#!/usr/bin/env bash
# Dry-run the dev100 chain: split check, preflight plan, off/enforce batch plan,
# archive plan, paired-stats self-test, and the mini-swe isolation guard.
# Does not build images and does not call a model.
# --execute is only for an x86_64 Linux host. It runs preflight, then off, then enforce.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LIST="$ROOT/evals/splits/dev100.txt"
BUDGET="30"
PREFIX="dev100"
MODEL="deepseek-flash"
WORKERS="1"
EXECUTE=0
PY="${PATCHLOOP_PYTHON:-python3}"

usage() {
  echo "usage: $0 [--list evals/splits/dev100.txt] [--budget-cny 30] [--workers 1] [--model deepseek-flash] [--execute]" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list) LIST="$2"; shift 2 ;;
    --budget-cny) BUDGET="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --workers) WORKERS="$2"; shift 2 ;;
    --execute) EXECUTE=1; shift ;;
    *) usage ;;
  esac
done

cd "$ROOT"

if [[ "$EXECUTE" -eq 1 ]]; then
  if [[ "$(uname -s)" != "Linux" || "$(uname -m)" != "x86_64" ]]; then
    echo "execute is for an x86_64 Linux host" >&2
    exit 2
  fi
  bash evals/cloud/00-check-host.sh
  "$PY" evals/cloud/03-preflight-batch.py \
    --list "$LIST" \
    --execute \
    --patchloop-root "$ROOT" \
    --artifacts "$ROOT/evals/results/${PREFIX}-preflight" \
    --out "$ROOT/evals/results/${PREFIX}-preflight.json"
  PATCHLOOP_ROOT="$ROOT" bash evals/cloud/04-run-batch.sh \
    --list "$LIST" --prefix "${PREFIX}-off" --budget-cny "$BUDGET" \
    --command-policy off --workers "$WORKERS" --model "$MODEL" --execute
  PATCHLOOP_ROOT="$ROOT" bash evals/cloud/04-run-batch.sh \
    --list "$LIST" --prefix "${PREFIX}-enforce" --budget-cny "$BUDGET" \
    --command-policy enforce --workers "$WORKERS" --model "$MODEL" --execute
  echo "waves finished. Pack with evals/cloud/06-pack-results.sh, then compare with evals/cloud/08-paired-stats.py."
  exit 0
fi

echo "stage split-check"
"$PY" evals/cloud/split_dev100_test400.py --check
echo "stage preflight-plan"
"$PY" evals/cloud/03-preflight-batch.py --list "$LIST"
echo "stage plan"
"$PY" -c 'import runpy,sys; from pathlib import Path; sys.path.insert(0, "src"); raise SystemExit(runpy.run_module("patchloop.eval_pipeline", run_name="__main__"))' \
  --list "$LIST" --budget-cny "$BUDGET" --prefix "$PREFIX" --model "$MODEL" --workers "$WORKERS"
echo "stage batch-off"
PATCHLOOP_ROOT="$ROOT" bash evals/cloud/04-run-batch.sh \
  --list "$LIST" --prefix "${PREFIX}-off" --budget-cny "$BUDGET" \
  --command-policy off --workers "$WORKERS" --model "$MODEL"
echo "stage batch-enforce"
PATCHLOOP_ROOT="$ROOT" bash evals/cloud/04-run-batch.sh \
  --list "$LIST" --prefix "${PREFIX}-enforce" --budget-cny "$BUDGET" \
  --command-policy enforce --workers "$WORKERS" --model "$MODEL"
echo "stage archive-plan"
bash evals/cloud/06-pack-results.sh --prefix "${PREFIX}-off" --plan
bash evals/cloud/06-pack-results.sh --prefix "${PREFIX}-enforce" --plan
echo "stage cost-monitor"
"$PY" evals/cloud/05-monitor-cost.py --self-test
echo "stage paired-stats"
"$PY" evals/cloud/08-paired-stats.py --self-test
echo "stage miniswe-default"
if "$PY" evals/cloud/09-miniswe-guard.py --check-default; then
  echo "default docker config was accepted" >&2
  exit 2
fi
echo "stage miniswe-isolated"
"$PY" evals/cloud/09-miniswe-guard.py --dry-run \
  --image-id "sha256:$(printf 'ab%.0s' {1..32})" \
  --base-commit "$(printf 'a%.0s' {1..40})" \
  --modules pkg \
  --model "$MODEL" \
  --step-limit 40 \
  --workers "$WORKERS"
echo "dry-run ok: model_calls 0, image_builds 0"
