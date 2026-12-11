#!/usr/bin/env bash
# Point Docker at the large data disk when DOCKER_DATA_ROOT is set.
# Keeps the default root otherwise. Refuses to overwrite a daemon.json it did not write.
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "run as root" >&2
  exit 2
fi

marker=/etc/docker/daemon.json.patchloop-cloud
dest=/etc/docker/daemon.json
mkdir -p /etc/docker

if [[ -z "${DOCKER_DATA_ROOT:-}" ]]; then
  echo "DOCKER_DATA_ROOT is empty; left Docker data-root unchanged"
  exit 0
fi
mkdir -p "$DOCKER_DATA_ROOT"
if [[ -f "$dest" && ! -f "$marker" ]]; then
  echo "refuse to replace existing $dest" >&2
  exit 2
fi

cat >"$dest" <<EOF
{
  "data-root": "${DOCKER_DATA_ROOT}",
  "log-driver": "json-file",
  "log-opts": { "max-size": "20m", "max-file": "3" }
}
EOF
printf '%s\n' "$DOCKER_DATA_ROOT" >"$marker"
systemctl restart docker
docker info --format 'data-root {{.DockerRootDir}}'
