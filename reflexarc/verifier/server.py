"""Verifier 在线服务（VER-04）：加载训练好的 LoRA 和分类头，用 HTTP 给 Agent Loop 打分。

  uv run --extra train python -m reflexarc.verifier.server --config configs/verifier.4090.yaml --port 8601

POST /score：{"instruction", "subgoal", "status", "message", "before", "after"}，截图是 base64 PNG → {"p_done", "logit"}
GET /health：模型目录、温度、提示词设置

只用标准库，模型推理加锁串行。服务只监听 127.0.0.1，远程调用走 SSH 隧道。
"""

import argparse
import base64
import io
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import torch
import yaml
from PIL import Image

from reflexarc.verifier.labels import VerifierSample
from reflexarc.verifier.model import Collator, Verifier
from reflexarc.verifier.train import TrainConfig


class Scorer:
    def __init__(self, cfg: TrainConfig, model_dir: Path) -> None:
        self.cfg = cfg
        self.model_dir = model_dir
        model, self.temperature = Verifier.load(cfg.base_model, model_dir, dtype=getattr(torch, cfg.dtype))
        self.model = model.to(cfg.device).eval()
        self.collate = Collator(cfg.base_model, [], cfg.max_pixels, cfg.prompt_message)
        self.lock = threading.Lock()

    @torch.no_grad()
    def score(self, req: dict) -> dict:
        s = VerifierSample(
            sample_id="",
            episode_id="",
            turn=0,
            task_id="",
            instruction=req["instruction"],
            subgoal=req["subgoal"],
            executor=req.get("executor", ""),
            status=req["status"],
            message=req.get("message", ""),
            before_ref="",
            after_ref="",
        )
        images = [[decode_image(req["before"]), decode_image(req["after"])]]
        with self.lock:
            inputs = self.collate.encode([s], images)
            logit = float(self.model(**{k: v.to(self.cfg.device) for k, v in inputs.items()})[0])
        return {"p_done": 1 / (1 + math.exp(-logit / self.temperature)), "logit": logit}

    def health(self) -> dict:
        return {
            "model_dir": str(self.model_dir),
            "temperature": self.temperature,
            "prompt_message": self.cfg.prompt_message,
        }


def decode_image(b64: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")


def make_handler(scorer: Scorer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code: int, obj: dict) -> None:
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self.reply(200, scorer.health())
            else:
                self.reply(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/score":
                self.reply(404, {"error": "not found"})
                return
            try:
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.reply(200, scorer.score(req))
            except (KeyError, ValueError, OSError) as e:
                self.reply(400, {"error": f"{type(e).__name__}: {e}"})

        def log_message(self, format: str, *args) -> None:  # noqa: A002 每次打分都打访问日志太吵
            pass

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="训练配置，取其中的基座、截图尺寸和提示词设置")
    ap.add_argument("--model-dir", help="默认用训练配置的 out_dir")
    ap.add_argument("--port", type=int, default=8601)
    args = ap.parse_args()
    cfg = TrainConfig(**yaml.safe_load(Path(args.config).read_text()))
    scorer = Scorer(cfg, Path(args.model_dir or cfg.out_dir))
    print(json.dumps(scorer.health(), ensure_ascii=False), flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(scorer)).serve_forever()


if __name__ == "__main__":
    main()
