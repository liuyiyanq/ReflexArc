#!/usr/bin/env bash
# PERF-03：先在几档并发下各压测几分钟，找出这台机器的并发上限；再在目标并发下预热实例，连续压测 2 小时看是否泄漏。
# 每档都重启 envd，第一批 Reset 是冷启动（建容器、起浏览器），之后是复用实例；预热阶段第一批也是复用。
#   bash scripts/gpu/perf03.sh            # 结果在 runs/perf03/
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

# $1 = 配置文件，$2 = 等多少个空闲实例就绪
start_envd() {
  setsid nohup bin/envd-linux-amd64 -config "$1" > "$OUT/envd-$(basename "$1" .yaml).log" 2>&1 < /dev/null &
  for _ in $(seq 1 300); do
    idle=$(curl -s --noproxy '*' 127.0.0.1:9464/metrics | awk '/^envd_pool_instances\{.*state="idle"/ {s += $2} END {print s + 0}') || idle=0
    [ "${idle:-0}" -ge "$2" ] && curl -s --noproxy '*' 127.0.0.1:9464/metrics >/dev/null && return 0
    sleep 2
  done
  say "envd 启动失败或预热超时"; exit 1
}

stop_envd
for w in $PROBE; do
  say "探测：$w 路，$PROBE_MIN 分钟，不预热"
  start_envd "$CONFIG" 0
  uv run --frozen python scripts/envd_soak.py soak --workers "$w" --minutes "$PROBE_MIN" --out "$OUT/probe-$w.json" > "$OUT/probe-$w.log" 2>&1
  stop_envd
  say "探测 $w 路完成，剩余容器 $(docker ps -q --filter name=reflexarc-env- | wc -l) 个"
done

warm=/tmp/envd.perf03.warm.yaml
sed "s/min_idle: 0/min_idle: $TARGET/" "$CONFIG" > "$warm"
say "压测：$TARGET 路，$SOAK_MIN 分钟，预热 $TARGET 个实例"
start_envd "$warm" "$TARGET"
uv run --frozen python scripts/envd_soak.py soak --workers "$TARGET" --minutes "$SOAK_MIN" --out "$OUT/soak-$TARGET.json" > "$OUT/soak-$TARGET.log" 2>&1
stop_envd
say "PERF03_DONE，剩余容器 $(docker ps -q --filter name=reflexarc-env- | wc -l) 个"
