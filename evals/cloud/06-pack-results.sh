#!/usr/bin/env bash
# Copy finished run directories and write a sha256 manifest.
# Refuses to pack .env files or private keys. --plan only prints the layout.
set -euo pipefail

PREFIX=""
DEST=""
PLAN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --dest) DEST="$2"; shift 2 ;;
    --plan) PLAN=1; shift ;;
    *) echo "unknown arg $1" >&2; exit 2 ;;
  esac
done
if [[ -z "$PREFIX" ]]; then
  echo "usage: PATCHLOOP_ROOT=... $0 --prefix dev100-off --dest /tmp/pack" >&2
  exit 2
fi
if [[ "$PLAN" -eq 1 ]]; then
  echo "plan pack prefix=$PREFIX files=summary.json predictions.jsonl official/"
  exit 0
fi
if [[ -z "$DEST" || -z "${PATCHLOOP_ROOT:-}" ]]; then
  echo "usage: PATCHLOOP_ROOT=... $0 --prefix dev100-off --dest /tmp/pack" >&2
  exit 2
fi
if [[ "$(uname -s)" != "Linux" ]]; then
  echo "pack a finished cloud run on the Linux host" >&2
  exit 2
fi
ROOT="$(cd "$PATCHLOOP_ROOT" && pwd)"
RESULTS="$ROOT/evals/results"
mkdir -p "$DEST"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
found=0
shopt -s nullglob
for dir in "$RESULTS"/"$PREFIX"-*; do
  [[ -d "$dir" ]] || continue
  found=$((found + 1))
  name="$(basename "$dir")"
  if [[ ! -f "$dir/summary.json" ]]; then
    echo "missing summary.json in $dir" >&2
    exit 2
  fi
  mkdir -p "$stage/$name"
  cp -a "$dir/summary.json" "$stage/$name/summary.json"
  if [[ -f "$dir/predictions.jsonl" ]]; then
    cp -a "$dir/predictions.jsonl" "$stage/$name/predictions.jsonl"
  fi
  if [[ -d "$dir/official" ]]; then
    cp -a "$dir/official" "$stage/$name/official"
  fi
done
if [[ "$found" -eq 0 ]]; then
  echo "no runs with prefix $PREFIX under $RESULTS" >&2
  exit 2
fi
if find "$stage" -iname '.env' -o -iname 'id_rsa' -o -iname '*.pem' | grep -q .; then
  echo "refuse to pack a secret-looking file" >&2
  exit 2
fi
archive="$DEST/${PREFIX}-results.tar.gz"
tar -C "$stage" -czf "$archive" .
(
  cd "$DEST"
  sha256sum "$(basename "$archive")" > "${PREFIX}-results.tar.gz.sha256"
)
echo "packed $found runs -> $archive"
