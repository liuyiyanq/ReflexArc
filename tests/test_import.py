import importlib

import pytest

SUBPACKAGES = ["executors", "planner", "verifier", "rollout", "rl", "data", "eval"]


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_importable(name: str) -> None:
    importlib.import_module(f"reflexarc.{name}")
