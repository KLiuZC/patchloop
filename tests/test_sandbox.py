import json
import subprocess
from types import SimpleNamespace

import pytest

from patchloop.sandbox import DockerRunner, LocalRunner


def _docker_available() -> bool:
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _image_present(name: str) -> bool:
    try:
        return (
            subprocess.run(
                ["docker", "image", "inspect", name], capture_output=True, timeout=15
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _git_repo(path):
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=path, check=True)
    (path / "f.txt").write_text("one\n")
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=path, check=True)


# ---------------------------------------------------------------- local


def test_local_runs_in_workdir(tmp_path):
    (tmp_path / "marker.txt").write_text("")
    assert "marker.txt" in LocalRunner(tmp_path).run("ls", timeout=10)


def test_local_merges_stderr_and_reports_exit_code(tmp_path):
    out = LocalRunner(tmp_path).run("echo out; echo err >&2; exit 3", timeout=10)
    assert "out" in out and "err" in out and "[exit code 3]" in out


def test_local_timeout_kills_command(tmp_path):
    assert "timed out" in LocalRunner(tmp_path).run("sleep 5", timeout=1)


def test_local_exit_137_without_deadline_is_not_a_timeout(tmp_path):
    result = LocalRunner(tmp_path).run_result("exit 137", timeout=10)
    assert result.exit_code == 137 and not result.timed_out


def test_local_diff_returns_staged_and_unstaged_changes(tmp_path):
    _git_repo(tmp_path)
    runner = LocalRunner(tmp_path)
    runner.run("echo two >> f.txt && echo new > g.txt", timeout=10)
    patch = runner.diff()
    assert "+two" in patch and "+new" in patch
    # diff() must not leave anything staged behind
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"], cwd=tmp_path, capture_output=True, text=True
    )
    assert staged.stdout.strip() == ""


def test_local_diff_excludes_python_bytecode_without_gitignore(tmp_path):
    _git_repo(tmp_path)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "calc.pyc").write_bytes(b"binary")
    (tmp_path / "calc.py").write_text("two\n")
    patch = LocalRunner(tmp_path).diff()
    assert "calc.pyc" not in patch
    assert "+two" in patch


def test_local_diff_outside_git_is_empty(tmp_path):
    assert LocalRunner(tmp_path).diff() == ""


def test_collected_binary_patch_applies_to_a_clean_checkout(tmp_path):
    _git_repo(tmp_path)
    image = tmp_path / "file.bin"
    data = bytes(range(256))
    image.write_bytes(data)
    patch = LocalRunner(tmp_path).diff()
    assert "GIT binary patch" in patch
    image.unlink()
    subprocess.run(["git", "apply", "-"], cwd=tmp_path, input=patch, text=True, check=True)
    assert image.read_bytes() == data


def test_hardened_docker_uses_a_non_root_user_and_resource_limits(tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr("patchloop.sandbox.os.getuid", lambda: 1001)
    monkeypatch.setattr("patchloop.sandbox.os.getgid", lambda: 1002)

    def run(argv, **kwargs):
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def exec_(argv, **kwargs):
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("patchloop.sandbox.subprocess.run", run)
    runner = DockerRunner(
        "test-image", mount=tmp_path, workdir="/work/subdir", mount_target="/work", hardened=True
    )
    monkeypatch.setattr(runner, "_exec", exec_)
    with runner:
        start, init = commands
        for flag, value in {
            "--network": "none",
            "--cap-drop": "ALL",
            "--security-opt": "no-new-privileges",
            "--pids-limit": "256",
            "--user": "1001:1002",
            "--env": "HOME=/tmp",
        }.items():
            assert start[start.index(flag) + 1] == value
        assert init[-2:] == ["safe.directory", "/work"]


@pytest.mark.parametrize(
    "code, stderr, timed_out",
    [
        (137, "", False),
        (124, "", False),
        (137, "timeout: sending signal KILL to command 'bash'\n", True),
        (125, "docker exec failed\n", False),
    ],
)
def test_docker_timeout_uses_watchdog_diagnostic(monkeypatch, code, stderr, timed_out):
    runner = DockerRunner("test-image")
    runner._started = True
    output = "timeout: sending signal KILL to command 'bash'\n"

    def exec_(argv, timeout, merge):
        assert not merge
        return subprocess.CompletedProcess(argv, code, output, stderr)

    monkeypatch.setattr(runner, "_exec", exec_)
    result = runner.run_result("command", timeout=1)
    assert result.exit_code == code and result.timed_out == timed_out
    assert result.output == output + ("" if timed_out else stderr)


def test_docker_client_deadline_preserves_partial_output(monkeypatch):
    runner = DockerRunner("test-image")
    runner._started = True

    def exec_(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1, output="partial")

    monkeypatch.setattr(runner, "_exec", exec_)
    result = runner.run_result("command", timeout=1)
    assert result.output == "partial" and result.timed_out


# ---------------------------------------------------------------- docker

TOY_IMAGE = "patchloop-toy"


@pytest.fixture(scope="module")
def toy_docker():
    if not _docker_available():
        pytest.skip("docker is not running")
    if not _image_present(TOY_IMAGE):
        pytest.skip(f"{TOY_IMAGE} not built (docker build -t patchloop-toy examples/toy_image)")


@pytest.mark.docker
@pytest.mark.usefixtures("toy_docker")
def test_docker_runs_commands_and_cleans_up():
    with DockerRunner(TOY_IMAGE, workdir="/tmp") as runner:
        assert runner.run("pwd", timeout=10).strip() == "/tmp"
        out = runner.run("echo out; echo err >&2; exit 3", timeout=10)
        assert "out" in out and "err" in out and "[exit code 3]" in out
        killed = runner.run_result("exit 137", timeout=10)
        assert killed.exit_code == 137 and not killed.timed_out
        assert "timed out" in runner.run("sleep 5", timeout=1)
        name = runner.name
    gone = subprocess.run(["docker", "container", "inspect", name], capture_output=True)
    assert gone.returncode != 0


@pytest.mark.docker
@pytest.mark.usefixtures("toy_docker")
def test_docker_mounts_workdir_and_diffs(tmp_path):
    _git_repo(tmp_path)
    with DockerRunner(TOY_IMAGE, workdir="/work", mount=tmp_path) as runner:
        runner.run("echo two >> f.txt", timeout=10)
        assert "+two" in runner.diff()
    assert (tmp_path / "f.txt").read_text() == "one\ntwo\n"


@pytest.mark.docker
@pytest.mark.usefixtures("toy_docker")
def test_docker_mount_root_can_differ_from_nested_workdir(tmp_path):
    _git_repo(tmp_path)
    nested = tmp_path / "subdir"
    nested.mkdir()
    (nested / "marker.txt").write_text("nested")
    with DockerRunner(
        TOY_IMAGE, workdir="/work/subdir", mount=tmp_path, mount_target="/work"
    ) as runner:
        result = runner.run_result("cat marker.txt && printf '\\n[exit code 127]'", timeout=10)
        assert result.exit_code == 0
        assert result.output.startswith("nested")
        runner.run("echo new > addition.txt", timeout=10)
        assert "subdir/addition.txt" in runner.diff()


@pytest.mark.docker
@pytest.mark.usefixtures("toy_docker")
def test_repair_cli_verifies_nested_directory_in_docker(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from patchloop import cli

    _git_repo(tmp_path)
    nested = tmp_path / "subdir"
    nested.mkdir()
    (nested / "f.txt").write_text("one\n")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "nested"], cwd=tmp_path, check=True)
    replies = iter(
        [
            SimpleNamespace(
                content=None,
                tool_calls=[
                    SimpleNamespace(
                        id="edit",
                        function=SimpleNamespace(
                            name="bash", arguments=json.dumps({"cmd": "echo two > f.txt"})
                        ),
                    )
                ],
            ),
            SimpleNamespace(content="done", tool_calls=[]),
        ]
    )
    llm = SimpleNamespace(provider="fake", model="fake", chat=lambda *a: (next(replies), None))
    monkeypatch.setattr(cli, "LLM", lambda *a: llm)
    monkeypatch.setattr(cli, "load_dotenv", lambda: None)
    artifacts = tmp_path / "artifacts"
    result = CliRunner().invoke(
        cli.app,
        [
            "repair",
            "--repo",
            str(nested),
            "--goal",
            "change one to two",
            "--task-id",
            "nested",
            "--verify",
            'test "$(id -u)" -ne 0 && test "$(cat f.txt)" = two',
            "--image",
            TOY_IMAGE,
            "--max-model-calls",
            "2",
            "--artifacts",
            str(artifacts),
        ],
    )
    assert result.exit_code == 0, result.output
    report = json.loads((artifacts / "nested" / "validation.json").read_text())
    assert report["baseline"]["status"] == "failed"
    assert report["candidate"]["status"] == "passed"
    assert "subdir/f.txt" in (artifacts / "nested" / "patch.diff").read_text()
    assert (nested / "f.txt").read_text() == "one\n"
