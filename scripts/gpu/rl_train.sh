#!/usr/bin/env bash
# GPU 窗口 2：verl GRPO 训练 Planner（RL-05 小规模、RL-06 正式）。
# 这份参数还没在 GPU 上实跑过，RL-01 冒烟时按实测的显存和速度调整，尤其是 gpu_memory_utilization、长度和 batch。
#
#   MODEL=runs/sft-merged STEPS=5 EXP=smoke bash scripts/gpu/rl_train.sh
#
# 前置：envd 已起（configs/rl.yaml 的 envd 地址）、Verifier 服务已起（verifier_url，可留空）、
#      runs/rl-data/{train,val}.parquet 已生成（scripts/rl_dataset.py）、rl 环境已装（UV_PROJECT_ENVIRONMENT）、
#      仓库根目录有 .env；国内机器先 source /data/proxy.sh（TypeSafe 对中国大陆返回 451，见 docs/gpu-window.md）。
#      envd 用 configs/envd.soak.yaml（每个应用最多 8 个实例）：同一任务的 G 条轨迹会挤在同一个池子里。
set -euo pipefail
cd "$(dirname "$0")/../.."

: "${MODEL:=Qwen/Qwen3-VL-4B-Instruct}" # RL-02 SFT 之后换成合并了 LoRA 的 checkpoint
: "${STEPS:=150}"
: "${TASKS_PER_STEP:=16}"
: "${GROUP:=8}"
: "${EXP:=grpo}"
export REFLEXARC_RL_CONFIG="${REFLEXARC_RL_CONFIG:-configs/rl.yaml}"
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-/data/venv-rl}"
# FlashInfer 的采样算子启动时要用 nvcc 现编，租来的机器只有驱动没有 CUDA 工具链，退回 PyTorch 采样
export VLLM_USE_FLASHINFER_SAMPLER=0

uv run --frozen --extra rl python -m verl.trainer.main_ppo \
  algorithm.adv_estimator=grpo_drop_env \
  algorithm.use_kl_in_reward=false \
  data.train_files=runs/rl-data/train.parquet \
  data.val_files=runs/rl-data/val.parquet \
  data.train_batch_size="$TASKS_PER_STEP" \
  data.max_prompt_length=4096 \
  data.max_response_length=12288 \
  data.filter_overlong_prompts=false \
  data.return_raw_chat=true \
  +data.mm_processor_kwargs.max_pixels=368640 \
  actor_rollout_ref.model.path="$MODEL" \
  actor_rollout_ref.model.lora_rank=16 \
  actor_rollout_ref.model.lora_alpha=32 \
  actor_rollout_ref.model.target_modules=all-linear \
  actor_rollout_ref.model.enable_gradient_checkpointing=true \
  actor_rollout_ref.actor.optim.lr=1e-5 \
  actor_rollout_ref.actor.ppo_mini_batch_size="$TASKS_PER_STEP" \
  actor_rollout_ref.actor.ppo_micro_batch_size_per_gpu=1 \
  actor_rollout_ref.actor.use_kl_loss=true \
  actor_rollout_ref.actor.kl_loss_coef=0.001 \
  actor_rollout_ref.ref.log_prob_micro_batch_size_per_gpu=1 \
  actor_rollout_ref.rollout.name=vllm \
  actor_rollout_ref.rollout.mode=async \
  actor_rollout_ref.rollout.n="$GROUP" \
  actor_rollout_ref.rollout.tensor_model_parallel_size=1 \
  actor_rollout_ref.rollout.gpu_memory_utilization=0.45 \
  actor_rollout_ref.rollout.free_cache_engine=true \
  actor_rollout_ref.rollout.load_format=safetensors \
  actor_rollout_ref.rollout.layered_summon=true \
  actor_rollout_ref.rollout.log_prob_micro_batch_size_per_gpu=1 \
  actor_rollout_ref.rollout.agent.num_workers=4 \
  actor_rollout_ref.rollout.agent.default_agent_loop=reflexarc_planner \
  actor_rollout_ref.rollout.agent.agent_loop_config_path=configs/rl_agent_loop.yaml \
  trainer.n_gpus_per_node=1 \
  trainer.nnodes=1 \
  trainer.total_training_steps="$STEPS" \
  trainer.save_freq=10 \
  trainer.test_freq=10 \
  trainer.logger='["console"]' \
  trainer.project_name=reflexarc \
  trainer.experiment_name="$EXP" \
  trainer.default_local_dir="runs/rl-ckpt/$EXP" \
  +ray_kwargs.ray_init.runtime_env.worker_process_setup_hook=reflexarc.rl.verl_agent_loop.setup \
  "$@"
