"""Runs actions against the API with guards, a ledger entry for each, and backoff on failure.

Guards (checked right before each POST):
  assign - the guest is not already staying (that would be a move); the room is still free and clean.
  move   - only with a reason; target room free and clean.
  clean  - a fresh /rooms reading shows nobody staying and no cleaner inside.
  reply  - never twice for the same message (ledger), even across restarts.
"""
from __future__ import annotations

import time

from .api.client import HotelApi, first_list
from .journal import Journal
from .planners.assignment import Action
from .state.store import Store
from .state.world import World


class Executor:
    def __init__(self, api: HotelApi, world: World, store: Store, journal: Journal):
        self.api = api
        self.world = world
        self.store = store
        self.journal = journal
        self.paused = False
        self._backoff: dict[str, tuple[int, float]] = {}   # key -> (failures, retry after monotonic)

    def _blocked(self, key: str) -> bool:
        fails, until = self._backoff.get(key, (0, 0.0))
        return time.monotonic() < until

    def _failed(self, key: str) -> None:
        fails, _ = self._backoff.get(key, (0, 0.0))
        fails += 1
        self._backoff[key] = (fails, time.monotonic() + min(8.0, 0.75 * 2 ** (fails - 1)))

    async def refresh_rooms(self, priority: int = 1) -> bool:
        res = await self.api.rooms(priority)
        if res.ok:
            self.world.apply_rooms(first_list(res.body, "rooms"))
        return res.ok

    async def run(self, a: Action, manual: bool = False) -> bool:
        if a.kind == "note":
            self.journal.log(a.reason)
            return True
        if self.paused and not manual:
            return False
        key = a.key or f"{a.kind}:{a.params}"
        if not manual and self._blocked(key):
            return False
        handler = getattr(self, f"_do_{a.kind}", None)
        if handler is None:
            self.journal.warn(f"unknown action {a.kind}")
            return False
        try:
            return await handler(a, key, manual)
        except Exception as exc:     # never let one action kill the loop
            self.journal.alert(f"action {a.kind} crashed: {type(exc).__name__}: {exc}")
            self._failed(key)
            return False

    def _ledger(self, a: Action, key: str, manual: bool) -> int:
        reason = ("[MANUAL] " if manual else "") + a.reason
        return self.store.ledger_start(key, a.kind, a.params, reason, self.world.now())

    # -- assign / move ---------------------------------------------------------
    async def _do_assign(self, a: Action, key: str, manual: bool) -> bool:
        b = self.world.booking(a.params["booking_id"])
        room = int(a.params["room"])
        r = self.world.rooms[room]
        if b and b.in_house and b.room != room:
            self.journal.alert(f"refused: assigning {b.key} would MOVE an in-house guest; use a move with a reason")
            return False
        if not manual and (self.world.room_taken(room) or not r.clean or r.cleaner_inside):
            return False
        row = self._ledger(a, key, manual)
        res = await self.api.assign(a.params["booking_id"], room, urgent=a.priority == 0)
        if res.ok:
            self.store.ledger_finish(row, "ok", res.body)
            if b:
                b.room = room
            if b and b.arrived_at is not None:
                r.occupied_by = b.booking_id
            self.world.touch()
            self.journal.action(("[MANUAL] " if manual else "") + a.reason)
            return True
        if res.uncertain:
            await self.refresh_rooms(0)
            if self.world.rooms[room].occupied_by not in (None, "") and b and b.room == room:
                self.store.ledger_finish(row, "ok", {"verified": True})
                return True
        self.store.ledger_finish(row, "failed", {"status": res.status, "body": res.body, "error": res.error})
        self.journal.warn(f"assign {a.params} failed: {res.error} {res.text()[:150]}")
        self._failed(key)
        return False

    async def _do_move(self, a: Action, key: str, manual: bool) -> bool:
        b = self.world.booking(a.params["booking_id"])
        room = int(a.params["room"])
        r = self.world.rooms[room]
        if not manual and (self.world.room_taken(room) or not r.clean or r.cleaner_inside):
            return False
        old = b.room if b else a.params.get("from")
        row = self._ledger(a, key, manual)
        res = await self.api.assign(a.params["booking_id"], room, urgent=True)
        if res.ok:
            self.store.ledger_finish(row, "ok", res.body)
            if b:
                b.room = room
            r.occupied_by = a.params["booking_id"]
            if old and old in self.world.rooms:
                o = self.world.rooms[old]
                o.occupied_by = None
                o.clean = False
                o.dirty_since = self.world.now()
            self.world.touch()
            self.journal.action(("[MANUAL] " if manual else "") + a.reason)
            return True
        self.store.ledger_finish(row, "failed", {"status": res.status, "body": res.body, "error": res.error})
        self.journal.warn(f"move {a.params} failed: {res.error} {res.text()[:150]}")
        self._failed(key)
        return False

    # -- clean -----------------------------------------------------------------
    async def _do_clean(self, a: Action, key: str, manual: bool) -> bool:
        room = int(a.params["room"])
        # Fresh look first: never send a cleaner where a guest is staying.
        if time.monotonic() - self.world.rooms_snapshot_real > 2.0:
            await self.refresh_rooms(0 if a.priority == 0 else 1)
        r = self.world.rooms[room]
        if self.world.room_taken(room) or r.cleaner_inside or (r.clean and not manual):
            return False
        if not manual and len(self.world.cleaners_busy()) >= self.world.cleaners:
            return False
        row = self._ledger(a, key, manual)
        res = await self.api.clean(room, urgent=a.priority == 0)
        if res.ok:
            self.store.ledger_finish(row, "ok", res.body)
            r.cleaning_sent_at = self.world.now()
            self.world.touch()
            self.journal.action(("[MANUAL] " if manual else "") + a.reason)
            return True
        self.store.ledger_finish(row, "failed", {"status": res.status, "body": res.body, "error": res.error})
        self.journal.warn(f"clean {room} failed: {res.error} {res.text()[:150]}")
        self._failed(key)
        return False

    # -- repair ----------------------------------------------------------------
    async def _do_repair(self, a: Action, key: str, manual: bool) -> bool:
        room = int(a.params["room"])
        r = self.world.rooms[room]
        if not manual and len(self.world.repairs_busy()) >= self.world.repair_staff:
            return False
        row = self._ledger(a, key, manual)
        res = await self.api.repair(room, urgent=a.priority == 0)
        if res.ok:
            self.store.ledger_finish(row, "ok", res.body)
            r.repair_sent_at = self.world.now()
            self.world.repair_queue = [j for j in self.world.repair_queue if j.room != room]
            self.world.touch()
            self.journal.action(("[MANUAL] " if manual else "") + a.reason)
            return True
        self.store.ledger_finish(row, "failed", {"status": res.status, "body": res.body, "error": res.error})
        self.journal.warn(f"repair {room} failed: {res.error} {res.text()[:150]}")
        self._failed(key)
        return False

    # -- reply -----------------------------------------------------------------
    async def _do_reply(self, a: Action, key: str, manual: bool) -> bool:
        p = a.params
        m = self.world.messages.get(str(p["message_id"]))
        if self.store.ledger_has(key, ("ok",)):
            if m:
                m.replied = True
            return True
        row = self._ledger(a, key, manual)
        res = await self.api.reply(p["message_id"], p["text"], p["topics"], p["escalate"], urgent=a.priority == 0)
        text = (res.text() or "").lower()
        if not res.ok and res.uncertain:
            # No answer: try once more. If the first one did land, the server says 'already replied'.
            res = await self.api.reply(p["message_id"], p["text"], p["topics"], p["escalate"], urgent=True)
            text = (res.text() or "").lower()
        if res.ok or "already" in text:
            self.store.ledger_finish(row, "ok", res.body)
            if m:
                m.replied = True
            self.world.touch()
            self.journal.action(("[MANUAL] " if manual else "") + a.reason)
            return True
        self.store.ledger_finish(row, "uncertain" if res.uncertain else "failed",
                                 {"status": res.status, "body": res.body, "error": res.error})
        self.journal.warn(f"reply {p['message_id']} failed: {res.error} {res.text()[:150]}")
        self._failed(key)
        return False
