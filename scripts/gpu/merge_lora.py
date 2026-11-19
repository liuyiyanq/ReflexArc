"""把 SFT 的 LoRA 合并进基座，存成完整 checkpoint，供 vLLM 评测和 verl GRPO 加载（RL-02 → RL-05）。

  UV_PROJECT_ENVIRONMENT=/data/venv-rl uv run --extra rl python scripts/gpu/merge_lora.py \
      --base Qwen/Qwen3-VL-4B-Instruct --lora runs/sft-v1/lora --out runs/sft-merged

在 rl 环境里合并，保存出来的配置和 verl 用的 transformers 版本一致。
合并和校验都在 fp32 下做（bf16 下合并本身的舍入误差就能让 logits 差到 1 以上，校验不出问题），保存时再转成 --dtype。
"""

import argparse
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoModelForImageTextToText, AutoProcessor


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--lora", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--dtype", default="bfloat16")
    args = ap.parse_args()
    dtype = getattr(torch, args.dtype)

    processor = AutoProcessor.from_pretrained(args.base)
    base = AutoModelForImageTextToText.from_pretrained(args.base, dtype=torch.float32, use_safetensors=True)
    model = PeftModel.from_pretrained(base, args.lora).eval()
    probe = processor.tokenizer("任务：把订单发货。", return_tensors="pt")
    with torch.no_grad():
        before = model(**probe).logits.float()
        merged = model.merge_and_unload()
        after = merged(**probe).logits.float()
    diff = (before - after).abs().max().item()
    if diff > 1e-2:
        raise SystemExit(f"合并前后 logits 最大差 {diff:.4g}，超过 1e-2")

    out = Path(args.out)
    merged.to(dtype).save_pretrained(out, safe_serialization=True)
    processor.save_pretrained(out)
    print(f"已合并到 {out}，合并前后 logits 最大差 {diff:.2g}")


if __name__ == "__main__":
    main()
