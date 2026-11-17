"""Verifier 模型：Qwen3-VL + LoRA + 二分类头，输入任务、子目标、执行器自报和执行前后两张截图，输出子目标完成的 logit。

LoRA 只加在语言模型的注意力投影上；取最后一个 token（左填充）的最后一层隐状态接线性分类头。
"""

from pathlib import Path

import torch
from peft import LoraConfig, PeftModel, get_peft_model
from PIL import Image
from torch import nn
from transformers import AutoModelForImageTextToText, AutoProcessor

from reflexarc.data.writer import screenshot_path
from reflexarc.verifier.labels import VerifierSample

PROMPT = """判断网页自动化执行器是否完成了子目标。
任务：{instruction}
子目标：{subgoal}
执行器自报：{status}，{message}
第一张图是执行前的页面，第二张图是执行后的页面。"""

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
        # 左填充时最后一个位置就是每条样本的最后一个 token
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
    """把一批样本转成模型输入：每条样本两张截图（执行前、执行后）加一段文字。"""

    def __init__(self, base_model: str, shot_roots: list[Path], max_pixels: int):
        self.processor = AutoProcessor.from_pretrained(base_model)
        self.processor.tokenizer.padding_side = "left"
        self.roots = shot_roots
        self.max_pixels = max_pixels

    def image(self, ref: str) -> Image.Image:
        for root in self.roots:
            p = screenshot_path(root, ref)
            if p.exists():
                return Image.open(p).convert("RGB")
        raise FileNotFoundError(ref)

    def __call__(self, batch: list[VerifierSample]) -> tuple[dict, torch.Tensor]:
        texts, images = [], []
        for s in batch:
            prompt = PROMPT.format(
                instruction=s.instruction, subgoal=s.subgoal, status=s.status, message=s.message[:200]
            )
            msgs = [
                {"role": "user", "content": [{"type": "image"}, {"type": "image"}, {"type": "text", "text": prompt}]}
            ]
            texts.append(self.processor.apply_chat_template(msgs, add_generation_prompt=False, tokenize=False))
            images.append([self.image(s.before_ref), self.image(s.after_ref)])
        inputs = self.processor(
            text=texts,
            images=images,
            return_tensors="pt",
            padding=True,
            images_kwargs={"size": {"longest_edge": self.max_pixels, "shortest_edge": 56 * 56}},
        )
        labels = torch.tensor([float(s.label) for s in batch])
        return dict(inputs), labels
