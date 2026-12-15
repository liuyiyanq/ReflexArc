"""Verifier training (VER-03): LoRA fine-tuning + class weighting + hard-negative upsampling + temperature scaling.

  uv run --extra train python -m reflexarc.verifier.train --config configs/verifier.tiny.yaml

Metrics: accuracy, false-complete rate (fraction of incomplete calls predicted complete—the costliest error), and ECE,
compared against blindly trusting the executor's `claimed_done`. When `heldout` is configured, evaluates the held-out
set using the temperature fitted on validation.
"""

import argparse
import json
import math
import random
from dataclasses import dataclass, field
from pathlib import Path

import torch
import yaml

from reflexarc.verifier.labels import VerifierSample, read_jsonl
from reflexarc.verifier.model import Collator, Verifier


@dataclass
class TrainConfig:
    base_model: str
    samples: str
    shots: list[str]
    out_dir: str
    # Held-out samples (val / test tasks) used for evaluation only; empty disables held-out eval
    heldout: str = ""
    lora_r: int = 16
    lora_alpha: int = 32
    lr: float = 2e-4
    epochs: int = 2
    batch_size: int = 4
    grad_accum: int = 4
    max_pixels: int = 768 * 480
    max_samples: int = 0
    hard_negative_upsample: int = 3
    val_ratio: float = 0.2
    threshold: float = 0.5
    # Whether to include the executor's self-reported message in the prompt; must match between training and inference
    prompt_message: bool = True
    # Extra samples added only to the training split (e.g., counterfactual negatives); samples from validation tasks
    # are dropped so the validation set stays identical to the unaugmented run.
    augment: str = ""
    seed: int = 0
    device: str = "cpu"
    dtype: str = "float32"
    extra: dict = field(default_factory=dict)


def split_by_task(samples: list[VerifierSample], ratio: float, seed: int) -> tuple[list, list]:
    """Split by task_id so all samples from a task stay on one side and validation contains only unseen tasks."""
    tasks = sorted({s.task_id for s in samples})
    random.Random(seed).shuffle(tasks)
    val_tasks = set(tasks[: max(1, round(len(tasks) * ratio))])
    return [s for s in samples if s.task_id not in val_tasks], [s for s in samples if s.task_id in val_tasks]


def ece(probs: list[float], labels: list[int], bins: int = 10) -> float:
    total, err = len(probs), 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, p in enumerate(probs) if lo <= p < hi or (b == bins - 1 and p == 1.0)]
        if idx:
            conf = sum(probs[i] for i in idx) / len(idx)
            acc = sum(labels[i] for i in idx) / len(idx)
            err += len(idx) / total * abs(conf - acc)
    return err


def metrics(probs: list[float], labels: list[int], threshold: float) -> dict:
    preds = [int(p >= threshold) for p in probs]
    neg = [i for i, y in enumerate(labels) if y == 0]
    return {
        "n": len(labels),
        "accuracy": sum(p == y for p, y in zip(preds, labels, strict=True)) / max(1, len(labels)),
        "false_complete_rate": sum(preds[i] for i in neg) / max(1, len(neg)),
        "ece": ece(probs, labels),
    }


def fit_temperature(logits: torch.Tensor, labels: torch.Tensor) -> float:
    """Fit temperature T by minimizing validation NLL so calibrated probability = sigmoid(logit / T)."""
    log_t = torch.zeros(1, requires_grad=True)
    opt = torch.optim.LBFGS([log_t], lr=0.1, max_iter=100)
    loss_fn = torch.nn.BCEWithLogitsLoss()

    def closure():
        opt.zero_grad()
        loss = loss_fn(logits / log_t.exp(), labels)
        loss.backward()
        return loss

    opt.step(closure)
    return float(log_t.exp().clamp(0.05, 20))


def eval_report(samples: list[VerifierSample], logits: torch.Tensor, temperature: float, threshold: float) -> dict:
    """Calibrated overall metrics, breakdown by label source, and comparison against trusting the executor.

    Also breaks out samples where the executor hit step_limit but the teacher labeled done: B8 spot checks
    found these teacher labels the most suspect, so we track whether the Verifier agrees. They are rare in
    heldout, so focus mainly on the validation numbers.
    """
    probs = [float(torch.sigmoid(x / temperature)) for x in logits]

    def subset(keep) -> dict:
        idx = [i for i, s in enumerate(samples) if keep(s)]
        return metrics([probs[i] for i in idx], [samples[i].label for i in idx], threshold)

    labels = [s.label for s in samples]
    trust = [1.0 if s.status == "claimed_done" else 0.0 for s in samples]
    sources = sorted({s.label_source for s in samples})
    return {
        "calibrated": subset(lambda s: True),
        "trust_executor": metrics(trust, labels, 0.5),
        "by_source": {src: subset(lambda s, src=src: s.label_source == src) for src in sources},
        "step_limit_teacher_done": subset(
            lambda s: s.status == "step_limit" and s.label_source == "teacher" and s.label == 1
        ),
    }


@torch.no_grad()
def predict(model: Verifier, collate: Collator, samples: list, cfg: TrainConfig) -> torch.Tensor:
    model.eval()
    out = []
    for i in range(0, len(samples), cfg.batch_size):
        inputs, _ = collate(samples[i : i + cfg.batch_size])
        out.append(model(**{k: v.to(cfg.device) for k, v in inputs.items()}).cpu())
    return torch.cat(out) if out else torch.zeros(0)


def train(cfg: TrainConfig) -> dict:
    torch.manual_seed(cfg.seed)
    samples = read_jsonl(Path(cfg.samples))
    if cfg.max_samples:
        samples = random.Random(cfg.seed).sample(samples, min(cfg.max_samples, len(samples)))
    train_set, val_set = split_by_task(samples, cfg.val_ratio, cfg.seed)
    if cfg.augment:
        train_tasks = {s.task_id for s in train_set}
        train_set += [s for s in read_jsonl(Path(cfg.augment)) if s.task_id in train_tasks]
    dtype = getattr(torch, cfg.dtype)
    model = Verifier(cfg.base_model, cfg.lora_r, cfg.lora_alpha, dtype=dtype).to(cfg.device)
    collate = Collator(cfg.base_model, [Path(p) for p in cfg.shots], cfg.max_pixels, cfg.prompt_message)

    # Upsample hard negatives (executor claimed done while env judged incomplete); use pos_weight for class balance
    pool = [s for s in train_set for _ in range(cfg.hard_negative_upsample if s.hard_negative else 1)]
    pos = sum(s.label for s in pool)
    pos_weight = torch.tensor([(len(pool) - pos) / max(1, pos)], device=cfg.device)
    loss_fn = torch.nn.BCEWithLogitsLoss(pos_weight=pos_weight)
    params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(params, lr=cfg.lr)
    steps, losses = 0, []
    for _ in range(cfg.epochs):
        model.train()
        random.Random(cfg.seed + steps).shuffle(pool)
        for i in range(0, len(pool), cfg.batch_size):
            inputs, labels = collate(pool[i : i + cfg.batch_size])
            logits = model(**{k: v.to(cfg.device) for k, v in inputs.items()})
            loss = loss_fn(logits, labels.to(cfg.device)) / cfg.grad_accum
            loss.backward()
            losses.append(float(loss.detach()) * cfg.grad_accum)
            if (i // cfg.batch_size + 1) % cfg.grad_accum == 0:
                torch.nn.utils.clip_grad_norm_(params, 1.0)
                opt.step()
                opt.zero_grad()
                steps += 1
    opt.step()
    opt.zero_grad()

    logits = predict(model, collate, val_set, cfg)
    labels = [s.label for s in val_set]
    raw = [float(torch.sigmoid(x)) for x in logits]
    temperature = fit_temperature(logits, torch.tensor(labels, dtype=torch.float32)) if len(set(labels)) > 1 else 1.0
    calibrated = [float(torch.sigmoid(x / temperature)) for x in logits]
    trust = [1.0 if s.status == "claimed_done" else 0.0 for s in val_set]
    report = {
        "train_samples": len(train_set),
        "train_after_upsample": len(pool),
        "val_samples": len(val_set),
        "optimizer_steps": steps,
        "final_loss": sum(losses[-5:]) / max(1, len(losses[-5:])),
        "temperature": temperature,
        "val_raw": metrics(raw, labels, cfg.threshold),
        "val_calibrated": metrics(calibrated, labels, cfg.threshold),
        "val_trust_executor": metrics(trust, labels, 0.5),
        "val_detail": eval_report(val_set, logits, temperature, cfg.threshold),
    }
    if cfg.heldout:
        heldout = read_jsonl(Path(cfg.heldout))
        if cfg.max_samples:
            heldout = random.Random(cfg.seed).sample(heldout, min(cfg.max_samples, len(heldout)))
        report["heldout"] = eval_report(heldout, predict(model, collate, heldout, cfg), temperature, cfg.threshold)
    out = Path(cfg.out_dir)
    model.save(out, temperature)
    (out / "metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    cfg = TrainConfig(**yaml.safe_load(Path(args.config).read_text()))
    report = train(cfg)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not math.isfinite(report["final_loss"]):
        raise SystemExit("Training loss is not finite")


if __name__ == "__main__":
    main()
