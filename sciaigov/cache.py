"""Lightweight thread-safe in-memory LRU/TTL cache with zero third-party dependencies."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")


class TTLMemoryCache(Generic[K, V]):
    """Bounded LRU cache with per-entry monotonic TTL expiration."""

    def __init__(self, maxsize: int = 512, ttl: float = 45.0) -> None:
        self.maxsize = maxsize
        self.ttl = ttl
        self._lock = threading.RLock()
        self._data: OrderedDict[K, tuple[float, V]] = OrderedDict()

    def get(self, key: K, default: V | None = None) -> V | None:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return default
            expires_at, val = entry
            if expires_at <= now:
                del self._data[key]
                return default
            self._data.move_to_end(key)
            return val

    def set(self, key: K, value: V, ttl: float | None = None) -> None:
        expires_at = time.monotonic() + (self.ttl if ttl is None else ttl)
        with self._lock:
            self._data[key] = (expires_at, value)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def delete(self, key: K) -> None:
        with self._lock:
            self._data.pop(key, None)

    def delete_prefix(self, prefix: str) -> None:
        with self._lock:
            keys = [k for k in self._data if isinstance(k, str) and k.startswith(prefix)]
            for k in keys:
                del self._data[k]

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __contains__(self, key: K) -> bool:
        return self.get(key) is not None

    def __len__(self) -> int:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, (exp, _) in self._data.items() if exp <= now]
            for k in expired:
                del self._data[k]
            return len(self._data)
