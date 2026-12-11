#!/usr/bin/env bash
# Checks to run on the VM before releasing it. Does not delete the instance or Docker data.
set -euo pipefail

PACK_SHA=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --pack-sha) PACK_SHA="$2"; shift 2 ;;
    *) echo "unknown arg $1" >&2; exit 2 ;;
  esac
done
if [[ -z "$PACK_SHA" || ! -f "$PACK_SHA" ]]; then
  echo "pass --pack-sha path/to/prefix-results.tar.gz.sha256" >&2
  exit 2
fi
sha_dir="$(cd "$(dirname "$PACK_SHA")" && pwd)"
if ! (cd "$sha_dir" && sha256sum -c "$(basename "$PACK_SHA")"); then
  echo "pack checksum failed; do not destroy the VM" >&2
  exit 2
fi
archive="${PACK_SHA%.sha256}"
if tar -tzf "$archive" | grep -Ei '(^|/)\.env$|id_rsa|\.pem$'; then
  echo "pack contains a secret-looking name" >&2
  exit 2
fi

echo
echo "Pack checksum matches. Before releasing the VM, confirm each line:"
echo "  [ ] The archive is already copied off this host."
echo "  [ ] evals/results for this prefix exist inside that archive."
echo "  [ ] No provider key remains in the shell history you care about: history -c on this VM only."
echo "  [ ] ~/.bashrc and the checkout have no API key. Do not commit .env."
echo "  [ ] docker system df   # note image size; this script does not prune"
echo "  [ ] Release the instance from the cloud console. This script does not delete it."
if command -v docker >/dev/null 2>&1; then
  docker system df || true
fi
