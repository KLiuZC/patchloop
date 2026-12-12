import json
import os
import platform
import shlex
import signal
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

GitCommand = Callable[[list[str]], subprocess.CompletedProcess]


@dataclass(frozen=True)
class CommandResult:
    output: str
    exit_code: int
    timed_out: bool = False

    def display(self, timeout: int) -> str:
        if self.timed_out:
            return self.output + f"\n[command timed out after {timeout}s]"
        if self.exit_code != 0:
            return self.output + f"\n[exit code {self.exit_code}]"
        return self.output


_IGNORED_PATHS = (
    ":(exclude,glob)**/__pycache__/**",
    ":(exclude,glob)**/*.pyc",
)


@lru_cache(maxsize=1)
def _workspace_tool_source() -> str:
    return Path(__file__).with_name("workspace_tools.py").read_text(encoding="utf-8")


def _workspace_reply(process: subprocess.CompletedProcess) -> dict:
    if process.returncode == 137:
        return {"error_code": "timeout", "output": "workspace tool timed out"}
    if process.returncode:
        return {
            "error_code": "execution_error",
            "output": f"workspace tool failed (exit {process.returncode})\n{process.stderr}",
        }
    try:
        reply = json.loads(process.stdout.rstrip().rsplit("\n", 1)[-1])
        if isinstance(reply, dict) and isinstance(reply.get("output"), str):
            return reply
    except ValueError:
        pass
    return {"error_code": "execution_error", "output": "workspace tool returned invalid JSON"}


def _collect_patch(git: GitCommand, excluded_paths: tuple[str, ...] = ()) -> str:
    """Stage everything under the working directory, read the diff, then unstage again."""
    if git(["rev-parse", "--is-inside-work-tree"]).returncode != 0:
        return ""
    pathspec = [".", *_IGNORED_PATHS, *(f":(exclude,literal){p}" for p in excluded_paths)]
    git(["add", "-A", "--", *pathspec])
    try:
        return git(["diff", "--cached", "--binary", "--", *pathspec]).stdout
    finally:
        git(["reset", "-q", "--", "."])


def _snapshot_patch(git: GitCommand, base_sha: str) -> str:
    pathspec = [".", *_IGNORED_PATHS]
    for args in (
        ["read-tree", base_sha],
        ["add", "-A", "--", *pathspec],
        ["diff", "--cached", "--binary", "--no-ext-diff", base_sha, "--", *pathspec],
    ):
        result = git(args)
        if result.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


class LocalRunner:
    """Runs commands directly on this machine, inside a fixed working directory."""

    def __init__(self, workdir: Path):
        self.workdir = Path(workdir).resolve()

    @property
    def environment(self) -> str:
        system = {"Darwin": "macOS"}.get(platform.system(), platform.system())
        return f"{system} shell on the host machine"

    def describe(self) -> dict:
        return {"sandbox": "local", "workdir": str(self.workdir)}

    def start(self) -> "LocalRunner":
        return self

    def close(self) -> None:
        pass

    def __enter__(self) -> "LocalRunner":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    def run(self, cmd: str, timeout: int) -> str:
        return self.run_result(cmd, timeout).display(timeout)

    def run_result(self, cmd: str, timeout: int) -> CommandResult:
        # own process group, so a timeout kills the whole pipeline rather than just the shell
        proc = subprocess.Popen(
            cmd,
            shell=True,
            cwd=self.workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, _ = proc.communicate()
            return CommandResult(out or "", 124, timed_out=True)
        return CommandResult(out or "", proc.returncode)

    def put(self, path: str, content: str) -> None:
        target = Path(path) if Path(path).is_absolute() else self.workdir / path
        target.write_text(content, encoding="utf-8")

    def run_workspace_tool(self, request: dict, timeout: int) -> dict:
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-B", "-c", _workspace_tool_source()],
                cwd=self.workdir,
                input=json.dumps(request),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"error_code": "timeout", "output": "workspace tool timed out"}
        return _workspace_reply(completed)

    def workspace_path(self, path: Path) -> str | None:
        target = path.resolve()
        if target.is_relative_to(self.workdir):
            return target.relative_to(self.workdir).as_posix()
        return None

    def diff(self, *, excluded_paths: tuple[str, ...] = ()) -> str:
        def git(args: list[str]) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["git", "-c", "core.fileMode=false", *args],
                cwd=self.workdir,
                capture_output=True,
                text=True,
            )

        return _collect_patch(git, excluded_paths)

    def snapshot(self, base_sha: str) -> str:
        """Collect a patch against the base using a separate, disposable index."""
        with tempfile.TemporaryDirectory(prefix="patchloop-index-") as directory:
            environment = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}

            def git(args: list[str]) -> subprocess.CompletedProcess:
                return subprocess.run(
                    ["git", "-c", "core.fileMode=false", *args],
                    cwd=self.workdir,
                    env=environment,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )

            return _snapshot_patch(git, base_sha)


class DockerRunner:
    """Runs commands inside a throwaway container; the host never executes them.

    Commands go through a login shell so the image's own environment (conda etc.)
    is active, and through `timeout` inside the container so a runaway command is
    killed where it lives.
    """

    def __init__(
        self,
        image: str,
        workdir: str = "/testbed",
        mount: Path | None = None,
        platform: str | None = None,
        memory: str = "2g",
        cpus: float = 2.0,
        network: str = "none",
        mount_target: str | None = None,
        labels: dict[str, str] | None = None,
        hidden_paths: tuple[str, ...] = (),
        local_only: bool = False,
        hardened: bool = False,
    ):
        self.image = image
        self.workdir = workdir
        self.mount = Path(mount).resolve() if mount else None
        self.mount_target = mount_target or workdir
        self.labels = labels or {}
        self.platform = platform
        self.memory = memory
        self.cpus = cpus
        self.network = network
        self.local_only = local_only
        self.hardened = hardened
        for path in hidden_paths:
            if (
                not path.startswith("/")
                or path == "/"
                or any(part in path for part in (":", ",", "..", "\x00"))
            ):
                raise ValueError("hidden paths must be absolute container directories")
            if workdir == path or workdir.startswith(path.rstrip("/") + "/"):
                raise ValueError("cannot hide the working directory")
        self.hidden_paths = tuple(hidden_paths)
        self.name = f"patchloop-{uuid.uuid4().hex[:8]}"
        self._started = False

    @property
    def environment(self) -> str:
        return "Linux Docker container"

    def describe(self) -> dict:
        return {
            "sandbox": "docker",
            "image": self.image,
            "workdir": self.workdir,
            "container": self.name,
            "hidden_paths": list(self.hidden_paths),
        }

    def start(self) -> "DockerRunner":
        cmd = [
            "docker",
            "run",
            "-d",
            "--name",
            self.name,
            "--network",
            self.network,
            "--memory",
            self.memory,
            "--cpus",
            str(self.cpus),
            "--workdir",
            self.workdir,
        ]
        if self.platform:
            cmd += ["--platform", self.platform]
        if self.local_only:
            cmd += ["--pull", "never"]
        if self.hidden_paths or self.hardened:
            cmd += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
        if self.hardened:
            uid, gid = os.getuid(), os.getgid()
            if uid == 0:
                raise RuntimeError("run patchloop as a non-root user with access to Docker")
            # Match the checkout owner and give numeric users a writable HOME.
            cmd += ["--user", f"{uid}:{gid}", "--env", "HOME=/tmp", "--pids-limit", "256"]
        for path in self.hidden_paths:
            cmd += ["--tmpfs", f"{path}:ro,nosuid,nodev,noexec,size=1m"]
        for key, value in self.labels.items():
            cmd += ["--label", f"{key}={value}"]
        if self.mount:
            cmd += ["--volume", f"{self.mount}:{self.mount_target}"]
        cmd += [self.image, "sleep", "infinity"]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"docker run failed: {proc.stderr.strip()}")
        self._started = True
        # the repository may be owned by a different uid than the one running git
        try:
            safe_directory = self.mount_target if self.hardened else "*"
            initialized = self._exec(
                ["git", "config", "--global", "--add", "safe.directory", safe_directory], timeout=30
            )
            if initialized.returncode != 0:
                raise RuntimeError(f"container initialization failed: {self.name}")
        except BaseException:
            self.close()
            raise
        return self

    def close(self) -> None:
        if self._started:
            removed = subprocess.run(
                ["docker", "rm", "-f", self.name], capture_output=True, text=True
            )
            if removed.returncode != 0:
                checked = subprocess.run(
                    ["docker", "inspect", "--type", "container", self.name],
                    capture_output=True,
                    text=True,
                )
                absent = {
                    f"{prefix}: no such {kind}: {self.name}"
                    for prefix in ("error", "error response from daemon")
                    for kind in ("container", "object")
                }
                missing = checked.returncode == 1 and any(
                    line.strip().lower() in absent for line in checked.stderr.splitlines()
                )
                if not missing:
                    raise RuntimeError(
                        f"container cleanup failed: {self.name}; {removed.stderr.strip()}"
                    )
            self._started = False

    def __enter__(self) -> "DockerRunner":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    def run(self, cmd: str, timeout: int) -> str:
        return self.run_result(cmd, timeout).display(timeout)

    def run_result(self, cmd: str, timeout: int) -> CommandResult:
        if not self._started:
            raise RuntimeError("container is not running; call start() first")
        # GNU timeout and a command killed by SIGKILL can both exit 137.
        # Keep the watchdog diagnostic separate from the command's combined output.
        try:
            proc = self._exec(
                [
                    "env",
                    "LC_ALL=C",
                    "timeout",
                    "--verbose",
                    "-s",
                    "KILL",
                    str(timeout),
                    "bash",
                    "-c",
                    'exec 2>&1; exec bash -lc "$1"',
                    "bash",
                    cmd,
                ],
                timeout=timeout + 15,
                merge=False,
            )
        except subprocess.TimeoutExpired as exc:
            return CommandResult((exc.output or "") + (exc.stderr or ""), 124, timed_out=True)
        diagnostic = "timeout: sending signal KILL to command 'bash'"
        stderr_lines = proc.stderr.splitlines(keepends=True)
        timed_out = any(line.strip() == diagnostic for line in stderr_lines)
        output = proc.stdout + "".join(line for line in stderr_lines if line.strip() != diagnostic)
        return CommandResult(output, proc.returncode, timed_out=timed_out)

    def put(self, path: str, content: str) -> None:
        proc = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "-w",
                self.workdir,
                self.name,
                "bash",
                "-c",
                f"cat > {shlex.quote(path)}",
            ],
            input=content,
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker exec failed: {proc.stderr.strip()}")

    def run_workspace_tool(self, request: dict, timeout: int) -> dict:
        if not self._started:
            raise RuntimeError("container is not running; call start() first")
        try:
            completed = self._exec(
                [
                    "bash",
                    "-lc",
                    'exec timeout -s KILL "$1" python -I -B -c "$2"',
                    "bash",
                    str(timeout),
                    _workspace_tool_source(),
                ],
                timeout=timeout + 15,
                merge=False,
                input_text=json.dumps(request),
            )
        except subprocess.TimeoutExpired:
            return {"error_code": "timeout", "output": "workspace tool timed out"}
        return _workspace_reply(completed)

    def workspace_path(self, path: Path) -> str | None:
        target = path.resolve()
        if self.mount and target.is_relative_to(self.mount):
            in_container = (
                PurePosixPath(self.mount_target) / target.relative_to(self.mount).as_posix()
            )
            if in_container.is_relative_to(self.workdir):
                return in_container.relative_to(self.workdir).as_posix()
        return None

    def diff(self, *, excluded_paths: tuple[str, ...] = ()) -> str:
        def git(args: list[str]) -> subprocess.CompletedProcess:
            return self._exec(["git", "-c", "core.fileMode=false", *args], timeout=60, merge=False)

        return _collect_patch(git, excluded_paths)

    def snapshot(self, base_sha: str) -> str:
        index = f"/tmp/patchloop-index-{uuid.uuid4().hex}"

        def git(args: list[str]) -> subprocess.CompletedProcess:
            return self._exec(
                ["env", f"GIT_INDEX_FILE={index}", "git", "-c", "core.fileMode=false", *args],
                timeout=60,
                merge=False,
            )

        try:
            return _snapshot_patch(git, base_sha)
        finally:
            self._exec(["rm", "-f", "--", index, f"{index}.lock"], timeout=10)

    def _exec(
        self, argv: list[str], timeout: int, merge: bool = True, input_text: str | None = None
    ) -> subprocess.CompletedProcess:
        proc = subprocess.Popen(
            [
                "docker",
                "exec",
                *(["-i"] if input_text is not None else []),
                "-w",
                self.workdir,
                self.name,
                *argv,
            ],
            stdin=subprocess.PIPE if input_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge else subprocess.PIPE,
            text=True,
            errors="replace",
        )
        try:
            out, err = proc.communicate(input=input_text, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err) from None
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)
