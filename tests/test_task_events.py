import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from patchloop.api import create_app
from patchloop.api import events as event_module
from patchloop.api.models import ExecutionConfig, TaskRecord


@pytest.fixture
def app(tmp_path):
    app = create_app(tmp_path / "tasks.sqlite3")
    app.state.task_store.initialize()
    return app


def enqueue(app, *, configured=True):
    store = app.state.task_store
    now = datetime.now(UTC)
    task = TaskRecord(
        task_id=uuid4(),
        repo_path=str(store.path.parent),
        workdir=".",
        base_sha="a" * 40,
        goal="Repair an example",
        verification_command="true",
        status="queued",
        created_at=now,
        updated_at=now,
        execution=ExecutionConfig(image="example") if configured else None,
    )
    store.create(task)
    return task.task_id


def claim(app, task_id):
    store = app.state.task_store
    claimed = store.claim(store.path.parent / "runs", task_id)
    path = Path(claimed.artifacts_dir) / "events.jsonl"
    path.parent.mkdir(parents=True)
    return path


def finish(app, task_id, status="completed"):
    app.state.task_store.finish(task_id, status=status, validation_status="passed")


def append(path, value):
    line = (json.dumps(value, ensure_ascii=False) + "\n").encode()
    with path.open("ab") as stream:
        stream.write(line)
        return str(stream.tell())


def parse(text):
    return [
        dict(line.split(": ", 1) for line in frame.splitlines())
        for frame in text.strip().split("\n\n")
    ]


def test_replay_and_resume_at_exact_utf8_byte_offsets(app):
    task_id = enqueue(app)
    path = claim(app, task_id)
    first = {"type": "run_started", "heading": "开始"}
    second = {"type": "command_end", "output": "\x1b[31m一\x1b[0m\r\n二"}
    first_id = append(path, first)
    with path.open("ab") as stream:
        stream.write(b'not json\n[]\n{"type": 2}\n{"type": "x", "value": NaN}\n\xff\n')
    second_id = append(path, second)
    with path.open("ab") as stream:
        stream.write(b'{"type":"unfinished"}')
    finish(app, task_id)

    with TestClient(app, base_url="http://localhost") as client:
        url = f"/tasks/{task_id}/events"
        initial = client.get(url)
        resumed = client.get(url, headers={"Last-Event-ID": first_id})
        exhausted = client.get(url, headers={"Last-Event-ID": second_id})
        for response in (initial, resumed, exhausted):
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["x-accel-buffering"] == "no"
            assert "no-transform" in response.headers["cache-control"]
            end = parse(response.text)[-1]
            assert end["event"] == "terminal" and "id" not in end
            assert json.loads(end["data"]) == {
                "status": "completed",
                "validation_status": "passed",
                "error": "",
            }
        rows = [row for row in parse(initial.text) if "id" in row]
        assert [(row["id"], json.loads(row["data"])) for row in rows] == [
            (first_id, first),
            (second_id, second),
        ]
        assert [row for row in parse(resumed.text) if "id" in row] == rows[1:]
        assert not any("id" in row for row in parse(exhausted.text))
        assert client.get(url, headers={"Last-Event-ID": "1e4"}).status_code == 400
        assert (
            parse(client.get(url, headers={"Last-Event-ID": "1"}).text)[-1]["event"]
            == "stream-error"
        )


def test_missing_legacy_and_unreadable_logs_have_defined_responses(app, tmp_path):
    legacy_id = enqueue(app, configured=False)
    failed_id = enqueue(app)
    path = claim(app, failed_id)
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"type":"private"}\n')
    path.symlink_to(outside)
    finish(app, failed_id, "error")
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get(f"/tasks/{uuid4()}/events").status_code == 404
        assert client.get(f"/tasks/{legacy_id}/events").status_code == 409
        response = client.get(f"/tasks/{failed_id}/events")
        assert parse(response.text)[-1]["event"] == "stream-error"
        assert "private" not in response.text
        path.unlink()
        response = client.get(f"/tasks/{failed_id}/events")
        assert json.loads(parse(response.text)[-1]["data"])["status"] == "error"


class LiveStream:
    def __init__(self, app, task_id, last_event_id=None):
        self.output = asyncio.Queue()
        self.disconnected = asyncio.Event()
        headers = [(b"host", b"localhost")]
        if last_event_id is not None:
            headers.append((b"last-event-id", last_event_id.encode()))
        self.task = asyncio.create_task(
            app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": f"/tasks/{task_id}/events",
                    "root_path": "",
                    "query_string": b"",
                    "headers": headers,
                    "server": ("localhost", 80),
                    "client": ("127.0.0.1", 12345),
                },
                self.receive,
                self.output.put,
            )
        )

    async def receive(self):
        await self.disconnected.wait()
        return {"type": "http.disconnect"}

    async def next(self):
        return await self.output.get()

    async def read_until(self, expected):
        while frame := (await self.next()).get("body", b""):
            if frame.startswith(expected):
                return frame
        pytest.fail(f"stream closed before sending {expected!r}")


def test_queued_stream_heartbeats_then_two_clients_follow_append_and_disconnect(app, monkeypatch):
    monkeypatch.setattr(event_module, "POLL_SECONDS", 0.003)
    monkeypatch.setattr(event_module, "HEARTBEAT_SECONDS", 0.02)
    opened = []
    original_fdopen = os.fdopen

    def track_open(*args):
        handle = original_fdopen(*args)
        opened.append(handle)
        return handle

    monkeypatch.setattr(event_module.os, "fdopen", track_open)

    async def scenario():
        task_id = enqueue(app)
        left = LiveStream(app, task_id)
        assert (await left.next())["status"] == 200
        await left.read_until(b": heartbeat")
        path = claim(app, task_id)
        first_id = append(path, {"type": "run_started"})
        await left.read_until(f"id: {first_id}\n".encode())

        right = LiveStream(app, task_id, last_event_id=first_id)
        assert (await right.next())["status"] == 200
        await right.read_until(b"retry:")
        with path.open("ab") as stream:
            stream.write(b'{"type":"command_end"')
        assert await right.read_until(b": heartbeat") == b": heartbeat\n\n"
        with path.open("ab") as stream:
            stream.write(b"}\n")
            second_id = stream.tell()
        left_next, right_next = await asyncio.gather(
            left.read_until(b"id:"), right.read_until(b"id:")
        )
        assert left_next == right_next and left_next.startswith(f"id: {second_id}\n".encode())

        left.disconnected.set()
        await left.task
        assert opened and all(handle.closed for handle in opened)
        third_id = append(path, {"type": "run_finished"})
        finish(app, task_id)
        await right.read_until(f"id: {third_id}\n".encode())
        await right.read_until(b"event: terminal")
        assert not (await right.next())["more_body"]
        await right.task
        assert all(handle.closed for handle in opened)

    async def bounded():
        async with asyncio.timeout(5):
            await scenario()

    asyncio.run(bounded())
