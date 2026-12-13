"""Room requirements that come from a booking's flags and its free-text comment."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .rooms import ROOMS, bigger, norm_type


class Constraints(BaseModel):
    """What a comment says about which room suits the guest. Also the LLM's output schema."""

    affects_room: bool = Field(False, description="True only if the comment changes which room suits the guest.")
    min_room_type: Literal["single", "double", "family"] | None = Field(
        None, description="Smallest room type the comment implies (e.g. 'travelling with two kids' -> family).")
    floors_allowed: list[int] = Field(
        default_factory=list,
        description="HARD: the guest can only use these floors (e.g. cannot use stairs -> [1]). Empty = any.")
    floors_preferred: list[int] = Field(default_factory=list, description="Soft wish, e.g. 'high floor, nice view' -> [3, 4].")
    floors_avoided: list[int] = Field(default_factory=list, description="Soft wish to avoid these floors.")
    rooms_preferred: list[int] = Field(default_factory=list, description="Specific room numbers wished for.")
    rooms_avoided: list[int] = Field(default_factory=list, description="Specific room numbers to avoid.")
    same_floor_as_booking: str | None = Field(None, description="booking_id of another booking to be on the same floor as.")
    notes: str = Field("", description="One short sentence explaining the interpretation.")

    @field_validator("floors_allowed", "floors_preferred", "floors_avoided")
    @classmethod
    def _floors(cls, v: list[int]) -> list[int]:
        return sorted({int(f) for f in v if 1 <= int(f) <= 4})

    @field_validator("rooms_preferred", "rooms_avoided")
    @classmethod
    def _rooms(cls, v: list[int]) -> list[int]:
        return sorted({int(r) for r in v if int(r) in ROOMS})


# --------------------------------------------------------------------------
# Keyword rules: used when Claude is off, slow, or fails. Deliberately cautious.
# --------------------------------------------------------------------------
_GROUND = re.compile(
    r"wheel ?chair|mobility|can'?t (do|use|manage|climb) (the )?stairs|cannot (use|climb) stairs|no stairs|"
    r"ground floor|first floor|step[- ]?free|walking (frame|stick)|crutch|zimmer|disab|accessib|"
    r"bad (knee|hip|leg)|elderly|pregnan|pushchair|stroller|pram",
    re.I)
_HIGH = re.compile(r"high(er)? floor|top floor|view|upper floor|away from the street", re.I)
_NOT_HIGH = re.compile(r"(afraid|scared|fear) of height|vertigo|not too high|low floor|lower floor", re.I)
_FAMILY = re.compile(r"(\b[2-9]\b|two|three|four|several) (kids|children|little ones)|family room|whole family|cot and|extra beds?", re.I)
_DOUBLE = re.compile(r"\b(kid|child|baby|infant|toddler|son|daughter|partner|wife|husband|cot)\b|double bed|two of us|couple|"
                     r"\bis joining\b|joining (me|us)|plus one|extra person|one more (person|guest)", re.I)
# "we need a bigger bed/room than I booked": one size up from the booking
_BIGGER = re.compile(r"(bigger|larger) (bed|room)|more (space|room) than|upgrade|\bis joining\b|joining (me|us)|"
                     r"plus one|extra (person|guest)|one more (person|guest)", re.I)

# Explicit floor limits are requirements, not wishes ("floor 3 or higher", "nothing above the second floor").
_ORD = {"ground": 1, "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
        "top": 4, "1": 1, "2": 2, "3": 3, "4": 4}
_F = r"(?:floor\s*(?P<{0}a>[1-4])|(?:the\s+)?(?P<{0}b>ground|first|second|third|fourth|top|[1-4](?:st|nd|rd|th))\s+floor)"
_AT_LEAST = re.compile(_F.format("x") + r"\s*(?:or|and)\s*(?:higher|above|up(?:wards)?)|"
                       r"(?:at least|not below|nothing below|no lower than|minimum)\s+(?:on\s+)?" + _F.format("y"), re.I)
_AT_MOST = re.compile(_F.format("x") + r"\s*(?:or|and)\s*(?:lower|below|down)|"
                      r"(?:nothing|not|no higher|no room)\s+(?:above|higher than|over)\s+" + _F.format("y") +
                      r"|(?:at most|maximum|no higher than)\s+(?:on\s+)?" + _F.format("z"), re.I)


def _floor_of_match(m: re.Match) -> int | None:
    for k, v in m.groupdict().items():
        if v:
            return _ORD.get(v.lower())
    return None
_ROOM = re.compile(r"\broom\s*(\d{3})\b", re.I)
_BOOKING_REF = re.compile(r"\b(?:booking|reservation)\s*#?\s*([A-Za-z0-9-]{2,})", re.I)
_FLOOR_N = re.compile(r"floor\s*([1-4])|([1-4])(?:st|nd|rd|th) floor", re.I)


def rule_parse(comment: str | None, booked: str | None = None) -> Constraints:
    if not comment or not comment.strip():
        return Constraints(notes="No comment.")
    c = Constraints()
    notes = []
    lo, hi = _AT_LEAST.search(comment), _AT_MOST.search(comment)
    if lo and _floor_of_match(lo):
        f = _floor_of_match(lo)
        c.floors_allowed = list(range(f, 5))
        notes.append(f"needs floor {f} or higher")
    elif hi and _floor_of_match(hi):
        f = _floor_of_match(hi)
        c.floors_allowed = list(range(1, f + 1))
        notes.append(f"needs floor {f} or lower")
    if c.floors_allowed and _GROUND.search(comment) and 1 in c.floors_allowed:
        c.floors_allowed = [1]
        notes.append("needs floor 1 (stairs/mobility)")
    elif c.floors_allowed:
        pass
    elif _GROUND.search(comment):
        c.floors_allowed = [1]
        notes.append("needs floor 1 (stairs/mobility)")
    elif _NOT_HIGH.search(comment):
        c.floors_preferred = [1, 2]
        c.floors_avoided = [3, 4]
        notes.append("prefers a low floor")
    elif _HIGH.search(comment):
        c.floors_preferred = [3, 4]
        notes.append("prefers a high floor")
    if _FAMILY.search(comment):
        c.min_room_type = "family"
        notes.append("needs a family room")
    elif _BIGGER.search(comment) and norm_type(booked):
        c.min_room_type = {"single": "double", "double": "family", "family": "family"}[norm_type(booked)]
        notes.append(f"needs a bigger room than the booked {norm_type(booked)}")
    elif _DOUBLE.search(comment):
        c.min_room_type = "double"
        notes.append("needs at least a double")
    for m in _ROOM.finditer(comment):
        r = int(m.group(1))
        if r in ROOMS:
            if re.search(rf"(not|avoid|don'?t)[^.]*{r}", comment, re.I):
                c.rooms_avoided.append(r)
            else:
                c.rooms_preferred.append(r)
    if re.search(r"same floor|next to|near|close to|together with", comment, re.I):
        m = _BOOKING_REF.search(comment)
        if m:
            c.same_floor_as_booking = m.group(1)
            notes.append(f"same floor as {m.group(1)}")
    c.affects_room = bool(c.floors_allowed or c.floors_preferred or c.min_room_type or c.rooms_preferred
                          or c.rooms_avoided or c.same_floor_as_booking)
    c.notes = "; ".join(notes) or "Comment does not affect the room."
    return Constraints.model_validate(c.model_dump())


def required_type(booked: str | None, children: int, c: Constraints | None, children_hard_rule: bool) -> str:
    t = norm_type(booked) or "single"
    if c and c.min_room_type:
        t = bigger(t, c.min_room_type)
    if children_hard_rule and children:
        t = bigger(t, "family" if children >= 3 else "double")
    return t
