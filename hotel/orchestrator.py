"""The main loop: poll the hotel, keep the world model current, plan, act.

Concurrent tasks:
  events   - GET /events, apply each new event once, in order (the source of what happened)
  rooms    - GET /rooms every few seconds (the source of room state now)
  bookings - GET /bookings once per hotel hour (fills gaps only)
  status   - GET /status, stops when the day is over
  planner  - runs on every change: assign, follow up messages, notice moves, repairs, replies, cleaning
  LLM jobs - comments, messages and the notice, in the background; never block the planner
  console  - local operator commands (127.0.0.1)
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from .api.client import HotelApi, first_list
from .config import Settings
from .domain.clock import HotelClock, fmt, to_minutes
from .domain.constraints import rule_parse
from .executor import Executor
from .journal import Journal
from .llm.client import LLM
from .llm.services import fallback_triage, interpret_notice, parse_comment, triage_message
from .planners.assignment import Action, hard_ok, plan_assignments, plan_relocation
from .planners.housekeeping import plan_cleaning
from .planners.notice import NoticeRunner
from .planners.service import plan_message_followups, plan_repairs
from .state.store import Store
from .state.world import Booking, Message, Notice, World, event_seq


def is_finished(body) -> bool:
    if not isinstance(body, dict):
        return False
    for k in ("finished", "day_finished", "is_finished", "day_over", "over", "ended", "done", "complete"):
        if body.get(k) is True:
            return True
    s = str(body.get("status", body.get("state", ""))).lower()
    return s in ("finished", "ended", "over", "complete", "completed", "done", "closed", "day_over")


class Orchestrator:
    def __init__(self, cfg: Settings, run_dir: Path, dashboard: bool = True, transport=None):
        self.cfg = cfg
        self.run_dir = run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        self.journal = Journal(run_dir / "decisions.jsonl", echo=not dashboard)
        self.store = Store(run_dir / "state.db")
        self.clock = HotelClock()
        self.journal.now = lambda: self.clock.last_hotel
        self.world = World(self.clock, cleaners=cfg.rule("cleaners", 2), repair_staff=cfg.rule("repair_staff", 1))
        self.api = HotelApi(cfg.base_url, cfg.api_key, run_dir / "api.jsonl", rps=cfg.get("rate_limit_rps", 4),
                            timeout_s=cfg.get("http_timeout_s", 10), on_hotel_time=self.clock.observe,
                            transport=transport)
        self.llm = LLM(cfg.get("llm.model", "claude-opus-5-5"), bool(cfg.get("llm.enabled", True)),
                       float(cfg.get("llm.timeout_s", 40)), store=self.store, journal=self.journal,
                       backend=cfg.get("llm.backend", "auto"), cli_concurrency=int(cfg.get("llm.cli_concurrency", 3)))
        self.llm.effort_fast = cfg.get("llm.effort_fast", "low")
        self.llm.effort_notice = cfg.get("llm.effort_notice", "medium")
        self.llm_sem = asyncio.Semaphore(6)
        self.executor = Executor(self.api, self.world, self.store, self.journal)
        self.notices = NoticeRunner(self.world, cfg, self.journal)
        self.use_dashboard = dashboard
        self.wake = asyncio.Event()
        self.stop = asyncio.Event()
        self.tasks: list[asyncio.Task] = []
        self.bg: set[asyncio.Task] = set()
        self.need_bookings = asyncio.Event()
        self._seen_notes: set[str] = set()
        self._alerted: set[str] = set()
        self.cursor = 0
        self.last_status: dict = {}
        self.notice_veto: dict[int, bool] = {}

    # ------------------------------------------------------------------ helpers
    def spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self.bg.add(t)
        t.add_done_callback(self._bg_done)
        return t

    def _bg_done(self, t: asyncio.Task) -> None:
        self.bg.discard(t)
        if not t.cancelled() and t.exception():
            self.journal.alert(f"background job failed: {t.exception()!r}")

    def note_once(self, text: str, level: str = "warn") -> None:
        if text not in self._seen_notes:
            self._seen_notes.add(text)
            self.journal.log(text, level)

    def alert_once(self, key: str, text: str) -> None:
        if key not in self._alerted:
            self._alerted.add(key)
            self.journal.alert(text)

    # ------------------------------------------------------------------ startup
    async def startup(self) -> None:
        self.journal.log(f"Starting run in {self.cfg.mode} mode; logs in {self.run_dir}")
        st = await self.api.status()
        self.last_status = st.body if isinstance(st.body, dict) else {"raw": st.body}
        self.journal.log(f"status: {json.dumps(st.body)[:300] if st.body is not None else st.error}")
        if not st.ok and st.status in (401, 403):
            raise SystemExit("The hotel API refused the key (401/403). Check HOTEL_API_KEY.")
        await self.replay_from_store()
        await self.executor.refresh_rooms(1)
        await self.sync_bookings()
        self.journal.log(f"Hotel time {fmt(self.clock.now())}; {len(self.world.bookings)} bookings known")

    async def replay_from_store(self) -> None:
        """After a restart: rebuild the world from saved events and the action ledger."""
        events = self.store.all_events()
        self.cursor = int(self.store.get("cursor", 0) or 0)
        if not events:
            return
        self.journal.warn(f"Resuming: replaying {len(events)} saved events, cursor {self.cursor}")
        signals = []
        last_clean: dict[int, float] = {}
        last_repair: dict[int, float] = {}
        for ev in events:
            t = to_minutes(ev.get("occurred_at")) or 0
            room = (ev.get("data") or {}).get("room")
            if ev.get("type") == "cleaning.finished" and room:
                last_clean[int(room)] = t
            if ev.get("type") == "repair.finished" and room:
                last_repair[int(room)] = t
            signals += self.world.apply_event(ev)
        for row in self.store.ledger_rows():
            if row["status"] != "ok":
                continue
            p = row["params"]
            if row["kind"] in ("assign", "move"):
                b = self.world.booking(p["booking_id"])
                if b and b.active:
                    b.room = int(p["room"])
            elif row["kind"] == "reply":
                m = self.world.messages.get(str(p["message_id"]))
                if m:
                    m.replied = True
            elif row["kind"] == "clean" and row["hotel_time"] > last_clean.get(int(p["room"]), -1):
                self.world.rooms[int(p["room"])].cleaning_sent_at = row["hotel_time"]
            elif row["kind"] == "repair" and row["hotel_time"] > last_repair.get(int(p["room"]), -1):
                self.world.rooms[int(p["room"])].repair_sent_at = row["hotel_time"]
        for s in signals:
            if s[0] == "message" and s[1].replied:
                continue
            if s[0] in ("parse", "message", "notice"):
                self.handle_signal(s, replay=True)

    async def sync_bookings(self) -> None:
        # The report comes in pages ({"page": 1, "pages": 4}, 8 per page); read them all.
        items: list = []
        page, pages = 1, 1
        while page <= pages and page <= 30:
            res = await self.api.bookings(page)
            if not res.ok:
                self.journal.warn(f"/bookings page {page} failed: {res.error}")
                break
            items += first_list(res.body, "bookings")
            try:
                pages = int(res.body.get("pages", 1)) if isinstance(res.body, dict) else 1
            except (TypeError, ValueError):
                pages = 1
            page += 1
        if not items:
            return
        for b in self.world.merge_booking_report(items):
            self.start_parse(b)
        self.world.touch()

    # ------------------------------------------------------------------ signals
    def handle_signal(self, s: tuple, replay: bool = False) -> None:
        kind = s[0]
        if kind == "parse":
            self.start_parse(s[1])
        elif kind == "message":
            m: Message = s[1]
            if not replay:
                self.journal.log(f"Message {m.key} from {m.booking_id}: \"{m.text[:140]}\""
                                 + ("  [possible safety]" if m.urgent_hint else ""), "warn" if m.urgent_hint else "info")
            self.spawn(self.triage(m))
        elif kind == "notice":
            n: Notice = s[1]
            self.journal.alert(f"NOTICE at {fmt(n.received_at)}: {n.text}")
            (self.run_dir / "NOTICE.txt").write_text(f"{fmt(n.received_at)}\n{n.text}\n")
            self.spawn(self.handle_notice(n))
        elif kind == "arrived":
            b: Booking = s[1]
            if b.room is not None:
                r = self.world.rooms[b.room]
                ok, why = hard_ok(r, b, self.cfg)
                other = self.world.rooms[b.room].occupied_by
                if not ok or not r.clean or (other not in (None, "") and str(other) not in (b.key, str(b.guest))):
                    self.journal.warn(f"{b.key} arrived but pre-assigned room {b.room} is not ready/suitable ({why or 'dirty or taken'}); choosing again")
                    b.room = None
            self.journal.log(f"Guest {b.key} ({b.guest or '?'}) arrived: booked {b.room_type}"
                             + (", step_free" if b.step_free else "") + (f", {b.children} children" if b.children else "")
                             + (f", comment: \"{b.comment}\"" if b.comment else ""))
            if b.comment and b.parsed_comment != b.comment:
                b.constraints, b.constraints_source, b.parsed_comment = rule_parse(b.comment, b.room_type), "rules", b.comment
        elif kind == "checked_out":
            b, room = s[1], s[2]
            self.journal.log(f"{b.key if b else '?'} checked out of room {room}; room is now dirty")
        elif kind == "booking_changed":
            b, changed = s[1], s[2]
            self.journal.log(f"Booking {b.key} changed: {', '.join(sorted(changed)) or 'nothing relevant'}")
            if b.in_house and b.room and changed & {"room_type", "step_free", "children", "comment"}:
                self.spawn(self.check_still_suitable(b))
        elif kind == "booking_cancelled":
            self.journal.log(f"Booking {s[1].key} cancelled")
        elif kind == "booking_created":
            b = s[1]
            self.journal.log(f"New booking {b.key}: {b.room_type}, arrives {fmt(b.arrival_time)}"
                             + (", step_free" if b.step_free else "") + (f", comment: \"{b.comment}\"" if b.comment else ""))
        elif kind == "need_bookings":
            self.need_bookings.set()
        elif kind == "unknown":
            self.journal.alert(f"Unknown event type: {json.dumps(s[1])[:300]}")
        elif kind in ("cleaned", "repaired"):
            self.journal.log(f"{'Cleaning' if kind == 'cleaned' else 'Repair'} finished in room {s[1]}")
        self.wake.set()

    def start_parse(self, b: Booking) -> None:
        if not b.comment or b.parsed_comment == b.comment:
            return
        # Keyword rules immediately, so a guest who arrives now is still handled; Claude refines it.
        b.constraints, b.constraints_source, b.parsed_comment = rule_parse(b.comment, b.room_type), "rules", b.comment
        self.spawn(self.parse_with_llm(b, b.comment))

    async def parse_with_llm(self, b: Booking, comment: str) -> None:
        if not self.llm.enabled:
            self.log_constraints(b)
            return
        async with self.llm_sem:
            try:
                c, src = await asyncio.wait_for(
                    parse_comment(self.llm, comment, b.room_type, b.children, b.step_free),
                    timeout=float(self.cfg.timing("llm_comment_budget_s", 10)))
            except asyncio.TimeoutError:
                self.log_constraints(b)
                return
        if b.comment == comment:
            b.constraints, b.constraints_source = c, src
            self.log_constraints(b)
            self.world.touch()
            self.wake.set()

    def log_constraints(self, b: Booking) -> None:
        c = b.constraints
        if c is None:
            return
        level = "llm" if b.constraints_source == "llm" else "info"
        if c.affects_room:
            self.journal.log(f"Comment on {b.key} -> {c.notes} [{b.constraints_source}] "
                             f"{c.model_dump(exclude_defaults=True, exclude={'notes', 'affects_room'})}", level)
        else:
            self.journal.log(f"Comment on {b.key} does not affect the room [{b.constraints_source}]", level)

    async def check_still_suitable(self, b: Booking) -> None:
        await asyncio.sleep(0)
        ok, why = hard_ok(self.world.rooms[b.room], b, self.cfg)
        if not ok:
            mv = plan_relocation(self.world, b, self.cfg, f"booking changed, room {b.room} no longer suitable ({why})")
            if mv:
                await self.executor.run(mv)
            else:
                self.journal.alert(f"{b.key}'s room {b.room} no longer suits them ({why}) and no clean room is free")

    async def triage(self, m: Message) -> None:
        m.triage_started = time.monotonic()
        b = self.world.booking(m.booking_id)
        budget = float(self.cfg.timing("llm_reply_budget_s", 10))
        if m.urgent_hint:
            budget = budget / 2
        try:
            async with self.llm_sem:
                tri, esc, src, notes = await asyncio.wait_for(
                    triage_message(self.llm, m.text, m.booking_id, b.room if b else None, b.guest if b else None),
                    timeout=budget)
        except asyncio.TimeoutError:
            tri, esc, src, notes = fallback_triage(m.text)
            notes.append("Claude too slow; used keyword rules")
        m.triage, m.triage_source = tri, src
        m.escalate = esc
        self.journal.log(f"Triage {m.key} [{src}]: topics={tri.topics} escalate={esc} repair={tri.needs_repair}"
                         + (f" ({'; '.join(notes)})" if notes else ""), "llm" if src == "llm" else "info")
        self.world.touch()
        self.wake.set()

    async def handle_notice(self, n: Notice) -> None:
        async with self.llm_sem:
            plan, src = await interpret_notice(self.llm, n.text, self.world)
        n.plan, n.plan_source, n.status = plan, src, "planned"
        for a in plan.actions:
            self.journal.alert(f"  proposed: {a.type} rooms={a.rooms} floors={a.floors} bookings={a.booking_ids} "
                               f"value={a.value} {a.note}")
        self.journal.alert(f"  success check: {plan.success_check}")
        window = float(self.cfg.timing("notice_veto_window_s", 10))
        key = id(n)
        self.notice_veto[key] = False
        if window > 0:
            self.journal.alert(f"Running this plan in {window:.0f}s. Console: `notice veto` to stop it, `notice run` to run now.")
            end = time.monotonic() + window
            while time.monotonic() < end and not self.notice_veto.get(key) and n.status == "planned":
                await asyncio.sleep(0.25)
        if self.notice_veto.get(key):
            self.journal.alert("Notice plan vetoed; handle it from the console.")
            n.status = "manual"
            return
        if n.status == "planned":
            self.notices.apply(n)
        self.wake.set()

    # ------------------------------------------------------------------ loops
    async def events_loop(self) -> None:
        while not self.stop.is_set():
            res = await self.api.events(self.cursor)
            if not res.ok:
                await asyncio.sleep(1.0)
                continue
            events = first_list(res.body, "events")
            events = sorted((e for e in events if isinstance(e, dict)), key=event_seq)
            for ev in events:
                self.store.add_event(event_seq(ev), ev)
                for s in self.world.apply_event(ev):
                    self.handle_signal(s)
            nxt = res.body.get("next") if isinstance(res.body, dict) else None
            new_cursor = int(nxt) if nxt is not None else max([self.cursor] + [event_seq(e) for e in events])
            if new_cursor != self.cursor:
                self.cursor = new_cursor
                self.store.put("cursor", self.cursor)
            if len(events) >= 50:
                continue
            await asyncio.sleep(float(self.cfg.timing("events_poll_s", 1.0)))

    async def rooms_loop(self) -> None:
        while not self.stop.is_set():
            await asyncio.sleep(float(self.cfg.timing("rooms_poll_s", 3)))
            if time.monotonic() - self.world.rooms_snapshot_real < 1.0:
                continue
            res = await self.api.rooms()
            if res.ok:
                for note in self.world.apply_rooms(first_list(res.body, "rooms")):
                    self.note_once(note, "info")
                self.wake.set()

    async def bookings_loop(self) -> None:
        last_hour = int(self.clock.now() // 60)
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.need_bookings.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass
            hour = int((self.clock.now() - 2) // 60)      # 2 minutes after each refresh
            if self.need_bookings.is_set() or hour != last_hour:
                self.need_bookings.clear()
                last_hour = hour
                await self.sync_bookings()
                self.wake.set()

    async def status_loop(self) -> None:
        while not self.stop.is_set():
            await asyncio.sleep(float(self.cfg.timing("status_poll_s", 10)))
            res = await self.api.status()
            if res.ok:
                self.last_status = res.body if isinstance(res.body, dict) else {"raw": res.body}
                if is_finished(res.body):
                    self.journal.alert(f"The day is over: {json.dumps(res.body)[:200]}")
                    self.world.day_over = True
                    self.stop.set()
            if self.cfg.reload():
                self.journal.log("settings.yaml changed; reloaded")

    async def planner_loop(self) -> None:
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            try:
                await self.tick()
            except Exception as exc:
                self.journal.alert(f"planner error: {type(exc).__name__}: {exc}")
                await asyncio.sleep(0.5)

    async def tick(self) -> None:
        cfg, w = self.cfg, self.world
        w.cleaners = int(cfg.rule("cleaners", 2))
        w.repair_staff = int(cfg.rule("repair_staff", 1))
        for note in w.expire_stale(cfg.rule("clean_minutes", 30), cfg.rule("repair_minutes", 45),
                                   cfg.rule("wait_limit_minutes", 30)):
            self.note_once(note, "alert" if "left" in note else "warn")
        self.watchdog()

        actions: list[Action] = []
        assigns, needs = plan_assignments(w, cfg)
        actions += assigns
        for n in needs:
            self.alert_once(f"noroom:{n.booking.key}:{int(w.now() // 5)}",
                            f"No clean suitable room for {n.booking.key} ({n.booking.room_type}"
                            f"{', step_free' if n.booking.step_free else ''}). Dirty options: {n.dirty_candidates or '-'}; "
                            f"being cleaned: {n.cleaning_candidates or '-'}")
        # Messages: follow-ups (repairs, moves) first, then the reply.
        replies = []
        for m in sorted(w.messages.values(), key=lambda m: m.received_at):
            if m.triage is None or m.replied:
                continue
            if not m.followups_done:
                actions += plan_message_followups(w, m, cfg)
                m.followups_done = True
            safety = "safety" in m.triage.topics
            replies.append(Action("reply", {"message_id": m.message_id, "text": m.triage.reply_text,
                                            "topics": list(m.triage.topics), "escalate": bool(getattr(m, "escalate", False))},
                                  f"reply to {m.key}: topics={m.triage.topics} escalate={getattr(m, 'escalate', False)}",
                                  priority=0 if safety else 1, key=f"reply:{m.key}"))
        self.notices.release_due()
        actions += self.notices.plan_moves()
        for n in w.notices:
            if n.status == "executing" and not self.notices.pending_moves:
                n.status = "done"
                self.journal.alert(f"Notice handled at {fmt(w.now())} (deadline {fmt(n.deadline)}): "
                                   f"{n.plan.success_check if n.plan else ''}")
        actions += plan_repairs(w, cfg)
        actions += replies
        actions += plan_cleaning(w, cfg, needs, forced=self.notices.forced_clean)
        actions.sort(key=lambda a: a.priority)
        for a in actions:
            if self.stop.is_set():
                break
            await self.executor.run(a)

    def watchdog(self) -> None:
        w, now = self.world, self.world.now()
        for b in w.bookings.values():
            if b.waiting and now - b.arrived_at >= 15:
                self.alert_once(f"wait15:{b.key}", f"{b.key} has waited {now - b.arrived_at:.0f} min for a room!")
        for m in w.messages.values():
            if m.replied:
                continue
            limit = 30 if (m.triage and "safety" in m.triage.topics) or (m.triage is None and m.urgent_hint) else 120
            if now - m.received_at >= limit * 0.5:
                self.alert_once(f"msg:{m.key}", f"Message {m.key} still unanswered after {now - m.received_at:.0f} min")
        for r in w.rooms.values():
            if r.dirty_since is not None and not r.clean and now - r.dirty_since >= 180:
                self.alert_once(f"dirty:{r.number}:{int(r.dirty_since)}", f"Room {r.number} dirty for {now - r.dirty_since:.0f} min")
        for j in w.repair_queue:
            if now - j.requested_at >= 75:
                self.alert_once(f"repair:{j.room}:{int(j.requested_at)}", f"Repair for room {j.room} waiting {now - j.requested_at:.0f} min")
        for n in w.notices:
            if n.deadline and n.status != "done" and now >= n.deadline - 30:
                self.alert_once(f"notice:{id(n)}", f"Notice deadline {fmt(n.deadline)} is close. {self.notices.progress()}")

    # ------------------------------------------------------------------ run
    async def run(self) -> None:
        from .console import serve_console
        await self.startup()
        self.tasks = [asyncio.create_task(c) for c in (
            self.events_loop(), self.rooms_loop(), self.bookings_loop(), self.status_loop(), self.planner_loop(),
            serve_console(self, int(self.cfg.get("operator.console_port", 8765))))]
        if self.use_dashboard:
            from .dashboard import run_dashboard
            self.tasks.append(asyncio.create_task(run_dashboard(self)))
        try:
            await self.stop.wait()
        finally:
            for t in self.tasks + list(self.bg):
                t.cancel()
            await asyncio.gather(*self.tasks, *self.bg, return_exceptions=True)
            self.write_summary()
            await self.api.close()

    def write_summary(self) -> None:
        w = self.world
        unanswered = [m.key for m in w.messages.values() if not m.replied]
        left = [b.key for b in w.bookings.values() if b.gave_up]
        summary = {
            "hotel_time": fmt(self.clock.now()), "bookings": len(w.bookings), "messages": len(w.messages),
            "unanswered": unanswered, "guests_left_without_room": left, "api_calls": self.api.stats.calls,
            "api_errors": self.api.stats.errors, "rate_limited": self.api.stats.rate_limited,
            "llm_calls": self.llm.calls, "llm_failures": self.llm.failures,
            "notices": [{"text": n.text, "status": n.status, "executed": n.executed} for n in w.notices],
        }
        (self.run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
        self.journal.log(f"Run summary written: {json.dumps(summary)[:400]}")
