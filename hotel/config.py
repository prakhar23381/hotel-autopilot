"""Settings: config/settings.yaml + .env, with the practice/final mode merged in."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "config" / "settings.yaml"


class Settings:
    """Dot-access view of the YAML. Re-reads the file when it changes (hot reload)."""

    def __init__(self, mode: str = "practice", path: Path = SETTINGS_PATH, overrides: dict | None = None):
        load_dotenv(ROOT / ".env")
        self.mode = mode
        self.path = path
        self._mtime = 0.0
        self._data: dict[str, Any] = {}
        self._overrides: dict[str, Any] = dict(overrides or {})
        self.reload()

    # -- loading ---------------------------------------------------------
    def reload(self) -> bool:
        """Re-read the YAML if it changed. Returns True when it did."""
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return False
        if mtime == self._mtime:
            return False
        raw = yaml.safe_load(self.path.read_text()) or {}
        data = {k: v for k, v in raw.items() if k != "modes"}
        data["timing"] = dict((raw.get("modes") or {}).get(self.mode, {}))
        self._data = data
        self._mtime = mtime
        for dotted, value in self._overrides.items():
            self._set(dotted, value)
        return True

    def set(self, dotted: str, value: Any) -> None:
        """Change a value at run time (console). Survives reloads."""
        self._overrides[dotted] = value
        self._set(dotted, value)

    def _set(self, dotted: str, value: Any) -> None:
        node = self._data
        parts = dotted.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self._data
        for p in dotted.split("."):
            if not isinstance(node, dict) or p not in node:
                return default
            node = node[p]
        return node

    # -- shortcuts -------------------------------------------------------
    def rule(self, name: str, default: Any = None) -> Any:
        return self.get(f"rules.{name}", default)

    def timing(self, name: str, default: Any = None) -> Any:
        return self.get(f"timing.{name}", default)

    @property
    def base_url(self) -> str:
        return os.environ.get("HOTEL_BASE_URL") or self.get("base_url")

    @property
    def api_key(self) -> str:
        key = os.environ.get("HOTEL_API_KEY", "").strip()
        if not key:
            raise SystemExit("HOTEL_API_KEY is not set. Put it in .env (see .env.example).")
        return key
