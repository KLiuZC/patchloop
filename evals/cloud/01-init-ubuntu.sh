#!/usr/bin/env bash
# One-shot host setup for a disposable Ubuntu 22.04/24.04 x86 VM.
# Installs Docker, git and uv. Does not clone the repo and does not start an evaluation.
set -euo pipefail

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "run this on the Ubuntu cloud host" >&2
  exit 2
fi
if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root on the fresh VM" >&2
  exit 2
fi
# shellcheck disable=SC1091
. /etc/os-release
case "${VERSION_ID:-}" in
  22.04|24.04) ;;
  *) echo "expected Ubuntu 22.04 or 24.04, got ${VERSION_ID:-unknown}" >&2; exit 2 ;;
esac
case "$(uname -m)" in
  x86_64|amd64) ;;
  *) echo "expected x86_64, got $(uname -m)" >&2; exit 2 ;;
esac

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl git python3 python3-venv python3-pip docker.io
if apt-cache show docker-buildx >/dev/null 2>&1; then
  apt-get install -y docker-buildx || true
fi
systemctl enable --now docker

install_user="${SUDO_USER:-}"
if [[ -n "$install_user" && "$install_user" != "root" ]]; then
  usermod -aG docker "$install_user"
fi

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOCKER_DATA_ROOT="${DOCKER_DATA_ROOT:-}" bash "$SCRIPT_DIR/02-docker-config.sh"
echo "init finished. Log out and back in if docker group membership changed."
echo "Next: bash evals/cloud/00-check-host.sh"
