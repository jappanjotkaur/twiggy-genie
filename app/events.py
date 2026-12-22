"""In-process pub/sub so order-status changes can be pushed to the browser over SSE."""

import asyncio
import threading
from collections import defaultdict
from typing import Any


class EventBus:
    def __init__(self) -> None:
        self._subs: dict[int, set[asyncio.Queue]] = defaultdict(set)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, user_id: int) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        with self._lock:
            self._subs[user_id].add(q)
        return q

    def unsubscribe(self, user_id: int, q: asyncio.Queue) -> None:
        with self._lock:
            self._subs[user_id].discard(q)

    def publish(self, user_id: int, event: dict[str, Any]) -> None:
        """Safe to call from worker threads as well as the event loop."""
        with self._lock:
            queues = list(self._subs.get(user_id, ()))
        if not queues or self._loop is None:
            return
        for q in queues:
            self._loop.call_soon_threadsafe(_put_nowait, q, event)


def _put_nowait(q: asyncio.Queue, event: dict[str, Any]) -> None:
    if not q.full():
        q.put_nowait(event)


bus = EventBus()
