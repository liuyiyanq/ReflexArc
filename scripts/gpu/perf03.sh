#!/usr/bin/env bash
# PERF-03: stress-test several concurrency levels for a few minutes each to find this machine's concurrency ceiling,
# then warm up instances at the target concurrency and run a 2-hour soak test to check for leaks.
# envd restarts at every level: the first batch of Resets are cold starts (container + browser), followed by warm reuse;
# in the warmed soak stage, even the first batch reuses warm instances.
#   bash scripts/gpu/perf03.sh            # outputs go to runs/perf03/
set -euo pipefail
cd "$(dirname "$0")/../.."
OUT=${OUT:-runs/perf03}
PROBE=${PROBE:-"8 16 32 48"}
PROBE_MIN=${PROBE_MIN:-6}
TARGET=${TARGET:-32}
SOAK_MIN=${SOAK_MIN:-120}
CONFIG=configs/envd.perf03.yaml
export ENVD_CHROME=${ENVD_CHROME:-$(ls -d /root/.cache/ms-playwright/chromium-*/chrome-linux64/chrome | tail -1)}
mkdir -p "$OUT"

say() { echo "$(date '+%F %T') $*"; }

stop_envd() {
  pkill -f "envd-linux-amd64 -config" || true
  for _ in $(seq 1 60); do pgrep -f "envd-linux-amd64 -config" >/dev/null || break; sleep 2; done
}

# $1 = config file, $2 = number of idle instances to wait for
start_envd() {
  setsid nohup bin/envd-linux-amd64 -config "$1" > "$OUT/envd-$(basename "$1" .yaml).log" 2>&1 < /dev/null &
  for _ in $(seq 1 300); do
    idle=$(curl -s --noproxy '*' 127.0.0.1:9464/metrics | awk '/^envd_pool_instances\{.*state="idle"/ {s += $2} END {print s + 0}') || idle=0
    [ "${idle:-0}" -ge "$2" ] && curl -s --noproxy '*' 127.0.0.1:9464/metrics >/dev/null && return 0
    sleep 2
  done
  say "envd failed to start or warm-up timed out"; exit 1
}

stop_envd
for w in $PROBE; do
  say "Probe: $w workers, $PROBE_MIN min, no warm-up"
  start_envd "$CONFIG" 0
  uv run --frozen python scripts/envd_soak.py soak --workers "$w" --minutes "$PROBE_MIN" --out "$OUT/probe-$w.json" > "$OUT/probe-$w.log" 2>&1
  stop_envd
  say "Probe $w workers done; remaining containers: $(docker ps -q --filter name=reflexarc-env- | wc -l)"
done

warm=/tmp/envd.perf03.warm.yaml
sed "s/min_idle: 0/min_idle: $TARGET/" "$CONFIG" > "$warm"
say "Soak: $TARGET workers, $SOAK_MIN min, warming up $TARGET instances"
start_envd "$warm" "$TARGET"
uv run --frozen python scripts/envd_soak.py soak --workers "$TARGET" --minutes "$SOAK_MIN" --out "$OUT/soak-$TARGET.json" > "$OUT/soak-$TARGET.log" 2>&1
stop_envd
say "PERF03_DONE, remaining containers: $(docker ps -q --filter name=reflexarc-env- | wc -l)"
