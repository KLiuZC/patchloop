import json
from types import SimpleNamespace

import pytest

from patchloop.loop import run
from patchloop.sandbox import LocalRunner


class FakeLLM:
    provider = "fake"
    model = "fake"

    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []
        self.tool_definitions = []

    def chat(self, messages, tools):
        self.requests.append([dict(m) for m in messages])
        self.tool_definitions.append(list(tools))
        return next(self.replies), SimpleNamespace(prompt_tokens=10, completion_tokens=5)


def message(content=None, tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


def tool_call(call_id, arguments, name="bash"):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


def test_tool_output_is_fed_back_and_run_finishes(tmp_path):
    llm = FakeLLM(
        [
            message(tool_calls=[tool_call("c1", '{"cmd": "echo hi"}')]),
            message(content="done"),
        ]
    )
    result = run("task", llm, LocalRunner(tmp_path), traj_dir=tmp_path / "traj")

    assert result.finished
    assert result.turns == 2
    assert result.final_message == "done"
    tool_msg = llm.requests[1][-1]
    assert tool_msg["role"] == "tool"
    assert tool_msg["tool_call_id"] == "c1"
    assert "hi" in tool_msg["content"]


def test_tool_exception_keeps_received_usage_and_response(tmp_path):
    class BrokenRunner(LocalRunner):
        def run(self, cmd, timeout):
            raise RuntimeError("container disappeared")

    llm = FakeLLM([message(tool_calls=[tool_call("c1", '{"cmd":"echo hi"}')])])
    result = run(
        "task", llm, BrokenRunner(tmp_path), traj_dir=tmp_path / "traj", capture_errors=True
    )
    assert result.stop_reason == "error" and not result.finished
    assert result.prompt_tokens == 10 and result.completion_tokens == 5
    rows = [
        json.loads(line)
        for line in (tmp_path / "traj" / f"{result.run_id}.jsonl").read_text().splitlines()
    ]
    assert rows[-2]["assistant"]["tool_calls"][0]["id"] == "c1"
    assert "container disappeared" in rows[-1]["error"]


def test_failed_default_run_preserves_existing_staged_files(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        ).stdout

    git("init", "-q")
    (tmp_path / "file.txt").write_text("base\n")
    git("add", ".")
    git("-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "base")
    (tmp_path / "file.txt").write_text("user's staged change\n")
    git("add", "file.txt")
    before = git("diff", "--cached")
    assert before
    with pytest.raises(StopIteration):
        run("task", FakeLLM([]), LocalRunner(tmp_path), traj_dir=tmp_path / "traj")
    assert git("diff", "--cached") == before


def test_bad_arguments_are_reported_to_the_model(tmp_path):
    llm = FakeLLM(
        [
            message(tool_calls=[tool_call("c1", "{not json")]),
            message(content="ok"),
        ]
    )
    run("task", llm, LocalRunner(tmp_path), traj_dir=tmp_path / "traj")
    assert "invalid arguments" in llm.requests[1][-1]["content"]


def test_max_turns_stops_the_run(tmp_path):
    llm = FakeLLM([message(tool_calls=[tool_call(f"c{i}", '{"cmd": "true"}')]) for i in range(5)])
    result = run("task", llm, LocalRunner(tmp_path), max_turns=3, traj_dir=tmp_path / "traj")
    assert not result.finished
    assert result.turns == 3


def test_trajectory_has_meta_turns_and_result(tmp_path):
    llm = FakeLLM(
        [
            message(tool_calls=[tool_call("c1", '{"cmd": "true"}')]),
            message(content="done"),
        ]
    )
    result = run("task", llm, LocalRunner(tmp_path), traj_dir=tmp_path / "traj")
    lines = [
        json.loads(line)
        for line in (tmp_path / "traj" / f"{result.run_id}.jsonl").read_text().splitlines()
    ]
    assert [line["type"] for line in lines] == ["meta", "turn", "turn", "result"]
    assert lines[0]["task"] == "task"
    assert lines[-1]["prompt_tokens"] == 20


def test_reasoning_content_is_echoed_back(tmp_path):
    first = message(tool_calls=[tool_call("c1", '{"cmd": "true"}')])
    first.reasoning_content = "think"
    llm = FakeLLM([first, message(content="ok")])
    run("task", llm, LocalRunner(tmp_path), traj_dir=tmp_path / "traj")
    assistant = llm.requests[1][-2]
    assert assistant["role"] == "assistant"
    assert assistant["reasoning_content"] == "think"


@pytest.mark.parametrize("explicit_finish", [False, True])
def test_patch_is_collected_and_saved(tmp_path, explicit_finish):
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    (tmp_path / "f.txt").write_text("one\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)

    last = (
        message(tool_calls=[tool_call("end", '{"summary": "Added two"}', name="finish")])
        if explicit_finish
        else message(content="done")
    )
    llm = FakeLLM(
        [
            message(tool_calls=[tool_call("c1", '{"cmd": "echo two >> f.txt"}')]),
            last,
        ]
    )
    result = run(
        "task",
        llm,
        LocalRunner(tmp_path),
        traj_dir=tmp_path / "traj",
        explicit_finish=explicit_finish,
    )
    assert "+two" in result.patch
    assert (tmp_path / "traj" / f"{result.run_id}.patch").read_text() == result.patch
    assert result.finished and result.stop_reason == (
        "finish" if explicit_finish else "no_tool_calls"
    )


def test_run_id_names_the_trajectory_and_cache_hits_are_counted(tmp_path):
    class Usage:
        prompt_tokens = 100
        completion_tokens = 5
        prompt_cache_hit_tokens = 60

    class CachingLLM(FakeLLM):
        def chat(self, messages, tools):
            self.requests.append([dict(m) for m in messages])
            return next(self.replies), Usage()

    llm = CachingLLM([message(content="done")])
    result = run(
        "task", llm, LocalRunner(tmp_path), traj_dir=tmp_path / "traj", run_id="my-instance"
    )
    assert result.run_id == "my-instance"
    assert (tmp_path / "traj" / "my-instance.jsonl").exists()
    assert result.prompt_tokens == 100 and result.cached_tokens == 60


def test_command_key_is_accepted_as_alias_for_cmd(tmp_path):
    llm = FakeLLM(
        [
            message(tool_calls=[tool_call("c1", '{"command": "echo aliased"}')]),
            message(content="ok"),
        ]
    )
    run("task", llm, LocalRunner(tmp_path), traj_dir=tmp_path / "traj")
    assert "aliased" in llm.requests[1][-1]["content"]


class MemoryRunner(LocalRunner):
    def run(self, cmd, timeout):
        return "tool completed"

    def diff(self):
        return ""


def repeated_calls(count):
    # Two tool calls per response verify that budget is counted by model calls.
    return [
        message(
            tool_calls=[
                tool_call(f"{i}-a", '{"cmd": "true"}'),
                tool_call(f"{i}-b", '{"cmd": "true"}'),
            ]
        )
        for i in range(count)
    ]


def test_reminders_follow_all_tool_results_at_exact_turns(tmp_path):
    llm = FakeLLM(repeated_calls(40))
    result = run(
        "task",
        llm,
        MemoryRunner(tmp_path),
        max_turns=40,
        traj_dir=tmp_path,
        run_id="enabled",
        budget_reminders=True,
    )
    assert result.turns == 40 and not result.finished
    assert result.budget_reminders_sent == 2
    assert [i + 1 for i, req in enumerate(llm.requests) if req[-1]["role"] == "user"] == [1, 21, 36]
    for turn, remaining in [(21, 20), (36, 5)]:
        req = llm.requests[turn - 1]
        assert f"{remaining} model calls remain" in req[-1]["content"]
        assert [m["role"] for m in req[-4:]] == ["assistant", "tool", "tool", "user"]
        assert {m["tool_call_id"] for m in req[-3:-1]} == {c["id"] for c in req[-4]["tool_calls"]}
    rows = [json.loads(line) for line in (tmp_path / "enabled.jsonl").read_text().splitlines()]
    assert rows[0]["budget_reminders"] is True
    reminders = [r for r in rows if r["type"] == "budget_reminder"]
    assert [(r["turn"], r["remaining"]) for r in reminders] == [(21, 20), (36, 5)]
    for r in reminders:
        i = rows.index(r)
        assert rows[i - 1]["turn"] == r["turn"] - 1
        assert rows[i + 1]["type"] == "turn" and rows[i + 1]["turn"] == r["turn"]
        assert r["message"] == llm.requests[r["turn"] - 1][-1]


def test_default_off_preserves_original_conversation(tmp_path):
    implicit = FakeLLM(repeated_calls(40))
    explicit = FakeLLM(repeated_calls(40))
    for name, llm, options in [
        ("implicit", implicit, {}),
        ("explicit", explicit, {"budget_reminders": False}),
    ]:
        result = run(
            "task",
            llm,
            MemoryRunner(tmp_path),
            max_turns=40,
            traj_dir=tmp_path,
            run_id=name,
            **options,
        )
        assert result.budget_reminders_sent == 0
        assert all(m["role"] != "user" for req in llm.requests for m in req[2:])
        rows = [json.loads(line) for line in (tmp_path / f"{name}.jsonl").read_text().splitlines()]
        assert all(r["type"] != "budget_reminder" for r in rows)
    assert implicit.requests == explicit.requests


def test_early_finish_does_not_trigger_later_reminder(tmp_path):
    llm = FakeLLM([*repeated_calls(19), message(content="done")])
    result = run(
        "task", llm, MemoryRunner(tmp_path), max_turns=40, traj_dir=tmp_path, budget_reminders=True
    )
    assert result.finished and result.turns == 20 and result.budget_reminders_sent == 0


@pytest.mark.parametrize("limit,turns", [(30, [11, 26]), (20, [16]), (6, [2]), (5, []), (4, [])])
def test_reminders_with_other_budgets(tmp_path, limit, turns):
    llm = FakeLLM(repeated_calls(limit))
    run(
        "task",
        llm,
        MemoryRunner(tmp_path),
        max_turns=limit,
        traj_dir=tmp_path,
        budget_reminders=True,
    )
    assert [
        i + 1 for i, req in enumerate(llm.requests) if i > 0 and req[-1]["role"] == "user"
    ] == turns


def test_reminder_is_logged_before_a_failed_request(tmp_path):
    llm = FakeLLM(repeated_calls(20))
    with pytest.raises(StopIteration):
        run(
            "task",
            llm,
            MemoryRunner(tmp_path),
            max_turns=40,
            traj_dir=tmp_path,
            run_id="interrupted",
            budget_reminders=True,
        )
    rows = [json.loads(line) for line in (tmp_path / "interrupted.jsonl").read_text().splitlines()]
    assert rows[-2]["type"] == "budget_reminder" and rows[-2]["turn"] == 21
    assert rows[-1]["type"] == "result" and rows[-1]["stop_reason"] == "error"
    assert rows[-1]["turns"] == 20


def finish_message(summary="Completed task"):
    return message(tool_calls=[tool_call("end", json.dumps({"summary": summary}), name="finish")])


def test_finish_submits_summary_without_running_a_command(tmp_path):
    class NoCommandRunner(MemoryRunner):
        def run(self, cmd, timeout):
            pytest.fail("finish must not execute a shell command")

    llm = FakeLLM([finish_message("  No changes needed  ")])
    result = run(
        "task",
        llm,
        NoCommandRunner(tmp_path),
        explicit_finish=True,
        traj_dir=tmp_path,
        run_id="finish",
    )
    assert result.finished and result.turns == 1 and result.stop_reason == "finish"
    assert result.final_message == "No changes needed" and result.patch == ""
    assert [t["function"]["name"] for t in llm.tool_definitions[0]] == ["bash", "finish"]
    rows = [json.loads(line) for line in (tmp_path / "finish.jsonl").read_text().splitlines()]
    assert rows[0]["explicit_finish"] is True
    assert rows[1]["tools"][0]["id"] == "end"
    assert "Submission accepted" in rows[1]["tools"][0]["output"]
    assert rows[-1]["final_message"] == "No changes needed"
    assert rows[-1]["stop_reason"] == "finish"


def test_text_reply_in_finish_mode_gets_feedback_then_can_submit(tmp_path):
    llm = FakeLLM([message(content="Done."), finish_message()])
    result = run(
        "task",
        llm,
        MemoryRunner(tmp_path),
        explicit_finish=True,
        traj_dir=tmp_path,
        run_id="feedback",
    )
    assert result.finished and result.turns == 2
    feedback = llm.requests[1][-1]
    assert feedback["role"] == "user" and "does not submit" in feedback["content"]
    rows = [json.loads(line) for line in (tmp_path / "feedback.jsonl").read_text().splitlines()]
    assert [r["type"] for r in rows] == ["meta", "turn", "finish_required", "turn", "result"]
    assert rows[2]["turn"] == 2 and rows[2]["message"] == feedback


def test_text_replies_cannot_bypass_turn_limit_in_finish_mode(tmp_path):
    llm = FakeLLM([message(content="Done.") for _ in range(3)])
    result = run(
        "task", llm, MemoryRunner(tmp_path), explicit_finish=True, max_turns=3, traj_dir=tmp_path
    )
    assert not result.finished and result.turns == 3 and result.stop_reason == "max_turns"
    assert result.final_message == ""


@pytest.mark.parametrize(
    "arguments",
    [
        "{bad",
        "[]",
        "null",
        "{}",
        '{"summary": 3}',
        '{"summary": "  "}',
        '{"summary": "ok", "extra": 1}',
    ],
)
def test_invalid_finish_does_not_submit_and_model_can_retry(tmp_path, arguments):
    llm = FakeLLM(
        [message(tool_calls=[tool_call("invalid", arguments, "finish")]), finish_message()]
    )
    result = run("task", llm, MemoryRunner(tmp_path), explicit_finish=True, traj_dir=tmp_path)
    assert result.finished and result.turns == 2
    assert llm.requests[1][-1]["tool_call_id"] == "invalid"
    assert "invalid finish arguments" in llm.requests[1][-1]["content"]


@pytest.mark.parametrize("finish_first", [True, False])
def test_finish_cannot_skip_other_calls_in_same_response(tmp_path, finish_first):
    calls = [tool_call("end", '{"summary":"done"}', "finish"), tool_call("work", '{"cmd":"true"}')]
    if not finish_first:
        calls.reverse()
    llm = FakeLLM([message(tool_calls=calls), finish_message()])
    result = run("task", llm, MemoryRunner(tmp_path), explicit_finish=True, traj_dir=tmp_path)
    assert result.finished and result.turns == 2
    outputs = {m["tool_call_id"]: m["content"] for m in llm.requests[1] if m["role"] == "tool"}
    assert set(outputs) == {"end", "work"}
    assert "call it alone" in outputs["end"] and outputs["work"] == "tool completed"


def test_disabled_finish_tool_does_not_change_original_protocol(tmp_path):
    from patchloop.prompts import SYSTEM_PROMPT, BUDGET_REMINDER, budget_reminder
    from patchloop.tools import TOOLS

    llm = FakeLLM([finish_message(), message(content="done")])
    runner = MemoryRunner(tmp_path)
    result = run("task", llm, runner, max_turns=40, traj_dir=tmp_path)
    assert [t["function"]["name"] for t in TOOLS] == ["bash"]
    assert all([t["function"]["name"] for t in tools] == ["bash"] for tools in llm.tool_definitions)
    assert result.stop_reason == "no_tool_calls" and result.turns == 2
    assert "unknown tool" in llm.requests[1][-1]["content"]
    assert llm.requests[0][0]["content"] == SYSTEM_PROMPT.format(
        environment=runner.environment, workdir=runner.workdir, max_turns=40
    )
    assert budget_reminder(21, 40)["content"] == BUDGET_REMINDER.format(remaining=20)


def test_budget_reminder_and_system_prompt_agree_on_finish(tmp_path):
    llm = FakeLLM([*repeated_calls(35), finish_message()])
    result = run(
        "task",
        llm,
        MemoryRunner(tmp_path),
        explicit_finish=True,
        budget_reminders=True,
        max_turns=40,
        traj_dir=tmp_path,
    )
    assert result.finished and result.turns == 36 and result.budget_reminders_sent == 2
    assert "call `finish` alone" in llm.requests[0][0]["content"]
    assert "stop calling tools" not in llm.requests[0][0]["content"]
    for turn, remaining in [(21, 20), (36, 5)]:
        reminder = llm.requests[turn - 1][-1]["content"]
        assert f"{remaining} model calls remain" in reminder
        assert "call `finish` alone" in reminder and "stop calling tools" not in reminder


def test_structured_run_keeps_history_and_records_offloads_and_edits(tmp_path):
    import re
    import subprocess

    from patchloop.command_policy import PolicyContext
    from patchloop.command_runtime import CommandPolicy
    from patchloop.sandbox import CommandResult
    from patchloop.tool_metrics import summarize_tool_metrics
    from patchloop.tools import MAX_OUTPUT_CHARS

    repo = tmp_path / "project"
    repo.mkdir()
    for args in [
        ("init", "-q"),
        ("config", "user.email", "test@example.com"),
        ("config", "user.name", "Test"),
    ]:
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "math_ops.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "search.txt").write_text("".join(f"needle {i} {'x' * 150}\n" for i in range(65)))
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)

    test_output = "pytest start\n" + "test output\n" * 500 + "FAILED tests/test_math.py\n"

    class ScriptedRunner(LocalRunner):
        def run_result(self, cmd, timeout):
            if cmd == "pytest -q":
                return CommandResult(test_output, 1)
            if cmd.startswith("grep -R"):
                pytest.fail("the enforced policy must block this command")
            return super().run_result(cmd, timeout)

    def operation(call_id, name, **arguments):
        return tool_call(call_id, json.dumps(arguments), name)

    def output_id(content):
        return re.search(r"out-[0-9a-f]{32}", content).group()

    class ScriptedLLM(FakeLLM):
        def chat(self, messages, tools):
            request = len(self.requests) + 1
            tool_messages = {
                m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"
            }
            if request == 1:
                calls = [
                    operation("outside", "view_file", path="../secret"),
                    operation("search", "search_code", query="needle"),
                ]
            elif request == 2:
                calls = [
                    operation("view", "view_file", path="math_ops.py"),
                    operation(
                        "search-read",
                        "read_output",
                        output_id=output_id(tool_messages["search"]),
                        start_line=10,
                        end_line=12,
                    ),
                    operation("blocked", "bash", cmd="grep -R needle /"),
                    operation("test", "bash", cmd="pytest -q"),
                ]
            elif request == 3:
                test_id = output_id(tool_messages["test"])
                calls = [
                    operation(
                        "test-read", "read_output", output_id=test_id, start_line=275, end_line=275
                    ),
                    operation(
                        "read-error", "read_output", output_id=test_id, start_line=502, end_line=800
                    ),
                    operation(
                        "no-match", "edit_file", path="math_ops.py", old_str="missing", new_str="0"
                    ),
                    operation(
                        "duplicates", "edit_file", path="math_ops.py", old_str="a", new_str="1"
                    ),
                    operation(
                        "rollback", "edit_file", path="math_ops.py", old_str="a - b", new_str="("
                    ),
                ]
            elif request == 4:
                calls = [
                    operation(
                        "edit", "edit_file", path="math_ops.py", old_str="a - b", new_str="a + b"
                    )
                ]
            else:
                calls = [operation("finish", "finish", summary="Correct addition")]
            self.replies = iter([message(tool_calls=calls)])
            return super().chat(messages, tools)

    llm = ScriptedLLM([])
    timeline = []
    result = run(
        "fix addition",
        llm,
        ScriptedRunner(repo),
        traj_dir=repo / "traj",
        command_policy=CommandPolicy("enforce", PolicyContext(str(repo), str(repo))),
        on_event=lambda kind, **fields: timeline.append({"type": kind, **fields}),
        explicit_finish=True,
        tool_mode="structured",
    )
    assert result.finished and result.stop_reason == "finish"
    assert result.command_policy_counts["blocked"] == 1
    assert "+    return a + b" in result.patch and "traj/" not in result.patch
    for prior, later in zip(llm.requests, llm.requests[1:]):
        assert later[: len(prior)] == prior
    assert {tool["function"]["name"] for tool in llm.tool_definitions[0]} == {
        "bash",
        "search_code",
        "find_symbol",
        "view_file",
        "edit_file",
        "read_output",
        "finish",
    }
    results = {m["tool_call_id"]: m["content"] for m in llm.requests[-1] if m["role"] == "tool"}
    assert len(results["test"]) == MAX_OUTPUT_CHARS
    assert "FAILED tests/test_math.py" in results["test"]
    assert "search.txt:11:" in results["search-read"]
    assert results["test-read"].endswith("\ntest output\n")
    assert "edit rolled back" in results["rollback"]
    commands = {e["tool_call_id"]: e for e in timeline if e["type"] == "command_end"}
    assert commands["blocked"]["blocked"]
    assert commands["test"]["exit_code"] == 1
    assert commands["rollback"]["error"] == "syntax_rollback"
    assert commands["view"]["command"].startswith("view_file ")
    assert commands["test"]["output"] == results["test"]

    path = repo / "traj" / f"{result.run_id}.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    saved = [event for event in events if event["type"] == "output_offloaded"]
    assert len(saved) == 2
    assert (path.parent / saved[1]["output_path"]).read_text() == test_output + "\n[exit code 1]"
    assert [event.get("error_code") for event in events if event["type"] == "output_read"] == [
        None,
        None,
        "invalid_range",
    ]
    metrics = summarize_tool_metrics(path, ["math_ops.py"])
    assert metrics["edit_attempts"] == 4 and metrics["edit_failure_rate"] == 0.75
    assert metrics["edit_failures_by_reason"] == {
        "multiple_matches": 1,
        "no_match": 1,
        "syntax_rollback": 1,
    }
    assert metrics["first_edit_turn"] == 3 and metrics["first_successful_edit_turn"] == 4
    assert metrics["first_target_view_turn"] == 2 and metrics["outside_workspace_attempts"] == 2
    assert metrics["offloaded_outputs"] == 2
    assert metrics["offloaded_bytes"] == sum(event["bytes"] for event in saved)
    assert metrics["offloaded_lines"] == sum(event["lines"] for event in saved)
    assert metrics["output_read_calls"] == 3 and metrics["output_read_failures"] == 1
    assert metrics["output_lines_read"] == 4


def test_default_bash_mode_preserves_schema_prompt_and_truncation(tmp_path):
    from patchloop.prompts import SYSTEM_PROMPT
    from patchloop.tools import TOOLS, truncate

    stdout = "first" + "x" * 8000 + "last"

    class VerboseRunner(MemoryRunner):
        def run(self, cmd, timeout):
            return stdout

    runner = VerboseRunner(tmp_path)
    model = FakeLLM([message(tool_calls=[tool_call("run", '{"cmd":"test"}')]), message("done")])
    run("task", model, runner, traj_dir=tmp_path, run_id="baseline")
    assert model.tool_definitions[0] == TOOLS
    assert model.requests[0][0]["content"] == SYSTEM_PROMPT.format(
        environment=runner.environment, workdir=runner.workdir, max_turns=30
    )
    assert model.requests[1][-1]["content"] == truncate(stdout)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["baseline.jsonl"]
