"""A small per-server cache of serialized, completed-run responses."""

import threading
from collections import OrderedDict
from collections.abc import Callable

from ez_bench.storage import BenchStore


class CompletedCache:
    def __init__(self, store: BenchStore, max_bytes: int = 24 * 1024 * 1024):
        self.store = store
        self.max_bytes = max_bytes
        self._items: OrderedDict[tuple, bytes] = OrderedDict()
        self._lock = threading.Lock()
        self._size = 0

    def render(self, run_ids: list[str], options: tuple, render: Callable[[], bytes]) -> bytes:
        revision = self.store.completed_revision(run_ids)
        if revision is None:
            return render()
        key = (revision, tuple(run_ids), options)
        with self._lock:
            if key in self._items:
                self._items.move_to_end(key)
                return self._items[key]
        data = render()
        if len(data) <= self.max_bytes and self.store.completed_revision(run_ids) == revision:
            with self._lock:
                if key not in self._items:
                    self._items[key] = data
                    self._size += len(data)
                    while self._size > self.max_bytes or len(self._items) > 64:
                        self._size -= len(self._items.popitem(last=False)[1])
        return data
