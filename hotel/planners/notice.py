"""Carry out a notice plan. Static steps (block rooms, change staff numbers) run once;
relocations keep being retried every planner tick until done or the deadline passes."""
from __future__ import annotations

from ..domain.clock import fmt, to_minutes
from ..domain.rooms import ROOMS
from ..state.world import Notice, World
from .assignment import Action, plan_relocation
from .service import request_repair


def rooms_of(act) -> set[int]:
    rooms = {r for r in act.rooms if r in ROOMS}
    for f in act.floors:
        rooms |= {r for r in ROOMS if r // 100 == f}
    return rooms


class NoticeRunner:
    def __init__(self, world: World, cfg, journal):
        self.world = world
        self.cfg = cfg
        self.journal = journal
        self.forced_clean: set[int] = set()
        self.pending_moves: dict[str, str] = {}      # booking key -> reason
        self.avoid_rooms: set[int] = set()

    def apply(self, n: Notice) -> None:
        """Run the static parts of the plan once."""
        plan = n.plan
        if n.deadline is None and plan.deadline:
            n.deadline = to_minutes(plan.deadline)
        n.status = "executing"
        self.journal.alert(f"NOTICE plan ({n.plan_source}): {plan.summary} | deadline {fmt(n.deadline)}")
        for act in plan.actions:
            rooms = rooms_of(act)
            label = f"{act.type} rooms={sorted(rooms) or '-'} bookings={act.booking_ids or '-'} value={act.value} {act.note}"
            if act.type == "block_rooms":
                for r in rooms:
                    self.world.rooms[r].blocked = f"notice: {act.note or 'closed'}"
                self.avoid_rooms |= rooms
            elif act.type == "unblock_rooms":
                for r in rooms:
                    self.world.rooms[r].blocked = None
                self.avoid_rooms -= rooms
            elif act.type == "relocate_guests":
                for b in self.world.bookings.values():
                    if b.in_house and (b.room in rooms or b.key in act.booking_ids):
                        self.pending_moves[b.key] = f"notice: {act.note or plan.summary}"
                    elif b.expected and b.room in rooms:
                        b.room = None        # pre-assigned there: choose again later
            elif act.type == "set_cleaners" and act.value is not None:
                self.cfg.set("rules.cleaners", int(act.value))
                self.world.cleaners = int(act.value)
            elif act.type == "set_repair_staff" and act.value is not None:
                self.cfg.set("rules.repair_staff", int(act.value))
                self.world.repair_staff = int(act.value)
            elif act.type == "force_clean":
                self.forced_clean |= rooms
            elif act.type == "force_repair":
                for r in rooms:
                    request_repair(self.world, r, f"notice: {act.note}", safety=True)
            elif act.type == "set_booking_constraints" and act.constraints:
                for bid in act.booking_ids:
                    b = self.world.booking(bid)
                    if b:
                        b.extra_constraints = act.constraints
                        if b.in_house:
                            self.pending_moves.setdefault(b.key, f"notice changed needs: {act.constraints.notes}")
            elif act.type == "manual":
                self.journal.alert(f"NOTICE needs a human: {act.note}")
                n.status = "manual"
            n.executed.append(label)
            self.journal.action(f"notice step: {label}")
        self.world.touch()

    def plan_moves(self) -> list[Action]:
        out = []
        done = []
        for key, reason in self.pending_moves.items():
            b = self.world.booking(key)
            if not b or not b.in_house:
                done.append(key)
                continue
            from .assignment import hard_ok
            ok, _ = hard_ok(self.world.rooms[b.room], b, self.cfg)
            if ok and b.room not in self.avoid_rooms:
                done.append(key)
                continue
            mv = plan_relocation(self.world, b, self.cfg, reason, avoid=self.avoid_rooms)
            if mv:
                out.append(mv)
        for k in done:
            self.pending_moves.pop(k, None)
        return out

    def progress(self) -> str:
        if not self.pending_moves:
            return "all moves done"
        return f"{len(self.pending_moves)} guest(s) still to move: {', '.join(self.pending_moves)}"
