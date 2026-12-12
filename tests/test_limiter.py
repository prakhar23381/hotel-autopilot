import asyncio
import time

from hotel.api.limiter import PriorityRateLimiter


async def test_never_more_than_rps_per_second():
    lim = PriorityRateLimiter(5)
    stamps = []

    async def go():
        await lim.acquire(3)
        stamps.append(time.monotonic())

    await asyncio.gather(*[go() for _ in range(12)])
    for i in range(len(stamps)):
        in_window = [s for s in stamps if 0 <= s - stamps[i] < 1.0]
        assert len(in_window) <= 5


async def test_urgent_requests_jump_the_queue():
    lim = PriorityRateLimiter(4)
    order = []

    async def go(name, prio):
        await lim.acquire(prio)
        order.append(name)

    tasks = [asyncio.create_task(go(f"read{i}", 3)) for i in range(6)]
    await asyncio.sleep(0.01)
    tasks.append(asyncio.create_task(go("assign", 0)))
    await asyncio.gather(*tasks)
    assert order.index("assign") <= 2
