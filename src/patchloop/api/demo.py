"""Read-only online demo: block writes, keep browsing, and seed canned evidence."""

import hashlib
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .models import ExecutionConfig, PathPolicy, ReviewRecord, TaskRecord, utc_timestamp
from .review import review_state
from .store import TaskStore

DEMO_TASK_ID = UUID("d5a0de00-0000-4000-8000-0000000000f5")
DEMO_REVIEW_ID = UUID("d5a0de00-0000-4000-8000-0000000000f6")
DEMO_REVIEW_REQUEST_ID = UUID("d5a0de00-0000-4000-8000-0000000000f7")
DEMO_WRITE_BODY = {
    "detail": "当前处于只读在线演示模式，禁止写操作。",
    "demo_mode": True,
    "error": "demo_read_only",
}
_TRUE_VALUES = {"1", "true", "yes", "on"}
_BASE_SOURCE = "def normalize_version(text):\n    return text\n"
_PARTIAL_SOURCE = (
    "def normalize_version(text):\n"
    '    if text.startswith("v"):\n'
    "        return text[1:]\n"
    "    return text\n"
)
_FINAL_SOURCE = (
    "def normalize_version(text):\n"
    '    if len(text) > 1 and text[0] == "v" and text[1].isdigit():\n'
    "        return text[1:]\n"
    "    return text\n"
)
_README = "# sample-repo\n\n离线演示用的最小示例。没有真实仓库、密钥、账号或私有数据。\n"
_VERIFY = "python -m pytest -q"


class ServiceStatus(BaseModel):
    status: str = "ok"
    demo_mode: bool


class ReadOnlyDemoMiddleware:
    """Reject every write method before a route can change state or call out."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("method") in {"POST", "PUT", "PATCH", "DELETE"}:
            await JSONResponse(status_code=403, content=DEMO_WRITE_BODY)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def demo_mode_enabled(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return explicit
    return os.environ.get("PATCHLOOP_DEMO_MODE", "").strip().lower() in _TRUE_VALUES


def resolve_db_path(db_path: Path | None) -> Path:
    if db_path is not None:
        return Path(db_path)
    return Path(os.environ.get("PATCHLOOP_DB_PATH", "data/tasks.sqlite3"))


def resolve_demo_root(db_path: Path, explicit: Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit)
    configured = os.environ.get("PATCHLOOP_DEMO_ROOT", "").strip()
    if configured:
        return Path(configured)
    return Path(db_path).expanduser().resolve().parent / "demo"


def normalize_host(value: str) -> str:
    host = value.strip().lower()
    if (
        not host
        or host == "*"
        or any(char in host for char in " /\\\x00")
        or ("*" in host and not (host.startswith("*.") and host.count("*") == 1))
    ):
        raise ValueError("allowed host must be an explicit hostname, or a *.example.com wildcard")
    return host


def parse_allowed_hosts(raw: str) -> list[str]:
    hosts = []
    for item in raw.split(","):
        if not item.strip():
            continue
        host = normalize_host(item)
        if host not in hosts:
            hosts.append(host)
    return hosts


def allowed_hosts_for(demo_mode: bool, explicit: list[str] | None = None) -> list[str]:
    """Keep the loopback default. Extra names apply only in demo mode, and only when set."""
    hosts = ["localhost", "127.0.0.1"]
    if not demo_mode:
        return hosts
    extra = (
        [normalize_host(item) for item in explicit]
        if explicit is not None
        else parse_allowed_hosts(os.environ.get("PATCHLOOP_ALLOWED_HOSTS", ""))
    )
    for host in extra:
        if host not in hosts:
            hosts.append(host)
    return hosts


def seed_demo_data(store: TaskStore, root: Path) -> UUID:
    """Install one finished task with review evidence and a replayable timeline.

    The sample is generated locally. It does not call a model, start a worker, or use the network.
    """
    root.mkdir(parents=True, exist_ok=True)
    existing = store.get(DEMO_TASK_ID)
    if _demo_ready(existing):
        return DEMO_TASK_ID
    if existing is not None:
        _delete_task(store, DEMO_TASK_ID)
        artifacts = existing.artifacts_dir
        if artifacts:
            shutil.rmtree(artifacts, ignore_errors=True)
    repo, base_sha, partial_patch, final_patch = _sample_repository(root / "sample-repo")
    now = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
    task = TaskRecord(
        task_id=DEMO_TASK_ID,
        repo_path=str(repo),
        workdir=".",
        base_sha=base_sha,
        goal=(
            "支持版本号字符串的单个小写 v 前缀。\n"
            "这是离线演示任务：只修改 calc.py，不修改测试，也不要访问网络。"
        ),
        verification_command=_VERIFY,
        status="queued",
        created_at=now,
        updated_at=now,
        execution=ExecutionConfig(
            image="demo/sample:local",
            provider="deepseek",
            model="demo-offline",
            platform="linux/amd64",
            max_model_calls=8,
            memory_mb=512,
        ),
        path_policy=PathPolicy(allowed_paths=["calc.py"]),
    )
    store.create(task)
    claimed = store.claim(root / "runs", DEMO_TASK_ID)
    if claimed is None or claimed.artifacts_dir is None:
        raise RuntimeError("demo task could not be prepared")
    artifacts = Path(claimed.artifacts_dir)
    artifacts.mkdir(parents=True, exist_ok=True)
    patch_bytes = final_patch.encode("utf-8")
    patch_hash = hashlib.sha256(patch_bytes).hexdigest()
    validation = _validation(base_sha, patch_hash)
    summary = {
        "task_id": str(DEMO_TASK_ID),
        "execution_status": "completed",
        "validation_status": "passed",
        "review_status": "pending",
        "stop_reason": "no_tool_calls",
        "patch": final_patch,
        "validation": validation,
        "artifacts_dir": claimed.artifacts_dir,
        "error": "",
        "prompt_tokens": 180,
        "cached_tokens": 0,
        "completion_tokens": 64,
        "cost": 0.0,
        "seconds": 12.0,
        "turns": 2,
    }
    _write_json(artifacts / "task.json", claimed.to_repair_task().to_dict())
    _write_json(artifacts / "validation.json", validation)
    _write_json(artifacts / "summary.json", summary)
    _write_json(
        artifacts / "runtime.json",
        {
            "image": "demo/sample:local",
            "platform": "linux/amd64",
            "container": None,
            "note": "离线演示记录，未创建容器，未调用模型。",
        },
    )
    (artifacts / "patch.diff").write_bytes(patch_bytes)
    events = _timeline(base_sha, partial_patch, final_patch)
    (artifacts / "events.jsonl").write_text(
        "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
        encoding="utf-8",
    )
    (artifacts / "trajectory" / f"{DEMO_TASK_ID}.jsonl").parent.mkdir(parents=True, exist_ok=True)
    (artifacts / "trajectory" / f"{DEMO_TASK_ID}.jsonl").write_text(
        json.dumps(
            {"type": "meta", "run_id": str(DEMO_TASK_ID), "note": "offline demo"},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    store.finish(
        DEMO_TASK_ID,
        status="completed",
        validation_status="passed",
        result=summary,
    )
    store.mark_clean(DEMO_TASK_ID)
    finished = store.get(DEMO_TASK_ID)
    if finished is None:
        raise RuntimeError("demo task disappeared while seeding")
    state = review_state(finished, None)
    if not state.can_accept or state.evidence is None:
        raise RuntimeError(state.reason or "demo evidence is not reviewable")
    record = ReviewRecord(
        review_id=DEMO_REVIEW_ID,
        task_id=DEMO_TASK_ID,
        revision=1,
        request_id=DEMO_REVIEW_REQUEST_ID,
        decision="accepted",
        comment="演示记录：补丁与验证证据一致，仅供浏览。",
        evidence=state.evidence,
        created_at=finished.finished_at or datetime.now(UTC),
    )
    with store._connection() as connection:
        connection.execute(
            """
            INSERT INTO task_reviews
                (review_id, task_id, revision, request_id, decision, comment, evidence_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record.review_id),
                str(record.task_id),
                record.revision,
                str(record.request_id),
                record.decision,
                record.comment,
                record.evidence.model_dump_json(),
                utc_timestamp(record.created_at),
            ),
        )
    return DEMO_TASK_ID


def _demo_ready(task: TaskRecord | None) -> bool:
    if task is None or task.status != "completed" or task.cleanup_pending or not task.artifacts_dir:
        return False
    root = Path(task.artifacts_dir)
    return (root / "events.jsonl").is_file() and (root / "patch.diff").is_file()


def _delete_task(store: TaskStore, task_id: UUID) -> None:
    key = str(task_id)
    with store._connection() as connection:
        connection.execute("DELETE FROM github_publications WHERE task_id = ?", (key,))
        connection.execute("DELETE FROM task_deliveries WHERE task_id = ?", (key,))
        connection.execute("DELETE FROM task_reviews WHERE task_id = ?", (key,))
        connection.execute("DELETE FROM issue_task_requests WHERE task_id = ?", (key,))
        connection.execute("DELETE FROM tasks WHERE task_id = ?", (key,))


def _sample_repository(repo: Path) -> tuple[Path, str, str, str]:
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    (repo / "calc.py").write_text(_BASE_SOURCE, encoding="utf-8")
    (repo / "README.md").write_text(_README, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "--local", "user.name", "Patchloop Demo")
    _git(repo, "config", "--local", "user.email", "demo@example.invalid")
    _git(repo, "config", "--local", "commit.gpgsign", "false")
    _git(repo, "add", "calc.py", "README.md")
    _git(repo, "commit", "-qm", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    partial = _diff_against_base(repo, _PARTIAL_SOURCE)
    final = _diff_against_base(repo, _FINAL_SOURCE)
    if not partial.strip() or not final.strip() or partial == final:
        raise RuntimeError("demo patches were not generated")
    return repo.resolve(), base_sha, partial, final


def _diff_against_base(repo: Path, source: str) -> str:
    (repo / "calc.py").write_text(source, encoding="utf-8")
    diff = _git(repo, "diff", "--", "calc.py")
    _git(repo, "checkout", "--", "calc.py")
    if not diff.endswith("\n"):
        diff += "\n"
    return diff


def _git(repo: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
            env=_git_env(),
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git is required to prepare the offline demo repository") from exc
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "git failed while preparing demo data")
    return result.stdout.strip() if args[:1] == ("rev-parse",) else result.stdout


def _git_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_AUTHOR_NAME="Patchloop Demo",
        GIT_AUTHOR_EMAIL="demo@example.invalid",
        GIT_COMMITTER_NAME="Patchloop Demo",
        GIT_COMMITTER_EMAIL="demo@example.invalid",
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def _validation(base_sha: str, patch_hash: str) -> dict:
    profile = {"base_sha": base_sha, "command": _VERIFY, "profile_id": "api"}
    baseline = {
        **profile,
        "status": "failed",
        "exit_code": 1,
        "output": "F..\n1 failed, 2 passed\n",
        "seconds": 0.4,
        "error": "",
    }
    candidate = {
        **profile,
        "status": "passed",
        "exit_code": 0,
        "output": "...\n3 passed\n",
        "seconds": 0.4,
        "error": "",
        "patch_sha256": patch_hash,
    }
    return {
        **profile,
        "status": "passed",
        "patch_sha256": patch_hash,
        "exit_code": 0,
        "output": "",
        "seconds": 0.8,
        "error": "",
        "baseline": baseline,
        "candidate": candidate,
    }


def _usage(prompt: int, completion: int) -> dict:
    return {
        "prompt_tokens": prompt,
        "cached_tokens": 0,
        "completion_tokens": completion,
        "cost": 0.0,
        "known_cost": 0.0,
    }


def _timeline(base_sha: str, partial_patch: str, final_patch: str) -> list[dict]:
    return [
        {
            "type": "run_started",
            "at": 1765526400.0,
            "task_id": str(DEMO_TASK_ID),
            "base_sha": base_sha,
            "timeline_version": 1,
        },
        {"type": "workspace_ready", "at": 1765526400.2, "base_sha": base_sha},
        {
            "type": "model_response",
            "at": 1765526401.0,
            "turn": 1,
            "content": "先看 calc.py 里的版本号解析，再补一个只接受小写 v 加数字的分支。",
            "usage": _usage(80, 24),
        },
        {
            "type": "command_policy",
            "at": 1765526401.1,
            "turn": 1,
            "phase": "repair",
            "classification": "allow",
            "action": "execute",
            "mode": "audit",
            "reason": "读取示例源码，允许执行。",
            "rule_ids": ["read"],
        },
        {
            "type": "command_start",
            "at": 1765526401.2,
            "turn": 1,
            "tool_call_id": "demo-read",
            "command": "sed -n 1,20p calc.py",
            "phase": "repair",
        },
        {
            "type": "command_end",
            "at": 1765526401.4,
            "turn": 1,
            "tool_call_id": "demo-read",
            "command": "sed -n 1,20p calc.py",
            "phase": "repair",
            "output": _BASE_SOURCE,
            "exit_code": 0,
            "timed_out": False,
            "error": "",
            "blocked": False,
            "seconds": 0.05,
        },
        {"type": "patch_snapshot", "at": 1765526402.0, "turn": 1, "patch": partial_patch},
        {
            "type": "command_start",
            "at": 1765526402.2,
            "turn": 1,
            "tool_call_id": "demo-test-1",
            "command": _VERIFY,
            "phase": "repair",
        },
        {
            "type": "command_end",
            "at": 1765526402.8,
            "turn": 1,
            "tool_call_id": "demo-test-1",
            "command": _VERIFY,
            "phase": "repair",
            "output": "F..\n1 failed, 2 passed\n",
            "exit_code": 1,
            "timed_out": False,
            "error": "",
            "blocked": False,
            "seconds": 0.4,
        },
        {
            "type": "model_response",
            "at": 1765526403.2,
            "turn": 2,
            "content": "上一轮把任意 v 前缀都去掉了。收窄为 v 后面紧跟数字再去掉前缀。",
            "usage": _usage(180, 64),
        },
        {"type": "patch_snapshot", "at": 1765526403.6, "turn": 2, "patch": final_patch},
        {
            "type": "command_start",
            "at": 1765526403.8,
            "turn": 2,
            "tool_call_id": "demo-test-2",
            "command": _VERIFY,
            "phase": "repair",
        },
        {
            "type": "command_end",
            "at": 1765526404.2,
            "turn": 2,
            "tool_call_id": "demo-test-2",
            "command": _VERIFY,
            "phase": "repair",
            "output": "...\n3 passed\n",
            "exit_code": 0,
            "timed_out": False,
            "error": "",
            "blocked": False,
            "seconds": 0.4,
        },
        {
            "type": "model_summary",
            "at": 1765526404.4,
            "turn": 2,
            "content": "只在小写 v 后紧跟数字时去掉前缀，其余输入保持不变。",
        },
        {
            "type": "execution_finished",
            "at": 1765526404.5,
            "stop_reason": "no_tool_calls",
            "finished": True,
            "patch_present": True,
            "usage": _usage(180, 64),
            "error": "",
        },
        {
            "type": "validation_finished",
            "at": 1765526405.0,
            "status": "passed",
            "patch_sha256": hashlib.sha256(final_patch.encode("utf-8")).hexdigest(),
            "exit_code": 0,
            "error": "",
        },
        {
            "type": "run_finished",
            "at": 1765526405.1,
            "execution_status": "completed",
            "validation_status": "passed",
        },
    ]


def _write_json(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
