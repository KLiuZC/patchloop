import json
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .llm import LLM, estimate_cost
from .eval_usage import normalize_usage
from .command_runtime import COUNT_FIELDS, CommandPolicy, count_policy_event
from .output_store import OutputStore, summarize_output
from .prompts import (
    FINISH_REQUIRED,
    STRUCTURED_FINISH_REQUIRED,
    build_system_prompt,
    budget_reminder,
)
from .tools import (
    FINISH_TOOL,
    MAX_OUTPUT_CHARS,
    STRUCTURED_BASH_TOOL,
    STRUCTURED_TOOLS,
    TOOLS,
    bash,
    structured_arguments,
    truncate,
    validate_tool_mode,
)
from .trajectory import EventSink, Trajectory, record_command


@dataclass
class RunResult:
    run_id: str
    turns: int = 0
    finished: bool = False  # the model stopped on its own rather than hitting max_turns
    final_message: str = ""
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost: float | None = None
    seconds: float = 0.0
    patch: str = ""
    budget_reminders_sent: int = 0
    stop_reason: str = "max_turns"
    error: str = ""
    command_policy_counts: dict[str, int] = field(default_factory=dict)
    model_calls_attempted: int = 0
    http_attempts: int | None = 0
    unreported_http_attempts: int = 0
    missing_usage: bool = False
    known_cost: float | None = None

    def usage_totals(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "cost": self.cost,
            "known_cost": self.known_cost,
        }


class RunInterrupted(KeyboardInterrupt):
    def __init__(self, result: RunResult):
        super().__init__("run interrupted")
        self.result = result


def cached_tokens_of(usage) -> int:
    """Prompt tokens served from the provider's cache; the field name differs per provider."""
    hit = getattr(usage, "prompt_cache_hit_tokens", None)  # DeepSeek
    if hit is None:
        details = getattr(usage, "prompt_tokens_details", None)  # OpenAI-style, e.g. GLM
        hit = getattr(details, "cached_tokens", None) if details else None
    return int(hit or 0)


def run(
    task: str,
    llm: LLM,
    runner,
    max_turns: int = 30,
    timeout: int = 60,
    traj_dir: Path = Path("traj"),
    on_turn: Callable[[int, dict, list[dict]], None] | None = None,
    run_id: str | None = None,
    budget_reminders: bool = False,
    explicit_finish: bool = False,
    capture_errors: bool = False,
    command_policy: CommandPolicy | None = None,
    on_policy: Callable[[dict], None] | None = None,
    on_event: EventSink | None = None,
    snapshot: Callable[[], str] | None = None,
    tool_mode: str = "bash",
) -> RunResult:
    validate_tool_mode(tool_mode)
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    run_started = time.time()
    result = RunResult(run_id=run_id)
    if command_policy is not None and command_policy.mode != "off":
        if command_policy.context.cwd != (str(runner.workdir).rstrip("/") or "/"):
            raise ValueError("command policy cwd must match the runner workdir")
        result.command_policy_counts = dict.fromkeys(COUNT_FIELDS, 0)
    traj_dir = Path(traj_dir)
    traj_path = traj_dir / f"{run_id}.jsonl"
    patch_path = traj_dir / f"{run_id}.patch"
    store = OutputStore(traj_dir) if tool_mode == "structured" else None
    excluded_paths = _artifact_exclusions(runner, traj_path, patch_path, store) if store else ()
    system_prompt = build_system_prompt(
        runner.environment, runner.workdir, max_turns, explicit_finish, tool_mode=tool_mode
    )
    tools = [STRUCTURED_BASH_TOOL, *STRUCTURED_TOOLS] if store else TOOLS
    if explicit_finish:
        tools = [*tools, FINISH_TOOL]
    traj = Trajectory(
        traj_path,
        meta={
            "task": task,
            **runner.describe(),
            "provider": llm.provider,
            "model": llm.model,
            "max_turns": max_turns,
            "timeout": timeout,
            "budget_reminders": budget_reminders,
            "explicit_finish": explicit_finish,
            "tool_mode": tool_mode,
            "system_prompt": system_prompt,
            "command_policy": command_policy.metadata() if command_policy else {"mode": "off"},
        },
    )
    messages = [
        {
            "role": "system",
            "content": system_prompt,
        },
        {"role": "user", "content": task},
    ]

    failure = None
    try:
        for turn in range(1, max_turns + 1):
            started = time.time()
            reminder = (
                budget_reminder(turn, max_turns, explicit_finish) if budget_reminders else None
            )
            if reminder:
                # All previous tool results are already in messages; never split a tool-call group.
                messages.append(reminder)
                traj.budget_reminder(turn, max_turns - turn + 1, reminder)
                result.budget_reminders_sent += 1
            result.model_calls_attempted += 1
            usage = None
            try:
                msg, usage = llm.chat(messages, tools)
            except (Exception, KeyboardInterrupt):
                usage = getattr(llm, "last_usage", None)
                if getattr(llm, "last_response_received", False):
                    result.turns = turn
                    turn_usage = _accumulate_usage(result, usage)
                    traj.turn(
                        turn=turn,
                        assistant={"role": "assistant", "content": ""},
                        tools=[],
                        usage=turn_usage,
                        error="model response decoding failed",
                        seconds=round(time.time() - started, 2),
                    )
                raise
            finally:
                attempts = getattr(llm, "last_http_attempts", None)
                if type(attempts) is int and attempts >= 0:
                    if result.http_attempts is not None:
                        result.http_attempts += attempts
                    result.unreported_http_attempts += max(
                        0, attempts - int(normalize_usage(usage) is not None)
                    )
                else:
                    result.http_attempts = None
            result.turns = turn
            turn_usage = _accumulate_usage(result, usage)
            try:
                assistant = _assistant_message(msg)
            except (Exception, KeyboardInterrupt):
                traj.turn(
                    turn=turn,
                    assistant={"role": "assistant", "content": ""},
                    tools=[],
                    usage=turn_usage,
                    error="assistant message normalization failed",
                    seconds=round(time.time() - started, 2),
                )
                raise
            if on_event:
                _update_cost(result, llm.model)
                on_event(
                    "model_response",
                    turn=turn,
                    content=assistant["content"],
                    reasoning_content=assistant.get("reasoning_content"),
                    usage=result.usage_totals(),
                )
            messages.append(assistant)
            tool_records = []
            calls = msg.tool_calls or []
            submission = None

            def record_policy(event):
                traj.command_policy(turn=turn, **event)
                count_policy_event(result.command_policy_counts, event)
                if on_policy:
                    on_policy({"turn": turn, **event})
                if on_event:
                    on_event("command_policy", turn=turn, phase="repair", **event)

            try:
                for call in calls:
                    name = call.function.name
                    record = {"id": call.id, "name": name, "arguments": call.function.arguments}

                    def bound_output(output: str, command: str = "") -> str:
                        if store is None or len(output) <= MAX_OUTPUT_CHARS:
                            return output
                        meta = store.save(output)
                        traj.output_event(
                            "output_offloaded",
                            turn=turn,
                            tool_call_id=call.id,
                            tool_name=name,
                            **meta,
                        )
                        record["output_id"] = meta["output_id"]
                        return summarize_output(output, meta, command)

                    if explicit_finish and name == "finish":
                        if len(calls) != 1:
                            output = "finish was not accepted: call it alone after reading all other tool results."
                        else:
                            try:
                                submission = _finish_summary(call.function.arguments)
                            except ValueError as e:
                                output = f"invalid finish arguments: {e}"
                            else:
                                output = "Submission accepted. Evaluation has not been performed by this tool."
                    elif store is not None and name != "bash":
                        output = _execute_structured(
                            record,
                            runner,
                            timeout,
                            store,
                            excluded_paths,
                            command_policy=command_policy,
                            bound_output=bound_output,
                            on_event=on_event,
                            turn=turn,
                        )
                        if name == "read_output":
                            traj.output_event(
                                "output_read",
                                turn=turn,
                                tool_call_id=call.id,
                                **{
                                    field: record[field]
                                    for field in (
                                        "output_id",
                                        "range",
                                        "lines_read",
                                        "bytes_read",
                                        "error_code",
                                    )
                                    if field in record
                                },
                            )
                    else:
                        output = _execute(
                            call,
                            runner,
                            timeout,
                            command_policy=command_policy,
                            on_policy=record_policy,
                            on_event=on_event,
                            turn=turn,
                            bound_output=bound_output if store is not None else None,
                            record=record if store is not None else None,
                        )
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
                    tool_records.append({**record, "output": output})

            finally:
                traj.turn(
                    turn=turn,
                    assistant=assistant,
                    tools=tool_records,
                    usage=turn_usage,
                    seconds=round(time.time() - started, 2),
                )
            if on_turn:
                on_turn(turn, assistant, tool_records)
            if snapshot and on_event:
                try:
                    patch = snapshot()
                except Exception as exc:
                    on_event(
                        "patch_snapshot_error", turn=turn, error=f"{type(exc).__name__}: {exc}"
                    )
                else:
                    on_event("patch_snapshot", turn=turn, patch=patch)

            if submission is not None:
                result.finished = True
                result.final_message = submission
                result.stop_reason = "finish"
                if on_event:
                    on_event("model_summary", turn=turn, content=submission)
                break
            if not calls:
                if not explicit_finish:
                    result.finished = True
                    result.final_message = msg.content or ""
                    result.stop_reason = "no_tool_calls"
                    break
                if turn < max_turns:
                    feedback = {
                        "role": "user",
                        "content": STRUCTURED_FINISH_REQUIRED if store else FINISH_REQUIRED,
                    }
                    messages.append(feedback)
                    traj.finish_required(turn + 1, feedback)

    except (Exception, KeyboardInterrupt) as exc:
        failure = exc
        result.finished = False
        result.stop_reason = "interrupted" if isinstance(exc, KeyboardInterrupt) else "error"
        result.error = f"{type(exc).__name__}: {exc}"

    # Repair callers own disposable workspaces and opt into snapshots on error.
    # Legacy callers may use the user's index: preserve it on a failed request.
    def collect_patch():
        return runner.diff(excluded_paths=excluded_paths) if excluded_paths else runner.diff()

    if failure is None or capture_errors:
        try:
            result.patch = collect_patch()
            if result.patch:
                patch_path.write_text(result.patch, encoding="utf-8")
        except KeyboardInterrupt as exc:
            failure = exc
            result.finished = False
            result.stop_reason = "interrupted"
            result.error += ("; " if result.error else "") + "patch snapshot interrupted"
            if capture_errors:
                # The caller still owns a live disposable checkout. Retry once
                # before cleanup, and retain received usage even if retry fails.
                try:
                    result.patch = collect_patch()
                    if result.patch:
                        patch_path.write_text(result.patch, encoding="utf-8")
                except (Exception, KeyboardInterrupt) as retry_error:
                    result.error += f"; patch snapshot retry failed: {type(retry_error).__name__}: {retry_error}"
        except Exception as exc:
            failure = failure or exc
            result.finished = False
            result.stop_reason = "error"
            result.error += (
                "; " if result.error else ""
            ) + f"patch snapshot failed: {type(exc).__name__}: {exc}"
    result.seconds = round(time.time() - run_started, 1)
    _update_cost(result, llm.model, failed=failure is not None)
    try:
        traj.close(result)
    except KeyboardInterrupt as exc:
        result.finished = False
        result.stop_reason = "interrupted"
        result.error += ("; " if result.error else "") + "trajectory finalization interrupted"
        result.cost = None
        if capture_errors:
            raise RunInterrupted(result) from exc
        raise
    if isinstance(failure, KeyboardInterrupt) and capture_errors:
        raise RunInterrupted(result) from failure
    if failure is not None and not capture_errors:
        raise failure
    return result


def _accumulate_usage(result, usage):
    counts = normalize_usage(usage)
    if counts is not None:
        for name, value in counts.items():
            setattr(result, name, getattr(result, name) + value)
    else:
        result.missing_usage = True
    return counts


def _update_cost(result: RunResult, model: str, *, failed: bool = False) -> None:
    result.known_cost = estimate_cost(
        model, result.prompt_tokens, result.cached_tokens, result.completion_tokens
    )
    result.cost = (
        result.known_cost
        if not result.missing_usage and not result.unreported_http_attempts and not failed
        else None
    )


def _finish_summary(arguments: str) -> str:
    try:
        args = json.loads(arguments)
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError("expected JSON with a non-empty string field 'summary'") from e
    if not isinstance(args, dict) or set(args) != {"summary"}:
        raise ValueError("expected exactly one field: 'summary'")
    summary = args["summary"]
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("'summary' must be a non-empty string")
    return summary.strip()


def _assistant_message(msg) -> dict:
    """Normalise the SDK message into the plain dict the next request (and the log) needs."""
    out = {"role": "assistant", "content": msg.content or ""}
    # thinking models put their chain of thought here; DeepSeek rejects later
    # tool-calling requests with a 400 unless every earlier turn's copy is sent back
    reasoning = getattr(msg, "reasoning_content", None)
    if reasoning:
        out["reasoning_content"] = reasoning
    if msg.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.function.name, "arguments": call.function.arguments},
            }
            for call in msg.tool_calls
        ]
    return out


def _artifact_exclusions(runner, trajectory, patch, store):
    directory = runner.workspace_path(trajectory.parent)
    if directory and directory != ".":
        return (directory,)
    return tuple(
        relative
        for path in (trajectory, patch, store.path)
        if (relative := runner.workspace_path(path))
    )


def _execute_structured(
    record, runner, timeout, store, excluded_paths, *, command_policy, bound_output, on_event, turn
):
    name = record["name"]
    try:
        args = structured_arguments(name, record["arguments"])
    except KeyError:
        record["error_code"] = "unknown_tool"
        return f"unknown tool {name!r}"
    except ValueError as exc:
        record["error_code"] = "invalid_arguments"
        return f"invalid arguments: {exc}"

    label = (
        name
        + " "
        + json.dumps(
            {key: value for key, value in args.items() if key not in {"old_str", "new_str"}},
            ensure_ascii=True,
        )
    )
    log = (
        record_command(
            on_event, truncate(label), tool_call_id=record["id"], phase="repair", turn=turn
        )
        if on_event
        else nullcontext()
    )
    with log as outcome:
        if name == "read_output":
            record["output_id"] = args["output_id"]
            record["range"] = {key: value for key, value in args.items() if key != "output_id"}
            reply = store.read(**args)
        else:
            context = (
                command_policy.context
                if command_policy and command_policy.mode == "enforce"
                else None
            )
            reply = runner.run_workspace_tool(
                {
                    "name": name,
                    "arguments": args,
                    "excluded_paths": excluded_paths,
                    "workdir": str(runner.workdir),
                    "policy_root": context.repository_root if context else None,
                },
                timeout,
            )
        output = reply.pop("output")
        record.update(reply)
        if name != "read_output":
            output = bound_output(output)
        if outcome is not None:
            error_code = record.get("error_code", "")
            outcome.update(output=output, error=error_code, timed_out=error_code == "timeout")
        return output


def _execute(
    call,
    runner,
    timeout: int,
    *,
    command_policy=None,
    on_policy=None,
    on_event=None,
    turn=None,
    bound_output=None,
    record=None,
) -> str:
    if call.function.name != "bash":
        return f"unknown tool {call.function.name!r}; only `bash` is available"
    try:
        args = json.loads(call.function.arguments)
        cmd = args.get("cmd", args.get("command"))  # models drift to "command" now and then
        if cmd is None:
            raise KeyError("cmd")
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as e:
        # fed back to the model so it can retry with well-formed arguments
        if record is not None:
            record["error_code"] = "invalid_arguments"
        return f"invalid arguments ({e}); expected a JSON object with a string field 'cmd'"
    if not isinstance(cmd, str):
        if record is not None:
            record["error_code"] = "invalid_arguments"
        return "invalid arguments: 'cmd' must be a string"
    log = (
        record_command(on_event, cmd, tool_call_id=call.id, phase="repair", turn=turn)
        if on_event
        else nullcontext()
    )
    with log as outcome:
        if command_policy is not None:
            event = command_policy.inspect(cmd, call.id)
            if event is not None:
                if on_policy:
                    on_policy(event)
                if event["action"] == "block":
                    output = command_policy.rejection(event)
                    if record is not None:
                        record["error_code"] = "command_blocked"
                    if outcome is not None:
                        outcome.update(output=output, blocked=True)
                    return output
        if outcome is None and bound_output is None:
            return bash(cmd, runner, timeout=timeout)
        completed = runner.run_result(cmd, timeout)
        display = completed.display(timeout)
        output = (
            bound_output(display, cmd) if bound_output else truncate(display)
        ) or "[no output]"
        if record is not None:
            record.update(exit_code=completed.exit_code, timed_out=completed.timed_out)
        if outcome is not None:
            outcome.update(
                output=output, exit_code=completed.exit_code, timed_out=completed.timed_out
            )
        return output
