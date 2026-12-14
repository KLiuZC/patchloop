"""Batch preflight for a frozen id list. The default is a plan, not a Docker run.

Official resolved is never written here. An instance leaves the solved-rate
denominator only when a pre-registered rule marks it inapplicable. Other
failures stay needs_review and keep their place in the plan.

Rules, applied the same way to every instance:

  probe_python_syntax
    The image `python` could not parse the shared probe (SyntaxError). Record
    inapplicable. Do not point that instance at another interpreter.

  same_version_site_packages
    The probe drops installed top-level packages whose version and file hashes
    match the repository tree. Copies in package caches stay findings.
"""

from __future__ import annotations

import argparse
import json
import platform
import shlex
import subprocess
from pathlib import Path

from .environment import MODULES
from .environment_probe import native_test_runner

RULES = ("probe_python_syntax", "same_version_site_packages")


def verify_command(instance_id: str) -> str:
    repo = instance_id.rsplit("-", 1)[0].replace("__", "/", 1)
    runner = native_test_runner(MODULES.get(repo, ()))
    if runner:
        return (
            f'PYTHONPATH="$PWD${{PYTHONPATH:+:$PYTHONPATH}}" python -B {shlex.quote(runner)} --help'
        )
    return "python -m pytest --version"


def cloud_host_error(system: str, machine: str) -> str:
    if system != "Linux" or machine not in {"x86_64", "amd64"}:
        return f"execute is for an x86_64 Linux host, this host is {system} {machine}"
    return ""


def image_candidates(instance_id: str) -> list[str]:
    swapped = instance_id.replace("__", "_1776_")
    return [
        f"swebench/sweb.eval.x86_64.{swapped}:latest",
        f"sweb.eval.x86_64.{instance_id}:latest",
    ]


def read_ids(path: Path) -> list[str]:
    ids = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        ids.append(line.split()[0])
    if len(ids) != len(set(ids)):
        raise SystemExit(f"duplicate ids in {path}")
    return ids


def _copies(report: dict | None) -> list:
    if not report:
        return []
    copies = report.get("duplicate_copies")
    if isinstance(copies, list):
        return copies
    after = report.get("after")
    if isinstance(after, dict) and isinstance(after.get("duplicate_copies"), list):
        return after["duplicate_copies"]
    return []


def _harmless_copies(copies: list) -> bool:
    return bool(copies) and all(
        item.get("same_version") and item.get("same_bytes") for item in copies
    )


def classify_preflight(report: dict | None, log_text: str = "") -> dict:
    """Label one preflight result. The instance id is not an input."""
    status = (report or {}).get("status")
    rule = (report or {}).get("rule") or ""
    copies = _copies(report)
    if status == "passed":
        exemption = "same_version_site_packages" if _harmless_copies(copies) else ""
        return {"status": "passed", "rule": "", "exemption": exemption}
    if status == "inapplicable" and rule == "probe_python_syntax":
        return {"status": "inapplicable", "rule": rule, "exemption": ""}
    if _harmless_copies(copies) and status == "failed":
        findings = (report or {}).get("findings") or []
        copy_paths = {item.get("path") for item in copies}
        if (
            findings
            and not report.get("scan_errors")
            and not report.get("visible_check")
            and all(
                item.get("kind") == "external_project_directory" and item.get("path") in copy_paths
                for item in findings
            )
        ):
            return {
                "status": "passed",
                "rule": "",
                "exemption": "same_version_site_packages",
            }
    text = log_text or ""
    if report:
        text += "\n" + json.dumps(report, ensure_ascii=False)
    if "image is not available" in text or "No such image" in text:
        return {"status": "image_missing", "rule": "", "exemption": ""}
    return {"status": "needs_review", "rule": "", "exemption": ""}


def summarize(rows: list[dict]) -> dict:
    counts: dict[str, int] = {}
    exemptions: dict[str, int] = {}
    by_rule: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
        exemption = row.get("exemption") or ""
        if exemption:
            exemptions[exemption] = exemptions.get(exemption, 0) + 1
        if row["status"] == "inapplicable" and row.get("rule"):
            by_rule[row["rule"]] = by_rule.get(row["rule"], 0) + 1
    inapplicable = [row["instance_id"] for row in rows if row["status"] == "inapplicable"]
    return {
        "planned": len(rows),
        "counts": counts,
        "inapplicable": inapplicable,
        "inapplicable_by_rule": by_rule,
        "exemptions": exemptions,
        "denominator_note": (
            "passed and needs_review stay in the later solve denominator. "
            "inapplicable is the only pre-registered exclusion. "
            "image_missing is not solved and not excluded. "
            "same_version_site_packages is an exemption, not an exclusion."
        ),
    }


def docker_image_id(name: str) -> str | None:
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", name],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def run_one(root: Path, instance_id: str, artifacts: Path, memory: str, timeout: int) -> dict:
    present = [(name, docker_image_id(name)) for name in image_candidates(instance_id)]
    found = [(name, image_id) for name, image_id in present if image_id]
    verify = verify_command(instance_id)
    row = {
        "instance_id": instance_id,
        "images_checked": [name for name, _image_id in present],
        "image": found[0][0] if len(found) == 1 else "",
        "image_id": found[0][1] if len(found) == 1 else "",
        "verify": verify,
        "exemption": "",
    }
    if len(found) == 0:
        row.update(classify_preflight(None, "image is not available locally"))
        return row
    if len(found) > 1 and found[0][1] != found[1][1]:
        row.update(
            status="needs_review", rule="", error="two local tags point at different image ids"
        )
        return row
    out = artifacts / instance_id
    if out.exists():
        row.update(status="needs_review", rule="", error=f"refuse to reuse {out}")
        return row
    out.mkdir(parents=True)
    cmd = [
        "uv",
        "run",
        "agent",
        "preflight-swebench",
        "--instance",
        instance_id,
        "--verify",
        verify,
        "--artifacts",
        str(out),
        "--memory",
        memory,
        "--timeout",
        str(timeout),
    ]
    result = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    report_path = out / "preflight.json"
    report = None
    if report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))
    decision = classify_preflight(report, result.stderr + "\n" + result.stdout)
    row.update(decision)
    row["exit_code"] = result.returncode
    if result.returncode not in (0, 2) and row["status"] not in {"inapplicable", "image_missing"}:
        row["status"] = "needs_review"
        row["error"] = f"unexpected exit {result.returncode}"
    return row


def plan_rows(ids: list[str]) -> list[dict]:
    rows = []
    for instance_id in ids:
        rows.append(
            {
                "instance_id": instance_id,
                "status": "planned",
                "verify": verify_command(instance_id),
                "images_checked": image_candidates(instance_id),
                "rule": "",
                "exemption": "",
            }
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", type=Path, required=True)
    parser.add_argument("--patchloop-root", type=Path)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--memory", default="3g")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    ids = read_ids(args.list)
    if not args.execute:
        rows = plan_rows(ids)
        payload = {"mode": "plan", "summary": summarize(rows), "rows": rows}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8")
        print(f"plan {len(rows)} instances with repository test runners")
        return 0

    host = cloud_host_error(platform.system(), platform.machine())
    if host:
        raise SystemExit(host)
    if args.patchloop_root is None or args.artifacts is None or args.out is None:
        raise SystemExit("--execute needs --patchloop-root, --artifacts and --out")
    root = args.patchloop_root.resolve()
    if not (root / "pyproject.toml").is_file():
        raise SystemExit(f"not a patchloop checkout: {root}")
    args.artifacts.mkdir(parents=True, exist_ok=True)
    rows = [
        run_one(root, instance_id, args.artifacts, args.memory, args.timeout) for instance_id in ids
    ]
    payload = {"mode": "execute", "summary": summarize(rows), "rows": rows}
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
