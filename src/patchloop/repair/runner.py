import time
from functools import partial
from pathlib import Path

from ..command_policy import PolicyContext
from ..command_runtime import CommandPolicy
from ..loop import RunInterrupted, RunResult, run
from ..tools import validate_tool_mode
from .artifacts import ArtifactStore
from .contracts import RepairResult, RepairTask, ValidationResult
from .verifier import RunnerFactory, verify_patch
from .workspace import WorktreeWorkspace


class RepairRunner:
    """Run one coding attempt, then verify its exact patch from a clean base."""

    def __init__(
        self,
        task: RepairTask,
        artifacts_root: Path,
        runner_factory: RunnerFactory,
        *,
        timeline: bool = False,
        tool_mode: str = "bash",
    ):
        validate_tool_mode(tool_mode)
        self.task = task
        self.artifacts = ArtifactStore(Path(artifacts_root))
        self.runner_factory = runner_factory
        self.timeline = timeline
        self.tool_mode = tool_mode

    def run(self, llm) -> RepairResult:
        self.artifacts.require_empty()
        started = time.time()
        event = self.artifacts.event if self.timeline else None
        self.artifacts.write_task(self.task)
        self.artifacts.event(
            "run_started",
            task_id=self.task.task_id,
            base_sha=self.task.base_sha,
            **({"timeline_version": 1} if event else {}),
        )
        patch = ""
        execution = None
        error = ""
        interruption = None
        try:
            with WorktreeWorkspace(self.task.repo_path, self.task.base_sha) as workspace:
                self.artifacts.event("workspace_ready", base_sha=self.task.base_sha)
                with self.runner_factory(workspace.path, self.task.workdir) as runner:
                    command_policy = None
                    snapshot = None
                    if event:
                        cwd = str(runner.workdir)
                        root = (
                            cwd
                            if self.task.workdir == "."
                            else cwd.removesuffix(f"/{self.task.workdir}")
                        )
                        command_policy = CommandPolicy("audit", PolicyContext(root, cwd))
                        snapshot = partial(runner.snapshot, self.task.base_sha)
                    execution = run(
                        self.task.goal,
                        llm,
                        runner,
                        max_turns=self.task.limits.max_model_calls,
                        timeout=self.task.limits.command_timeout_seconds,
                        traj_dir=self.artifacts.root / "trajectory",
                        budget_reminders=self.task.budget_reminders,
                        explicit_finish=self.task.explicit_finish,
                        run_id=self.task.task_id,
                        capture_errors=True,
                        command_policy=command_policy,
                        on_event=event,
                        snapshot=snapshot,
                        tool_mode=self.tool_mode,
                    )
                    patch = execution.patch
                    error = execution.error
                self.artifacts.event(
                    "execution_finished",
                    stop_reason=execution.stop_reason,
                    finished=execution.finished,
                    patch_present=bool(patch),
                    **(
                        {"usage": execution.usage_totals(), "error": execution.error}
                        if event
                        else {}
                    ),
                )
        except RunInterrupted as exc:
            interruption = exc
            execution = exc.result
            patch, error = execution.patch, execution.error
            self.artifacts.event(
                "execution_interrupted",
                error=error,
                **({"usage": execution.usage_totals()} if event else {}),
            )
        except KeyboardInterrupt as exc:
            interruption = exc
            error = "repair interrupted"
            self.artifacts.event("execution_interrupted", error=error)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            self.artifacts.event("execution_error", error=error)

        patch_hash = self.artifacts.write_patch(patch)
        execution = execution or RunResult(
            run_id=self.task.task_id, stop_reason="error", error=error
        )
        if error:
            validation = ValidationResult(
                status="inconclusive",
                profile_id=self.task.verification.id,
                command=self.task.verification.command,
                base_sha=self.task.base_sha,
                patch_sha256=patch_hash or None,
                error=f"execution failed; verification not run: {error}",
            )
        else:
            try:
                validation = verify_patch(self.task, patch, self.runner_factory, on_event=event)
            except (Exception, KeyboardInterrupt) as exc:
                if isinstance(exc, KeyboardInterrupt):
                    interruption = exc
                    error = "verification interrupted"
                validation = ValidationResult(
                    status="inconclusive",
                    profile_id=self.task.verification.id,
                    command=self.task.verification.command,
                    base_sha=self.task.base_sha,
                    patch_sha256=patch_hash or None,
                    error=f"{type(exc).__name__}: {exc}",
                )
                self.artifacts.event("validation_error", error=validation.error)
        self.artifacts.write_validation(validation)
        self.artifacts.event(
            "validation_finished",
            status=validation.status,
            patch_sha256=patch_hash or None,
            exit_code=validation.exit_code,
            **({"error": validation.error} if event else {}),
        )
        result = RepairResult(
            task_id=self.task.task_id,
            execution_status="interrupted"
            if interruption is not None
            else "error"
            if error
            else "completed"
            if execution.finished
            else "interrupted",
            validation_status=validation.status,
            stop_reason="interrupted"
            if interruption is not None
            else "error"
            if error
            else execution.stop_reason,
            patch=patch,
            validation=validation,
            artifacts_dir=self.artifacts.root,
            error=error,
            turns=execution.turns,
            prompt_tokens=execution.prompt_tokens,
            cached_tokens=execution.cached_tokens,
            completion_tokens=execution.completion_tokens,
            cost=execution.cost,
            seconds=round(time.time() - started, 1),
        )
        self.artifacts.write_summary(result.to_dict())
        self.artifacts.event(
            "run_finished",
            execution_status=result.execution_status,
            validation_status=result.validation_status,
        )
        if interruption is not None:
            raise interruption
        return result
