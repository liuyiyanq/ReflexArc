"""把 SFT 的 LoRA 合并进基座，存成完整 checkpoint，供 vLLM 评测和 verl GRPO 加载（RL-02 → RL-05）。

  UV_PROJECT_ENVIRONMENT=/data/venv-rl uv run --extra rl python scripts/gpu/merge_lora.py \
      --base Qwen/Qwen3-VL-4B-Instruct --lora runs/sft-v1/lora --out runs/sft-merged

在 rl 环境里合并，保存出来的配置和 verl 用的 transformers 版本一致。合并后用同一条输入对比合并前后的 logits。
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
    base = AutoModelForImageTextToText.from_pretrained(args.base, dtype=dtype, use_safetensors=True)
    model = PeftModel.from_pretrained(base, args.lora).eval()
    probe = processor.tokenizer("任务：把订单发货。", return_tensors="pt")
    with torch.no_grad():
        before = model(**probe).logits.float()
        merged = model.merge_and_unload()
        after = merged(**probe).logits.float()
    diff = (before - after).abs().max().item()
    tol = 1e-3 if dtype == torch.float32 else 0.1
    if diff > tol:
        raise SystemExit(f"合并前后 logits 最大差 {diff:.4g}，超过 {tol}")

    out = Path(args.out)
    merged.save_pretrained(out, safe_serialization=True)
    processor.save_pretrained(out)
    print(f"已合并到 {out}，合并前后 logits 最大差 {diff:.2g}")


if __name__ == "__main__":
    main()
