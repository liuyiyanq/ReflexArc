"""In-process state: frozen clock, RNG, and cache, all configured via /__reset."""

import random
from datetime import datetime
from typing import Any


class AppState:
    def __init__(self) -> None:
        self.frozen_now: datetime | None = None
        self.rng = random.Random(0)
        self.cache: dict[str, Any] = {}

    def now(self) -> datetime:
        """When frozen_now is set, all writes and displays use it for deterministic rendering per seed."""
        if self.frozen_now is not None:
            return self.frozen_now
        return datetime.now().replace(microsecond=0)

    def reset(self, seed: int, now: datetime | None) -> None:
        self.frozen_now = now
        self.rng = random.Random(seed)
        self.cache.clear()
