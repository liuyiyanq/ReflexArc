import asyncio
import threading
from http.server import ThreadingHTTPServer

import pytest

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult
from reflexarc.verifier.client import HttpVerifier


def test_client_server_roundtrip() -> None:
    pytest.importorskip("torch")
    from reflexarc.verifier.server import make_handler

    class FakeScorer:
        def __init__(self) -> None:
            self.reqs: list[dict] = []

        def score(self, req: dict) -> dict:
            self.reqs.append(req)
            return {"p_done": 0.73, "logit": 1.2}

        def health(self) -> dict:
            return {"model_dir": "runs/verifier-v1"}

    scorer = FakeScorer()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(scorer))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        v = HttpVerifier(f"http://127.0.0.1:{server.server_address[1]}")
        assert v.health() == {"model_dir": "runs/verifier-v1"}
        out = asyncio.run(
            v.score(
                "Change priority",
                "Set to Low",
                pb.Observation(screenshot=b"before"),
                pb.Observation(screenshot=b"after"),
                ExecResult(status="claimed_done", message="Changed to Low"),
            )
        )
    finally:
        server.shutdown()
    assert out.p_done == pytest.approx(0.73)
    req = scorer.reqs[0]
    assert (req["instruction"], req["subgoal"], req["status"], req["message"]) == (
        "Change priority",
        "Set to Low",
        "claimed_done",
        "Changed to Low",
    )
    assert (req["before"], req["after"]) == ("YmVmb3Jl", "YWZ0ZXI=")
