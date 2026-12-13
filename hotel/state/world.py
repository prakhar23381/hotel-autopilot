"""The program's picture of the hotel, built from events (/events), room snapshots (/rooms)
and the hourly booking report (/bookings).

Sources of truth:
  * /events  - what happened (arrivals, check-outs, messages, ...). Applied once each, in order.
  * /rooms   - room state right now (occupied, clean, cleaner inside). Overrides our guesses.
  * /bookings - may be an hour old. Only fills gaps; never overrides newer event data.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from ..domain.clock import HotelClock, to_minutes
from ..domain.notice_text import notice_deadline, notice_hold_until
from ..domain.constraints import Constraints
from ..domain.rooms import ROOMS, floor_of, norm_type, type_of, valid_room


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------
@dataclass
class Room:
    number: int
    floor: int
    type: str
    occupied_by: Any = None
    clean: bool = True
    cleaner_inside: bool = False
    dirty_since: float | None = None           # hotel minutes
    cleaning_sent_at: float | None = None      # we sent a cleaner, not yet finished
    repair_sent_at: float | None = None        # we sent the repair person, not yet finished
    broken: list[str] = field(default_factory=list)
    blocked: str | None = None                 # reason the room must not be given out (notice, unsafe)
    snapshot_real: float = 0.0                 # monotonic time of the last /rooms reading

    @property
    def occupied(self) -> bool:
        return self.occupied_by not in (None, "", 0, False)


@dataclass
class Booking:
    booking_id: Any
    guest: str | None = None
    room_type: str | None = None
    children: int = 0
    step_free: bool = False
    nights: int | None = None
    status: str | None = None
    room: int | None = None
    comment: str | None = None
    arrival_time: float | None = None
    checkout_due: float | None = None
    arrived_at: float | None = None
    checked_out: bool = False
    cancelled: bool = False
    gave_up: bool = False                      # waited too long and (probably) left
    relax_floors: bool = False                 # waited too long: comment floor limit becomes a wish
    constraints: Constraints | None = None
    constraints_source: str | None = None      # 'llm' | 'rules' | 'manual'
    parsed_comment: str | None = None          # the comment text the constraints were made from
    extra_constraints: Constraints | None = None   # added by the notice or the console
    raw: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return str(self.booking_id)

    @property
    def active(self) -> bool:
        return not (self.cancelled or self.checked_out or self.gave_up)

    @property
    def in_house(self) -> bool:
        return self.active and self.arrived_at is not None and self.room is not None

    @property
    def waiting(self) -> bool:
        return self.active and self.arrived_at is not None and self.room is None

    @property
    def expected(self) -> bool:
        return self.active and self.arrived_at is None


@dataclass
class Message:
    message_id: Any
    booking_id: Any
    text: str
    received_at: float
    urgent_hint: bool = False                  # keyword pre-check says 'maybe safety'
    triage: Any = None                         # llm.schemas.Triage once known
    triage_source: str | None = None
    triage_started: float | None = None        # monotonic
    replied: bool = False
    followups_done: bool = False

    @property
    def key(self) -> str:
        return str(self.message_id)


@dataclass
class RepairJob:
    room: int
    reason: str
    requested_at: float
    safety: bool = False
    message_id: Any = None


@dataclass
class Notice:
    text: str
    received_at: float
    event_id: str | None = None
    deadline: float | None = None
    hold_until: float | None = None            # conditions must hold until this time, then rooms are released
    released: bool = False
    plan: Any = None                           # llm.schemas.NoticePlan
    plan_source: str | None = None
    status: str = "new"                        # new -> planned -> executing -> done | manual
    executed: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers for tolerant parsing (the API's exact field names are confirmed in recon)
# ---------------------------------------------------------------------------
_SAFETY_HINT = re.compile(
    r"fire|smoke|burn|gas|spark|shock|exposed wire|live wire|electric|bleed|blood|injur|hurt|fell|fall(en)?\b|"
    r"slipp|broken glass|unconscious|breath|chest pain|allerg|carbon monoxide|collaps|emergency|danger|unsafe|"
    r"threat|attack|ceiling|faint|choking|scald|flood",
    re.I)


def _truthy(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("true", "yes", "1", "y")
    return bool(v)


def event_key(ev: dict) -> str:
    """Identity of an event. The live API re-delivers the same event (same event_id, new seq),
    so duplicates are recognised by event_id."""
    for k in ("event_id", "id", "seq"):
        if ev.get(k) not in (None, ""):
            return str(ev[k])
    return repr(sorted(ev.items(), key=str))


def event_seq(ev: dict) -> int:
    """Position in the feed, used for ?after=. Live API: `seq` (int); `event_id` is "E12"."""
    for k in ("seq", "event_id", "id"):
        v = ev.get(k)
        if isinstance(v, int):
            return v
        if isinstance(v, str):
            m = re.search(r"\d+", v)
            if m:
                return int(m.group())
    return 0


def _int(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _status_flags(status: str | None) -> dict:
    s = (status or "").lower().replace("-", "_").replace(" ", "_")
    if "cancel" in s:
        return {"cancelled": True}
    if "checked_out" in s or "departed" in s or s in ("out", "checkedout", "completed"):
        return {"checked_out": True}
    if "no_show" in s or "noshow" in s or "walked" in s or s in ("left", "gave_up", "lost"):
        return {"gave_up": True}
    if any(w in s for w in ("in_house", "inhouse", "checked_in", "arrived", "staying", "occupied")):
        return {"arrived": True}
    return {}


# ---------------------------------------------------------------------------
# World
# ---------------------------------------------------------------------------
class World:
    def __init__(self, clock: HotelClock | None = None, cleaners: int = 2, repair_staff: int = 1):
        self.clock = clock or HotelClock()
        self.rooms: dict[int, Room] = {r: Room(r, floor_of(r), type_of(r)) for r in ROOMS}
        self.bookings: dict[str, Booking] = {}
        self.messages: dict[str, Message] = {}
        self.notices: list[Notice] = []
        self.repair_queue: list[RepairJob] = []
        self.cleaners = cleaners
        self.repair_staff = repair_staff
        self.seen_events: set[str] = set()
        self.unknown_events: list[dict] = []
        self.day_over = False
        self.rooms_snapshot_real = 0.0
        self.version = 0                    # bumps on every change; wakes the planner

    def now(self) -> float:
        return self.clock.now()

    def touch(self) -> None:
        self.version += 1

    # -- lookups --------------------------------------------------------------
    def booking(self, booking_id) -> Booking | None:
        return self.bookings.get(str(booking_id)) if booking_id is not None else None

    def booking_in_room(self, room: int) -> Booking | None:
        for b in self.bookings.values():
            if b.in_house and b.room == room:
                return b
        return None

    def room_taken(self, room: int) -> bool:
        """Occupied per /rooms, or one of our in-house bookings is in it (newer than the snapshot)."""
        r = self.rooms[room]
        return r.occupied or self.booking_in_room(room) is not None

    def cleaners_busy(self) -> set[int]:
        return {r.number for r in self.rooms.values() if r.cleaner_inside or r.cleaning_sent_at is not None}

    def repairs_busy(self) -> set[int]:
        return {r.number for r in self.rooms.values() if r.repair_sent_at is not None}

    def _find_by_occupant(self, occupant) -> Booking | None:
        if occupant in (None, ""):
            return None
        b = self.booking(occupant)
        if b:
            return b
        occ = str(occupant).strip().lower()
        for b in self.bookings.values():
            if b.guest and b.guest.strip().lower() == occ and not b.cancelled:
                return b
        return None

    # -- bookings ---------------------------------------------------------------
    def upsert_booking(self, d: dict, source: str) -> tuple[Booking, set[str]]:
        """Create or update a booking from a dict. Returns the fields that changed."""
        bid = d.get("booking_id", d.get("id"))
        key = str(bid)
        b = self.bookings.get(key)
        created = b is None
        if created:
            b = Booking(booking_id=bid)
            self.bookings[key] = b
        changed: set[str] = set()
        from_report = source == "report"

        def setf(name, value):
            if value is None:
                return
            if from_report and not created and getattr(b, name) not in (None, "", 0, False):
                return   # the report is stale: never overwrite what events told us
            if getattr(b, name) != value:
                setattr(b, name, value)
                changed.add(name)

        setf("guest", d.get("guest") if isinstance(d.get("guest"), str) else
             (d.get("guest") or {}).get("name") if isinstance(d.get("guest"), dict) else d.get("guest_name"))
        setf("room_type", norm_type(d.get("room_type")) or d.get("room_type"))
        if "children" in d:
            setf("children", _int(d.get("children")))
        if "step_free" in d:
            v = _truthy(d.get("step_free"))
            if from_report and not created:
                v = v or b.step_free
            if v != b.step_free:
                b.step_free = v
                changed.add("step_free")
        setf("nights", _int(d.get("nights"), None) if d.get("nights") is not None else None)
        setf("comment", d.get("comment") or d.get("comments") or d.get("note"))
        setf("arrival_time", to_minutes(d.get("arrival_time")))
        setf("checkout_due", to_minutes(d.get("checkout_due")))
        room = valid_room(d.get("room"))
        if room and (not from_report or b.room is None) and not b.checked_out:
            if b.room != room:
                b.room = room
                changed.add("room")
        status = d.get("status")
        if status:
            b.status = str(status)
            flags = _status_flags(b.status)
            if flags.get("cancelled") and not b.cancelled:
                b.cancelled = True
                changed.add("cancelled")
            if flags.get("checked_out") and not b.checked_out:
                b.checked_out = True
                changed.add("checked_out")
            if flags.get("gave_up") and not b.gave_up and b.arrived_at is None:
                b.gave_up = True          # live API: status "lost" = waited 30 min and left
                changed.add("gave_up")
            if flags.get("arrived") and b.arrived_at is None:
                b.arrived_at = self.now() if from_report else (to_minutes(d.get("arrived_at")) or self.now())
                changed.add("arrived")
        b.raw.update(d)
        if created:
            changed.add("created")
        if changed:
            self.touch()
        return b, changed

    def merge_booking_report(self, items: list[dict]) -> list[Booking]:
        """Fill gaps from /bookings. Returns bookings whose comment needs (re)parsing."""
        to_parse = []
        for d in items:
            if not isinstance(d, dict):
                continue
            b, changed = self.upsert_booking(d, source="report")
            if b.comment and b.parsed_comment != b.comment:
                to_parse.append(b)
        return to_parse

    # -- rooms ------------------------------------------------------------------
    def apply_rooms(self, items: list[dict]) -> list[str]:
        """Apply a /rooms snapshot. Returns plain-English notes on anything that surprised us."""
        notes = []
        now_real = time.monotonic()
        now = self.now()
        for d in items:
            if not isinstance(d, dict):
                continue
            num = valid_room(d.get("room", d.get("number")))
            if num is None:
                continue
            r = self.rooms[num]
            occ = d.get("occupied_by")
            clean = _truthy(d.get("clean", True))
            inside = _truthy(d.get("cleaner_inside", False))
            if r.occupied_by != occ:
                r.occupied_by = occ
                self.touch()
                b = self._find_by_occupant(occ)
                if b and b.room != num:
                    if b.room is not None:
                        notes.append(f"{b.key} is in room {num}, not {b.room} as we thought")
                    b.room = num
                    if b.arrived_at is None:
                        b.arrived_at = now
            if clean != r.clean or inside != r.cleaner_inside:
                self.touch()
            r.clean = clean
            r.cleaner_inside = inside
            if clean:
                r.dirty_since = None
                r.cleaning_sent_at = None
            elif r.dirty_since is None and not r.occupied:
                r.dirty_since = now
            r.snapshot_real = now_real
        self.rooms_snapshot_real = now_real
        # A booking we think is in a room that /rooms says is empty: trust /rooms only if
        # the snapshot is clearly newer than our own assignment (handled by the executor
        # refreshing after each assign), so here we just report it.
        for b in self.bookings.values():
            if b.in_house and b.room and not self.rooms[b.room].occupied:
                notes.append(f"{b.key} should be in room {b.room} but /rooms shows it empty")
        return notes

    # -- events -----------------------------------------------------------------
    def apply_event(self, ev: dict) -> list[tuple]:
        """Apply one event. Returns signals for the orchestrator, e.g. ('parse', booking)."""
        eid = event_key(ev)
        if eid in self.seen_events:
            return []
        self.seen_events.add(eid)
        etype = str(ev.get("type", "")).strip()
        data = ev.get("data") or {}
        if not isinstance(data, dict):
            data = {"value": data}
        t = to_minutes(ev.get("occurred_at"))
        if t is None:
            t = self.now()
        signals: list[tuple] = []
        self.touch()

        if etype == "booking.created":
            d = data.get("booking") if isinstance(data.get("booking"), dict) else data
            b, _ = self.upsert_booking(d, source="event")
            signals.append(("booking_created", b))
            if b.comment:
                signals.append(("parse", b))

        elif etype == "booking.changed":
            bid = data.get("booking_id")
            changes = data.get("changes", data.get("changed", data.get("fields")))
            fields: dict = {}
            if isinstance(changes, dict):
                for k, v in changes.items():   # {"field": new} or {"field": {"old":..,"new":..}}
                    fields[k] = v.get("new", v.get("to", v)) if isinstance(v, dict) else v
            elif isinstance(changes, list):
                for c in changes:
                    if isinstance(c, dict) and "field" in c:
                        fields[c["field"]] = c.get("new", c.get("to", c.get("value")))
            fields.update({k: v for k, v in data.items() if k not in ("booking_id", "changes", "changed", "fields")})
            b = self.booking(bid)
            if b is None:
                b, changed = self.upsert_booking({"booking_id": bid, **fields}, source="event")
            else:
                # events are authoritative: overwrite
                changed = set()
                before = {k: getattr(b, k) for k in ("room_type", "children", "step_free", "comment",
                                                      "arrival_time", "checkout_due", "nights", "room")}
                self.upsert_booking({"booking_id": bid, **fields}, source="event")
                if "step_free" in fields:
                    b.step_free = _truthy(fields["step_free"])
                for k, v in before.items():
                    if getattr(b, k) != v:
                        changed.add(k)
            signals.append(("booking_changed", b, changed))
            if "comment" in changed or (b.comment and b.parsed_comment != b.comment):
                signals.append(("parse", b))

        elif etype == "booking.cancelled":
            b = self.booking(data.get("booking_id"))
            if b:
                b.cancelled = True
                if b.arrived_at is None:
                    b.room = None
                signals.append(("booking_cancelled", b))

        elif etype == "guest.arrived":
            bid = data.get("booking_id")
            b = self.booking(bid)
            if b is None:
                b, _ = self.upsert_booking({"booking_id": bid, **data}, source="event")
                signals.append(("need_bookings",))
            if b.arrived_at is None:
                b.arrived_at = t
            # A room given before arrival counts only if it is still suitable; the planner checks.
            signals.append(("arrived", b))

        elif etype == "guest.checked_out":
            b = self.booking(data.get("booking_id"))
            room = valid_room(data.get("room")) or (b.room if b else None)
            if b:
                b.checked_out = True
            if room:
                r = self.rooms[room]
                r.occupied_by = None
                r.clean = False
                r.dirty_since = t
            signals.append(("checked_out", b, room))

        elif etype == "message.received":
            mid = data.get("message_id", data.get("id"))
            text = str(data.get("text", data.get("message", "")))
            m = Message(message_id=mid, booking_id=data.get("booking_id"), text=text, received_at=t,
                        urgent_hint=bool(_SAFETY_HINT.search(text)))
            if m.key not in self.messages:
                self.messages[m.key] = m
                signals.append(("message", m))

        elif etype == "cleaning.finished":
            room = valid_room(data.get("room"))
            if room:
                r = self.rooms[room]
                r.clean, r.cleaner_inside, r.cleaning_sent_at, r.dirty_since = True, False, None, None
                signals.append(("cleaned", room))

        elif etype == "repair.finished":
            room = valid_room(data.get("room"))
            if room:
                r = self.rooms[room]
                r.repair_sent_at = None
                r.broken.clear()
                if r.blocked and r.blocked.startswith("unsafe"):
                    r.blocked = None
                signals.append(("repaired", room))

        elif etype == "notice":
            text = str(data.get("text", data.get("message", data)))
            n = Notice(text=text, received_at=t, event_id=eid)
            deadline = to_minutes(data.get("deadline")) if data.get("deadline") else None
            if deadline is None:
                deadline = notice_deadline(text)
            n.deadline = deadline
            n.hold_until = notice_hold_until(text, deadline)
            self.notices.append(n)
            signals.append(("notice", n))

        else:
            self.unknown_events.append(ev)
            signals.append(("unknown", ev))
        return signals

    # -- housekeeping of our own guesses -----------------------------------------
    def expire_stale(self, clean_minutes: float, repair_minutes: float, wait_limit: float) -> list[str]:
        """Forget dispatches that never reported back, and mark guests who waited too long."""
        notes = []
        now = self.now()
        for r in self.rooms.values():
            if r.cleaning_sent_at is not None and not r.cleaner_inside and now - r.cleaning_sent_at > clean_minutes + 20:
                notes.append(f"No cleaning.finished for room {r.number}; will send a cleaner again if still dirty")
                r.cleaning_sent_at = None
            if r.repair_sent_at is not None and now - r.repair_sent_at > repair_minutes + 30:
                notes.append(f"No repair.finished for room {r.number}; treating the repair person as free")
                r.repair_sent_at = None
        for b in self.bookings.values():
            if b.waiting and now - b.arrived_at > wait_limit + 3:
                b.gave_up = True
                notes.append(f"Guest {b.key} waited {now - b.arrived_at:.0f} min without a room and has probably left")
        return notes
