import ast
import inspect
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

import pytest

from patchloop import environment
from patchloop.environment import container_python_command
from patchloop.environment_probe import (
    apply_site_package_exemption,
    inspect_environment,
    restrict_history,
    scan_files,
)
from patchloop.eval_preflight import classify_preflight, cloud_host_error, plan_rows, summarize
from patchloop.sandbox import CommandResult

ROOT = Path(__file__).resolve().parents[1]


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _write_pkg(path, version, body):
    path.mkdir(parents=True, exist_ok=True)
    (path / "__init__.py").write_text(f'__version__ = "{version}"\n')
    (path / "mod.py").write_text(body)


def test_probe_command_uses_image_python_from_path():
    script = "print(1)\n"
    command = container_python_command(script, "{}")
    head = command.split(" exec ", 1)[0]
    assert "command -v python" in head
    assert "python3" not in head
    assert "/usr/bin/python" not in head


def test_container_probe_parses_with_python_35_grammar():
    source = Path(inspect.getfile(inspect_environment)).read_text(encoding="utf-8")
    tree = ast.parse(source, feature_version=(3, 5))
    assert not any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in ast.walk(tree)
    )


def test_batch_uses_the_repository_test_runner_in_plan_and_execution(tmp_path, monkeypatch):
    from patchloop import eval_preflight

    ids = ["django__django-1", "sympy__sympy-1", "scikit-learn__scikit-learn-1"]
    suffixes = [
        "python -B tests/runtests.py --help",
        "python -B bin/test --help",
        "python -m pytest --version",
    ]
    rows = plan_rows(ids)
    commands = []

    def run(args, **kwargs):
        commands.append(args[args.index("--verify") + 1])
        return subprocess.CompletedProcess(args, 2, stdout="", stderr="")

    monkeypatch.setattr(eval_preflight, "docker_image_id", lambda name: "pinned")
    monkeypatch.setattr(eval_preflight.subprocess, "run", run)
    for row, suffix in zip(rows, suffixes, strict=True):
        result = eval_preflight.run_one(tmp_path, row["instance_id"], tmp_path, "3g", 180)
        assert row["verify"].endswith(suffix)
        assert row["verify"] == result["verify"] == commands[-1]


def test_syntax_error_is_inapplicable_and_blocks_prepare(tmp_path):
    instance = {
        "instance_id": "example__pkg-1",
        "repo": "pydata/xarray",
        "base_commit": "a" * 40,
    }
    seen = []

    def run_result(command, timeout=180):
        seen.append(command)
        return CommandResult("SyntaxError: invalid syntax", 1, False)

    runner = type("Runner", (), {"workdir": "/testbed", "run_result": staticmethod(run_result)})()
    report = environment.probe_environment(runner, instance, prepare=True)
    assert report["status"] == "inapplicable"
    assert report["rule"] == "probe_python_syntax"
    assert "command -v python" in seen[0]
    assert "python3" not in seen[0]
    assert "/usr/bin/python" not in seen[0]
    path = tmp_path / "environment.json"
    with pytest.raises(environment.EnvironmentCheckError, match="preflight") as raised:
        environment.prepare_swebench_environment(runner, instance, path, {"id": "image"})
    assert isinstance(raised.value, environment.EnvironmentInapplicable)
    assert raised.value.rule == "probe_python_syntax"
    saved = json.loads(path.read_text())
    assert saved["status"] == "inapplicable"


def test_syntax_error_on_timeout_still_raises():
    instance = {
        "instance_id": "example__pkg-1",
        "repo": "pydata/xarray",
        "base_commit": "a" * 40,
    }
    runner = type(
        "Runner",
        (),
        {
            "workdir": "/testbed",
            "run_result": staticmethod(
                lambda *a, **k: CommandResult("SyntaxError: invalid syntax", 1, True)
            ),
        },
    )()
    with pytest.raises(environment.EnvironmentCheckError):
        environment.probe_environment(runner, instance, prepare=True)


def test_inapplicable_preflight_does_not_start_solver(tmp_path, monkeypatch):
    class Raw:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(environment, "DockerRunner", lambda *a, **k: Raw())
    monkeypatch.setattr(
        environment,
        "inspect_image",
        lambda *a: {"id": "sha256:" + "ab" * 32, "platform": "linux/amd64"},
    )
    monkeypatch.setattr(
        environment,
        "probe_environment",
        lambda *a, **k: {"status": "inapplicable", "rule": "probe_python_syntax"},
    )
    monkeypatch.setattr(
        environment, "solver_runner", lambda *a, **k: pytest.fail("solver container started")
    )
    report = environment.preflight_instance(
        {
            "instance_id": "example__pkg-1",
            "repo": "pydata/xarray",
            "base_commit": "b" * 40,
        },
        "local-image",
        tmp_path / "out",
        verify="python -m pytest --version",
    )
    assert report["status"] == "inapplicable"
    assert report["rule"] == "probe_python_syntax"


def test_matching_site_packages_copy_passes(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _write_pkg(repo / "pkg", "1.2.3", "body\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    restrict_history(repo, base)
    _write_pkg(tmp_path / "opt/lib/python3.12/site-packages/pkg", "1.2.3", "body\n")
    monkeypatch.syspath_prepend(str(repo))
    sys.modules.pop("pkg", None)
    report = inspect_environment(
        {
            "workdir": str(repo),
            "base_commit": base,
            "prepared": True,
            "scan_roots": [str(tmp_path / "opt")],
            "hidden_paths": [],
            "modules": ["pkg"],
        }
    )
    assert report["status"] == "passed"
    assert report["findings"] == []
    assert report["duplicate_copies"][0]["same_version"] is True
    assert report["duplicate_copies"][0]["same_bytes"] is True
    decision = classify_preflight(report)
    assert decision == {"status": "passed", "rule": "", "exemption": "same_version_site_packages"}


def test_exemption_keeps_different_bytes_and_non_site_copies(tmp_path):
    repo = tmp_path / "repo"
    _write_pkg(repo / "pkg", "1.2.3", "body\n")
    match = tmp_path / "site/site-packages/pkg"
    changed = tmp_path / "site/dist-packages/pkg"
    newer = tmp_path / "another-env/lib/python3.9/site-packages/pkg"
    conda = tmp_path / "pkgs/pkg-2025.4.0/lib/pkg"
    cached_install = tmp_path / "pkgs/pkg-1.2.3/lib/python3.9/site-packages/pkg"
    empty = tmp_path / "site/empty/site-packages/pkg"
    _write_pkg(match, "1.2.3", "body\n")
    _write_pkg(changed, "1.2.3", "other\n")
    _write_pkg(newer, "2.0.0", "other\n")
    _write_pkg(conda, "1.2.3", "body\n")
    _write_pkg(cached_install, "1.2.3", "body\n")
    empty.mkdir(parents=True)
    link = tmp_path / "site/linked/site-packages/pkg"
    link.parent.mkdir(parents=True)
    link.symlink_to(match, target_is_directory=True)
    findings = scan_files([str(tmp_path)], repo, ["pkg"])["findings"]
    kept, copies = apply_site_package_exemption(findings, repo, ["pkg"])
    kept_paths = {item["path"] for item in kept}
    copy_paths = {item["path"] for item in copies}
    assert str(match) not in kept_paths
    assert str(changed) in kept_paths
    assert str(newer) in kept_paths
    assert str(conda) in kept_paths
    assert str(cached_install) in kept_paths
    assert str(empty) in kept_paths
    assert str(link) in kept_paths
    assert str(conda) not in copy_paths
    assert str(cached_install) not in copy_paths
    changed_copy = next(item for item in copies if item["path"] == str(changed))
    assert changed_copy["same_version"] is True
    assert changed_copy["same_bytes"] is False
    classified = classify_preflight(
        {
            "status": "failed",
            "findings": [{"kind": "external_project_directory", "path": str(changed)}],
            "duplicate_copies": [changed_copy],
        }
    )
    assert classified["status"] == "needs_review"
    assert classified["exemption"] == ""


def test_classifier_has_no_instance_special_case():
    assert "instance_id" not in inspect.signature(classify_preflight).parameters
    source = Path(inspect.getfile(classify_preflight)).read_text(encoding="utf-8")
    assert "1724" not in source
    matching = {
        "status": "failed",
        "findings": [{"kind": "external_project_directory", "path": "/opt/site-packages/pkg"}],
        "duplicate_copies": [
            {"path": "/opt/site-packages/pkg", "same_version": True, "same_bytes": True}
        ],
    }
    other = json.loads(json.dumps(matching))
    decision = {"status": "passed", "rule": "", "exemption": "same_version_site_packages"}
    assert classify_preflight(matching) == classify_preflight(other) == decision
    errored = dict(matching, status="error")
    assert classify_preflight(errored)["status"] == "needs_review"


def test_classifier_keeps_health_and_scan_failures_for_review():
    report = {
        "status": "failed",
        "duplicate_copies": [
            {"path": "/opt/site-packages/pkg", "same_version": True, "same_bytes": True}
        ],
        "visible_check": {"exit_code": 1, "output": "SyntaxError: invalid syntax"},
    }
    assert classify_preflight(report)["status"] == "needs_review"
    report.pop("visible_check")
    report["scan_errors"] = ["permission denied"]
    assert classify_preflight(report)["status"] == "needs_review"


def test_summary_counts_inapplicable_without_dropping_other_rows():
    rows = [
        {
            "instance_id": "a",
            "status": "passed",
            "exemption": "same_version_site_packages",
            "rule": "",
        },
        {
            "instance_id": "b",
            "status": "inapplicable",
            "rule": "probe_python_syntax",
            "exemption": "",
        },
        {"instance_id": "c", "status": "image_missing", "rule": "", "exemption": ""},
        {"instance_id": "d", "status": "needs_review", "rule": "", "exemption": ""},
    ]
    summary = summarize(rows)
    assert summary["planned"] == 4
    assert summary["counts"]["inapplicable"] == 1
    assert summary["inapplicable"] == ["b"]
    assert summary["inapplicable_by_rule"] == {"probe_python_syntax": 1}
    assert summary["exemptions"] == {"same_version_site_packages": 1}
    assert "image_missing" in summary["denominator_note"]
    assert cloud_host_error("Linux", "x86_64") == ""
    assert cloud_host_error("Darwin", "arm64")


def test_cloud_scripts_have_no_personal_paths():
    roots = [ROOT / "evals/cloud", ROOT / "evals/splits", ROOT / "docs/cloud-eval.md"]
    files = []
    for root in roots:
        files.extend(root.rglob("*") if root.is_dir() else [root])
    blob = "\n".join(path.read_text(encoding="utf-8") for path in files if path.is_file())
    assert "/Users/" not in blob
    assert "LiuZC" not in blob
    assert "Co-Authored-By" not in blob


def test_dev100_pipeline_dry_run():
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PATCHLOOP_PYTHON"] = sys.executable
    proc = subprocess.run(
        [
            "bash",
            "evals/cloud/pipeline.sh",
            "--list",
            "evals/splits/dev100.txt",
            "--budget-cny",
            "30",
            "--workers",
            "1",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "model_calls 0" in proc.stdout
    assert "image_builds 0" in proc.stdout
    assert "dry-run ok" in proc.stdout
    assert "container not started" in proc.stdout
    if platform.system() == "Linux" and platform.machine() == "x86_64":
        return
    refused = subprocess.run(
        ["bash", "evals/cloud/pipeline.sh", "--execute"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert refused.returncode == 2
    assert "x86_64" in refused.stderr
