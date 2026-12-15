"""Load rollout-relevant fields from task definitions (apps/<app>/tasks/*.yaml); full validation is handled by envd."""

from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class TaskSpec:
    id: str
    app: str
    fixture: str
    instruction: str
    max_turns: int
    tags: tuple[str, ...] = ()


def load_tasks(apps_dir: Path = ROOT / "apps") -> dict[str, TaskSpec]:
    tasks: dict[str, TaskSpec] = {}
    for f in sorted(apps_dir.glob("*/tasks/*.yaml")):
        for t in yaml.safe_load(f.read_text()) or []:
            tasks[t["id"]] = TaskSpec(
                id=t["id"],
                app=t["app"],
                fixture=t["fixture"],
                instruction=t["instruction"],
                max_turns=t["max_turns"],
                tags=tuple(t.get("tags", [])),
            )
    return tasks
