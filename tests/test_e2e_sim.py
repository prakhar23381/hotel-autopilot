"""Run a whole (fast) simulated day through the real orchestrator. Takes about a minute.
Skip with: pytest -m 'not slow'"""
import asyncio
import os

import httpx
import pytest

from hotel.config import Settings
from hotel.orchestrator import Orchestrator
from sim.simulator import Sim, make_app


@pytest.mark.slow
async def test_full_day_in_simulator(tmp_path):
    os.environ["HOTEL_API_KEY"] = "test"
    sim = Sim(seed=3, speed=15.0)
    app = make_app(sim)
    cfg = Settings("practice", overrides={"llm.enabled": False, "base_url": "http://sim/api/hotel/v1",
                                          "timing.notice_veto_window_s": 0, "operator.console_port": 0})
    orch = Orchestrator(cfg, tmp_path / "run", dashboard=False, transport=httpx.ASGITransport(app=app))
    orch.journal.echo = False
    sim.t0 = __import__("time").monotonic()
    await asyncio.wait_for(orch.run(), timeout=120)
    card = sim.scorecard()
    print({k: card[k] for k in ("total", "rooms", "comments", "cleaning", "messages", "notice")})
    assert card["notice"] == 25
    assert card["unjustified_moves"] == 0
    assert card["rate_limited"] == 0
    assert card["messages"] >= 18
    assert card["cleaning"] >= 8
    assert card["total"] >= 80
