"""A priority rate limiter: at most `rps` requests per second, most urgent first.

Priorities: 0 = a waiting guest or a safety reply, 1 = other writes, 2 = event polling, 3 = other reads.
"""
from __future__ import annotations

import asyncio
import heapq
import itertools
import time
from collections import deque


class PriorityRateLimiter:
    def __init__(self, rps: float, window_s: float = 1.0):
        self.rps = rps
        self.window_s = window_s
        self._sent: deque[float] = deque()
        self._heap: list[tuple[int, int, asyncio.Future]] = []
        self._seq = itertools.count()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self.paused_until = 0.0          # set by the client when the server says slow down

    def set_rps(self, rps: float) -> None:
        self.rps = max(0.2, float(rps))

    async def acquire(self, priority: int) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run())
        fut = asyncio.get_running_loop().create_future()
        heapq.heappush(self._heap, (priority, next(self._seq), fut))
        self._wake.set()
        await fut

    async def _run(self) -> None:
        while True:
            while not self._heap:
                self._wake.clear()
                await self._wake.wait()
            now = time.monotonic()
            if now < self.paused_until:
                await asyncio.sleep(self.paused_until - now)
                continue
            while self._sent and now - self._sent[0] >= self.window_s:
                self._sent.popleft()
            limit = max(1, int(self.rps * self.window_s))
            if len(self._sent) >= limit:
                await asyncio.sleep(self.window_s - (now - self._sent[0]) + 0.01)
                continue
            # Also space requests evenly so bursts never hit the server's own window edges.
            if self._sent and now - self._sent[-1] < 1.0 / self.rps:
                await asyncio.sleep(1.0 / self.rps - (now - self._sent[-1]))
                continue
            _, _, fut = heapq.heappop(self._heap)
            if fut.cancelled():
                continue
            self._sent.append(time.monotonic())
            fut.set_result(None)
