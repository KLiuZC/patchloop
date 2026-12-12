#!/usr/bin/env bash
# Report CPU, memory and free disk. Warn when the host is below the planned 32C/64G/500G.
# Does not install packages and does not touch a git checkout.
set -euo pipefail

warn=0
note() { printf 'WARN %s\n' "$1"; warn=1; }

os="$(uname -s)"
if [[ "$os" != "Linux" ]]; then
  note "kernel is $os; the init script expects Ubuntu 22.04 or 24.04 on the cloud host"
fi
if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  printf 'os %s %s\n' "${ID:-unknown}" "${VERSION_ID:-unknown}"
  if [[ "${ID:-}" != "ubuntu" || ( "${VERSION_ID:-}" != "22.04" && "${VERSION_ID:-}" != "24.04" ) ]]; then
    note "expected Ubuntu 22.04 or 24.04"
  fi
fi

cpu="$(getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || echo 0)"
printf 'cpu %s\n' "$cpu"
if [[ "$cpu" -lt 32 ]]; then
  note "cpu $cpu is below the planned 32"
fi

mem_kb="$(awk '/MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
mem_gb=$((mem_kb / 1024 / 1024))
printf 'mem_gb %s\n' "$mem_gb"
if [[ "$mem_gb" -lt 60 ]]; then
  note "memory ${mem_gb}G is below the planned 64G"
fi

df -h / /var/lib/docker 2>/dev/null || df -h /
docker_root="${DOCKER_DATA_ROOT:-/var/lib/docker}"
if [[ -d "$docker_root" ]]; then
  free_gb="$(df -BG "$docker_root" | awk 'NR==2 {gsub(/G/,"",$4); print $4}')"
  printf 'docker_root %s free_gb %s\n' "$docker_root" "$free_gb"
  if [[ "${free_gb:-0}" -lt 400 ]]; then
    note "free space under $docker_root is ${free_gb}G, planned disk is 500G"
  fi
else
  note "docker data root $docker_root does not exist yet"
fi

if command -v docker >/dev/null 2>&1; then
  docker info >/dev/null
  docker info --format 'docker_arch {{.Architecture}} cpus {{.NCPU}} mem {{.MemTotal}}'
else
  note "docker is not installed"
fi

if [[ "$warn" -ne 0 ]]; then
  exit 2
fi
echo "host check passed"
