"""Validate all task YAML files against apps/task.schema.json to keep the schema aligned with real tasks."""

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "apps" / "task.schema.json").read_text())
TASK_FILES = sorted(ROOT.glob("apps/*/tasks/*.yaml"))


def test_schema_is_valid() -> None:
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("path", TASK_FILES, ids=lambda p: f"{p.parent.parent.name}/{p.name}")
def test_task_file_matches_schema(path: Path) -> None:
    errors = list(Draft202012Validator(SCHEMA).iter_errors(yaml.safe_load(path.read_text())))
    assert not errors, "\n".join(f"{list(e.absolute_path)}: {e.message}" for e in errors)


def test_task_ids_unique() -> None:
    ids = [t["id"] for p in TASK_FILES for t in yaml.safe_load(p.read_text())]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "sql", "query": "DELETE FROM orders", "expect": 1},
        {"type": "sql", "query": "SELECT 1"},
        {"type": "redis", "key": "k", "expect": "1", "pattern": "x"},
        {"type": "magic"},
    ],
)
def test_schema_rejects_bad_checks(bad: dict) -> None:
    task = {"id": "shop.x.y", "app": "a", "fixture": "tpl_a", "instruction": "x", "max_turns": 1, "checks": [bad]}
    assert list(Draft202012Validator(SCHEMA).iter_errors([task]))
