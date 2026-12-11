import asyncio
import json
import os
import sqlite3
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from time import monotonic
from uuid import UUID

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from .store import TaskStore

POLL_SECONDS = 0.25
HEARTBEAT_SECONDS = 15
TERMINAL_STATUSES = {"completed", "interrupted", "error"}
_BATCH_LINES = 128
_BATCH_BYTES = 256 * 1024


def _control(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _read_batch(directory: str | None, offset: int) -> tuple[list[str], int, bool]:
    if directory is None and not offset:
        return [], offset, False
    if directory is None:
        raise ValueError("event log is missing")
    path = Path(directory) / "events.jsonl"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if offset:
            raise
        return [], offset, False

    frames = []
    start = offset
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or offset > info.st_size:
            raise ValueError("invalid event log or cursor")
        if offset:
            stream.seek(offset - 1)
            if stream.read(1) != b"\n":
                raise ValueError("event cursor is not at a record boundary")
        for _ in range(_BATCH_LINES):
            line = stream.readline()
            if not line.endswith(b"\n"):
                # The next read starts before an unfinished write.
                return frames, offset, False
            offset = stream.tell()
            try:
                event = json.loads(line.decode("utf-8"))
                if isinstance(event, dict) and isinstance(event.get("type"), str) and event["type"]:
                    data = json.dumps(event, allow_nan=False)
                    frames.append(f"id: {offset}\ndata: {data}\n\n")
            except (ValueError, RecursionError):
                # Bad complete rows still occupy their original byte range.
                pass
            if offset - start >= _BATCH_BYTES:
                break
    return frames, offset, True


async def stream_task_events(
    request: Request, store: TaskStore, task_id: UUID, offset: int
) -> AsyncIterator[str]:
    yield "retry: 1000\n\n"
    heartbeat_at = monotonic() + HEARTBEAT_SECONDS
    while not await request.is_disconnected():
        try:
            state = await run_in_threadpool(store.event_stream_state, task_id)
            if state is None:
                yield _control("stream-error", {"detail": "Task not found"})
                return
            frames, offset, more = await run_in_threadpool(
                _read_batch, state["artifacts_dir"], offset
            )
        except (OSError, ValueError, sqlite3.Error):
            yield _control("stream-error", {"detail": "Task events are unavailable"})
            return

        for frame in frames:
            yield frame
        if frames:
            heartbeat_at = monotonic() + HEARTBEAT_SECONDS
        if more:
            continue
        if state["status"] in TERMINAL_STATUSES:
            yield _control(
                "terminal", {key: state[key] for key in ("status", "validation_status", "error")}
            )
            return
        if monotonic() >= heartbeat_at:
            yield ": heartbeat\n\n"
            heartbeat_at = monotonic() + HEARTBEAT_SECONDS
        await asyncio.sleep(POLL_SECONDS)
