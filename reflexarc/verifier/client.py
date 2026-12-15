"""HTTP client for the Verifier service implementing the Agent Loop Verifier protocol
(server in reflexarc/verifier/server.py).
"""

import asyncio
import base64
import json
import urllib.request

from reflexarc.data.schema import VerifierOutput
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult


class HttpVerifier:
    def __init__(self, url: str, timeout_s: float = 60.0) -> None:
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s

    def health(self) -> dict:
        with urllib.request.urlopen(f"{self.url}/health", timeout=self.timeout_s) as r:
            return json.loads(r.read())

    async def score(
        self, instruction: str, subgoal: str, before: pb.Observation, after: pb.Observation, result: ExecResult
    ) -> VerifierOutput:
        body = {
            "instruction": instruction,
            "subgoal": subgoal,
            "status": result.status,
            "message": result.message,
            "before": base64.b64encode(before.screenshot).decode(),
            "after": base64.b64encode(after.screenshot).decode(),
        }
        out = await asyncio.to_thread(self._post, body)
        return VerifierOutput(p_done=out["p_done"])

    def _post(self, body: dict) -> dict:
        req = urllib.request.Request(
            f"{self.url}/score", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
            return json.loads(r.read())
