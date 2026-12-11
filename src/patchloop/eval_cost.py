"""Sum known price-table cost for run ids with a given prefix.

Reads evals/results/<run-id>/summary.json. Does not call a model.
Exit 0 when the batch may continue.
Exit 3 when known cost is at or above the budget.
Exit 4 when a summary is missing a batch cost or grading is incomplete.
A null cost is not treated as zero.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_runs(results: Path, prefix: str) -> list[dict]:
    runs = []
    if not results.is_dir():
        return runs
    for summary in sorted(results.glob("*/summary.json")):
        run_id = summary.parent.name
        if not run_id.startswith(prefix):
            continue
        payload = json.loads(summary.read_text(encoding="utf-8"))
        runs.append(payload)
    return runs


def assess(runs: list[dict], budget: float) -> dict:
    known = 0.0
    instances = 0
    unknown = []
    incomplete = []
    wall = 0.0
    for run in runs:
        run_id = str(run.get("run_id") or "")
        results = run.get("results") or []
        instances += len(results)
        cost = run.get("cost_cny")
        if cost is None:
            item_costs = [item.get("cost") for item in results]
            if results and all(item is not None for item in item_costs):
                cost = sum(float(item) for item in item_costs)
            else:
                unknown.append(run_id)
                cost = None
        if cost is not None:
            known += float(cost)
        if (
            run.get("resolve_rate") is None
            or run.get("environment_failures")
            or run.get("requires_review")
        ):
            incomplete.append(run_id)
        invocation = run.get("invocation") or {}
        if invocation.get("wall_seconds") is not None:
            wall += float(invocation["wall_seconds"])
    status = "continue"
    if unknown or incomplete:
        status = "hold"
    elif known >= budget:
        status = "budget"
    return {
        "runs": len(runs),
        "instances": instances,
        "known_cost_cny": round(known, 6),
        "budget_cny": budget,
        "wall_seconds": round(wall, 3),
        "unknown_cost": unknown,
        "incomplete_grading": incomplete,
        "status": status,
    }


def self_test() -> None:
    hold = assess([{"run_id": "p-1", "results": [{"cost": None}], "cost_cny": None}], 10)
    if hold["status"] != "hold":
        raise SystemExit("null cost was treated as zero")
    stop = assess(
        [
            {
                "run_id": "p-1",
                "cost_cny": 3,
                "results": [{}, {}],
                "resolve_rate": 0.5,
                "invocation": {"wall_seconds": 10},
            },
            {
                "run_id": "p-2",
                "cost_cny": 8,
                "results": [{}],
                "resolve_rate": 0,
                "invocation": {"wall_seconds": 5},
            },
        ],
        10,
    )
    if stop["status"] != "budget" or stop["known_cost_cny"] != 11 or stop["wall_seconds"] != 15:
        raise SystemExit("budget stop failed")
    go = assess([{"run_id": "p-1", "results": [{"cost": 1.5}], "resolve_rate": 1.0}], 10)
    if go["status"] != "continue" or go["known_cost_cny"] != 1.5:
        raise SystemExit("continue path failed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", type=Path)
    parser.add_argument("--prefix")
    parser.add_argument("--budget-cny", type=float)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        self_test()
        print("self-test ok")
        return 0
    if args.results is None or not args.prefix or args.budget_cny is None:
        raise SystemExit("pass --results, --prefix and --budget-cny, or --self-test")
    report = assess(load_runs(args.results, args.prefix), args.budget_cny)
    print(json.dumps(report, ensure_ascii=False))
    return {"continue": 0, "budget": 3, "hold": 4}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
