"""Dry-run plan for dev100 preflight, paired runs, grading archive, and stats.

The plan does not build images and does not call a model. `--execute` is refused
here; the shell wrapper is what starts work on the x86 host.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .eval_preflight import plan_rows, read_ids, summarize

STEP_LIMIT = 40
MEMORY = "3g"


def build_plan(
    list_path: Path,
    *,
    budget: float,
    prefix: str,
    model: str,
    workers: int,
    policies: tuple[str, ...] = ("off", "enforce"),
) -> dict:
    ids = read_ids(list_path)
    if list(policies) != ["off", "enforce"]:
        raise SystemExit("the paired run is off then enforce")
    batches = []
    for policy in policies:
        batches.append(
            {
                "policy": policy,
                "prefix": f"{prefix}-{policy}",
                "model": model,
                "workers": workers,
                "max_turns": STEP_LIMIT,
                "memory": MEMORY,
                "timeout": 180,
                "judge": True,
                "judge_workers": 1,
                "budget_reminders": True,
                "budget_cny": budget,
                "instances": len(ids),
            }
        )
    shared = {key: value for key, value in batches[0].items() if key not in {"policy", "prefix"}}
    for batch in batches[1:]:
        other = {key: value for key, value in batch.items() if key not in {"policy", "prefix"}}
        if other != shared:
            raise SystemExit("off and enforce differ by more than the policy switch")
    return {
        "list": str(list_path),
        "instances": len(ids),
        "model_calls": 0,
        "image_builds": 0,
        "preflight": summarize(plan_rows(ids)),
        "batches": batches,
        "archive": {"files": ["summary.json", "predictions.jsonl", "official/"]},
        "stats": {
            "labels": ["command-policy-off", "command-policy-enforce"],
            "tests": ["wilson95", "mcnemar_sign", "bootstrap"],
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", type=Path, required=True)
    parser.add_argument("--budget-cny", type=float, required=True)
    parser.add_argument("--prefix", default="dev100")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    plan = build_plan(
        args.list,
        budget=args.budget_cny,
        prefix=args.prefix,
        model=args.model,
        workers=args.workers,
    )
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    print(
        f"dry-run {plan['instances']} instances, model_calls {plan['model_calls']}, "
        f"image_builds {plan['image_builds']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
