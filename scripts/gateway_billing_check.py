"""EXE-01 acceptance: make a real OpenRouter call via Gateway, then query the generation endpoint
to verify that the platform-recorded billing matches.

Usage: uv run python scripts/gateway_billing_check.py (requires OPENROUTER_API_KEY in repo-root .env)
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
            time.sleep(2)  # billing record lags by a few seconds
    raise RuntimeError("generation not found")


async def main() -> None:
    load_dotenv(ROOT / ".env")
    gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
    for role in ("jev_text",):
        r = await gw.chat(role, [{"role": "user", "content": "Reply with one word only: ok"}], max_tokens=50)
        billed = generation_cost(r.request_id)
        same = abs(billed - r.cost_usd) < 1e-9
        print(
            f"{'✓' if same else '✗'} {role} {gw.cfg.roles[role].model}: Gateway recorded ${r.cost_usd:.8f}, "
            f"platform billed ${billed:.8f} ({r.input_tokens} in / {r.output_tokens} out, {r.latency_s:.2f}s)"
        )
    print(f"Total this run: ${gw.budget.spent:.8f}")


if __name__ == "__main__":
    asyncio.run(main())
