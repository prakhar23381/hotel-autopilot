"""Room assignment: give every arriving guest a free, clean, suitable room at once,
while keeping scarce rooms (floor 1, family rooms) for the guests who will need them.

Hard rules (a room is out if any fails):
  size >= what the guest needs (booking type, comment, optional children rule)
  floor 1 if step_free or the comment says no stairs; any floor list from the comment
  free, clean, no cleaner inside, not blocked
Soft scoring (higher is better): comment wishes, exact size, protecting floor 1 and family rooms.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..domain.constraints import Constraints, required_type
from ..domain.rooms import SIZE, fits, size
from ..state.world import Booking, Room, World


@dataclass
class Action:
    kind: str                       # assign | move | clean | repair | reply | note
    params: dict
    reason: str
    priority: int = 1               # 0 = most urgent
    key: str | None = None          # idempotency key in the ledger


@dataclass
class Need:
    """An arrived guest with no clean suitable room: housekeeping must help."""
    booking: Booking
    dirty_candidates: list[int] = field(default_factory=list)
    cleaning_candidates: list[int] = field(default_factory=list)


def merged_constraints(b: Booking) -> Constraints:
    c = (b.constraints or Constraints()).model_copy(deep=True)
    x = b.extra_constraints
    if x:
        if x.min_room_type:
            c.min_room_type = x.min_room_type if not c.min_room_type else (
                x.min_room_type if SIZE[x.min_room_type] > SIZE[c.min_room_type] else c.min_room_type)
        if x.floors_allowed:
            c.floors_allowed = sorted(set(c.floors_allowed) & set(x.floors_allowed)) if c.floors_allowed else x.floors_allowed
        for f in ("floors_preferred", "floors_avoided", "rooms_preferred", "rooms_avoided"):
            setattr(c, f, sorted(set(getattr(c, f)) | set(getattr(x, f))))
        c.same_floor_as_booking = x.same_floor_as_booking or c.same_floor_as_booking
    if getattr(b, "relax_floors", False) and c.floors_allowed and c.floors_allowed != [1]:
        # Better a room on the wrong floor than a guest who walks out. Floor 1 for mobility is never relaxed.
        c.floors_preferred = sorted(set(c.floors_preferred) | set(c.floors_allowed))
        c.floors_allowed = []
    return c


def needs_of(b: Booking, cfg) -> tuple[str, set[int] | None]:
    """(minimum room type, allowed floors or None for any)."""
    c = merged_constraints(b)
    t = required_type(b.room_type, b.children, c, bool(cfg.rule("children_hard_rule", False)))
    floors: set[int] | None = set(c.floors_allowed) if c.floors_allowed else None
    if b.step_free:
        floors = {1} if floors is None else (floors & {1}) or {1}
    return t, floors


def hard_ok(room: Room, b: Booking, cfg) -> tuple[bool, str]:
    t, floors = needs_of(b, cfg)
    if not fits(room.number, t):
        return False, f"too small (needs {t})"
    if floors is not None and room.floor not in floors:
        return False, f"floor {room.floor} not allowed (needs {sorted(floors)})"
    if room.blocked:
        return False, f"blocked: {room.blocked}"
    return True, ""


def free_now(world: World, room: Room, claimed: set[int]) -> bool:
    return (room.number not in claimed and not world.room_taken(room.number) and room.clean
            and not room.cleaner_inside and room.cleaning_sent_at is None and not room.blocked)


def reserved_rooms(world: World, exclude: Booking | None = None) -> set[int]:
    """Rooms already given to guests who have not arrived yet (pre-assignment)."""
    return {b.room for b in world.bookings.values()
            if b.expected and b.room is not None and b is not exclude}


def demand(world: World, cfg, horizon: float = 600.0) -> dict:
    """What upcoming guests (not yet arrived, no room) will need: floor-1 guests and family rooms."""
    now = world.now()
    d = {"floor1": 0, "family": 0, "double": 0}
    for b in world.bookings.values():
        if not b.expected or b.room is not None:
            continue
        if b.arrival_time is not None and b.arrival_time > now + horizon:
            continue
        t, floors = needs_of(b, cfg)
        if floors == {1}:
            d["floor1"] += 1
        if t == "family":
            d["family"] += 1
        elif t == "double":
            d["double"] += 1
    return d


def supply(world: World, floor1: bool = False, rtype: str | None = None) -> int:
    """Rooms that could still be given out today (empty and not blocked; clean or not)."""
    n = 0
    for r in world.rooms.values():
        if r.blocked or world.room_taken(r.number):
            continue
        if floor1 and r.floor != 1:
            continue
        if rtype and r.type != rtype:
            continue
        n += 1
    return n


def score(world: World, room: Room, b: Booking, cfg, dem: dict) -> tuple[float, list[str]]:
    c = merged_constraints(b)
    t, floors = needs_of(b, cfg)
    s = 0.0
    why = []
    extra = SIZE[room.type] - size(t)
    if extra:
        s -= 12 * extra
        why.append(f"upgrade +{extra}")
    else:
        s += 10
    if room.floor in c.floors_preferred:
        s += 25
        why.append("preferred floor")
    if room.floor in c.floors_avoided:
        s -= 40
        why.append("avoided floor")
    if room.number in c.rooms_preferred:
        s += 30
        why.append("requested room")
    if room.number in c.rooms_avoided:
        s -= 60
        why.append("room they asked to avoid")
    if c.same_floor_as_booking:
        other = world.booking(c.same_floor_as_booking)
        if other and other.room:
            if room.floor == other.room // 100:
                s += 30
                why.append(f"same floor as {other.key}")
            else:
                s -= 10
    if b.children and room.type == "family" and size(t) < 3:
        s += 4      # a little extra room for the kids, if it costs nothing else
    # Protect scarce rooms for the guests who can use nothing else.
    if room.floor == 1 and floors != {1} and dem["floor1"] > 0:
        spare = supply(world, floor1=True) - dem["floor1"]
        s -= 50 if spare <= 1 else 15
        why.append("keeps floor 1 for step-free guests")
    if room.type == "family" and t != "family" and dem["family"] > 0:
        spare = supply(world, rtype="family") - dem["family"]
        s -= 45 if spare <= 1 else 12
        why.append("keeps family room free")
    if room.type == "double" and t == "single" and dem["double"] > 0:
        s -= 6
    if room.broken:
        s -= 20
        why.append("has a pending repair")
    return s, why


def choose_room(world: World, b: Booking, cfg, claimed: set[int] | None = None,
                exclude: set[int] | None = None) -> tuple[int, float, list[str]] | None:
    claimed = set(claimed or ()) | reserved_rooms(world, exclude=b)
    exclude = exclude or set()
    dem = demand(world, cfg)
    best = None
    for room in world.rooms.values():
        if room.number in exclude:
            continue
        ok, _ = hard_ok(room, b, cfg)
        if not ok or not free_now(world, room, claimed):
            continue
        s, why = score(world, room, b, cfg, dem)
        cand = (s, -room.number, room.number, why)
        if best is None or cand[:2] > best[:2]:
            best = cand
    if best is None:
        return None
    return best[2], best[0], best[3]


def explain_needs(b: Booking, cfg) -> str:
    t, floors = needs_of(b, cfg)
    c = merged_constraints(b)
    parts = [f"needs {t}"]
    if floors:
        parts.append(f"floor {sorted(floors)}")
    if c.notes and c.affects_room:
        parts.append(f"comment: {c.notes}")
    return ", ".join(parts)


def plan_assignments(world: World, cfg) -> tuple[list[Action], list[Need]]:
    actions: list[Action] = []
    needs: list[Need] = []
    claimed: set[int] = set()
    now = world.now()

    def tightness(b: Booking):
        t, floors = needs_of(b, cfg)
        return (0 if floors == {1} else 1, -size(t), b.arrived_at or 0)

    # 1. Guests standing at the desk.
    waiting = sorted((b for b in world.bookings.values() if b.waiting), key=tightness)
    relax_after = float(cfg.rule("relax_comment_floors_after", 20) or 0)
    for b in waiting:
        pick = choose_room(world, b, cfg, claimed)
        if (not pick and relax_after and not b.relax_floors and b.arrived_at is not None
                and now - b.arrived_at >= relax_after and merged_constraints(b).floors_allowed not in ([], [1])):
            b.relax_floors = True
            pick = choose_room(world, b, cfg, claimed)
            if pick:
                why_relax = f"waited {now - b.arrived_at:.0f} min and no room on the floors the comment asks for"
                pick = (pick[0], pick[1], pick[2] + [why_relax])
            else:
                b.relax_floors = False
        if pick:
            room, s, why = pick
            claimed.add(room)
            actions.append(Action("assign", {"booking_id": b.booking_id, "room": room},
                                  f"{b.key} arrived; {explain_needs(b, cfg)} -> room {room}"
                                  + (f" ({', '.join(why)})" if why else ""), priority=0,
                                  key=f"assign:{b.key}:{room}"))
        else:
            need = Need(b)
            for r in world.rooms.values():
                ok, _ = hard_ok(r, b, cfg)
                if not ok or world.room_taken(r.number) or r.number in claimed:
                    continue
                if r.cleaner_inside or r.cleaning_sent_at is not None:
                    need.cleaning_candidates.append(r.number)
                elif not r.clean:
                    need.dirty_candidates.append(r.number)
            needs.append(need)

    # 2. Optional pre-assignment shortly before arrival (only if practice shows it is allowed).
    pre = float(cfg.rule("pre_assign_minutes", 0) or 0)
    if pre > 0:
        upcoming = sorted((b for b in world.bookings.values()
                           if b.expected and b.room is None and b.arrival_time is not None
                           and b.arrival_time - now <= pre), key=tightness)
        for b in upcoming:
            pick = choose_room(world, b, cfg, claimed)
            if pick:
                room, s, why = pick
                claimed.add(room)
                actions.append(Action("assign", {"booking_id": b.booking_id, "room": room},
                                      f"pre-assign {b.key} (arrives ~{int(b.arrival_time)//60:02d}:{int(b.arrival_time)%60:02d}); "
                                      f"{explain_needs(b, cfg)} -> room {room}", priority=1,
                                      key=f"assign:{b.key}:{room}"))
    return actions, needs


def plan_relocation(world: World, b: Booking, cfg, reason: str, avoid: set[int] | None = None) -> Action | None:
    """Move an in-house guest (only for a good reason: unsafe room, notice, changed needs)."""
    exclude = set(avoid or ()) | ({b.room} if b.room else set())
    pick = choose_room(world, b, cfg, exclude=exclude)
    if not pick:
        return None
    room, _, why = pick
    return Action("move", {"booking_id": b.booking_id, "room": room, "from": b.room},
                  f"move {b.key} from {b.room} to {room}: {reason}", priority=0,
                  key=f"move:{b.key}:{b.room}->{room}")
