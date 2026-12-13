"""The three language jobs: read a booking comment, triage a guest message, interpret the notice.
Each tries Claude first and falls back to rules, so an answer always comes back."""
from __future__ import annotations

import re

from ..domain.clock import fmt
from ..domain.constraints import Constraints, rule_parse
from ..domain.notice_text import notice_deadline, notice_hold_until
from ..domain.rooms import ROOMS
from .client import LLM
from .fallbacks import finalize, rule_triage
from .prompts import (COMMENT_SYSTEM, COMMENT_USER, NOTICE_SYSTEM, NOTICE_USER, TRIAGE_SYSTEM, TRIAGE_USER)
from .schemas import NoticeAction, NoticePlan, Triage


async def parse_comment(llm: LLM, comment: str, room_type, children, step_free) -> tuple[Constraints, str]:
    if not comment or not comment.strip():
        return Constraints(notes="No comment."), "rules"
    out = await llm.structured(
        COMMENT_SYSTEM,
        COMMENT_USER.format(room_type=room_type, children=children, step_free=step_free, comment=comment.strip()),
        Constraints, effort=llm_effort(llm, "fast"), max_tokens=2000, cache_key="comment")
    if out is None:
        return rule_parse(comment, room_type), "rules"
    out = Constraints.model_validate(out.model_dump())      # re-run validators (clamp floors/rooms)
    # Safety net: if the rules see a clear stairs/mobility need that Claude missed, keep floor 1.
    rules = rule_parse(comment, room_type)
    if rules.floors_allowed and not out.floors_allowed:
        out.floors_allowed = rules.floors_allowed
        out.affects_room = True
        out.notes += f" (floors {rules.floors_allowed} kept by the floor rule)"
    return out, "llm"


async def triage_message(llm: LLM, text: str, booking_id, room, guest) -> tuple[Triage, bool, str, list[str]]:
    out = await llm.structured(
        TRIAGE_SYSTEM, TRIAGE_USER.format(booking_id=booking_id, room=room or "unknown", guest=guest or "unknown",
                                          text=text.strip()),
        Triage, effort=llm_effort(llm, "fast"), max_tokens=3000)
    source = "llm"
    if out is None:
        out, source = rule_triage(text), "rules"
    tri, escalate, notes = finalize(out, text)
    return tri, escalate, source, notes


def fallback_triage(text: str) -> tuple[Triage, bool, str, list[str]]:
    tri, escalate, notes = finalize(rule_triage(text), text)
    return tri, escalate, "rules", notes


def state_summary(world) -> str:
    lines = []
    for r in world.rooms.values():
        b = world.booking_in_room(r.number)
        who = f"guest {b.key}" + (" (step_free)" if b and b.step_free else "") if b else (
            f"occupied by {r.occupied_by}" if r.occupied else "empty")
        lines.append(f"room {r.number} floor {r.floor} {r.type}: {who}, {'clean' if r.clean else 'dirty'}"
                     + (f", blocked: {r.blocked}" if r.blocked else ""))
    expected = [b for b in world.bookings.values() if b.expected]
    lines.append(f"Expected arrivals today: {len(expected)}. Cleaners: {world.cleaners}. Repair staff: {world.repair_staff}.")
    lines.append(f"Hotel time now: {fmt(world.now())}")
    return "\n".join(lines)


async def interpret_notice(llm: LLM, text: str, world) -> tuple[NoticePlan, str]:
    out = await llm.structured(
        NOTICE_SYSTEM, NOTICE_USER.format(received=fmt(world.now()), text=text, state=state_summary(world)),
        NoticePlan, effort=llm_effort(llm, "notice"), max_tokens=8000)
    rules = rule_notice(text)
    if out is None:
        return rules, "rules"
    return merge_notice_plans(out, rules), "llm"


def merge_notice_plans(llm_plan: NoticePlan, rules: NoticePlan) -> NoticePlan:
    """Safety net: a step the keyword rules are sure of (block / move out / clean the named rooms) is kept even
    if Claude left it out. In practice Claude once returned only block_rooms for 'rooms must be empty and clean'."""
    plan = llm_plan.model_copy(deep=True)
    have = {(a.type, r) for a in plan.actions for r in a.rooms} | {(a.type, f"f{f}") for a in plan.actions for f in a.floors}
    for a in rules.actions:
        if a.type == "manual":
            continue
        targets = [r for r in a.rooms] + [f"f{f}" for f in a.floors]
        if a.type in ("set_cleaners", "set_repair_staff"):
            if not any(x.type == a.type for x in plan.actions):
                plan.actions.append(a)
            continue
        missing = [t for t in targets if (a.type, t) not in have]
        if missing:
            plan.actions.append(a.model_copy(update={
                "rooms": [t for t in missing if isinstance(t, int)],
                "floors": [int(t[1:]) for t in missing if isinstance(t, str)],
                "note": (a.note + " (added by rules)").strip()}))
    plan.deadline = plan.deadline or rules.deadline
    plan.hold_until = plan.hold_until or rules.hold_until
    return plan


def rule_notice(text: str) -> NoticePlan:
    actions: list[NoticeAction] = []
    floors = sorted({int(f) for g in re.findall(r"floor\s*([1-4])|([1-4])(?:st|nd|rd|th) floor", text, re.I)
                     for f in g if f})
    rooms = sorted({int(r) for r in re.findall(r"\b(\d{3})\b", text) if int(r) in ROOMS})
    closing = re.search(r"clos|flood|leak|out of (service|order|use)|unavailable|unusable|evacuat|no power|"
                        r"power cut|inspect|do not use|don'?t use|maintenance|must be (empty|free|vacant)|"
                        r"be moved|vacate|keep\b.{0,30}\b(empty|free)", text, re.I)
    if closing and (floors or rooms):
        actions.append(NoticeAction(type="block_rooms", floors=floors, rooms=rooms, note="closed by notice"))
        actions.append(NoticeAction(type="relocate_guests", floors=floors, rooms=rooms, note="move guests out"))
        if re.search(r"\bclean", text, re.I):
            actions.append(NoticeAction(type="force_clean", floors=floors, rooms=rooms, note="must be clean"))
    m = re.search(r"(only|just)\s+(one|1|two|2)\s+cleaner|cleaner\w*\s+(is |are )?(sick|ill|off|away|absent|unavailable)",
                  text, re.I)
    if m:
        actions.append(NoticeAction(type="set_cleaners", value=1, note="fewer cleaners"))
    if re.search(r"repair (person|man|staff)\w* (is |are )?(sick|ill|off|away|unavailable)", text, re.I):
        actions.append(NoticeAction(type="set_repair_staff", value=0, note="no repair person"))
    if not actions:
        actions.append(NoticeAction(type="manual", note="Rules could not interpret this notice; a human must act."))
    dl = notice_deadline(text)
    hold = notice_hold_until(text, dl)
    return NoticePlan(summary=text[:200], deadline=fmt(dl) if dl is not None else None,
                      hold_until=fmt(hold) if hold is not None else None, actions=actions,
                      success_check="Check the affected rooms and guests by hand.")


def llm_effort(llm: LLM, kind: str) -> str:
    return getattr(llm, f"effort_{kind}", "low")
