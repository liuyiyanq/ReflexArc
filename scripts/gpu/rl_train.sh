#!/usr/bin/env bash
# GPU 窗口 2：verl GRPO 训练 Planner（RL-05 小规模、RL-06 正式）。
# 这份参数还没在 GPU 上实跑过，RL-01 冒烟时按实测的显存和速度调整，尤其是 gpu_memory_utilization、长度和 batch。
#
#   MODEL=runs/sft-merged STEPS=5 EXP=smoke bash scripts/gpu/rl_train.sh
#
# 前置：envd 已起（configs/rl.yaml 的 envd 地址）、Verifier 服务已起（verifier_url，可留空）、
#      runs/rl-data/{train,val}.parquet 已生成（scripts/rl_dataset.py；别的数据集用 TRAIN_FILE / VAL_FILE 指定）；
#      每个 checkpoint 约 8.6GB，默认留 8 个，磁盘小时用 KEEP_CKPT 调小；内存小时用 AGENT_WORKERS 减少 rollout worker；
#      显存大（如 96G）时 OFFLOAD=false 不把参数卸载到主机内存，ROLLOUT_GPU_UTIL 调 vLLM 的显存占比；
#      rl 环境已装（UV_PROJECT_ENVIRONMENT）、
#      仓库根目录有 .env；国内机器先 source /data/proxy.sh（TypeSafe 对中国大陆返回 451，见 docs/gpu-window.md）。
#      envd 用 configs/envd.rl.yaml（实例数按训练集各应用的任务占比分）：同一任务的 G 条轨迹会挤在同一个池子里。
set -euo pipefail
cd "$(dirname "$0")/../.."

: "${MODEL:=Qwen/Qwen3-VL-4B-Instruct}" # RL-02 SFT 之后换成合并了 LoRA 的 checkpoint
: "${STEPS:=150}"
: "${TASKS_PER_STEP:=16}"
: "${GROUP:=8}"
: "${EXP:=grpo}"
: "${RESPONSE_LEN:=10000}"
MAX_LEN=$((4096 + RESPONSE_LEN))
# 动态 batch 每个 micro-batch 的 token 预算，至少放得下一条最长的序列
MB_TOKENS=$((MAX_LEN > 16384 ? MAX_LEN : 16384))
export REFLEXARC_RL_CONFIG="${REFLEXARC_RL_CONFIG:-configs/rl.yaml}"
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-/data/venv-rl}"
# FlashInfer 的采样算子启动时要用 nvcc 现编，租来的机器只有驱动没有 CUDA 工具链，退回 PyTorch 采样；
# 单卡 24GB 放不下 fp32 的 4B 训练侧模型加 vLLM：LoRA 下基座不训练，训练侧和参考模型都用 bf16，
# FSDP2 的 CPU 卸载策略让参数常驻 CPU（内存 94GB）、算到哪层搬哪层。LoRA 同步权重时 verl 会把整份训练侧模型
# 搬回 GPU 再取 LoRA 部分，和 vLLM 的 9GB 权重叠在一起放不下，卸载策略下会跳过这一步；
# 同理没装 flash-attn（verl 的 fsdp extra 要按 CUDA 版本装预编译包），训练侧用 PyTorch 的 sdpa，去填充也依赖 flash-attn，一并关掉。
# vLLM 分到 0.55 张卡，扣掉权重后 KV 缓存只剩约 2GB：最大长度按 prompt + response 设，关掉 CUDA graph 省下它预留的显存。
# logprob 和熵按 512 个位置分块算（use_fused_kernels），不一次性展开全词表 logits：回复 9k token 时后者要 20GB 以上。
# CPU 卸载下每个 micro-batch 都要把整份参数搬上 GPU 一次，按 token 预算动态打包能少搬几倍（训练阶段 vLLM 在休眠，显存够）。
# checkpoint 每个约 8.6GB（含完整的训练侧模型），150 步每 10 步存一次会有 15 个，只留最近 8 个（约 70GB）。
# agent loop 不回传逐 token 概率，关掉 rollout 与训练侧概率对比的调试指标（它要读 rollout_log_probs）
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
