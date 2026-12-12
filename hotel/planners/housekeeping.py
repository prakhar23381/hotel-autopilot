"""Cleaning: every dirty room within 4 hours, rooms needed soonest first.
Never a cleaner in an occupied room; never more cleaners than we have."""
from __future__ import annotations

from ..domain.rooms import fits
from ..state.world import World
from .assignment import Action, Need, demand, needs_of


def plan_cleaning(world: World, cfg, needs: list[Need], forced: set[int] | None = None) -> list[Action]:
    free = world.cleaners - len(world.cleaners_busy())
    if free <= 0:
        return []
    now = world.now()
    limit = float(cfg.rule("dirty_limit_minutes", 240))
    clean_blocked = bool(cfg.rule("clean_blocked_rooms", False))
    forced = forced or set()
    emergency = {r for n in needs for r in n.dirty_candidates}
    dem = demand(world, cfg, horizon=180)
    upcoming_types = [needs_of(b, cfg) for b in world.bookings.values()
                      if b.expected and b.room is None and b.arrival_time is not None
                      and b.arrival_time - now <= 180]

    def ready_supply(pred) -> int:
        return sum(1 for r in world.rooms.values()
                   if r.clean and not r.blocked and not world.room_taken(r.number) and pred(r))

    candidates = []
    for r in world.rooms.values():
        if r.clean or r.cleaner_inside or r.cleaning_sent_at is not None:
            continue
        if world.room_taken(r.number):
            continue                                     # never clean where a guest is staying
        if r.blocked and not clean_blocked and r.number not in forced:
            continue
        age = now - (r.dirty_since if r.dirty_since is not None else now)
        score = age
        why = [f"dirty {age:.0f} min"]
        if r.number in emergency:
            score += 10000
            why.insert(0, "a guest is waiting for this room")
        if r.number in forced:
            score += 5000
            why.insert(0, "notice asks for it")
        if age >= limit - 75:
            score += 2000
            why.insert(0, "close to the 4-hour limit")
        # Upcoming guests who could use this room, against clean rooms already available for them.
        users = [1 for t, floors in upcoming_types if fits(r.number, t) and (floors is None or r.floor in floors)]
        if users:
            have = ready_supply(lambda x: True)
            if r.floor == 1 and dem["floor1"] > ready_supply(lambda x: x.floor == 1):
                score += 600
                why.append("step-free guests coming")
            if r.type == "family" and dem["family"] > ready_supply(lambda x: x.type == "family"):
                score += 500
                why.append("family coming")
            if len(users) > have:
                score += 300
                why.append("arrivals soon")
        candidates.append((score, r.number, why))

    candidates.sort(reverse=True)
    actions = []
    for score, room, why in candidates[:free]:
        urgent = score >= 10000
        actions.append(Action("clean", {"room": room}, f"clean room {room}: {', '.join(why)}",
                              priority=0 if urgent else 1, key=f"clean:{room}"))
    return actions
