"""Thin wrapper for asking Claude for structured answers: timeout, cache, never raises.

Two ways to reach Claude (llm.backend in settings.yaml):
- "api":        the Anthropic API via the SDK. Needs ANTHROPIC_API_KEY (or `ant auth login`). Billed per use.
- "claude_cli": the Claude Code command line (`claude -p`), which runs on your Claude subscription login
                (Pro/Max). No API key needed; each call takes ~3-5 s and counts toward the plan's usage limits.
- "auto":       "api" if ANTHROPIC_API_KEY is set, otherwise "claude_cli" if `claude` is installed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import tempfile
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def pick_backend(wanted: str) -> str | None:
    wanted = (wanted or "auto").lower()
    if wanted == "auto":
        if os.environ.get("ANTHROPIC_API_KEY", "").strip():
            return "api"
        return "claude_cli" if shutil.which("claude") else "api"
    return wanted


class LLM:
    def __init__(self, model: str, enabled: bool, timeout_s: float, store=None, journal=None,
                 backend: str = "auto", cli_concurrency: int = 3):
        self.model = model
        self.enabled = enabled
        self.timeout_s = timeout_s
        self.store = store
        self.journal = journal
        self.calls = 0
        self.failures = 0
        self.backend = pick_backend(backend) if enabled else None
        self._client = None
        self._cli = shutil.which("claude")
        # Two lanes, so a backlog of booking comments never delays a guest message or the notice.
        self._sem_bulk = asyncio.Semaphore(max(1, cli_concurrency - 1))
        self._sem_urgent = asyncio.Semaphore(max(1, cli_concurrency))
        self._cwd = tempfile.mkdtemp(prefix="hotel-claude-")   # neutral folder: no project files for the CLI to load
        if not enabled:
            return
        if self.backend == "claude_cli":
            if not self._cli:
                self.enabled = False
                self._warn("`claude` (Claude Code) is not installed; using keyword rules only")
            else:
                self._info("Claude via your Claude Code login (claude -p), model " + model)
        else:
            try:
                import anthropic
                self._client = anthropic.AsyncAnthropic(timeout=timeout_s, max_retries=1)
                self._info("Claude via the Anthropic API, model " + model)
            except Exception as exc:          # no credentials: run on the keyword rules
                self.enabled = False
                self._warn(f"Claude is unavailable ({exc}); using keyword rules only")

    def _warn(self, text: str) -> None:
        if self.journal:
            self.journal.warn(text)

    def _info(self, text: str) -> None:
        if self.journal:
            self.journal.log(text)

    async def structured(self, system: str, user: str, schema: type[T], effort: str = "low",
                         max_tokens: int = 4000, cache_key: str | None = None) -> T | None:
        """Ask Claude for an answer in `schema`. Returns None on any failure (caller falls back)."""
        if not self.enabled:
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
            if self.backend == "claude_cli":
                out = await self._via_cli(system, user, schema, effort, bulk=cache_key == "comment")
            else:
                out = await self._via_api(system, user, schema, effort, max_tokens)
        except Exception as exc:
            self.failures += 1
            self._warn(f"Claude call failed for {schema.__name__}: {type(exc).__name__}: {str(exc)[:160]}")
            return None
        if ck and self.store is not None:
            self.store.cache_put(ck, json.loads(out.model_dump_json()))
        return out

    # -- Anthropic API ----------------------------------------------------------------
    async def _via_api(self, system: str, user: str, schema: type[T], effort: str, max_tokens: int) -> T:
        if self._client is None:
            raise RuntimeError("no API client")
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
        return resp.parsed_output

    # -- Claude Code CLI (subscription login) -------------------------------------------
    async def _via_cli(self, system: str, user: str, schema: type[T], effort: str, bulk: bool = False) -> T:
        args = [self._cli, "-p",
                "--safe-mode",                    # no hooks, plugins, MCP servers or CLAUDE.md; login is kept
                "--tools", "",                    # answer only: no tools
                "--no-session-persistence",
                "--output-format", "json",
                "--model", self.model,
                "--effort", effort,
                "--system-prompt", system,
                "--json-schema", json.dumps(schema.model_json_schema()),
                user]
        env = {k: v for k, v in os.environ.items()
               if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "ANTHROPIC_API_KEY")}
        async with (self._sem_bulk if bulk else self._sem_urgent):
            proc = await asyncio.create_subprocess_exec(
                *args, cwd=self._cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_s + 5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                raise
        if proc.returncode != 0 and not stdout:
            raise RuntimeError(f"claude exited {proc.returncode}: {stderr.decode(errors='replace')[:200]}")
        body = json.loads(stdout.decode())
        if body.get("is_error") or body.get("subtype") != "success":
            raise RuntimeError(f"claude: {body.get('subtype')} {str(body.get('result'))[:160]}")
        data = body.get("structured_output")
        if data is None:                      # older CLIs: the JSON is in `result`
            data = json.loads(body.get("result") or "null")
        return schema.model_validate(data)
