"""EXE-01 验收：经 Gateway 真实调用一次 OpenRouter，再用 generation 接口查平台记录的费用，核对是否一致。

用法：uv run python scripts/gateway_billing_check.py（需要仓库根目录 .env 里的 OPENROUTER_API_KEY）
"""

import asyncio
import json
import os
import time
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.executors.gateway import Gateway, GatewayConfig

ROOT = Path(__file__).resolve().parents[1]


def generation_cost(gen_id: str) -> float:
    req = urllib.request.Request(
        f"https://openrouter.ai/api/v1/generation?id={gen_id}",
        headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
    )
    for _ in range(10):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return float(json.load(resp)["data"]["total_cost"])
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            time.sleep(2)  # 账单记录有几秒延迟
    raise RuntimeError("generation not found")


async def main() -> None:
    load_dotenv(ROOT / ".env")
    gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
    for role in ("dom", "dom_backup"):
        r = await gw.chat(role, [{"role": "user", "content": "只回复两个字：收到"}], max_tokens=50)
        billed = generation_cost(r.request_id)
        same = abs(billed - r.cost_usd) < 1e-9
        print(
            f"{'✓' if same else '✗'} {role} {gw.cfg.roles[role].model}: Gateway 记录 ${r.cost_usd:.8f}，"
            f"平台账单 ${billed:.8f}（{r.input_tokens} in / {r.output_tokens} out，{r.latency_s:.2f}s）"
        )
    print(f"本次合计 ${gw.budget.spent:.8f}")


if __name__ == "__main__":
    asyncio.run(main())
