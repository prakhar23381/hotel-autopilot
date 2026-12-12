"""The Claude path end to end against a mocked Messages API (no network, no key needed)."""
import json

import anthropic
import httpx2

from hotel.llm.client import LLM
from hotel.llm.services import parse_comment, triage_message


def fake_llm(answer: dict | None, status: int = 200) -> LLM:
    def handler(request):
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "api_error", "message": "down"}})
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(answer)}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 10}})

    llm = LLM("claude-opus-5-5", enabled=False, timeout_s=5)
    llm.enabled = True
    llm._client = anthropic.AsyncAnthropic(api_key="x", max_retries=0, http_client=anthropic.DefaultAsyncHttpxClient(
        transport=httpx2.MockTransport(handler)))
    return llm


async def test_triage_uses_claude_and_still_enforces_rules():
    llm = fake_llm({"topics": ["room_problem"], "someone_could_get_hurt": False, "wants_money_back": True,
                    "needs_repair": True, "repair_room": 204, "broken_item": "shower", "room_unusable": False,
                    "guest_asks_to_move": False, "late_arrival_time": None, "early_checkin": False,
                    "reply_text": "So sorry! We will issue a full refund right away. Front Desk"})
    tri, esc, src, notes = await triage_message(llm, "Shower broken, I want my money back", "B1", 204, "Ann")
    assert src == "llm"
    assert esc is True and set(tri.topics) == {"room_problem", "refund"}
    assert "full refund" not in tri.reply_text and "manager" in tri.reply_text.lower()
    assert tri.repair_room == 204


async def test_triage_falls_back_when_claude_fails():
    llm = fake_llm(None, status=500)
    tri, esc, src, _ = await triage_message(llm, "There is smoke coming from the socket!", "B1", 204, "Ann")
    assert src == "rules" and esc and "safety" in tri.topics


async def test_comment_parse_keeps_floor_1_safety_net():
    llm = fake_llm({"affects_room": False, "min_room_type": None, "floors_allowed": [], "floors_preferred": [],
                    "floors_avoided": [], "rooms_preferred": [], "rooms_avoided": [], "same_floor_as_booking": None,
                    "notes": "nothing"})
    c, src = await parse_comment(llm, "My husband is in a wheelchair", "double", 0, False)
    assert src == "llm" and c.floors_allowed == [1]


async def test_comment_parse_clamps_bad_values():
    llm = fake_llm({"affects_room": True, "min_room_type": "family", "floors_allowed": [1, 9],
                    "floors_preferred": [], "floors_avoided": [], "rooms_preferred": [999, 305], "rooms_avoided": [],
                    "same_floor_as_booking": None, "notes": "kids"})
    c, _ = await parse_comment(llm, "We have three kids and need the ground floor", "double", 3, False)
    assert c.floors_allowed == [1] and c.rooms_preferred == [305] and c.min_room_type == "family"
