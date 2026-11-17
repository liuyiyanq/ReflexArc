"""Verifier 标签的人工抽检页面（B8）：逐条看执行前后截图和 teacher 的判断，点“对”或“错”。

  uv run python scripts/spot_check.py runs/ver02/spot_check.jsonl --shots runs/ver01/rule --port 8765
然后在浏览器打开 http://127.0.0.1:8765 。结果实时写进同目录的 review.json，结束时打印一致率。
"""

import argparse
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from reflexarc.data.writer import screenshot_path
from reflexarc.verifier.labels import read_jsonl

PAGE = """<!doctype html><meta charset="utf-8"><title>Verifier 标签抽检</title>
<style>body{{font:14px -apple-system,"PingFang SC",sans-serif;margin:20px;max-width:1500px}}
.imgs{{display:flex;gap:12px}} .imgs img{{width:720px;border:1px solid #ccc}}
button{{font-size:16px;padding:8px 28px;margin-right:12px}}
.meta{{background:#f5f6f7;padding:10px;margin:10px 0}}</style>
<h2>第 {i} / {n} 条（已完成 {done}，与 teacher 一致 {agree}）</h2>
<div class="meta"><b>任务：</b>{instruction}<br><b>子目标：</b>{subgoal}<br>
<b>执行器：</b>{executor}，自报 {status}：{message}<br>
<b>teacher 判断：</b>{teacher}</div>
<p>请只根据两张截图判断：<b>子目标是否已经完成？</b></p>
<form method="post" action="/answer?i={idx}">
<button name="v" value="1">已完成</button><button name="v" value="0">未完成</button>
<a href="/?i={prev}">上一条</a> · <a href="/?i={next}">下一条</a></form>
<div class="imgs"><figure><figcaption>执行前</figcaption><img src="/shot/{before}"></figure>
<figure><figcaption>执行后</figcaption><img src="/shot/{after}"></figure></div>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("samples")
    ap.add_argument("--shots", nargs="+", required=True, help="截图所在的轨迹目录（可多个）")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    samples = read_jsonl(Path(args.samples))
    review_path = Path(args.samples).with_name("review.json")
    review: dict[str, int] = json.loads(review_path.read_text()) if review_path.exists() else {}
    roots = [Path(r) for r in args.shots]

    def stats() -> tuple[int, int]:
        done = [s for s in samples if s.sample_id in review]
        return len(done), sum(review[s.sample_id] == s.label for s in done)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802
            url = urlparse(self.path)
            if url.path.startswith("/shot/"):
                ref = url.path.removeprefix("/shot/")
                for root in roots:
                    p = screenshot_path(root, ref)
                    if p.exists():
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.end_headers()
                        self.wfile.write(p.read_bytes())
                        return
                self.send_error(404)
                return
            i = int(parse_qs(url.query).get("i", ["0"])[0]) % len(samples)
            s = samples[i]
            done, agree = stats()
            body = PAGE.format(
                i=i + 1,
                n=len(samples),
                done=done,
                agree=agree,
                idx=i,
                prev=i - 1,
                next=i + 1,
                instruction=html.escape(s.instruction),
                subgoal=html.escape(s.subgoal),
                executor=s.executor,
                status=s.status,
                message=html.escape(s.message[:200]),
                before=s.before_ref,
                after=s.after_ref,
                teacher="已完成" if s.label == 1 else "未完成",
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self) -> None:  # noqa: N802
            i = int(parse_qs(urlparse(self.path).query)["i"][0])
            form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            review[samples[i].sample_id] = int(form["v"][0])
            review_path.write_text(json.dumps(review, ensure_ascii=False, indent=2))
            self.send_response(303)
            self.send_header("Location", f"/?i={i + 1}")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"抽检页面：http://127.0.0.1:{args.port} （共 {len(samples)} 条，Ctrl+C 结束）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    done, agree = stats()
    print(f"已抽检 {done} 条，与 teacher 一致 {agree} 条（{agree / max(1, done):.0%}）")


if __name__ == "__main__":
    main()
