#!/usr/bin/env python3
"""Freeze dev100 and test400 from the local SWE-bench Verified snapshot.

Reads only selection columns. Does not load gold patches into the written index.
The 94 used ids are the exclusion snapshot in the command-policy draft, all inside
the 500-row cache. Previously used ids stay in dev100 so they cannot enter the holdout.

Fill of the remaining 6 slots, seed string 20261212:
  1. One instance for each repository that has zero used ids, largest repository first.
  2. Remaining slots go to the repository with the largest deficit against its share
     of the 500 (count/500*100 - current dev count). Ties break by repository size, then name.
  3. Inside a repository, prefer the difficulty whose count is furthest below its share
     of 100, then SHA256("20261212:" + instance_id), then the id.

Check the committed lists from the repository root:
  python3 evals/cloud/split_dev100_test400.py --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

SEED = "20261212"
DEV_SIZE = 100
ARROW_SHA256 = "dac1b34d5d92454c90d41ac9876448ffd2585463a70b98b204da83034c3ccab6"
CACHE_SNAPSHOT = "78f471bf655a3137b2e8a75af1501690ec009ec3"
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARROW = Path.home() / (
    ".cache/huggingface/datasets/SWE-bench___swe-bench_verified/default/0.0.0/"
    f"{CACHE_SNAPSHOT}/swe-bench_verified-test.arrow"
)
DEFAULT_DRAFT = ROOT / "evals/profiles/command-policy-ab6/draft-r2.json"
INDEX_COLUMNS = ("instance_id", "repo", "difficulty", "version", "base_commit")
SPLIT_DIR = ROOT / "evals" / "splits"
PRODUCT_SMOKE_ID = "pallets__flask-6146"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rank_key(instance_id: str) -> tuple[str, str]:
    digest = hashlib.sha256(f"{SEED}:{instance_id}".encode()).hexdigest()
    return digest, instance_id


def load_arrow(path: Path) -> list[dict]:
    if sha256_file(path) != ARROW_SHA256:
        raise SystemExit(f"arrow sha256 does not match the frozen snapshot: {path}")
    import pyarrow.ipc as ipc

    with path.open("rb") as stream:
        table = ipc.RecordBatchStreamReader(stream).read_all()
    rows = []
    for i in range(table.num_rows):
        row = {name: table.column(name)[i].as_py() for name in INDEX_COLUMNS}
        if not row["instance_id"] or not row["repo"]:
            raise SystemExit(f"row {i} is missing instance_id or repo")
        rows.append(row)
    if len(rows) != 500 or len({row["instance_id"] for row in rows}) != 500:
        raise SystemExit(f"expected 500 unique instances, got {len(rows)}")
    return rows


def load_index(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def load_used(draft: Path) -> list[str]:
    payload = json.loads(draft.read_text(encoding="utf-8"))
    used = payload["selection"]["excluded_snapshot_ids"]
    if len(used) != len(set(used)):
        raise SystemExit("excluded snapshot contains duplicate ids")
    return list(used)


def choose_fill(rows: list[dict], used: set[str]) -> list[dict]:
    by_id = {row["instance_id"]: row for row in rows}
    missing = [item for item in used if item not in by_id]
    if missing:
        raise SystemExit("used ids missing from the 500: " + ", ".join(missing))
    if len(used) > DEV_SIZE:
        raise SystemExit("used set is larger than dev100")

    repo_counts = Counter(row["repo"] for row in rows)
    diff_counts = Counter(row["difficulty"] for row in rows)
    chosen = [by_id[item] for item in used]
    chosen_ids = set(used)
    slots = DEV_SIZE - len(chosen)

    def current_repo() -> Counter:
        return Counter(row["repo"] for row in chosen)

    def current_diff() -> Counter:
        return Counter(row["difficulty"] for row in chosen)

    zero_repos = [repo for repo, _count in repo_counts.most_common() if current_repo()[repo] == 0]
    for repo in zero_repos:
        if slots <= 0:
            break
        pick = pick_from_repo(rows, chosen_ids, repo, current_diff(), diff_counts)
        chosen.append(pick)
        chosen_ids.add(pick["instance_id"])
        slots -= 1

    while slots > 0:
        present = current_repo()
        candidates = []
        for repo, count in repo_counts.items():
            unused = [
                row for row in rows if row["repo"] == repo and row["instance_id"] not in chosen_ids
            ]
            if not unused:
                continue
            deficit = count / 500 * DEV_SIZE - present[repo]
            candidates.append((-deficit, -count, repo))
        if not candidates:
            raise SystemExit("ran out of unused instances before dev100 was full")
        _deficit, _count, repo = min(candidates)
        pick = pick_from_repo(rows, chosen_ids, repo, current_diff(), diff_counts)
        chosen.append(pick)
        chosen_ids.add(pick["instance_id"])
        slots -= 1

    if len(chosen_ids) != DEV_SIZE:
        raise SystemExit(f"dev size {len(chosen_ids)}")
    return chosen


def pick_from_repo(rows, chosen_ids, repo, dev_diff: Counter, all_diff: Counter) -> dict:
    pool = [row for row in rows if row["repo"] == repo and row["instance_id"] not in chosen_ids]
    if not pool:
        raise SystemExit(f"no unused instance left in {repo}")

    def diff_deficit(difficulty: str) -> float:
        return all_diff[difficulty] / 500 * DEV_SIZE - dev_diff[difficulty]

    return min(
        pool,
        key=lambda row: (-diff_deficit(row["difficulty"]),) + rank_key(row["instance_id"]),
    )


def write_list(path: Path, header: list[str], rows: list[dict]) -> None:
    lines = [f"# {line}" for line in header]
    lines.append("# instance_id repo version difficulty base_commit")
    ordered = sorted(rows, key=lambda row: (row["repo"], row["instance_id"]))
    for row in ordered:
        lines.append(
            f"{row['instance_id']}\t{row['repo']}\t{row['version']}\t{row['difficulty']}\t{row['base_commit']}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def parse_list(path: Path) -> list[str]:
    ids = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        ids.append(line.split("\t", 1)[0])
    return ids


def distribution_text(rows: list[dict], dev: list[dict], test: list[dict], used: set[str]) -> str:
    repos = [repo for repo, _count in Counter(row["repo"] for row in rows).most_common()]
    dev_repo = Counter(row["repo"] for row in dev)
    test_repo = Counter(row["repo"] for row in test)
    used_repo = Counter(by_id["repo"] for by_id in rows if by_id["instance_id"] in used)
    lines = [
        "# 仓库分布",
        "",
        f"来源：SWE-bench Verified test 快照 `{CACHE_SNAPSHOT}`，arrow sha256 `{ARROW_SHA256}`。",
        "已用 94 题是 `draft-r2.json` 的 `excluded_snapshot_ids`，94/94 都在这 500 题里。",
        "django 在已用集里已有 21 题。当时零覆盖的是 matplotlib、scikit-learn、astropy、seaborn。",
        "dev100 先收下全部 94 题，再按脚本规则补 6 题。test400 是其余 400 题，不含已用题。",
        "pylint 的 10 题和 flask 的 1 题都已经用过，留出集里这两仓是 0。",
        "",
        "| 仓库 | Verified | 已用 94 | dev100 | test400 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for repo in repos:
        total = sum(1 for row in rows if row["repo"] == repo)
        lines.append(
            f"| {repo} | {total} | {used_repo[repo]} | {dev_repo[repo]} | {test_repo[repo]} |"
        )
    lines.append(f"| 合计 | {len(rows)} | {len(used)} | {len(dev)} | {len(test)} |")
    lines.append("")
    lines.append("| 难度 | Verified | dev100 | test400 |")
    lines.append("| --- | ---: | ---: | ---: |")
    for difficulty, _count in Counter(row["difficulty"] for row in rows).most_common():
        lines.append(
            "| {d} | {v} | {dev} | {test} |".format(
                d=difficulty,
                v=sum(1 for row in rows if row["difficulty"] == difficulty),
                dev=sum(1 for row in dev if row["difficulty"] == difficulty),
                test=sum(1 for row in test if row["difficulty"] == difficulty),
            )
        )
    added = [row for row in dev if row["instance_id"] not in used]
    lines.append("")
    lines.append("补入 dev100 的 6 题：")
    lines.append("")
    for row in sorted(added, key=lambda item: (item["repo"], item["instance_id"])):
        lines.append(f"- `{row['instance_id']}` · {row['repo']} · {row['difficulty']}")
    lines.append("")
    return "\n".join(lines)


def leakage_errors(dev_ids: list[str], test_ids: list[str], used_ids: list[str]) -> list[str]:
    errors = []
    dev, test, used = set(dev_ids), set(test_ids), set(used_ids)
    if len(dev_ids) != 100 or len(dev) != 100:
        errors.append(f"dev100 size {len(dev_ids)}")
    if len(test_ids) != 400 or len(test) != 400:
        errors.append(f"test400 size {len(test_ids)}")
    if len(used_ids) != 94 or len(used) != 94:
        errors.append(f"used94 size {len(used_ids)}")
    overlap = dev & test
    if overlap:
        errors.append(f"dev and test overlap: {len(overlap)}")
    if not used <= dev:
        errors.append("a used id is missing from dev100")
    if used & test:
        errors.append("a used id entered the holdout")
    if PRODUCT_SMOKE_ID in dev or PRODUCT_SMOKE_ID in test or PRODUCT_SMOKE_ID in used:
        errors.append("product smoke id is in a split")
    return errors


def build(rows: list[dict], used_ids: list[str]) -> tuple[list[dict], list[dict]]:
    used = set(used_ids)
    dev = choose_fill(rows, used)
    dev_ids = {row["instance_id"] for row in dev}
    test = [row for row in rows if row["instance_id"] not in dev_ids]
    if len(test) != 400:
        raise SystemExit(f"test size {len(test)}")
    if used - dev_ids:
        raise SystemExit("a used id fell out of dev100")
    if dev_ids & {row["instance_id"] for row in test}:
        raise SystemExit("dev and test overlap")
    repos = {row["repo"] for row in rows}
    if repos - {row["repo"] for row in dev}:
        raise SystemExit("dev100 missed a repository")
    return dev, test


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--arrow", type=Path, default=DEFAULT_ARROW)
    parser.add_argument("--draft", type=Path, default=DEFAULT_DRAFT)
    parser.add_argument("--index", type=Path, default=SPLIT_DIR / "verified500-index.jsonl")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    if args.index.is_file() and args.check:
        rows = load_index(args.index)
    else:
        if not args.arrow.is_file():
            raise SystemExit(f"arrow not found: {args.arrow}")
        rows = load_arrow(args.arrow)
    used_ids = load_used(args.draft)
    dev, test = build(rows, used_ids)
    by_id = {row["instance_id"]: row for row in rows}
    used_rows = [by_id[item] for item in used_ids]

    if args.check:
        leaks = leakage_errors(
            [row["instance_id"] for row in dev],
            [row["instance_id"] for row in test],
            used_ids,
        )
        if leaks:
            raise SystemExit("split leak: " + "; ".join(leaks))
        for name, expected in (
            ("used94.txt", used_rows),
            ("dev100.txt", dev),
            ("test400.txt", test),
        ):
            found = parse_list(SPLIT_DIR / name)
            want = [
                row["instance_id"]
                for row in sorted(expected, key=lambda row: (row["repo"], row["instance_id"]))
            ]
            if found != want:
                raise SystemExit(f"{name} does not match a fresh split")
        text = (SPLIT_DIR / "distribution.md").read_text(encoding="utf-8")
        if text != distribution_text(rows, dev, test, set(used_ids)):
            raise SystemExit("distribution.md does not match a fresh split")
        print("check ok: 94 used, dev100, test400")
        return 0

    SPLIT_DIR.mkdir(parents=True, exist_ok=True)
    with args.index.open("w", encoding="utf-8") as stream:
        for row in sorted(rows, key=lambda item: item["instance_id"]):
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    write_list(
        SPLIT_DIR / "used94.txt",
        [
            "SWE-bench Verified ids already used before this split.",
            "Source: command-policy draft-r2 excluded_snapshot_ids. Count 94.",
            "pallets__flask-6146 was a product smoke and is not in this snapshot.",
        ],
        used_rows,
    )
    write_list(
        SPLIT_DIR / "dev100.txt",
        [
            f"dev100 seed={SEED}. Contains all 94 used ids plus 6 stratified fills.",
            "Iteration and paired A/B stay on this list. Do not add a test400 id back into dev.",
        ],
        dev,
    )
    write_list(
        SPLIT_DIR / "test400.txt",
        [
            "Frozen holdout. Run at the start baseline and the final comparison only.",
            "Do not use these ids to change prompts, tools, or the command policy.",
        ],
        test,
    )
    (SPLIT_DIR / "distribution.md").write_text(
        distribution_text(rows, dev, test, set(used_ids)), encoding="utf-8"
    )
    print(f"wrote {len(dev)} dev and {len(test)} test under {SPLIT_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
