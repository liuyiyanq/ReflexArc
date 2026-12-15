"""Trajectory Writer: appends episodes to JSONL and content-addresses screenshots so duplicates are stored once."""

import hashlib
import os
import threading
from collections.abc import Iterator
from pathlib import Path

from reflexarc.data.schema import Episode

EPISODES_FILE = "episodes.jsonl"
SCREENSHOT_DIR = "screenshots"


class TrajectoryWriter:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._episodes = root / EPISODES_FILE
        self._screenshots = root / SCREENSHOT_DIR
        self._screenshots.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def put_screenshot(self, png: bytes) -> str:
        """Store a screenshot and return its SHA-256 digest; skip writing if already present."""
        digest = hashlib.sha256(png).hexdigest()
        path = screenshot_path(self._root, digest)
        if path.exists():
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write to a temp file first and rename atomically to avoid partial images on concurrent writes or crashes
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(png)
        tmp.replace(path)
        return digest

    def write(self, episode: Episode) -> None:
        line = episode.model_dump_json() + "\n"
        with self._lock, self._episodes.open("a", encoding="utf-8") as f:
            f.write(line)


def screenshot_path(root: Path, digest: str) -> Path:
    return root / SCREENSHOT_DIR / digest[:2] / f"{digest}.png"


def read_episodes(root: Path) -> Iterator[Episode]:
    with (root / EPISODES_FILE).open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield Episode.model_validate_json(line)
