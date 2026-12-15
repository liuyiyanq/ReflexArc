"""Verifier model: Qwen3-VL + LoRA + binary classification head. Takes task, subgoal, executor self-report,
and before/after screenshots, and outputs the subgoal-completion logit.

LoRA is applied only to the language model's attention projections; the final hidden state of the last token
(with left padding) is fed into a linear classification head.
"""

from pathlib import Path

import torch
from peft import LoraConfig, PeftModel, get_peft_model
from PIL import Image
from torch import nn
from transformers import AutoModelForImageTextToText, AutoProcessor

from reflexarc.data.writer import screenshot_path
from reflexarc.verifier.labels import VerifierSample

PROMPT = """Determine whether the web automation executor completed the subgoal.
Task: {instruction}
Subgoal: {subgoal}
Executor self-report: {status}{message}
The first image is the page before execution, and the second image is the page after execution."""


def build_prompt(s: VerifierSample, with_message: bool = True) -> str:
    """When with_message=False, include only the executor status without the self-reported message.

    Self-reported text often combines with on-page success toasts to mislead the model;
    omitting it forces the model to verify the fields in the screenshots.
    """
    message = f", {s.message[:200]}" if with_message else ""
    return PROMPT.format(instruction=s.instruction, subgoal=s.subgoal, status=s.status, message=message)


LORA_TARGETS = r".*language_model.*\.(q_proj|k_proj|v_proj|o_proj)"


class Verifier(nn.Module):
    def __init__(self, base_model: str, lora_r: int = 16, lora_alpha: int = 32, dtype: torch.dtype = torch.float32):
        super().__init__()
        base = AutoModelForImageTextToText.from_pretrained(base_model, dtype=dtype, use_safetensors=True)
        cfg = LoraConfig(r=lora_r, lora_alpha=lora_alpha, lora_dropout=0.05, target_modules=LORA_TARGETS)
        self.base = get_peft_model(base, cfg)
        self.head = nn.Linear(base.config.text_config.hidden_size, 1, dtype=dtype)

    def forward(self, **inputs) -> torch.Tensor:
        out = self.base(**inputs, output_hidden_states=True)
        # With left padding, the last position is always the final token of each sample
        pooled = out.hidden_states[-1][:, -1]
        return self.head(pooled).squeeze(-1).float()

    def save(self, out_dir: Path, temperature: float) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        self.base.save_pretrained(out_dir / "lora")
        torch.save({"head": self.head.state_dict(), "temperature": temperature}, out_dir / "head.pt")

    @classmethod
    def load(cls, base_model: str, out_dir: Path, dtype: torch.dtype = torch.float32) -> tuple["Verifier", float]:
        m = cls.__new__(cls)
        nn.Module.__init__(m)
        base = AutoModelForImageTextToText.from_pretrained(base_model, dtype=dtype, use_safetensors=True)
        m.base = PeftModel.from_pretrained(base, out_dir / "lora")
        state = torch.load(out_dir / "head.pt", weights_only=True)
        m.head = nn.Linear(base.config.text_config.hidden_size, 1, dtype=dtype)
        m.head.load_state_dict(state["head"])
        return m, float(state["temperature"])


class Collator:
    """Convert a batch of samples into model inputs: two screenshots (before, after) plus text per sample."""

    def __init__(self, base_model: str, shot_roots: list[Path], max_pixels: int, with_message: bool = True):
        self.processor = AutoProcessor.from_pretrained(base_model)
        self.processor.tokenizer.padding_side = "left"
        self.roots = shot_roots
        self.max_pixels = max_pixels
        self.with_message = with_message

    def image(self, ref: str) -> Image.Image:
        for root in self.roots:
            p = screenshot_path(root, ref)
            if p.exists():
                return Image.open(p).convert("RGB")
        raise FileNotFoundError(ref)

    def __call__(self, batch: list[VerifierSample]) -> tuple[dict, torch.Tensor]:
        images = [[self.image(s.before_ref), self.image(s.after_ref)] for s in batch]
        labels = torch.tensor([float(s.label) for s in batch])
        return self.encode(batch, images), labels

    def encode(self, batch: list[VerifierSample], images: list[list[Image.Image]]) -> dict:
        """`images` aligns 1:1 with `batch`, each being [before, after]; online serving passes images directly."""
        texts = []
        for s in batch:
            prompt = build_prompt(s, self.with_message)
            msgs = [
                {"role": "user", "content": [{"type": "image"}, {"type": "image"}, {"type": "text", "text": prompt}]}
            ]
            texts.append(self.processor.apply_chat_template(msgs, add_generation_prompt=False, tokenize=False))
        inputs = self.processor(
            text=texts,
            images=images,
            return_tensors="pt",
            padding=True,
            images_kwargs={"size": {"longest_edge": self.max_pixels, "shortest_edge": 56 * 56}},
        )
        return dict(inputs)
