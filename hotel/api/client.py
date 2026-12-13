"""The one gateway to the hotel API: rate limit, timeouts, careful retries, full logging.

GETs are retried on timeouts, 429 and 5xx. POSTs are NEVER retried blindly: the caller
gets an 'uncertain' result and checks the hotel's state before trying again.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from .limiter import PriorityRateLimiter

P_URGENT, P_WRITE, P_EVENTS, P_READ = 0, 1, 2, 3


@dataclass
class ApiResult:
    ok: bool
    status: int | None                 # HTTP status, None when no answer came back
    body: Any = None
    error: str | None = None
    uncertain: bool = False            # a write may or may not have happened
    latency_ms: float = 0.0
    hotel_time: Any = None

    def text(self) -> str:
        return json.dumps(self.body)[:300] if self.body is not None else (self.error or "")


@dataclass
class ApiStats:
    calls: int = 0
    errors: int = 0
    rate_limited: int = 0
    consecutive_failures: int = 0
    last_error: str | None = None
    by_path: dict[str, int] = field(default_factory=dict)


def first_list(body: Any, *preferred: str) -> list:
    """Answers may be a bare list or {'rooms': [...]}: find the list either way."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for key in preferred:
            if isinstance(body.get(key), list):
                return body[key]
        for value in body.values():
            if isinstance(value, list):
                return value
    return []


class HotelApi:
    def __init__(self, base_url: str, api_key: str, log_path: Path, rps: float = 4.0,
                 timeout_s: float = 10.0, on_hotel_time: Callable[[Any], None] | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.limiter = PriorityRateLimiter(rps)
        self.stats = ApiStats()
        self.on_hotel_time = on_hotel_time
        self._log = open(log_path, "a", buffering=1)
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            transport=transport,
        )

    async def close(self) -> None:
        await self._http.aclose()
        self._log.close()

    # -- low level ---------------------------------------------------------
    async def _once(self, method: str, path: str, priority: int, params=None, body=None) -> ApiResult:
        await self.limiter.acquire(priority)
        t0 = time.monotonic()
        self.stats.calls += 1
        self.stats.by_path[path] = self.stats.by_path.get(path, 0) + 1
        try:
            resp = await self._http.request(method, path, params=params, json=body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            res = ApiResult(False, None, error=f"{type(exc).__name__}: {exc}", uncertain=(method == "POST"))
        else:
            try:
                payload = resp.json()
            except ValueError:
                payload = resp.text
            ht = payload.get("hotel_time") if isinstance(payload, dict) else None
            if ht is not None and self.on_hotel_time:
                self.on_hotel_time(ht)
            res = ApiResult(200 <= resp.status_code < 300, resp.status_code, payload, hotel_time=ht,
                            uncertain=(method == "POST" and resp.status_code >= 500))
            if not res.ok:
                res.error = f"HTTP {resp.status_code}"
            if resp.status_code == 429:
                self.stats.rate_limited += 1
                retry_after = resp.headers.get("Retry-After")
                try:
                    pause = float(retry_after) if retry_after else 1.0
                except ValueError:
                    pause = 1.0
                self.limiter.paused_until = time.monotonic() + min(pause, 5.0)
        res.latency_ms = (time.monotonic() - t0) * 1000
        if res.ok:
            self.stats.consecutive_failures = 0
        else:
            self.stats.errors += 1
            self.stats.consecutive_failures += 1
            self.stats.last_error = f"{method} {path}: {res.error} {res.text()[:120]}"
            if self.stats.consecutive_failures >= 5:          # circuit breaker: back off
                self.limiter.paused_until = max(self.limiter.paused_until, time.monotonic() + 2.0)
        self._write_log(method, path, params, body, res)
        return res

    def _write_log(self, method, path, params, body, res: ApiResult) -> None:
        self._log.write(json.dumps({
            "t": round(time.time(), 3), "hotel_time": res.hotel_time, "method": method, "path": path,
            "params": params, "request": body, "status": res.status, "ok": res.ok,
            "latency_ms": round(res.latency_ms), "error": res.error, "response": res.body,
        }, default=str) + "\n")

    async def get(self, path: str, priority: int = P_READ, params=None, tries: int = 4) -> ApiResult:
        res = ApiResult(False, None, error="not tried")
        for attempt in range(tries):
            res = await self._once("GET", path, priority, params=params)
            retryable = res.status is None or res.status == 429 or (res.status or 0) >= 500
            if res.ok or not retryable:
                return res
            await asyncio.sleep(min(4.0, 0.4 * 2 ** attempt) + random.uniform(0, 0.3))
        return res

    async def post(self, path: str, body: dict, priority: int = P_WRITE) -> ApiResult:
        res = await self._once("POST", path, priority, body=body)
        if res.status == 429:      # the request was refused, not processed: safe to try again
            await asyncio.sleep(1.0)
            res = await self._once("POST", path, priority, body=body)
        return res

    # -- endpoints -----------------------------------------------------------
    async def status(self) -> ApiResult:
        return await self.get("/status")

    async def rooms(self, priority: int = P_READ) -> ApiResult:
        return await self.get("/rooms", priority)

    async def bookings(self, page: int | None = None) -> ApiResult:
        return await self.get("/bookings", params={"page": page} if page and page > 1 else None)

    async def events(self, after: int) -> ApiResult:
        return await self.get("/events", P_EVENTS, params={"after": after})

    async def assign(self, booking_id: str, room: int, urgent: bool = True) -> ApiResult:
        return await self.post("/assign", {"booking_id": booking_id, "room": room}, P_URGENT if urgent else P_WRITE)

    async def clean(self, room: int, urgent: bool = False) -> ApiResult:
        return await self.post("/clean", {"room": room}, P_URGENT if urgent else P_WRITE)

    async def repair(self, room: int, urgent: bool = False) -> ApiResult:
        return await self.post("/repair", {"room": room}, P_URGENT if urgent else P_WRITE)

    async def reply(self, message_id: str, text: str, topics: list[str], escalate: bool, urgent: bool = False) -> ApiResult:
        return await self.post("/reply", {"message_id": message_id, "text": text, "topics": topics,
                                          "escalate": escalate}, P_URGENT if urgent else P_WRITE)
