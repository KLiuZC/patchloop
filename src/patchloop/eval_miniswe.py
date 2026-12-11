"""Same-container launch plan for mini-swe-agent.

mini-swe-agent's SWE-bench runner starts the image itself. Its Docker defaults
are `--rm` plus a detached sleep, and it replaces `environment.image` with
`instance["image_name"]` or a floating `:latest` tag. A fair run has to pin that
image id, pass the solver's cache masks and privilege limits, and run the same
isolation probe with `prepare` before the first model call.

This module builds and checks that plan. It does not import mini-swe-agent and
does not start a container unless a caller explicitly executes the returned argv.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
from pathlib import Path

from .environment import HIDDEN_PATHS, policy_metadata, solver_run_args

IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
BASE_COMMIT = re.compile(r"[0-9a-f]{40}")
PROBE_PATH = Path(__file__).with_name("environment_probe.py")


def isolation_run_args() -> list[str]:
    # `--rm` is mini's container lifetime. The remaining tokens come from the solver runner.
    return ["--rm", *solver_run_args()]


def _payload(base_commit: str, modules: list[str]) -> dict:
    from .environment import SCAN_ROOTS

    return {
        "base_commit": base_commit,
        "hidden_paths": list(HIDDEN_PATHS),
        "modules": list(modules),
        "prepare": True,
        "prepared": True,
        "scan_roots": list(SCAN_ROOTS),
        "workdir": "/testbed",
    }


def startup_command(base_commit: str, modules: list[str]) -> str:
    """Shell command mini runs after the container starts and before the model."""
    script = PROBE_PATH.read_text(encoding="utf-8")
    payload = json.dumps(_payload(base_commit, modules), sort_keys=True)
    encoded_script = base64.b64encode(script.encode()).decode()
    encoded_payload = base64.b64encode(payload.encode()).decode()
    return (
        "py=$(command -v python) || exit 127; "
        '"$py" -c \'import base64,pathlib,runpy,sys,tempfile; '
        'root=pathlib.Path(tempfile.mkdtemp()); path=root/"probe.py"; '
        "path.write_bytes(base64.b64decode(sys.argv[1])); "
        "sys.argv=[str(path), base64.b64decode(sys.argv[2]).decode()]; "
        'runpy.run_path(str(path), run_name="__main__")\' '
        f"{encoded_script} {encoded_payload} > /tmp/patchloop-isolation.txt || exit $?; "
        'grep -F \'"status": "passed"\' /tmp/patchloop-isolation.txt >/dev/null'
    )


def assemble_baseline(
    *,
    image_id: str,
    base_commit: str,
    modules: list[str],
    model: str,
    step_limit: int,
    workers: int,
) -> dict:
    if not modules:
        raise ValueError("modules must name the packages the probe scans")
    spec = {
        "instance_image_name": image_id,
        "environment": {
            "environment_class": "docker",
            "cwd": "/testbed",
            "run_args": isolation_run_args(),
        },
        "agent": {"step_limit": step_limit},
        "model": {"model_name": model},
        "run": {"env_startup_command": startup_command(base_commit, list(modules))},
        "workers": workers,
        "paired": {"model": model, "step_limit": step_limit, "workers": workers},
        "isolation": {
            "probe_sha256": policy_metadata()["probe_sha256"],
            "base_commit": base_commit,
            "modules": list(modules),
        },
    }
    problems = isolation_problems(spec)
    if problems:
        raise ValueError("; ".join(problems))
    return spec


def pin_instance(instance: dict, image_id: str) -> dict:
    """Copy an instance row so mini uses the inspected image id, not `:latest`."""
    if not IMAGE_ID.fullmatch(image_id):
        raise ValueError("image id must be a pinned sha256")
    pinned = dict(instance)
    pinned["image_name"] = image_id
    pinned["docker_image"] = image_id
    return pinned


def default_mini_spec() -> dict:
    """The SWE-bench defaults that skip cache masks and the single-commit rewrite."""
    return {
        "instance_image_name": "docker.io/swebench/sweb.eval.x86_64.example:latest",
        "environment": {"environment_class": "docker", "cwd": "/testbed", "run_args": ["--rm"]},
        "agent": {"step_limit": 250},
        "model": {"model_name": "unspecified"},
        "run": {},
        "workers": 1,
        "paired": {"model": "deepseek-flash", "step_limit": 40, "workers": 4},
        "isolation": {},
    }


def isolation_problems(spec: dict) -> list[str]:
    problems = []
    image = spec.get("instance_image_name") or ""
    if not IMAGE_ID.fullmatch(image):
        problems.append("instance image_name must be the pinned sha256 image id")
    env_image = (spec.get("environment") or {}).get("image")
    if env_image and env_image != image:
        problems.append("environment.image disagrees with the pinned image id")
    run_args = (spec.get("environment") or {}).get("run_args") or []
    required = solver_run_args()
    if not _subsequence(required, run_args):
        problems.append("docker run_args are missing the solver cache masks or privilege limits")
    paired = spec.get("paired") or {}
    agent_limit = (spec.get("agent") or {}).get("step_limit")
    if agent_limit != paired.get("step_limit"):
        problems.append("step limit differs from the paired patchloop run")
    model = (spec.get("model") or {}).get("model_name")
    if not model or model != paired.get("model"):
        problems.append("model differs from the paired patchloop run")
    if spec.get("workers") != paired.get("workers"):
        problems.append("worker cap differs from the paired patchloop run")
    startup = (spec.get("run") or {}).get("env_startup_command") or ""
    probe = PROBE_PATH.read_bytes()
    encoded = base64.b64encode(probe).decode()
    if encoded not in startup:
        problems.append("startup does not embed the current isolation probe")
    if "command -v python" not in startup.split(encoded)[0]:
        problems.append("startup does not use the image python from PATH")
    if "python3" in startup.split(encoded)[0]:
        problems.append("startup pins a python3 path")
    isolation = spec.get("isolation") or {}
    if isolation.get("probe_sha256") != policy_metadata()["probe_sha256"]:
        problems.append("probe sha256 does not match environment_probe.py")
    base_commit = isolation.get("base_commit") or ""
    if not BASE_COMMIT.fullmatch(base_commit):
        problems.append("base_commit is not a full sha")
    modules = isolation.get("modules") or []
    if not modules:
        problems.append("probe modules are empty")
    payload = json.dumps(_payload(base_commit, list(modules)), sort_keys=True)
    if base64.b64encode(payload.encode()).decode() not in startup:
        problems.append("startup payload is not the single-commit prepare probe")
    if '"prepare": true' not in payload or '"prepared": true' not in payload:
        problems.append("startup probe does not prepare the single-commit git history")
    if json.loads(payload)["hidden_paths"] != list(HIDDEN_PATHS):
        problems.append("startup probe checks different cache paths than the solver")
    if '"status": "passed"' not in startup:
        problems.append("startup does not stop when the isolation probe fails")
    if "{{" in startup or "{%" in startup:
        problems.append("startup is not safe to render as a mini template")
    return problems


def _subsequence(need: list[str], full: list[str]) -> bool:
    index = 0
    for token in full:
        if index < len(need) and token == need[index]:
            index += 1
    return index == len(need)


def write_config(spec: dict, path: Path) -> None:
    lines = [
        "agent:",
        f"  step_limit: {int(spec['agent']['step_limit'])}",
        "environment:",
        "  environment_class: docker",
        "  cwd: /testbed",
        "  run_args:",
    ]
    for arg in spec["environment"]["run_args"]:
        lines.append("    - " + json.dumps(arg))
    lines += [
        "model:",
        "  model_name: " + json.dumps(spec["model"]["model_name"]),
        "run:",
        "  env_startup_command: |-",
    ]
    for line in spec["run"]["env_startup_command"].splitlines():
        lines.append("    " + line)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def launch_argv(spec: dict, *, instances_file: Path, output: Path, config_path: Path) -> list[str]:
    problems = isolation_problems(spec)
    if problems:
        raise ValueError("; ".join(problems))
    write_config(spec, config_path)
    return [
        "mini-extra",
        "swebench",
        "--subset",
        str(instances_file),
        "--workers",
        str(spec["workers"]),
        "--model",
        spec["model"]["model_name"],
        "--config",
        str(config_path),
        "--output",
        str(output),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-default", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--image-id", default="")
    parser.add_argument("--base-commit", default="")
    parser.add_argument("--modules", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--step-limit", type=int, default=40)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    if args.check_default:
        problems = isolation_problems(default_mini_spec())
        print("mini-swe-agent is not started.")
        print(f"gap: {len(problems)} isolation check(s) failed for the default docker config.")
        for item in problems:
            print(f"- {item}")
        return 2
    if not args.dry_run:
        raise SystemExit("pass --dry-run or --check-default; this command does not start a model")
    modules = [item for item in args.modules.split(",") if item]
    spec = assemble_baseline(
        image_id=args.image_id,
        base_commit=args.base_commit,
        modules=modules,
        model=args.model,
        step_limit=args.step_limit,
        workers=args.workers,
    )
    print("isolation guard passed")
    print(f"image_id {spec['instance_image_name']}")
    print(
        f"model {spec['model']['model_name']} step_limit {spec['agent']['step_limit']} workers {spec['workers']}"
    )
    print("container not started")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
