"""Phase 0: call every GET endpoint, save the raw answers, and print a short field summary.
Read-only: it never POSTs. Run it while a practice day is running."""
from __future__ import annotations

import json
import time
from collections import Counter

from hotel.api.client import HotelApi, first_list
from hotel.config import ROOT, Settings


def shape(x, depth=0):
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in x.items()} if depth < 3 else "dict"
    if isinstance(x, list):
        return [shape(x[0], depth + 1)] if x else []
    return type(x).__name__ + (f"={x!r}"[:40] if not isinstance(x, (dict, list)) else "")


async def main() -> None:
    cfg = Settings()
    out = ROOT / "runs" / f"recon-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    api = HotelApi(cfg.base_url, cfg.api_key, out / "api.jsonl", rps=3)
    try:
        for name, call in [("status", api.status()), ("rooms", api.rooms()), ("bookings", api.bookings())]:
            res = await call
            (out / f"{name}.json").write_text(json.dumps(res.body, indent=2))
            print(f"\n=== GET /{name}  HTTP {res.status}  hotel_time={res.hotel_time!r}")
            items = first_list(res.body)
            print(json.dumps(shape(res.body if not items else {"<list item>": items[0], "count": len(items)}), indent=1)[:1500])
            if name == "bookings":
                print("status values:", Counter(str(i.get("status")) for i in items if isinstance(i, dict)))
                print("room_type values:", Counter(str(i.get("room_type")) for i in items if isinstance(i, dict)))
                print("comments:", [i.get("comment") for i in items if isinstance(i, dict) and i.get("comment")][:15])
        after, all_events = 0, []
        for _ in range(40):
            res = await api.events(after)
            evs = first_list(res.body, "events")
            all_events += evs
            nxt = res.body.get("next") if isinstance(res.body, dict) else None
            print(f"GET /events?after={after}: {len(evs)} events, next={nxt!r}, keys={list(res.body.keys()) if isinstance(res.body, dict) else type(res.body)}")
            if not evs or nxt is None or nxt == after:
                break
            after = nxt
        (out / "events.json").write_text(json.dumps(all_events, indent=2))
        by_type = {}
        for e in all_events:
            by_type.setdefault(e.get("type"), e)
        print("\n=== one example of each event type")
        for t, e in by_type.items():
            print(t, json.dumps(e)[:400])
        print(f"\nSaved everything in {out}")
    finally:
        await api.close()
