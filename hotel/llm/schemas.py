"""Structured outputs. Claude must answer in exactly these shapes; code checks them again after."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..domain.constraints import Constraints

Topic = Literal["room_problem", "noise", "late_arrival", "early_checkin", "refund", "lost_property", "safety", "question"]
TOPICS: tuple[str, ...] = ("room_problem", "noise", "late_arrival", "early_checkin", "refund", "lost_property",
                           "safety", "question")


class Triage(BaseModel):
    topics: list[Topic] = Field(description="EVERY topic that applies.")
    someone_could_get_hurt: bool = Field(description="True if anyone could be physically harmed.")
    wants_money_back: bool = Field(description="Refund, compensation, discount or a charge removed.")
    needs_repair: bool = Field(description="Something in a room is broken and the repair person should go.")
    repair_room: int | None = Field(None, description="Room number that needs the repair, if stated.")
    broken_item: str | None = Field(None, description="What is broken, in a few words.")
    room_unusable: bool = Field(False, description="The guest cannot safely or reasonably stay in the room until fixed.")
    guest_asks_to_move: bool = Field(False, description="The guest asks for a different room.")
    late_arrival_time: str | None = Field(None, description="New arrival time HH:MM if the guest says they arrive late.")
    early_checkin: bool = Field(False)
    reply_text: str = Field(description="The reply to send the guest: 2-4 short, warm sentences.")


class NoticeAction(BaseModel):
    type: Literal["block_rooms", "unblock_rooms", "relocate_guests", "set_cleaners", "set_repair_staff",
                  "force_clean", "force_repair", "set_booking_constraints", "manual"]
    rooms: list[int] = Field(default_factory=list, description="Room numbers the action applies to.")
    floors: list[int] = Field(default_factory=list, description="Whole floors the action applies to.")
    booking_ids: list[str] = Field(default_factory=list)
    value: int | None = Field(None, description="Number for set_cleaners / set_repair_staff.")
    constraints: Constraints | None = Field(None, description="For set_booking_constraints.")
    note: str = Field("", description="Why; for 'manual', exactly what a human must do.")


class NoticePlan(BaseModel):
    summary: str = Field(description="The notice in one plain sentence.")
    deadline: str | None = Field(None, description="Deadline as HH:MM hotel time, if any.")
    hold_until: str | None = Field(None, description="HH:MM until which the notice's conditions must keep holding "
                                   "(e.g. 'at 16:41 and stay that way for one hour' -> 17:41). Blocked rooms are "
                                   "released then. Null if the notice gives no end.")
    actions: list[NoticeAction]
    success_check: str = Field(description="How to tell the notice has been dealt with.")
