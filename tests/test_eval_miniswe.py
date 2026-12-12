import base64
import sys
from types import SimpleNamespace

from patchloop import environment
from patchloop.eval_miniswe import (
    PROBE_PATH,
    _subsequence,
    assemble_baseline,
    default_mini_spec,
    isolation_problems,
    isolation_run_args,
    launch_argv,
    main,
    solver_run_args,
)
from patchloop.sandbox import DockerRunner

IMAGE = "sha256:" + "ab" * 32
COMMIT = "a" * 40


def _spec():
    return assemble_baseline(
        image_id=IMAGE,
        base_commit=COMMIT,
        modules=["pkg"],
        model="deepseek-flash",
        step_limit=40,
        workers=4,
    )


def test_isolated_baseline_matches_solver_and_does_not_start_a_container(monkeypatch, tmp_path):
    def boom(*args, **kwargs):
        raise AssertionError("subprocess was called")

    monkeypatch.setattr("patchloop.sandbox.subprocess.run", boom)
    assert "minisweagent" not in sys.modules
    spec = _spec()
    assert isolation_problems(spec) == []
    assert spec["model"]["model_name"] == spec["paired"]["model"] == "deepseek-flash"
    assert spec["agent"]["step_limit"] == spec["paired"]["step_limit"] == 40
    assert spec["workers"] == spec["paired"]["workers"] == 4
    startup = spec["run"]["env_startup_command"]
    encoded = base64.b64encode(PROBE_PATH.read_bytes()).decode()
    prefix = startup.split(encoded)[0]
    assert "command -v python" in prefix
    assert "python3" not in prefix
    assert '"status": "passed"' in startup
    assert "{{" not in startup and "{%" not in startup
    argv = launch_argv(
        spec,
        instances_file=tmp_path / "ids.txt",
        output=tmp_path / "out",
        config_path=tmp_path / "mini.yaml",
    )
    assert argv[0] == "mini-extra"
    assert "deepseek-flash" in argv
    assert "minisweagent" not in sys.modules


def test_run_args_follow_the_solver_container(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("patchloop.sandbox.subprocess.run", run)
    monkeypatch.setattr(DockerRunner, "_exec", lambda *a, **k: SimpleNamespace(returncode=0))
    environment.solver_runner("image").start()
    command = calls[0]
    assert _subsequence(solver_run_args(), command)
    assert isolation_run_args()[0] == "--rm"
    assert _subsequence(solver_run_args(), isolation_run_args())
    for path in environment.HIDDEN_PATHS:
        assert f"{path}:ro,nosuid,nodev,noexec,size=1m" in command


def test_default_docker_config_is_rejected():
    problems = isolation_problems(default_mini_spec())
    text = "\n".join(problems)
    assert "cache" in text
    assert "probe" in text
    assert main(["--check-default"]) == 2
