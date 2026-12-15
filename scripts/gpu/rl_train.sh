#!/usr/bin/env bash
# GPU Window 2: verl GRPO training for Planner (RL-05 small-scale, RL-06 full run).
#
#   MODEL=runs/sft-merged STEPS=5 EXP=smoke bash scripts/gpu/rl_train.sh
#
# Prerequisites: envd running (address in configs/rl.yaml), Verifier service running only if verifier_url is set,
#      runs/rl-data/{train,val}.parquet generated (via scripts/rl_dataset.py; override with TRAIN_FILE / VAL_FILE);
#      each checkpoint is ~8.6 GB (8 kept by default; lower KEEP_CKPT on smaller disks; lower AGENT_WORKERS on less RAM);
#      on high-VRAM GPUs (e.g., 96 GB), set OFFLOAD=false to skip CPU offload and tune ROLLOUT_GPU_UTIL for vLLM;
#      rl venv installed (UV_PROJECT_ENVIRONMENT);
#      .env present at repo root with reachable executor APIs.
#      Run envd with configs/envd.rl.yaml (per-app reserved slots + shared overflow) since G trajectories for a task hit the same pool.
set -euo pipefail
cd "$(dirname "$0")/../.."

: "${MODEL:=Qwen/Qwen3-VL-4B-Instruct}" # swap to the LoRA-merged checkpoint after RL-02 SFT
: "${STEPS:=150}"
: "${TASKS_PER_STEP:=16}"
: "${GROUP:=8}"
: "${EXP:=grpo}"
: "${RESPONSE_LEN:=10000}"
MAX_LEN=$((4096 + RESPONSE_LEN))
# Per-micro-batch token budget for dynamic batching; must fit at least the longest sequence
MB_TOKENS=$((MAX_LEN > 16384 ? MAX_LEN : 16384))
export REFLEXARC_RL_CONFIG="${REFLEXARC_RL_CONFIG:-configs/rl.yaml}"
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-/data/venv-rl}"
# FlashInfer sampling kernels JIT-compile via nvcc at startup; rented machines have drivers without the CUDA toolkit,
# so fall back to PyTorch sampling.
# A single 24 GB GPU cannot fit an fp32 4B actor alongside vLLM: with LoRA the base weights are frozen, so both
# actor and ref use bf16, and FSDP2 CPU offload keeps parameters in host RAM (94 GB) and streams layers on demand.
# During LoRA weight sync, verl normally moves the full actor back to GPU before extracting LoRA adapters, which
# would OOM next to vLLM's 9 GB weights; offload_policy skips that step.
# Likewise, flash-attn is not installed (verl's fsdp extra needs CUDA-matched prebuilt wheels), so training uses
# PyTorch sdpa and disables remove-padding (which also requires flash-attn).
# vLLM gets 0.55 of the GPU, leaving ~2 GB for KV cache after weights: cap max_model_len at prompt + response and
# disable CUDA graphs (enforce_eager) to save reserved VRAM.
# Compute logprobs and entropy in 512-token chunks (use_fused_kernels) instead of materializing full-vocab logits
# at once (which takes >20 GB for a 9k-token response).
# With CPU offload, every micro-batch transfers all parameters to GPU once, so dynamic token-budget packing cuts
# transfers by several-fold (vLLM sleeps during training, leaving ample VRAM).
# Each checkpoint is ~8.6 GB (including full actor weights); 150 steps saved every 10 steps produces 15 checkpoints,
# so retain only the latest 8 (~70 GB).
# The agent loop does not return per-token logprobs, so disable rollout-vs-actor logprob diff metrics (calculate_log_probs=false).
export VLLM_USE_FLASHINFER_SAMPLER=0

uv run --frozen --extra rl python -m verl.trainer.main_ppo \
  algorithm.adv_estimator=grpo_drop_env \
  algorithm.use_kl_in_reward=false \
  data.train_files="${TRAIN_FILE:-runs/rl-data/train.parquet}" \
  data.val_files="${VAL_FILE:-runs/rl-data/val.parquet}" \
  data.train_batch_size="$TASKS_PER_STEP" \
  data.max_prompt_length=4096 \
  data.max_response_length="$RESPONSE_LEN" \
  data.filter_overlong_prompts=false \
  data.return_raw_chat=true \
  +data.mm_processor_kwargs.max_pixels=368640 \
  actor_rollout_ref.model.path="$MODEL" \
  actor_rollout_ref.model.lora_rank=16 \
  actor_rollout_ref.model.lora_alpha=32 \
  actor_rollout_ref.model.target_modules=all-linear \
  actor_rollout_ref.model.enable_gradient_checkpointing=true \
  +actor_rollout_ref.model.override_config.attn_implementation=sdpa \
  actor_rollout_ref.model.use_remove_padding=false \
  actor_rollout_ref.model.use_fused_kernels=true \
  actor_rollout_ref.actor.optim.lr=1e-5 \
  actor_rollout_ref.actor.ppo_mini_batch_size="$TASKS_PER_STEP" \
  actor_rollout_ref.actor.ppo_micro_batch_size_per_gpu=1 \
  actor_rollout_ref.actor.use_dynamic_bsz=true \
  actor_rollout_ref.actor.ppo_max_token_len_per_gpu="$MB_TOKENS" \
  actor_rollout_ref.actor.use_kl_loss=true \
  actor_rollout_ref.actor.fsdp_config.model_dtype=bf16 \
  actor_rollout_ref.ref.fsdp_config.model_dtype=bf16 \
  actor_rollout_ref.actor.strategy=fsdp2 \
  actor_rollout_ref.actor.fsdp_config.strategy=fsdp2 \
  actor_rollout_ref.ref.fsdp_config.strategy=fsdp2 \
  actor_rollout_ref.actor.fsdp_config.offload_policy="${OFFLOAD:-true}" \
  actor_rollout_ref.actor.kl_loss_coef=0.001 \
  actor_rollout_ref.ref.log_prob_micro_batch_size_per_gpu=1 \
  actor_rollout_ref.rollout.name=vllm \
  actor_rollout_ref.rollout.mode=async \
  actor_rollout_ref.rollout.n="$GROUP" \
  actor_rollout_ref.rollout.tensor_model_parallel_size=1 \
  actor_rollout_ref.rollout.gpu_memory_utilization="${ROLLOUT_GPU_UTIL:-0.55}" \
  actor_rollout_ref.rollout.max_model_len="$MAX_LEN" \
  actor_rollout_ref.rollout.free_cache_engine=true \
  actor_rollout_ref.rollout.enforce_eager=true \
  actor_rollout_ref.rollout.calculate_log_probs=false \
  actor_rollout_ref.rollout.load_format=safetensors \
  actor_rollout_ref.rollout.layered_summon=true \
  actor_rollout_ref.rollout.log_prob_micro_batch_size_per_gpu=1 \
  actor_rollout_ref.rollout.agent.num_workers="${AGENT_WORKERS:-4}" \
  actor_rollout_ref.rollout.agent.default_agent_loop=reflexarc_planner \
  actor_rollout_ref.rollout.agent.agent_loop_config_path=configs/rl_agent_loop.yaml \
  trainer.n_gpus_per_node=1 \
  trainer.nnodes=1 \
  trainer.total_training_steps="$STEPS" \
  trainer.save_freq=10 \
  trainer.max_actor_ckpt_to_keep="${KEEP_CKPT:-8}" \
  trainer.test_freq=10 \
  trainer.logger='["console"]' \
  trainer.project_name=reflexarc \
  trainer.experiment_name="$EXP" \
  trainer.default_local_dir="runs/rl-ckpt/$EXP" \
  +ray_kwargs.ray_init.runtime_env.worker_process_setup_hook=reflexarc.rl.verl_agent_loop.setup \
  "$@"
