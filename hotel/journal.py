"""Plain-English decision log: one line per decision, with the reason.

Written to runs/<id>/decisions.jsonl and shown on the dashboard. This is what you read
to explain the run on camera.
"""
from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path

from rich.console import Console

from .domain.clock import fmt

LEVEL_STYLE = {"info": "white", "action": "green", "warn": "yellow", "alert": "bold red", "llm": "cyan"}


class Journal:
    def __init__(self, path: Path, echo: bool = True):
        self._f = open(path, "a", buffering=1)
        self.recent: deque[tuple[str, str, str]] = deque(maxlen=200)
        self.alerts: deque[tuple[str, str]] = deque(maxlen=20)
        self.echo = echo
        self.console = Console(highlight=False)
        self.now = lambda: None   # replaced by the orchestrator with the hotel clock

    def log(self, text: str, level: str = "info", **data) -> None:
        ht = self.now()
        stamp = fmt(ht) if ht is not None else "--:--"
        self._f.write(json.dumps({"t": round(time.time(), 3), "hotel_time": stamp, "level": level,
                                  "text": text, **data}, default=str) + "\n")
        self.recent.append((stamp, level, text))
        if level == "alert":
            self.alerts.append((stamp, text))
            print("\a", end="", flush=True)           # terminal bell
        if self.echo:
            self.console.print(f"[dim]{stamp}[/dim] [{LEVEL_STYLE.get(level, 'white')}]{text}[/]")

    def action(self, text: str, **data) -> None:
        self.log(text, "action", **data)

    def warn(self, text: str, **data) -> None:
        self.log(text, "warn", **data)

    def alert(self, text: str, **data) -> None:
        self.log(text, "alert", **data)
