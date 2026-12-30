"""Record ids that are unique across servers and devices without asking any of them."""
from __future__ import annotations

import secrets
import threading
import time

_EPOCH_MS = 1_735_689_600_000  # 2025-01-01 UTC
_RANDOM_BITS = 11
_MIN_ELAPSED = 1 << 20  # keeps ids above the 1, 2, 3... of older data even if the clock is wrong


class IdSource:
    """Milliseconds since 2025 followed by random bits.

    Ids grow with time, so sorting by id is sorting by age, and they fit into a JavaScript number.
    """

    def __init__(self) -> None:
        self._last = 0
        self._lock = threading.Lock()

    def __call__(self) -> int:
        elapsed = max(int(time.time() * 1000) - _EPOCH_MS, _MIN_ELAPSED)
        candidate = elapsed << _RANDOM_BITS | secrets.randbits(_RANDOM_BITS)
        with self._lock:
            self._last = max(candidate, self._last + 1)
            return self._last


new_id = IdSource()
