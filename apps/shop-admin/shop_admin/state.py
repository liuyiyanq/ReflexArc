"""进程内状态：冻结时间、随机数和缓存，都由 /__reset 设定。"""

import random
from datetime import datetime
from typing import Any


class AppState:
    def __init__(self) -> None:
        self.frozen_now: datetime | None = None
        self.rng = random.Random(0)
        self.cache: dict[str, Any] = {}

    def now(self) -> datetime:
        """冻结时间设定后，所有写入和展示都用它，保证同一 seed 下页面一致。"""
        if self.frozen_now is not None:
            return self.frozen_now
        return datetime.now().replace(microsecond=0)

    def reset(self, seed: int, now: datetime | None) -> None:
        self.frozen_now = now
        self.rng = random.Random(seed)
        self.cache.clear()
