#!/usr/bin/env bash
# GPU window bootstrap (INF-05): run this first on a newly provisioned Linux GPU machine.
#   1. Verify GPU, driver, and CUDA
#   2. Create uv environment (including training dependencies)
#   3. Pre-download models (Hugging Face)
#   4. Verify datasets and envd Docker images are synced locally
#   5. Build envd
# Usage: bash scripts/gpu/prepare.sh [--skip-gpu-check] [--no-models] [--no-train]
set -euo pipefail
cd "$(dirname "$0")/../.."

SKIP_GPU=0; NO_MODELS=0; NO_TRAIN=0
MODELS=(Qwen/Qwen3-VL-2B-Instruct Qwen/Qwen3-VL-4B-Instruct)
for a in "$@"; do
  case "$a" in
    --skip-gpu-check) SKIP_GPU=1 ;;
    --no-models) NO_MODELS=1 ;;
    --no-train) NO_TRAIN=1 ;;
    *) echo "Unknown argument: $a" >&2; exit 2 ;;
  esac
done
ok() { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
fail() { echo "  ✗ $*" >&2; exit 1; }

echo "1. GPU & CUDA"
if [ "$SKIP_GPU" = 1 ]; then
  warn "Skipping GPU check"
else
  command -v nvidia-smi >/dev/null || fail "nvidia-smi not found; verify GPU drivers are installed"
  nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader | while read -r line; do ok "$line"; done
  mem=$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits | head -1)
  [ "${mem:-0}" -ge 23000 ] || warn "VRAM ${mem}MiB is below a 4090's 24GB; scale down configs"
fi

echo "2. Python environment"
command -v uv >/dev/null || python3 -m pip install --user --quiet uv
export PATH="$HOME/.local/bin:$PATH"
command -v uv >/dev/null || fail "uv installation failed"
ok "$(uv --version)"
if [ "$NO_TRAIN" = 1 ]; then
  uv sync --frozen --quiet && ok "Installed base dependencies (skipped training deps)"
else
  uv sync --frozen --extra train --quiet && ok "Installed training dependencies"
  if [ "$SKIP_GPU" = 0 ]; then
    uv run --extra train python -c "import torch; assert torch.cuda.is_available(), 'torch cannot see GPU'; print(torch.cuda.get_device_name(0))" \
      | while read -r line; do ok "torch GPU available: $line"; done
  fi
fi

echo "3. Models"
if [ "$NO_MODELS" = 1 ]; then
  warn "Skipping model downloads"
else
  for m in "${MODELS[@]}"; do
    uv run --extra train hf download "$m" --quiet >/dev/null && ok "$m"
  done
fi

echo "4. Data & images"
if ls datasets/*.json >/dev/null 2>&1; then ok "Dataset versions: $(ls datasets | sed 's/.json//' | tr '\n' ' ')"; else warn "datasets/ is empty: rsync datasets/ data/ runs/ from local machine"; fi
if [ -f runs/ver02/manifest.json ]; then ok "Verifier sample set: $(python3 -c 'import json;print(json.load(open("runs/ver02/manifest.json"))["version"])')"; else warn "Missing runs/ver02 (Verifier sample set)"; fi
if command -v docker >/dev/null; then
  for img in reflexarc/shop-admin:dev reflexarc/dashboard:dev reflexarc/cms:dev reflexarc/helpdesk:dev reflexarc/portal:dev; do
    if docker image inspect "$img" >/dev/null 2>&1; then ok "Image $img"; elif [ -f "images/${img//[\/:]/_}.tar" ]; then docker load -q -i "images/${img//[\/:]/_}.tar" && ok "Loaded $img"; else warn "Missing image $img: build it on this host with make (local Mac images are arm64 and incompatible)"; fi
  done
else
  warn "docker not found: envd app containers cannot start"
fi

echo "5. envd"
if command -v go >/dev/null; then (cd envd && go build -o ../bin/envd ./cmd/envd) && ok "bin/envd"; else warn "Go not found; skipping envd build"; fi
echo "Preparation complete"
