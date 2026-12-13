"""Repairs and guest-message follow-ups."""
from __future__ import annotations

from ..domain.clock import to_minutes
from ..state.world import Message, RepairJob, World
from .assignment import Action, plan_relocation


def request_repair(world: World, room: int, reason: str, safety: bool = False, message_id=None) -> bool:
    """Queue a repair unless one for this room is already queued or running."""
    if any(j.room == room for j in world.repair_queue) or world.rooms[room].repair_sent_at is not None:
        for j in world.repair_queue:
            if j.room == room and safety:
                j.safety = True
        return False
    world.repair_queue.append(RepairJob(room=room, reason=reason, requested_at=world.now(), safety=safety,
                                        message_id=message_id))
    world.rooms[room].broken.append(reason)
    world.touch()
    return True


def plan_repairs(world: World, cfg) -> list[Action]:
    free = world.repair_staff - len(world.repairs_busy())
    if free <= 0 or not world.repair_queue:
        return []
    now = world.now()
    jobs = sorted(world.repair_queue, key=lambda j: (not j.safety, j.requested_at))
    out = []
    for j in jobs[:free]:
        waited = now - j.requested_at
        out.append(Action("repair", {"room": j.room},
                          f"repair room {j.room}: {j.reason}" + (" [SAFETY]" if j.safety else "")
                          + f" (requested {waited:.0f} min ago)",
                          priority=0 if j.safety else 1, key=f"repair:{j.room}:{int(j.requested_at)}"))
    return out


def plan_message_followups(world: World, m: Message, cfg) -> list[Action]:
    """Things to do because of a triaged message (before the reply goes out)."""
    tri = m.triage
    out: list[Action] = []
    b = world.booking(m.booking_id)
    room = tri.repair_room if tri.repair_room in world.rooms else (b.room if b and b.room else None)
    safety = "safety" in tri.topics
    if tri.needs_repair and room:
        item = tri.broken_item or "reported problem"
        if request_repair(world, room, f"{item} (message {m.key})", safety=safety, message_id=m.message_id):
            out.append(Action("note", {}, f"queued repair for room {room}: {item}" + (" [SAFETY]" if safety else "")))
    if b and b.in_house and b.room and cfg.rule("auto_relocate_unsafe", False):
        must_move = safety and tri.room_unusable
        if must_move:
            world.rooms[b.room].blocked = "unsafe until repaired"
            mv = plan_relocation(world, b, cfg, "room is unsafe (message " + m.key + ")")
            if mv:
                out.append(mv)
    if b and tri.late_arrival_time and b.expected:
        t = to_minutes(tri.late_arrival_time)
        if t is not None:
            b.arrival_time = t
            out.append(Action("note", {}, f"{b.key} will arrive late (~{tri.late_arrival_time}); room is kept"))
    return out
