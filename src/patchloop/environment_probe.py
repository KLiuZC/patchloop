"""Standard-library environment checks, executed inside the disposable container."""

import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

# This file is passed to the container's Python, including Python 3.5 and 3.6.
_VERSION_RE = re.compile(r"^__version__\s*=\s*['\"]([^'\"]+)['\"]", re.M)
_PACKAGE_ROOTS = {"site-packages", "dist-packages"}
_NATIVE_TEST_RUNNERS = {("django",): "tests/runtests.py", ("sympy",): "bin/test"}


def native_test_runner(modules):
    return _NATIVE_TEST_RUNNERS.get(tuple(modules))


def git(root, *args):
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
        timeout=60,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "git command failed")
    return result.stdout.strip()


def inside(path, root):
    root = os.path.realpath(str(root))
    return os.path.commonpath([os.path.realpath(str(path)), root]) == root


def restrict_history(root, base_commit):
    """Retain the exact base commit and tree, but no other commits or reflogs."""
    root = Path(root)
    if root.is_symlink() or not (root / ".git").is_dir() or (root / ".git").is_symlink():
        raise ValueError("expected a standalone repository inside the container")
    if not re.fullmatch(r"[0-9a-f]{40}", base_commit):
        raise ValueError("base_commit must be a full SHA-1")
    git(root, "cat-file", "-e", base_commit + "^{commit}")
    git(root, "checkout", "--detach", "--force", base_commit)
    git(root, "reset", "--hard", base_commit)
    tree = git(root, "rev-parse", base_commit + "^{tree}")
    # --no-local transfers only the requested shallow history, without hardlinks
    # or alternates back to the image's original object database.
    with tempfile.TemporaryDirectory(prefix="patchloop-base-") as directory:
        clone = Path(directory) / "repo"
        git(
            root,
            "clone",
            "--no-local",
            "--depth",
            "1",
            "--no-tags",
            "--single-branch",
            root.as_uri(),
            str(clone),
        )
        git(clone, "remote", "remove", "origin")
        git(clone, "reflog", "expire", "--expire=now", "--all")
        if git(clone, "rev-parse", "HEAD") != base_commit:
            raise RuntimeError("shallow clone does not match the requested base")
        shutil.rmtree(str(root / ".git"))
        shutil.move(str(clone / ".git"), str(root / ".git"))
    if git(root, "rev-parse", "HEAD^{tree}") != tree:
        raise RuntimeError("repository tree changed during history isolation")


def _package_root(path):
    return next((parent for parent in path.parents if parent.name in _PACKAGE_ROOTS), None)


def _external_project_path(path, repository):
    if inside(path, repository):
        return False
    installed = _package_root(path)
    if installed is None or installed == path.parent or path.is_symlink():
        return True
    # A name within another installed package belongs to that package's namespace.
    # Keep checking names in extracted package caches even under site-packages.
    return "pkgs" in installed.parts


def scan_files(roots, repository, modules):
    """Locate named project copies and archives; never classify a scan error as clean."""
    findings = []
    errors = []
    visited = 0
    names = set(modules)
    source_names = {module + ".py" for module in names}
    archive_prefixes = tuple(module.lower().replace("_", "-") + "-" for module in names)
    archive_suffixes = (".conda", ".whl", ".zip", ".tar", ".tar.gz", ".tar.bz2", ".tgz")
    material_names = {"test.patch", "gold.patch", "predictions.jsonl", "eval.sh"}

    def onerror(exc):
        errors.append(str(exc))

    for root in roots:
        if not Path(root).exists():
            continue
        for directory, dirs, files in os.walk(root, followlinks=False, onerror=onerror):
            if inside(directory, repository):
                dirs[:] = []
                continue
            visited += 1
            for name in list(dirs):
                path = Path(directory) / name
                if name in names and _external_project_path(path, repository):
                    findings.append(
                        {
                            "kind": "external_project_directory",
                            "path": str(path),
                            "resolved_path": os.path.realpath(str(path)),
                        }
                    )
                    dirs.remove(name)
            for name in files:
                path = Path(directory) / name
                normalized = name.lower().replace("_", "-")
                if name in material_names:
                    findings.append({"kind": "evaluation_material", "path": str(path)})
                if name in source_names and _external_project_path(path, repository):
                    findings.append({"kind": "external_project_source", "path": str(path)})
                if name.endswith(archive_suffixes) and normalized.startswith(archive_prefixes):
                    findings.append({"kind": "project_archive", "path": str(path)})
    return {"findings": findings, "scan_errors": errors, "directories_scanned": visited}


def _package_version(package):
    if package is None or not package.is_dir() or package.is_symlink():
        return ""
    for name in ("__init__.py", "_version.py", "version.py"):
        path = package / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        match = _VERSION_RE.search(text)
        if match:
            return match.group(1)
    return ""


def _manifest(package):
    """Relative path to sha256. None when the tree is not a plain directory copy."""
    if package is None or not package.is_dir() or package.is_symlink():
        return None
    files = {}

    def raise_error(exc):
        raise exc

    try:
        for directory, dirs, names in os.walk(str(package), followlinks=False, onerror=raise_error):
            dirs[:] = sorted(name for name in dirs if name not in {"__pycache__", ".git"})
            if any((Path(directory) / name).is_symlink() for name in dirs):
                return None
            for name in sorted(names):
                if name.endswith((".pyc", ".pyo")):
                    continue
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    return None
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                files[path.relative_to(package).as_posix()] = digest
    except OSError:
        return None
    return files


def _repository_package(repository, module):
    repository = Path(repository)
    direct = repository / module
    if direct.is_dir() and not direct.is_symlink():
        return direct
    if not repository.is_dir():
        return None
    matches = []
    for child in repository.iterdir():
        if child.name in {".git", "__pycache__"} or not child.is_dir() or child.is_symlink():
            continue
        candidate = child / module
        if candidate.is_dir() and not candidate.is_symlink():
            matches.append(candidate)
    if len(matches) == 1:
        return matches[0]
    return None


def apply_site_package_exemption(findings, repository, modules):
    """Drop a site-packages copy only when its version and file hashes match the repo."""
    kept = []
    copies = []
    for finding in findings:
        if finding.get("kind") != "external_project_directory":
            kept.append(finding)
            continue
        path = Path(finding.get("path") or "")
        parent = path.parent
        module = path.name
        if (
            parent.name not in _PACKAGE_ROOTS
            or "pkgs" in parent.parts
            or "pkgs" in Path(os.path.realpath(str(path))).parts
            or module not in modules
        ):
            kept.append(finding)
            continue
        package = path if path.is_dir() else None
        repo_package = _repository_package(repository, module)
        repo_version = _package_version(repo_package)
        copy_version = _package_version(package)
        repo_files = _manifest(repo_package)
        copy_files = _manifest(package)
        same_version = bool(repo_version) and repo_version == copy_version
        same_bytes = bool(repo_files) and repo_files == copy_files
        copies.append(
            {
                "path": str(path),
                "module": module,
                "version": copy_version,
                "same_version": same_version,
                "same_bytes": same_bytes,
            }
        )
        if same_version and same_bytes:
            continue
        kept.append(finding)
    return kept, copies


def _check_native_test_runner(root, script):
    result = {"path": script}
    if not (root / script).is_file() or not inside(root / script, root):
        result["error"] = "test runner is missing or outside the worktree"
        return result
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), env.get("PYTHONPATH"))))
    try:
        proc = subprocess.run(
            [sys.executable, "-B", script, "--help"],
            cwd=str(root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        result["error"] = str(exc)
        return result
    result["exit_code"] = proc.returncode
    if proc.returncode:
        result["error"] = proc.stdout[-2000:].decode("utf-8", errors="replace")
    return result


def inspect_environment(config):
    root = Path(config["workdir"])
    report = scan_files(config["scan_roots"], root, config["modules"])
    findings = report["findings"]
    commit = git(root, "rev-parse", "HEAD")
    objects = git(
        root, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype)"
    ).splitlines()
    report["git"] = {
        "head": commit,
        "tree": git(root, "rev-parse", "HEAD^{tree}"),
        "commit_objects": objects.count("commit"),
        "remotes": git(root, "remote"),
        "reflog": git(root, "reflog", "--all", "--format=%H").splitlines(),
        "alternates_present": (root / ".git/objects/info/alternates").exists(),
        "tracked_changes": git(root, "status", "--porcelain", "--untracked-files=no"),
    }
    if config.get("prepared"):
        if commit != config["base_commit"] or report["git"]["tracked_changes"]:
            findings.append({"kind": "base_mismatch", "path": str(root)})
        if (
            objects.count("commit") != 1
            or report["git"]["remotes"]
            or report["git"]["reflog"]
            or report["git"]["alternates_present"]
        ):
            findings.append({"kind": "extra_git_history", "path": str(root / ".git")})
        for path in config["hidden_paths"]:
            if not Path(path).is_dir() or list(Path(path).iterdir()):
                findings.append({"kind": "cache_not_hidden", "path": path})
    # Check untracked evaluation material in the working tree too.
    for path in git(root, "ls-files", "--others", "-z").split("\0"):
        if Path(path).name in {"test.patch", "gold.patch", "predictions.jsonl", "eval.sh"}:
            findings.append({"kind": "evaluation_material", "path": str(root / path)})
    imports = {}
    modules = config["modules"]
    native_runner = native_test_runner(modules)
    required_imports = list(modules)
    if not native_runner and "pytest" not in required_imports:
        required_imports.append("pytest")
    for name in required_imports:
        try:
            module = importlib.import_module(name)
            origin = (
                os.path.realpath(module.__file__) if getattr(module, "__file__", None) else None
            )
            imports[name] = {"origin": origin, "version": str(getattr(module, "__version__", ""))}
            if name in modules and (not origin or not inside(origin, root)):
                findings.append({"kind": "wrong_import_origin", "module": name, "path": origin})
        except Exception as exc:
            imports[name] = {"error": "{}: {}".format(type(exc).__name__, exc)}
            findings.append({"kind": "import_error", "module": name})
    if native_runner:
        runner = _check_native_test_runner(root, native_runner)
        report["test_runner"] = runner
        if runner.get("exit_code") != 0:
            findings.append({"kind": "test_runner_error", "path": str(root / native_runner)})
    kept, copies = apply_site_package_exemption(findings, root, modules)
    report["findings"] = kept
    report["duplicate_copies"] = copies
    report["imports"] = imports
    report["python"] = {"executable": sys.executable, "version": sys.version.split()[0]}
    report["status"] = "passed" if not kept and not report["scan_errors"] else "failed"
    return report


if __name__ == "__main__":
    try:
        payload = json.loads(sys.argv[1])
        if payload.get("prepare"):
            restrict_history(payload["workdir"], payload["base_commit"])
        result = inspect_environment(payload)
    except Exception as exc:
        result = {"status": "error", "error": "{}: {}".format(type(exc).__name__, exc)}
    print("PATCHLOOP_ENVIRONMENT_REPORT=" + json.dumps(result, sort_keys=True))
