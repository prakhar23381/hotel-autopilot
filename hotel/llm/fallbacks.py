"""Keyword rules that stand in for Claude when it is off, slow or wrong, plus the reply safety check."""
from __future__ import annotations

import re

from .schemas import TOPICS, Triage

KW = {
    "safety": r"fire|smoke|burning|gas smell|smell of gas|\bgas\b|spark|electric shock|shock|exposed wire|live wire|"
              r"bleed|blood|injur|\bhurt|\bfell\b|fallen|slipp|broken glass|shattered|unconscious|can'?t breathe|"
              r"chest pain|allergic reaction|carbon monoxide|collaps|emergency|danger|unsafe|threat|attack|"
              r"ceiling (is )?(falling|collaps|crack)|faint|choking|scald|water (near|on|in) (the )?(socket|plug|electric)|"
              r"fuego|incendio|humo|herid|sangr|feu\b|fumée|incendie|bless[ée]|feuer|rauch|verletz|fuoco|fumo|ferit",
    "refund": r"refund|money back|reimburs|compensat|discount|charge ?back|overcharg|pay (me )?back|"
              r"credit (my|the) (card|account)|want (my|our) money|free night|waive|"
              r"reembolso|devoluci[oó]n|mi dinero|rembours|r[uü]ckerstatt|geld zur[uü]ck|rimborso",
    "room_problem": r"\bbroken\b|not working|doesn'?t work|does not work|stopped working|won'?t (turn|work|open|close|lock|flush|drain)|"
                    r"\bleak|no hot water|cold shower|\bheating\b|air ?con|\ba/?c\b|\btoilet|\bshower\b|\btv\b|television|"
                    r"\blights? (is |are )?(out|off|broken|flicker)|\bbulb|\block\b|key ?card|door (won'?t|doesn'?t|is broken|handle)|"
                    r"window (won'?t|doesn'?t|is broken|is stuck)|\bblocked\b|clogged|\bmou?ld|filthy|\bdirty\b|\bstain|"
                    r"\bfridge\b|\bkettle\b|radiator|\bsocket|\bsink\b|\btap\b|cracked|\bfan\b|smoke alarm|heater|"
                    r"cockroach|bed ?bugs?|insect|\bmice\b|\bmouse\b|no (towels|toilet paper)|"
                    # Spanish / French / German / Italian, for when Claude is off
                    r"no funciona|ducha|agua caliente|\broto\b|\brota\b|arregl|aire acondicionado|calefacci|inodoro|fuga|"
                    r"ne (marche|fonctionne) pas|douche|cass[ée]|r[ée]par|fuite|chauffage|climatisation|"
                    r"funktioniert nicht|kaputt|dusche|reparier|heizung|klimaanlage|"
                    r"non funziona|doccia|rott[oa]|ripar|riscaldamento|aria condizionata",
    "noise": r"nois|loud|party|music|shout|scream|bark|construction|drilling|banging|snor|can'?t sleep",
    "late_arrival": r"\blate\b|\bdelay|arriv\w* (after|around|at|by) ([01]?\d|2[0-3])|won'?t (make|get) (it|there) (until|before)|"
                    r"running behind|missed (my|our) (flight|train)",
    "early_checkin": r"early check|check[- ]in early|arrive early|arriving early|earlier than|before (the )?check[- ]in|"
                     r"room ready (before|early|by)",
    "lost_property": r"\blost\b|left (my|our|a)|forgot|missing|can'?t find|cannot find|lost and found",
    "question": r"\?|what time|where is|how do|is there|can i|could you tell|do you have|wifi|wi-fi|breakfast|parking",
}
_RX = {k: re.compile(v, re.I) for k, v in KW.items()}
_ROOM = re.compile(r"\broom\s*#?\s*(\d{3})\b", re.I)
_TIME = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")

PROMISE = re.compile(
    r"(we|i)('ll| will| shall| can| are going to| have)\s+(issue|give|process|arrange|offer|provide|refund|reimburse|"
    r"compensate|credit)[^.]{0,40}(refund|money|compensat|discount|credit|reimburs|free)"
    r"|you('ll| will) (get|receive|be given) (a |your |full |partial )?(refund|money back|compensation|discount|credit)"
    r"|(full|partial) refund (has been|is|will be)|refund (has been|is being|will be) (issued|processed|arranged)"
    r"|(complimentary|free) (night|stay|upgrade)|we('ll| will) waive|on the house",
    re.I)

TEMPLATES = {
    "safety": "Thank you for telling us right away. Please move away from the danger; a member of staff is on the "
              "way to you now, and if anyone is hurt or in immediate danger, please call emergency services. "
              "Our manager has been informed.",
    "refund": "Thank you for letting us know, and I'm sorry for the trouble. I've passed your request to our manager, "
              "who will contact you about it.",
    "room_problem": "I'm sorry about the problem in your room. Our repair person is on the way to fix it.",
    "noise": "I'm sorry you've been disturbed by noise. We're looking into it now and will do our best to keep it quiet.",
    "late_arrival": "Thank you for letting us know. Your room will be kept for you, so you can check in whenever you arrive.",
    "early_checkin": "Thank you for your message. We'll do our best to have your room ready as early as possible and "
                     "will assign it as soon as it's ready.",
    "lost_property": "I'm sorry to hear that. We've noted the details and our team will check for the item and get back to you.",
    "question": "Thank you for your question. Our front desk team is happy to help; please let us know if there's anything else you need.",
}
SIGN_OFF = "\n\nFront Desk"


def rule_triage(text: str) -> Triage:
    topics = [t for t in TOPICS if t != "question" and _RX[t].search(text)]
    if not topics and _RX["question"].search(text):
        topics = ["question"]
    elif topics and any(_INFO_Q.search(s) and not any(_RX[t].search(s) for t in topics)
                        for s in re.split(r"(?<=[.!?])\s+", text)):
        topics.append("question")
    if not topics:
        topics = ["question"]
    hurt = "safety" in topics
    money = "refund" in topics
    repair = needs_repair(text, topics, hurt)
    if repair and "room_problem" not in topics:
        topics.append("room_problem")
    room = None
    m = _ROOM.search(text)
    if m:
        room = int(m.group(1))
    late = None
    if "late_arrival" in topics:
        t = _TIME.search(text)
        late = f"{int(t.group(1)):02d}:{t.group(2)}" if t else None
    return Triage(topics=topics, someone_could_get_hurt=hurt, wants_money_back=money, needs_repair=repair,
                  repair_room=room, broken_item=None, room_unusable=hurt and repair, guest_asks_to_move=bool(
                      re.search(r"(move|change|switch|another|different) (me |us )?(to )?(a |another |different )?room", text, re.I)),
                  late_arrival_time=late, early_checkin="early_checkin" in topics,
                  reply_text=compose_template(topics))


_HOUSEKEEPING_ONLY = re.compile(r"\b(towels|toilet paper|dirty|filthy|stain\w*|pillows?|blankets?)\b", re.I)
_BROKEN = re.compile(r"broken|not working|stopped working|leak|cracked|won'?t|doesn'?t work|does not work|no hot water|"
                     r"no funciona|muy poca agua|arregl|roto|rota|ne (marche|fonctionne) pas|cass[ée]|r[ée]par|"
                     r"funktioniert nicht|kaputt|reparier|non funziona|rott[oa]|ripar", re.I)
# A separate information question inside a complaint ("No hot water. Also what time does breakfast finish?")
_INFO_Q = re.compile(r"what time|is there|are there|how much|where (is|are|can)|do you (have|serve|offer)|wi-?fi|"
                     r"breakfast|parking|\bpool\b|\bgym\b|restaurant|check-?out time|how (do|can) i", re.I)
_HAZARD = re.compile(r"wire|socket|spark|leak|ceiling|glass|lock|window|balcony|fan|smoke|heater|cracked|tray|floor", re.I)


def needs_repair(text: str, topics: list[str], hurt: bool) -> bool:
    """Send the repair person when something is broken, not when the room only needs housekeeping."""
    if hurt and _HAZARD.search(text):
        return True
    if "room_problem" not in topics:
        return False
    return bool(_BROKEN.search(text)) or not _HOUSEKEEPING_ONLY.search(text)


def compose_template(topics: list[str]) -> str:
    order = ["safety", "refund", "room_problem", "noise", "late_arrival", "early_checkin", "lost_property", "question"]
    parts = [TEMPLATES[t] for t in order if t in topics][:2] or [TEMPLATES["question"]]
    return " ".join(parts) + SIGN_OFF


def finalize(tri: Triage, text: str) -> tuple[Triage, bool, list[str]]:
    """Deterministic rules on top of any triage. Returns (triage, escalate, notes)."""
    notes = []
    topics = list(dict.fromkeys(tri.topics))
    # Keyword safety net: a clear danger word always adds safety.
    if _RX["safety"].search(text) and not tri.someone_could_get_hurt and "safety" not in topics:
        if re.search(r"fire|smoke|gas|spark|shock|exposed wire|bleed|unconscious|can'?t breathe|chest pain|"
                     r"carbon monoxide|collaps|broken glass", text, re.I):
            topics.append("safety")
            notes.append("safety added by keyword check")
    if tri.someone_could_get_hurt and "safety" not in topics:
        topics.append("safety")
    if tri.wants_money_back and "refund" not in topics:
        topics.append("refund")
    if _RX["refund"].search(text) and "refund" not in topics and re.search(r"refund|money back|compensat|reimburs", text, re.I):
        topics.append("refund")
        notes.append("refund added by keyword check")
    if tri.needs_repair and "room_problem" not in topics:
        topics.append("room_problem")
    topics = [t for t in TOPICS if t in topics] or ["question"]
    escalate = "refund" in topics or "safety" in topics
    reply = sanitize_reply(tri.reply_text, topics)
    if reply != tri.reply_text:
        notes.append("reply text replaced by the safe template")
    tri = tri.model_copy(update={"topics": topics, "reply_text": reply,
                                 "someone_could_get_hurt": "safety" in topics,
                                 "wants_money_back": "refund" in topics})
    return tri, escalate, notes


def sanitize_reply(text: str, topics: list[str]) -> str:
    text = (text or "").strip()
    if not text or PROMISE.search(text) or len(text) > 1200:
        return compose_template(topics)
    if "refund" in topics and "manager" not in text.lower():
        text += " I've passed your request to our manager, who will contact you."
    if "front desk" not in text.lower():
        text += SIGN_OFF
    return text
