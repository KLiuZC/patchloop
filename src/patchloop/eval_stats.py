"""Paired comparison for one dev100 A/B. No network and no model calls.

`a` and `b` are official resolved values. null stays out of the rates and out of
the tests. It is not turned into a failure, and it is not dropped from the planned
count. Repeats are paired by id + repeat. They are not independent samples.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter

Z95 = 1.959963984540054


def wilson(successes: int, total: int, z: float = Z95) -> tuple[float, float]:
    if total <= 0:
        raise ValueError("wilson total must be positive")
    phat = successes / total
    z2 = z * z
    denom = 1 + z2 / total
    center = (phat + z2 / (2 * total)) / denom
    margin = z * math.sqrt(phat * (1 - phat) / total + z2 / (4 * total * total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def binom_two_sided(k_minor: int, n: int) -> float:
    """Two-sided exact test of a fair coin on the discordant pairs."""
    if n == 0:
        return 1.0
    if k_minor < 0 or k_minor > n:
        raise ValueError("minor count out of range")
    tail = sum(math.comb(n, i) for i in range(k_minor + 1))
    return min(1.0, 2 * tail / (2**n))


def mcnemar(a_fail_b_pass: int, a_pass_b_fail: int) -> dict:
    n = a_fail_b_pass + a_pass_b_fail
    minor = min(a_fail_b_pass, a_pass_b_fail)
    return {
        "b_only": a_fail_b_pass,
        "a_only": a_pass_b_fail,
        "discordant": n,
        "exact_p": binom_two_sided(minor, n),
    }


def bootstrap_diff(pairs: list[tuple[bool, bool]], draws: int, seed: int) -> dict:
    if not pairs:
        raise ValueError("no complete pairs")
    rng = random.Random(seed)
    n = len(pairs)
    diffs = []
    for _ in range(draws):
        sample = [pairs[rng.randrange(n)] for _ in range(n)]
        rate_a = sum(item[0] for item in sample) / n
        rate_b = sum(item[1] for item in sample) / n
        diffs.append(rate_b - rate_a)
    diffs.sort()
    lo = diffs[int(0.025 * (draws - 1))]
    hi = diffs[int(0.975 * (draws - 1))]
    return {"draws": draws, "seed": seed, "diff_b_minus_a": {"p2.5": lo, "p97.5": hi}}


def analyze(label_a: str, label_b: str, rows: list[dict], draws: int, seed: int) -> dict:
    seen = set()
    complete = []
    incomplete = []
    for row in rows:
        key = (row.get("id"), row.get("repeat", 1))
        if key in seen:
            raise SystemExit(f"duplicate pair {key}")
        seen.add(key)
        if row.get("a") is None or row.get("b") is None:
            incomplete.append(key[0])
            continue
        complete.append((bool(row["a"]), bool(row["b"])))

    planned = len(rows)
    n = len(complete)
    a_pass = sum(item[0] for item in complete)
    b_pass = sum(item[1] for item in complete)
    both = sum(item[0] and item[1] for item in complete)
    neither = sum((not item[0]) and (not item[1]) for item in complete)
    b_only = sum((not item[0]) and item[1] for item in complete)
    a_only = sum(item[0] and (not item[1]) for item in complete)
    report = {
        "label_a": label_a,
        "label_b": label_b,
        "planned_pairs": planned,
        "complete_pairs": n,
        "incomplete_pairs": len(incomplete),
        "distinct_ids": len({row.get("id") for row in rows}),
        "a_resolved": None if n == 0 else f"{a_pass}/{n}",
        "b_resolved": None if n == 0 else f"{b_pass}/{n}",
        "note": (
            "Rates use complete pairs only. Incomplete pairs stay in planned_pairs "
            "and are not failures."
        ),
    }
    if n == 0:
        report["status"] = "no_complete_pairs"
        return report
    a_lo, a_hi = wilson(a_pass, n)
    b_lo, b_hi = wilson(b_pass, n)
    report.update(
        {
            "status": "complete" if not incomplete else "incomplete_official_results",
            "contingency": {"both": both, "a_only": a_only, "b_only": b_only, "neither": neither},
            "wilson95_a": [a_lo, a_hi],
            "wilson95_b": [b_lo, b_hi],
            "mcnemar_sign": mcnemar(b_only, a_only),
            "bootstrap": bootstrap_diff(complete, draws, seed),
        }
    )
    return report


def pairs_from_runs(left: dict, right: dict) -> list[dict]:
    """Zip two official summaries by instance id. A missing side stays null."""
    left_rows = _result_index(left)
    right_rows = _result_index(right)
    pairs = []
    for instance_id in sorted(set(left_rows) | set(right_rows)):
        pairs.append(
            {
                "id": instance_id,
                "repeat": 1,
                "a": left_rows[instance_id] if instance_id in left_rows else None,
                "b": right_rows[instance_id] if instance_id in right_rows else None,
            }
        )
    return pairs


def _result_index(summary: dict) -> dict:
    indexed = {}
    for row in summary.get("results") or []:
        instance_id = row.get("instance_id")
        if not instance_id or instance_id in indexed:
            raise SystemExit(f"summary results need one row per instance, got {instance_id!r}")
        indexed[instance_id] = row.get("resolved", None)
    return indexed


def format_table(report: dict) -> str:
    lines = [
        f"planned {report['planned_pairs']}  complete {report['complete_pairs']}  "
        f"incomplete {report['incomplete_pairs']}  distinct {report['distinct_ids']}",
        f"{report['label_a']}  {report['a_resolved']}",
        f"{report['label_b']}  {report['b_resolved']}",
    ]
    if report.get("wilson95_a"):
        lines.append(f"wilson95_a  {report['wilson95_a'][0]:.6f}  {report['wilson95_a'][1]:.6f}")
        lines.append(f"wilson95_b  {report['wilson95_b'][0]:.6f}  {report['wilson95_b'][1]:.6f}")
        sign = report["mcnemar_sign"]
        lines.append(
            f"mcnemar  discordant {sign['discordant']}  "
            f"a_only {sign['a_only']}  b_only {sign['b_only']}  exact_p {sign['exact_p']:.6f}"
        )
        diff = report["bootstrap"]["diff_b_minus_a"]
        lines.append(f"bootstrap  p2.5 {diff['p2.5']:.6f}  p97.5 {diff['p97.5']:.6f}")
    return "\n".join(lines)


def self_test() -> dict:
    lo, hi = wilson(0, 10)
    if lo != 0 or not 0 <= hi <= 1:
        raise SystemExit("wilson(0, 10) failed")
    lo, hi = wilson(20, 30)
    if not lo < 20 / 30 < hi:
        raise SystemExit("wilson(20, 30) failed")
    got = mcnemar(1, 6)
    if got["discordant"] != 7 or abs(got["exact_p"] - 16 / 128) >= 1e-12:
        raise SystemExit("mcnemar failed")
    if mcnemar(3, 3)["exact_p"] != 1:
        raise SystemExit("balanced mcnemar failed")
    pairs = [(True, False)] * 6 + [(False, True)] + [(True, True)] * 3
    diff = bootstrap_diff(pairs, draws=2000, seed=20261212)
    if diff["diff_b_minus_a"]["p2.5"] >= diff["diff_b_minus_a"]["p97.5"]:
        raise SystemExit("bootstrap interval failed")
    rows = [{"id": f"i{i}", "a": a, "b": b} for i, (a, b) in enumerate(pairs)]
    rows.append({"id": "missing", "a": None, "b": True})
    report = analyze("off", "enforce", rows, draws=200, seed=1)
    if report["planned_pairs"] != 11 or report["complete_pairs"] != 10:
        raise SystemExit("pair counts failed")
    if report["status"] != "incomplete_official_results" or report["a_resolved"] != "9/10":
        raise SystemExit("resolved accounting failed")
    zipped = pairs_from_runs(
        {"results": [{"instance_id": "t", "resolved": True}, {"instance_id": "u"}]},
        {"results": [{"instance_id": "t", "resolved": False}]},
    )
    if zipped != [
        {"id": "t", "repeat": 1, "a": True, "b": False},
        {"id": "u", "repeat": 1, "a": None, "b": None},
    ]:
        raise SystemExit("summary zip failed")
    return report


def load_pairs(path: str) -> tuple[str, str, list[dict]]:
    with open(path, encoding="utf-8") as stream:
        payload = json.load(stream)
    label_a = str(payload.get("label_a") or "a")
    label_b = str(payload.get("label_b") or "b")
    rows = payload.get("pairs")
    if not isinstance(rows, list) or not rows:
        raise SystemExit("pairs must be a non-empty list")
    return label_a, label_b, rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pairs", help="JSON file of paired official results")
    parser.add_argument("--draws", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=20261212)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        report = self_test()
        print(format_table(report))
        print("self-test ok")
        return 0
    if not args.pairs:
        raise SystemExit("pass --pairs or --self-test")
    label_a, label_b, rows = load_pairs(args.pairs)
    report = analyze(label_a, label_b, rows, args.draws, args.seed)
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    print(format_table(report))
    counts = Counter(row.get("repeat", 1) for row in rows)
    if any(count > 1 for count in counts.values()) or max(counts) > 1:
        print("repeats are paired, not independent samples", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
