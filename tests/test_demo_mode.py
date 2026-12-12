import json
import socket
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from patchloop.api import create_app
from patchloop.api.demo import DEMO_TASK_ID, DEMO_WRITE_BODY


def _client(tmp_path, **kwargs):
    return TestClient(create_app(tmp_path / "tasks.sqlite3", **kwargs), base_url="http://localhost")


def test_health_reports_demo_mode_without_relaxing_the_default_host_check(tmp_path, monkeypatch):
    monkeypatch.setenv("PATCHLOOP_ALLOWED_HOSTS", "workbench.example")
    monkeypatch.delenv("PATCHLOOP_DEMO_MODE", raising=False)
    with _client(tmp_path) as client:
        assert client.get("/health").json() == {"status": "ok", "demo_mode": False}
        assert client.get("/tasks", headers={"Host": "127.0.0.1:8000"}).status_code == 200
        assert client.get("/tasks", headers={"Host": "workbench.example"}).status_code == 400
        assert client.post("/health").status_code != 403


def test_demo_mode_blocks_every_write_and_keeps_loopback_hosts(tmp_path, monkeypatch):
    monkeypatch.delenv("PATCHLOOP_DEMO_MODE", raising=False)
    monkeypatch.delenv("PATCHLOOP_ALLOWED_HOSTS", raising=False)
    with _client(tmp_path, demo_mode=True) as client:
        assert client.get("/health").json()["demo_mode"] is True
        assert client.get("/health", headers={"Host": "workbench.example"}).status_code == 400
        denied = client.post("/tasks", json={"goal": "must not be stored"})
        assert denied.status_code == 403
        assert denied.json() == DEMO_WRITE_BODY
        assert "只读在线演示" in denied.json()["detail"]
        assert "禁止写操作" in denied.json()["detail"]
        assert client.get("/tasks").json()["items"]
        for route in client.app.routes:
            methods = getattr(route, "methods", None) or set()
            path = getattr(route, "path", "")
            if not path or "{" in path and "task_id" not in path and "name" not in path:
                continue
            url = (
                path.replace("{task_id}", str(DEMO_TASK_ID))
                .replace("{name}", "patch.diff")
                .replace("{preparation_id}", str(uuid4()))
                .replace("{source_id}", str(uuid4()))
            )
            for method in methods & {"POST", "PUT", "PATCH", "DELETE"}:
                response = client.request(method, url, json={})
                assert response.status_code == 403, (method, url, response.status_code)
                assert response.json()["error"] == "demo_read_only"
        assert client.request("DELETE", f"/tasks/{DEMO_TASK_ID}").status_code == 403
        assert client.get("/missing").status_code == 404


def test_demo_allowlist_is_explicit_and_ignored_outside_demo_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("PATCHLOOP_ALLOWED_HOSTS", "from-env.example")
    monkeypatch.setenv("PATCHLOOP_DEMO_MODE", "true")
    with _client(tmp_path, demo_mode=False) as closed:
        assert closed.get("/health", headers={"Host": "from-env.example"}).status_code == 400
    with _client(tmp_path / "other", demo_mode=True, allowed_hosts=["demo.example"]) as client:
        assert client.get("/health", headers={"Host": "demo.example:8080"}).status_code == 200
        assert client.get("/health", headers={"Host": "from-env.example"}).status_code == 400
        denied = client.post("/tasks", headers={"Host": "demo.example"}, json={})
        assert denied.status_code == 403
        assert denied.json()["demo_mode"] is True


def test_demo_seed_is_offline_replayable_and_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", lambda *args, **kwargs: pytest.fail("network"))
    monkeypatch.setattr(
        "patchloop.llm.LLM", lambda *args, **kwargs: pytest.fail("demo must not call a model")
    )
    database = tmp_path / "tasks.sqlite3"
    with TestClient(create_app(database, demo_mode=True), base_url="http://localhost") as client:
        page = client.get("/tasks").json()
        assert [item["task_id"] for item in page["items"]] == [str(DEMO_TASK_ID)]
        detail = client.get(f"/tasks/{DEMO_TASK_ID}").json()
        assert detail["status"] == "completed"
        assert detail["validation_status"] == "passed"
        assert detail["cleanup_pending"] is False
        assert detail["result"]["cost"] == 0
        assert detail["result"]["turns"] == 2
        assert "API_KEY" not in json.dumps(detail)
        review = client.get(f"/tasks/{DEMO_TASK_ID}/review").json()
        assert review["status"] == "accepted"
        assert review["can_accept"] is True
        assert review["evidence"]["base_sha"] == detail["base_sha"]
        assert review["evidence"]["patch_sha256"]
        history = client.get(f"/tasks/{DEMO_TASK_ID}/reviews").json()
        assert history["items"][0]["evidence"] == review["evidence"]
        patch = client.get(f"/tasks/{DEMO_TASK_ID}/artifacts/patch.diff")
        assert patch.status_code == 200
        assert patch.text == detail["result"]["patch"]
        events = client.get(f"/tasks/{DEMO_TASK_ID}/events")
        assert events.status_code == 200
        assert events.headers["content-type"].startswith("text/event-stream")
        assert events.headers["x-accel-buffering"] == "no"
        snapshots = [
            json.loads(row.split("data: ", 1)[1])
            for row in events.text.split("\n\n")
            if row.startswith("id: ") and '"patch_snapshot"' in row
        ]
        assert [item["turn"] for item in snapshots] == [1, 2]
        assert snapshots[1]["patch"] == patch.text
        assert snapshots[0]["patch"] != snapshots[1]["patch"]
        terminal = events.text.strip().split("\n\n")[-1]
        assert terminal.startswith("event: terminal")
        assert json.loads(terminal.split("data: ", 1)[1])["status"] == "completed"
        assert "ghp_" not in events.text
        assert client.get(f"/tasks/{DEMO_TASK_ID}/delivery").status_code == 200
    with TestClient(create_app(database, demo_mode=True), base_url="http://localhost") as again:
        assert [item["task_id"] for item in again.get("/tasks").json()["items"]] == [
            str(DEMO_TASK_ID)
        ]
        assert again.get(f"/tasks/{DEMO_TASK_ID}/reviews").json()["items"][0]["revision"] == 1


def test_invalid_allowlist_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        create_app(tmp_path / "tasks.sqlite3", demo_mode=True, allowed_hosts=["*"])
