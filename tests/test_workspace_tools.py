import json
import os
import subprocess
import sys

import pytest

from patchloop.sandbox import DockerRunner, LocalRunner
from patchloop.tools import STRUCTURED_TOOLS, structured_arguments
from patchloop.workspace_tools import MAX_FILE_BYTES


def invoke(runner, name, **arguments):
    return runner.run_workspace_tool(
        {
            "name": name,
            "arguments": structured_arguments(name, json.dumps(arguments)),
            "excluded_paths": [],
        },
        timeout=5,
    )


@pytest.mark.parametrize(
    ("tool", "args", "error"),
    [
        ("view_file", {}, "required"),
        ("view_file", {"path": "a", "start_line": True}, "integer"),
        ("view_file", {"path": "a", "start_line": 0}, "between"),
        ("view_file", {"path": "a", "other": 1}, "unexpected"),
        ("view_file", {"path": "a\x00b"}, "NUL"),
        ("search_code", {"query": "x", "regex": "yes"}, "boolean"),
        ("search_code", {"query": "x", "max_matches": 201}, "between"),
        ("edit_file", {"path": "a", "old_str": "", "new_str": "x"}, "length"),
        ("read_output", {"output_id": "../file", "start_line": 1, "end_line": 1}, "format"),
    ],
)
def test_argument_validation_matches_schema(tool, args, error):
    assert all(
        not tool["function"]["parameters"]["additionalProperties"] for tool in STRUCTURED_TOOLS
    )
    with pytest.raises(ValueError, match=error):
        structured_arguments(tool, json.dumps(args))


def test_view_file_lines_and_limits(tmp_path):
    runner = LocalRunner(tmp_path)
    path = tmp_path / "sample.py"
    path.write_text("first\nsecond\nthird\n", encoding="utf-8")
    assert invoke(runner, "view_file", path=str(path), start_line=2, end_line=3) == {
        "output": "2: second\n3: third",
        "path": "sample.py",
    }
    assert invoke(runner, "view_file", path="sample.py", start_line=3)["output"] == "3: third"
    for bounds in [{"start_line": 4}, {"end_line": 201}, {"start_line": 2, "end_line": 1}]:
        assert (
            invoke(runner, "view_file", path="sample.py", **bounds)["error_code"] == "invalid_range"
        )

    (tmp_path / "sample.bin").write_bytes(b"hello\x00world")
    assert invoke(runner, "view_file", path="sample.bin")["error_code"] == "binary_file"
    (tmp_path / "large").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    assert invoke(runner, "view_file", path="large")["error_code"] == "file_too_large"
    os.mkfifo(tmp_path / "pipe")
    assert invoke(runner, "view_file", path="pipe")["error_code"] == "not_file"
    (tmp_path / "empty").touch()
    assert invoke(runner, "view_file", path="empty")["output"] == "[empty file]"


def test_workspace_boundary_for_files_and_search(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("def f(): return 'secret'\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "alias.py").symlink_to(outside)
    (repo / "alias_dir").symlink_to(tmp_path, target_is_directory=True)
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("private")
    runner = LocalRunner(repo)
    tools = {
        "view_file": {},
        "search_code": {"query": "secret"},
        "find_symbol": {"symbol": "f"},
        "edit_file": {"old_str": "secret", "new_str": "exposed"},
    }
    for name, args in tools.items():
        for path in ("../outside.py", str(outside), "alias.py", "alias_dir/outside.py"):
            assert invoke(runner, name, path=path, **args)["error_code"] == "outside_workspace"
    assert invoke(runner, "view_file", path=".git/config")["error_code"] == "protected_path"
    assert invoke(runner, "search_code", query="secret")["output"] == "[no matches]"
    assert (
        invoke(runner, "search_code", query="secret", glob="../*.py")["error_code"]
        == "outside_workspace"
    )
    assert invoke(runner, "find_symbol", symbol="f")["output"] == "[no Python definitions found]"
    assert "secret" in outside.read_text()


def test_search_filters_limits_and_bounded_excerpts(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "nested").mkdir()
    (src / "a.py").write_text("a[0]\n" + "x" * 800 + "prefix12" + "z" * 800 + "\n")
    (src / "nested" / "b.py").write_text("prefix94\n")
    (src / "notes.txt").write_text("a[0]\n")
    (tmp_path / "outside.py").write_text("a[0]\n")
    runner = LocalRunner(tmp_path)

    assert (
        invoke(runner, "search_code", query="a[0]", path="src", glob="*.py")["output"]
        == "src/a.py:1: a[0]"
    )
    found = invoke(
        runner, "search_code", query=r"prefix\d+", regex=True, glob="src/**/*.py", max_matches=1
    )["output"]
    assert "src/a.py:2:" in found and "prefix12" in found and "match limit reached" in found
    assert len(found) < 500 and "b.py" not in found
    top_level = invoke(runner, "search_code", query="prefix", glob="src/*.py")["output"]
    assert "src/a.py:" in top_level and "b.py" not in top_level
    assert "src/nested/b.py:1:" in invoke(runner, "search_code", query="prefix")["output"]
    assert invoke(runner, "search_code", query="[", regex=True)["error_code"] == "invalid_regex"


def test_find_symbols_with_qualified_signatures(tmp_path):
    source = (
        "@decorate\n"
        "class Parser(Base):\n"
        "    async def parse(self,\n"
        "                    value: dict[str, int],\n"
        "                    *, default: str = 'x:y') -> str:\n"
        "        def nested():\n"
        "            return default\n"
        "        return nested()\n\n"
        "def parse(arg): return arg\n"
    )
    (tmp_path / "module.py").write_text(source)
    (tmp_path / "broken.py").write_text("class SyntaxError:\n")
    runner = LocalRunner(tmp_path)
    method = invoke(runner, "find_symbol", symbol="Parser.parse")["output"]
    assert method == (
        "module.py:3: Parser.parse — async def parse(self, value: dict[str, int], "
        "*, default: str = 'x:y') -> str"
    )
    assert (
        "module.py:2: Parser — class Parser(Base)"
        == invoke(runner, "find_symbol", symbol="Parser")["output"]
    )
    assert (
        "module.py:10: parse — def parse(arg)"
        in invoke(runner, "find_symbol", symbol="parse")["output"]
    )
    assert (
        "Parser.parse.nested"
        in invoke(runner, "find_symbol", symbol="nested", path="module.py")["output"]
    )
    assert (
        invoke(runner, "find_symbol", symbol="parse", glob="other*.py")["output"]
        == "[no Python definitions found]"
    )


def test_edit_unique_atomic_and_retains_original_on_error(tmp_path):
    runner = LocalRunner(tmp_path)
    path = tmp_path / "example.py"
    original = b"# coding: latin-1\r\n# caf\xe9\r\nx = 'aaa'\r\n"
    path.write_bytes(original)
    path.chmod(0o751)
    original_inode = path.stat().st_ino
    for old, new, code in [
        ("missing", "x", "no_match"),
        ("aa", "b", "multiple_matches"),
        ("x = 'aaa'", "return 1", "syntax_rollback"),
    ]:
        result = invoke(runner, "edit_file", path="example.py", old_str=old, new_str=new)
        assert result["error_code"] == code
        if code == "syntax_rollback":
            assert "line 3" in result["output"] and "outside function" in result["output"]
        assert path.read_bytes() == original and path.stat().st_ino == original_inode
        assert list(tmp_path.iterdir()) == [path]

    assert (
        invoke(runner, "edit_file", path="example.py", old_str="aaa", new_str="aaa")["changed"]
        is False
    )
    alias = tmp_path / "link.py"
    alias.symlink_to(path)
    result = invoke(runner, "edit_file", path="link.py", old_str="aaa", new_str="café")
    assert result["changed"] and result["path"] == "example.py" and alias.is_symlink()
    assert path.read_bytes() == original.replace(b"aaa", b"caf\xe9")
    assert path.stat().st_mode & 0o777 == 0o751


def test_docker_workspace_tool_uses_container_workdir_and_stdin(tmp_path, monkeypatch):
    workspace = tmp_path / "app"
    workspace.mkdir()
    (workspace / "actual.py").write_text("def run(): return 'old'\n")
    runner = DockerRunner("local-image", mount=tmp_path, workdir="/work/app", mount_target="/work")
    runner._started = True
    real_popen = subprocess.Popen

    def simulate_docker(argv, **kwargs):
        if argv[0] != "docker":
            return real_popen(argv, **kwargs)
        assert argv[:6] == [
            "docker",
            "exec",
            "-i",
            "-w",
            "/work/app",
            runner.name,
        ]
        assert argv[6:8] == ["bash", "-lc"]
        assert argv[9:11] == ["bash", "5"]
        assert kwargs["stderr"] == subprocess.PIPE
        assert kwargs["stdin"] == subprocess.PIPE
        assert "old_str" not in argv[8]

        class Process:
            returncode = 0

            def communicate(self, input, timeout):
                assert json.loads(input)["arguments"]["path"] == "actual.py"
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", argv[-1]],
                    cwd=workspace,
                    input=input,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                return "login banner\n" + result.stdout, result.stderr

        return Process()

    monkeypatch.setattr("patchloop.sandbox.subprocess.Popen", simulate_docker)
    assert runner.workspace_path(workspace / "traj") == "traj"
    assert runner.workspace_path(tmp_path / "outside.py") is None
    result = invoke(runner, "edit_file", path="actual.py", old_str="old", new_str="new")
    assert result["changed"]
    assert "new" in (workspace / "actual.py").read_text()


@pytest.mark.docker
def test_workspace_tools_in_existing_toy_container(tmp_path):
    try:
        inspected = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", "patchloop-toy"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("Docker or an existing toy image is unavailable")
    if inspected.returncode:
        pytest.skip("existing toy image is unavailable")
    checkout = tmp_path / "checkout"
    app = checkout / "app"
    app.mkdir(parents=True)
    (app / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (checkout / "neighbor.txt").write_text("outside")
    with DockerRunner(
        inspected.stdout.strip(),
        mount=checkout,
        mount_target="/work",
        workdir="/work/app",
        local_only=True,
    ) as runner:
        assert invoke(runner, "view_file", path="/work/app/calc.py")["path"] == "calc.py"
        assert (
            invoke(runner, "view_file", path="/work/neighbor.txt")["error_code"]
            == "outside_workspace"
        )
        host_path = str((app / "calc.py").resolve())
        assert invoke(runner, "view_file", path=host_path)["error_code"] == "outside_workspace"
        assert invoke(runner, "edit_file", path="calc.py", old_str="a - b", new_str="a + b")[
            "changed"
        ]
    assert "return a + b" in (app / "calc.py").read_text()
