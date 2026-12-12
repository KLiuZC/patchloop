#!/usr/bin/env bash
# Run one frozen list in waves. Default prints the plan and does not call a model.
# Results are written by `agent eval` under PATCHLOOP_ROOT/evals/results.
# --execute is for an x86_64 Linux host.
set -euo pipefail

LIST=""
PREFIX=""
BUDGET=""
POLICY="off"
WORKERS="4"
WAVE="10"
PROVIDER="deepseek"
MODEL="deepseek-flash"
EXECUTE=0
ALLOW_HIGH=0

usage() {
  echo "usage: PATCHLOOP_ROOT=... $0 --list evals/splits/dev100.txt --prefix dev100-off --budget-cny 30 [--command-policy off|enforce] [--execute]" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --list) LIST="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --budget-cny) BUDGET="$2"; shift 2 ;;
    --command-policy) POLICY="$2"; shift 2 ;;
    --workers) WORKERS="$2"; shift 2 ;;
    --wave-size) WAVE="$2"; shift 2 ;;
    --provider) PROVIDER="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --allow-high-workers) ALLOW_HIGH=1; shift ;;
    --execute) EXECUTE=1; shift ;;
    *) usage ;;
  esac
done

[[ -n "$LIST" && -n "$PREFIX" && -n "$BUDGET" && -n "${PATCHLOOP_ROOT:-}" ]] || usage
if [[ "$POLICY" != "off" && "$POLICY" != "enforce" && "$POLICY" != "audit" ]]; then
  echo "command policy must be off, audit or enforce" >&2
  exit 2
fi
ROOT="$(cd "$PATCHLOOP_ROOT" && pwd)"
if [[ ! -f "$ROOT/pyproject.toml" ]]; then
  echo "PATCHLOOP_ROOT is not a checkout: $ROOT" >&2
  exit 2
fi
if [[ "$EXECUTE" -eq 1 ]]; then
  if [[ "$(uname -s)" != "Linux" || "$(uname -m)" != "x86_64" ]]; then
    echo "execute is for an x86_64 Linux host" >&2
    exit 2
  fi
fi

cpu="$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 0)"
max_by_cpu=$((cpu / 2))
if [[ "$ALLOW_HIGH" -ne 1 && "$WORKERS" -gt 8 ]]; then
  echo "workers $WORKERS is above the default cap of 8 (2 CPU and 3g per container). Pass --allow-high-workers to override." >&2
  exit 2
fi
if [[ "$max_by_cpu" -gt 0 && "$WORKERS" -gt "$max_by_cpu" ]]; then
  echo "workers $WORKERS exceeds floor(cpu/2)=$max_by_cpu" >&2
  exit 2
fi

IDS=()
while IFS= read -r instance_id; do
  [[ -n "$instance_id" ]] && IDS+=("$instance_id")
done < <(grep -v '^[[:space:]]*#' "$LIST" | awk 'NF {print $1}')
if [[ "${#IDS[@]}" -eq 0 ]]; then
  echo "no ids in $LIST" >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

wave=0
start=$SECONDS
for ((i = 0; i < ${#IDS[@]}; i += WAVE)); do
  wave=$((wave + 1))
  run_id="${PREFIX}-w$(printf '%02d' "$wave")"
  slice=("${IDS[@]:i:WAVE}")
  printf '%s\n' "${slice[@]}" >"$WORK/ids.txt"
  echo "wave $wave run_id=$run_id instances=${#slice[@]} policy=$POLICY workers=$WORKERS"
  cmd=(
    uv run agent eval
    --run-id "$run_id"
    --instances-file "$WORK/ids.txt"
    --provider "$PROVIDER"
    --model "$MODEL"
    --mode agent
    --max-turns 40
    --timeout 180
    --workers "$WORKERS"
    --memory 3g
    --judge
    --judge-workers 1
    --budget-reminders
    --command-policy "$POLICY"
  )
  printf 'command'
  printf ' %q' "${cmd[@]}"
  printf '\n'
  if [[ "$EXECUTE" -ne 1 ]]; then
    continue
  fi
  (
    cd "$ROOT"
    "${cmd[@]}"
  ) || true
  if [[ ! -f "$ROOT/evals/results/$run_id/summary.json" ]]; then
    echo "wave $run_id wrote no summary.json; stop before the next wave" >&2
    exit 4
  fi
  set +e
  python3 "$SCRIPT_DIR/05-monitor-cost.py" \
    --results "$ROOT/evals/results" \
    --prefix "$PREFIX" \
    --budget-cny "$BUDGET"
  code=$?
  set -e
  printf 'elapsed_s %s\n' "$((SECONDS - start))"
  if [[ "$code" -eq 3 || "$code" -eq 4 ]]; then
    echo "stopped after $run_id (monitor exit $code)" >&2
    exit "$code"
  fi
  if [[ "$code" -ne 0 ]]; then
    echo "monitor failed with $code" >&2
    exit "$code"
  fi
done

if [[ "$EXECUTE" -ne 1 ]]; then
  echo "dry-run: ${#IDS[@]} ids, wave size $WAVE, policy=$POLICY, no model call"
fi
