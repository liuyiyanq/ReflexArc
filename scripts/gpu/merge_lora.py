"""Merge an SFT LoRA adapter into the base model and save a full checkpoint for vLLM evaluation and verl GRPO
(RL-02 -> RL-05).

  UV_PROJECT_ENVIRONMENT=/data/venv-rl uv run --extra rl python scripts/gpu/merge_lora.py \
      --base Qwen/Qwen3-VL-4B-Instruct --lora runs/sft-v1/lora --out runs/sft-merged

Run inside the rl environment so the saved config matches the transformers version used by verl.
Merging and verification run in fp32 (in bf16, merge rounding error alone can shift logits by >1, masking bugs);
the model is cast to --dtype when saving.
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
    probe = processor.tokenizer("Task: Ship the order.", return_tensors="pt")
    with torch.no_grad():
        before = model(**probe).logits.float()
        merged = model.merge_and_unload()
        after = merged(**probe).logits.float()
    diff = (before - after).abs().max().item()
    if diff > 1e-2:
        raise SystemExit(f"Max logits diff before/after merge is {diff:.4g}, exceeding 1e-2")

    out = Path(args.out)
    merged.to(dtype).save_pretrained(out, safe_serialization=True)
    processor.save_pretrained(out)
    print(f"Merged into {out}; max logits diff before/after merge: {diff:.2g}")


if __name__ == "__main__":
    main()
