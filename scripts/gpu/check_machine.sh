#!/usr/bin/env bash
# GPU Window 2 preflight check: GPU, disk, Docker, internet, and API connectivity. Read-only; installs nothing.
#
#   bash scripts/gpu/check_machine.sh
#
# Window 2 rollouts call OpenRouter and TypeSafe from this machine; if they are unreachable from mainland China,
# none of the executors will work and connectivity must be fixed before starting training.
set -uo pipefail

fail=0
pass() { printf '  ✓ %s\n' "$1"; }
bad() { printf '  ✗ %s\n' "$1"; fail=1; }
warn() { printf '  ! %s\n' "$1"; }

probe() { # name URL required(1/0)
  local code
  code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' "$2" || true)
  # 451 indicates geo-blocking (TypeSafe returns 451 in mainland China); 403 is usually a block — treat both as unreachable
  if [[ "$code" =~ ^[234] && "$code" != 451 && "$code" != 403 ]]; then
    pass "$1 reachable (HTTP $code)"
  elif [ "$3" = 1 ]; then
    bad "$1 unreachable ($2, HTTP ${code:-timeout})"
  else
    warn "$1 unreachable ($2); ignorable if an alternative mirror is available"
  fi
}

echo "GPU"
if command -v nvidia-smi >/dev/null; then
  pass "$(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader)"
else
  bad "nvidia-smi not found"
fi

echo "CPU / RAM / Disk"
cores=$(nproc)
mem=$(free -g | awk '/Mem:/{print $2}')
[ "$cores" -ge 16 ] && pass "$cores cores" || warn "$cores cores, below the recommended 16; lower envd concurrency"
[ "$mem" -ge 64 ] && pass "RAM ${mem}G" || warn "RAM ${mem}G, below the recommended 64G"
data_free=$(df -BG --output=avail /data 2>/dev/null | tail -1 | tr -dc 0-9)
if [ -n "$data_free" ] && [ "$data_free" -ge 100 ]; then
  pass "/data has ${data_free}G free"
else
  bad "/data not mounted or under 100G free (models, two venvs, trajectories, and checkpoints need ~60-80G)"
fi

echo "Docker (envd runs app containers, MySQL, and Redis)"
if ! command -v docker >/dev/null; then
  bad "Docker is not installed; if this is a container instance rather than a VM, switch machine types"
elif docker info >/dev/null 2>&1; then
  pass "Docker available ($(docker version --format '{{.Server.Version}}'))"
  mirrors=$(docker info --format '{{json .RegistryConfig.Mirrors}}')
  [ "$mirrors" != "[]" ] && pass "Registry mirrors: $mirrors" || warn "No registry mirror configured; pulling mysql, redis, or python base images may fail in China"
else
  bad "docker CLI found, but daemon is unreachable"
fi

echo "Internet"
probe "PyPI Aliyun mirror" https://mirrors.aliyun.com/pypi/simple/ 1
probe "hf-mirror" https://hf-mirror.com 0
probe "Docker mirror daocloud" https://docker.m.daocloud.io/v2/ 0
probe "Playwright Chromium China mirror" https://registry.npmmirror.com/-/binary/playwright/ 0
probe "GitHub" https://github.com 0

echo "Model APIs (required for rollout)"
probe "OpenRouter" https://openrouter.ai/api/v1/models 1
probe "TypeSafe" https://api.typesafe.ai 1
if [ -f .env ]; then
  key=$(grep -E '^OPENROUTER_API_KEY=' .env | cut -d= -f2- | tr -d '"')
  if [ -n "$key" ]; then
    code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Authorization: Bearer $key" https://openrouter.ai/api/v1/key || true)
    [ "$code" = 200 ] && pass "OpenRouter key valid" || bad "OpenRouter key check failed (HTTP ${code:-timeout})"
  fi
  unset key
else
  warn "No .env at repo root; skipping key check (upload .env with chmod 600 before rollout)"
fi

echo
if [ "$fail" = 0 ]; then echo "Preflight checks passed"; else echo "Blocking issues found (✗)"; fi
exit "$fail"
