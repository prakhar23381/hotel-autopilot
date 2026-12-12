"""Thin wrapper over the Anthropic SDK: structured output, timeout, cache, never raises."""
from __future__ import annotations

import asyncio
import hashlib
import json
from typing import TypeVar

import anthropic
from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLM:
    def __init__(self, model: str, enabled: bool, timeout_s: float, store=None, journal=None):
        self.model = model
        self.enabled = enabled
        self.timeout_s = timeout_s
        self.store = store
        self.journal = journal
        self.calls = 0
        self.failures = 0
        self._client: anthropic.AsyncAnthropic | None = None
        if enabled:
            try:
                self._client = anthropic.AsyncAnthropic(timeout=timeout_s, max_retries=1)
            except Exception as exc:          # no credentials: run on the keyword rules
                self.enabled = False
                if journal:
                    journal.warn(f"Claude is unavailable ({exc}); using keyword rules only")

    async def structured(self, system: str, user: str, schema: type[T], effort: str = "low",
                         max_tokens: int = 4000, cache_key: str | None = None) -> T | None:
        """Ask Claude for an answer in `schema`. Returns None on any failure (caller falls back)."""
        if not self.enabled or self._client is None:
            return None
        ck = None
        if cache_key and self.store is not None:
            ck = schema.__name__ + ":" + hashlib.sha256((system + "\n" + user).encode()).hexdigest()[:32]
            hit = self.store.cache_get(ck)
            if hit is not None:
                try:
                    return schema.model_validate(hit)
                except Exception:
                    pass
        self.calls += 1
        try:
            resp = await asyncio.wait_for(
                self._client.messages.parse(
                    model=self.model,
                    max_tokens=max_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    output_format=schema,
                    output_config={"effort": effort},
                ),
                timeout=self.timeout_s + 5,
            )
            if resp.stop_reason == "refusal" or resp.parsed_output is None:
                raise ValueError(f"no usable answer (stop_reason={resp.stop_reason})")
            out = resp.parsed_output
        except Exception as exc:
            self.failures += 1
            if self.journal:
                self.journal.warn(f"Claude call failed for {schema.__name__}: {type(exc).__name__}: {str(exc)[:160]}")
            return None
        if ck and self.store is not None:
            self.store.cache_put(ck, json.loads(out.model_dump_json()))
        return out
