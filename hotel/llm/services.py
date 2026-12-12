"""The three language jobs: read a booking comment, triage a guest message, interpret the notice.
Each tries Claude first and falls back to rules, so an answer always comes back."""
from __future__ import annotations

import re

from ..domain.clock import fmt
from ..domain.constraints import Constraints, rule_parse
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
        return rule_parse(comment), "rules"
    out = Constraints.model_validate(out.model_dump())      # re-run validators (clamp floors/rooms)
    # Safety net: if the rules see a clear stairs/mobility need that Claude missed, keep floor 1.
    rules = rule_parse(comment)
    if rules.floors_allowed == [1] and not out.floors_allowed:
        out.floors_allowed = [1]
        out.affects_room = True
        out.notes += " (floor 1 kept by the stairs rule)"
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
    if out is not None:
        return out, "llm"
    return rule_notice(text), "rules"


def rule_notice(text: str) -> NoticePlan:
    actions: list[NoticeAction] = []
    floors = sorted({int(f) for g in re.findall(r"floor\s*([1-4])|([1-4])(?:st|nd|rd|th) floor", text, re.I)
                     for f in g if f})
    rooms = sorted({int(r) for r in re.findall(r"\b(\d{3})\b", text) if int(r) in ROOMS})
    closing = re.search(r"clos|flood|leak|out of (service|order|use)|unavailable|unusable|evacuat|no power|"
                        r"power cut|inspection|do not use|don'?t use|maintenance", text, re.I)
    if closing and (floors or rooms):
        actions.append(NoticeAction(type="block_rooms", floors=floors, rooms=rooms, note="closed by notice"))
        actions.append(NoticeAction(type="relocate_guests", floors=floors, rooms=rooms, note="move guests out"))
    m = re.search(r"(only|just)\s+(one|1|two|2)\s+cleaner|cleaner\w*\s+(is |are )?(sick|ill|off|away|absent|unavailable)",
                  text, re.I)
    if m:
        actions.append(NoticeAction(type="set_cleaners", value=1, note="fewer cleaners"))
    if re.search(r"repair (person|man|staff)\w* (is |are )?(sick|ill|off|away|unavailable)", text, re.I):
        actions.append(NoticeAction(type="set_repair_staff", value=0, note="no repair person"))
    if not actions:
        actions.append(NoticeAction(type="manual", note="Rules could not interpret this notice; a human must act."))
    t = re.search(r"(?:by|before|until)\s*(\d{1,2}:\d{2})", text)
    return NoticePlan(summary=text[:200], deadline=t.group(1) if t else None, actions=actions,
                      success_check="Check the affected rooms and guests by hand.")


def llm_effort(llm: LLM, kind: str) -> str:
    return getattr(llm, f"effort_{kind}", "low")
