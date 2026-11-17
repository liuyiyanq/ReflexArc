"""Trajectory Writer：轨迹写 JSONL，截图按内容哈希存放，相同截图只存一份。"""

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
        """存一张截图，返回它的 sha256；已存在时不重复写入。"""
        digest = hashlib.sha256(png).hexdigest()
        path = screenshot_path(self._root, digest)
        if path.exists():
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再改名，避免并发写入或中途崩溃留下半张图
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
