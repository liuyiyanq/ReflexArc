"""Planner SFT data preparation and training (RL-02 prerequisite; INF-05 validates end-to-end on CPU).

Data: the top 50% most efficient successful cold-start trajectories (from teacher planning and rule routing),
ranked per task by the RL-04 latency estimate. Each trajectory becomes a multi-turn conversation:
system prompt (executor cards), per-turn prompt text and screenshot, and action JSON. Loss is on assistant replies only.
User messages place text before screenshot, matching PlannerContext (reflexarc/planner/prompt.py) and the RL stage.

  uv run --extra train python -m reflexarc.planner.sft --config configs/sft.tiny.yaml
"""

import argparse
import json
import math
import random
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import torch
import yaml
from peft import LoraConfig, get_peft_model
from PIL import Image
from transformers import AutoModelForImageTextToText, AutoProcessor

from reflexarc.data.schema import Episode
from reflexarc.data.writer import read_episodes, screenshot_path
from reflexarc.executors.base import ExecutorCard
from reflexarc.planner.prompt import SYSTEM_TEMPLATE
from reflexarc.rl.reward import LatencyModel, load_refs

LORA_TARGETS = r".*language_model.*\.(q_proj|k_proj|v_proj|o_proj)"


def conversation(ep: Episode, cards: list[ExecutorCard]) -> dict | None:
    """Convert a successful episode into a multi-turn conversation; skip unparseable turns or missing prompt text."""
    if not ep.success or any(t.action is None or not t.prompt_text for t in ep.turns):
        return None
    msgs = [{"role": "system", "content": SYSTEM_TEMPLATE.format(cards="\n".join(c.render() for c in cards))}]
    images = []
    for t in ep.turns:
        content = [{"type": "text", "text": t.prompt_text}]
        if t.observation_ref:
            content.append({"type": "image"})
            images.append(t.observation_ref)
        msgs.append({"role": "user", "content": content})
        msgs.append({"role": "assistant", "content": json.dumps(t.action, ensure_ascii=False)})
    return {"episode_id": ep.episode_id, "task_id": ep.task_id, "messages": msgs, "images": images}


def select_efficient(episodes: list[Episode], latency: LatencyModel, fraction: float) -> list[Episode]:
    """Sort successful episodes per task fastest-first by estimated latency and keep the top fraction (at least 1)."""
    by_task: dict[str, list[Episode]] = defaultdict(list)
    for e in episodes:
        if e.success:
            by_task[e.task_id].append(e)
    kept = []
    for _, eps in sorted(by_task.items()):
        eps.sort(key=lambda e: (latency.estimate(e), e.episode_id))
        kept += eps[: max(1, math.ceil(len(eps) * fraction))]
    return kept


def assistant_loss(model, inputs: dict, ids: list[int], mask: list[int]) -> torch.Tensor:
    """Compute LM head logits and cross-entropy only at assistant reply positions.

    Passing labels directly computes logits for all positions (16k x 150k vocab, ~10GB in fp32),
    whereas only a few hundred tokens need loss. Position t predicts token t+1, so select t where mask[t+1] is 1.
    """
    lm = model.get_base_model() if hasattr(model, "get_base_model") else model
    hidden = lm.model(**inputs, use_cache=False).last_hidden_state[0]
    pos = torch.tensor([t for t in range(len(ids) - 1) if mask[t + 1]], device=hidden.device)
    logits = lm.lm_head(hidden[pos]).float()
    target = torch.tensor(ids, device=hidden.device)[pos + 1]
    return torch.nn.functional.cross_entropy(logits, target)


def assistant_mask(ids: list[int], start: list[int], end: int) -> list[int]:
    """Mark assistant reply tokens (excluding "<|im_start|>assistant\\n" itself, including the trailing <|im_end|>)."""
    mask, i, inside = [0] * len(ids), 0, False
    while i < len(ids):
        if not inside and ids[i : i + len(start)] == start:
            inside, i = True, i + len(start)
            continue
        if inside:
            mask[i] = 1
            if ids[i] == end:
                inside = False
        i += 1
    return mask


@dataclass
class SFTConfig:
    base_model: str
    runs: list[str]
    out_dir: str
    lora_r: int = 16
    lora_alpha: int = 32
    lr: float = 1e-4
    epochs: int = 1
    max_pixels: int = 768 * 480
    max_length: int = 16384
    max_episodes: int = 0
    # Fraction of fastest successful episodes to keep per task; uses RL-04 latency profile,
    # or skips filtering if reward_refs is empty
    # A 4B model with 16k context won't fit activations on a 24GB GPU without gradient checkpointing
    gradient_checkpointing: bool = False
    top_fraction: float = 0.5
    reward_refs: str = "configs/reward_refs.json"
    seed: int = 0
    device: str = "cpu"
    dtype: str = "float32"


def train(cfg: SFTConfig, cards: list[ExecutorCard]) -> dict:
    torch.manual_seed(cfg.seed)
    roots = [Path(r) for r in cfg.runs]
    episodes = [ep for r in roots for ep in read_episodes(r) if conversation(ep, cards)]
    if cfg.reward_refs:
        latency, _ = load_refs(Path(cfg.reward_refs))
        episodes = select_efficient(episodes, latency, cfg.top_fraction)
    convs = [conversation(ep, cards) for ep in episodes]
    if cfg.max_episodes:
        convs = random.Random(cfg.seed).sample(convs, min(cfg.max_episodes, len(convs)))
    processor = AutoProcessor.from_pretrained(cfg.base_model)
    tok = processor.tokenizer
    start = tok.encode("<|im_start|>assistant\n", add_special_tokens=False)
    end = tok.convert_tokens_to_ids("<|im_end|>")
    dtype = getattr(torch, cfg.dtype)
    base = AutoModelForImageTextToText.from_pretrained(cfg.base_model, dtype=dtype, use_safetensors=True)
    if cfg.gradient_checkpointing:
        base.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
        base.enable_input_require_grads()
    model = get_peft_model(base, LoraConfig(r=cfg.lora_r, lora_alpha=cfg.lora_alpha, target_modules=LORA_TARGETS)).to(
        cfg.device
    )
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=cfg.lr)

    def image(ref: str) -> Image.Image:
        for root in roots:
            p = screenshot_path(root, ref)
            if p.exists():
                return Image.open(p).convert("RGB")
        raise FileNotFoundError(ref)

    losses, tokens = [], 0
    for _ in range(cfg.epochs):
        model.train()
        for c in convs:
            text = processor.apply_chat_template(c["messages"], tokenize=False)
            inputs = processor(
                text=[text],
                images=[[image(r) for r in c["images"]]] if c["images"] else None,
                return_tensors="pt",
                images_kwargs={"size": {"longest_edge": cfg.max_pixels, "shortest_edge": 56 * 56}},
            )
            ids = inputs["input_ids"][0].tolist()
            if len(ids) > cfg.max_length:
                continue
            mask = assistant_mask(ids, start, end)
            loss = assistant_loss(model, {k: v.to(cfg.device) for k, v in inputs.items()}, ids, mask)
            loss.backward()
            opt.step()
            opt.zero_grad()
            losses.append(float(loss.detach()))
            tokens += len(ids)
    out_dir = Path(cfg.out_dir)
    model.save_pretrained(out_dir / "lora")
    report = {
        "conversations": len(convs),
        "tasks": len({c["task_id"] for c in convs}),
        "steps": len(losses),
        "tokens": tokens,
        "first_loss": losses[0] if losses else None,
        "last_loss": losses[-1] if losses else None,
    }
    (out_dir / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main() -> None:
    from reflexarc.executors.jev import CARD as JEV
    from reflexarc.executors.vision import CARD as VISION

    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    cfg = SFTConfig(**yaml.safe_load(Path(args.config).read_text()))
    report = train(cfg, [JEV, VISION])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["last_loss"] is None or not math.isfinite(report["last_loss"]):
        raise SystemExit("No valid training steps")


if __name__ == "__main__":
    main()
