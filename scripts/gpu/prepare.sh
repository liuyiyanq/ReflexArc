#!/usr/bin/env bash
# GPU 窗口准备（INF-05）：在租来的 Linux GPU 机器上，开窗后第一件事就是跑这个脚本。
#   1. 检查显卡、驱动和 CUDA
#   2. 建 uv 环境（含训练依赖）
#   3. 预下载模型（Hugging Face）
#   4. 检查数据集和 envd 镜像是否已同步到本机
#   5. 编译 envd
# 用法：bash scripts/gpu/prepare.sh [--skip-gpu-check] [--no-models] [--no-train]
set -euo pipefail
cd "$(dirname "$0")/../.."

SKIP_GPU=0; NO_MODELS=0; NO_TRAIN=0
MODELS=(Qwen/Qwen3-VL-2B-Instruct Qwen/Qwen3-VL-4B-Instruct)
for a in "$@"; do
  case "$a" in
    --skip-gpu-check) SKIP_GPU=1 ;;
    --no-models) NO_MODELS=1 ;;
    --no-train) NO_TRAIN=1 ;;
    *) echo "未知参数 $a" >&2; exit 2 ;;
  esac
done
ok() { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
fail() { echo "  ✗ $*" >&2; exit 1; }

echo "1. 显卡与 CUDA"
if [ "$SKIP_GPU" = 1 ]; then
  warn "跳过 GPU 检查"
else
  command -v nvidia-smi >/dev/null || fail "找不到 nvidia-smi，确认驱动已安装"
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | while read -r line; do ok "$line"; done
  mem=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1)
  [ "${mem:-0}" -ge 23000 ] || warn "显存 ${mem}MiB，低于 4090 的 24GB，配置需要调小"
fi

echo "2. Python 环境"
command -v uv >/dev/null || python3 -m pip install --user --quiet uv
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || fail "uv 安装失败"
ok "$(uv --version)"
if [ "$NO_TRAIN" = 1 ]; then
  uv sync --frozen --quiet && ok "已安装基础依赖（跳过训练依赖）"
else
  uv sync --frozen --extra train --quiet && ok "已安装训练依赖"
  if [ "$SKIP_GPU" = 0 ]; then
    uv run --extra train python -c "import torch; assert torch.cuda.is_available(), 'torch 看不到 GPU'; print(torch.cuda.get_device_name(0))" \
      | while read -r line; do ok "torch 可用 GPU：$line"; done
  fi
fi

echo "3. 模型"
if [ "$NO_MODELS" = 1 ]; then
  warn "跳过模型下载"
else
  for m in "${MODELS[@]}"; do
    uv run --extra train hf download "$m" --quiet >/dev/null && ok "$m"
  done
fi

echo "4. 数据与镜像"
if ls datasets/*.json >/dev/null 2>&1; then ok "数据集版本：$(ls datasets | sed 's/.json//' | tr '\n' ' ')"; else warn "datasets/ 为空：从本地 rsync datasets/ data/ runs/ 过来"; fi
if [ -f runs/ver02/manifest.json ]; then ok "Verifier 样本集：$(python3 -c 'import json;print(json.load(open("runs/ver02/manifest.json"))["version"])')"; else warn "缺少 runs/ver02（Verifier 样本集）"; fi
if command -v docker >/dev/null; then
  for img in reflexarc/shop-admin:dev reflexarc/dashboard:dev reflexarc/cms:dev reflexarc/helpdesk:dev reflexarc/portal:dev; do
    if docker image inspect "$img" >/dev/null 2>&1; then ok "镜像 $img"; elif [ -f "images/${img//[\/:]/_}.tar" ]; then docker load -q -i "images/${img//[\/:]/_}.tar" && ok "已加载 $img"; else warn "缺少镜像 $img：在本机用 make 构建（本地 Mac 打的是 arm64 镜像，不能直接用）"; fi
  done
else
  warn "没有 docker：envd 的 App 容器跑不起来"
fi

echo "5. envd"
if command -v go >/dev/null; then (cd envd && go build -o ../bin/envd ./cmd/envd) && ok "bin/envd"; else warn "没有 Go，跳过编译 envd"; fi
echo "准备完成"
