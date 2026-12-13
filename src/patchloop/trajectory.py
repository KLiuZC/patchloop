import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

EventSink = Callable[..., None]


@contextmanager
def record_command(
    event: EventSink,
    command: str,
    *,
    tool_call_id: str,
    phase: str,
    turn: int | None = None,
) -> Iterator[dict]:
    fields = {"turn": turn, "tool_call_id": tool_call_id, "command": command, "phase": phase}
    outcome = {"output": "", "exit_code": None, "timed_out": False, "error": "", "blocked": False}
    event("command_start", **fields)
    started = time.monotonic()
    try:
        yield outcome
    except (Exception, KeyboardInterrupt) as exc:
        outcome["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        event("command_end", **fields, **outcome, seconds=round(time.monotonic() - started, 3))


class Trajectory:
    """Append-only JSONL: metadata, reminders/feedback, turns, then a result."""

    def __init__(self, path: Path, meta: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._file = path.open("w", encoding="utf-8")
        self._write({"type": "meta", **meta})

    def _write(self, record: dict) -> None:
        self._file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._file.flush()

    def turn(self, **record) -> None:
        self._write({"type": "turn", **record})

    def budget_reminder(self, turn: int, remaining: int, message: dict) -> None:
        self._write(
            {"type": "budget_reminder", "turn": turn, "remaining": remaining, "message": message}
        )

    def finish_required(self, turn: int, message: dict) -> None:
        self._write({"type": "finish_required", "turn": turn, "message": message})

    def command_policy(self, **record) -> None:
        self._write({"type": "command_policy", **record})

    def output_event(self, event_type: str, **record) -> None:
        self._write({"type": event_type, **record})

    def close(self, result) -> None:
        try:
            self._write({"type": "result", **asdict(result)})
        finally:
            self._file.close()
