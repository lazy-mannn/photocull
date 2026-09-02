"""RAM-budgeted LRU cache for decoded full-resolution image arrays.

Full-res decodes are large (hundreds of MB each for modern sensors), so this
tracks actual bytes rather than item count, and evicts least-recently-used
entries once the configured budget is exceeded.
"""
from __future__ import annotations

from collections import OrderedDict
from threading import Lock
from typing import Any


class ByteBudgetLRUCache:
    def __init__(self, max_bytes: int):
        self.max_bytes = max_bytes
        self._store: OrderedDict[str, tuple[Any, int]] = OrderedDict()
        self._current_bytes = 0
        self._lock = Lock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            if key not in self._store:
                return None
            self._store.move_to_end(key)
            value, _size = self._store[key]
            return value

    def put(self, key: str, value: Any, size_bytes: int) -> None:
        with self._lock:
            if key in self._store:
                _old_value, old_size = self._store.pop(key)
                self._current_bytes -= old_size

            self._store[key] = (value, size_bytes)
            self._current_bytes += size_bytes

            while self._current_bytes > self.max_bytes and self._store:
                _evicted_key, (_evicted_value, evicted_size) = self._store.popitem(last=False)
                self._current_bytes -= evicted_size

    def discard(self, key: str) -> None:
        """Drop one entry, for when the file behind it changed on disk.

        Distinct from `clear()`: writing an EXIF orientation invalidates the
        four frames it touched, not the whole shoot, and throwing away a
        warm cache of 40 decodes to correct 4 of them is a several-second
        stall for no reason.
        """
        with self._lock:
            entry = self._store.pop(key, None)
            if entry is not None:
                self._current_bytes -= entry[1]

    def clear(self) -> None:
        """Drop everything. Used when a settings change makes the cached
        work wrong rather than merely old — a new clipping threshold means
        every cached measurement was taken against the previous one."""
        with self._lock:
            self._store.clear()
            self._current_bytes = 0

    @property
    def current_bytes(self) -> int:
        return self._current_bytes

    def __contains__(self, key: str) -> bool:
        return key in self._store
