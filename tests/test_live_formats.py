"""Replays real data from practice day 1 (events and bookings saved from the live API)."""
import json
from pathlib import Path

from hotel.domain.clock import to_minutes
from hotel.domain.notice_text import notice_deadline, notice_hold_until
from hotel.llm.fallbacks import finalize, rule_triage
from hotel.llm.services import rule_notice
from hotel.state.world import World, event_seq

DATA = Path(__file__).parent / "data"
EVENTS = json.loads((DATA / "live_events_practice1.json").read_text())["events"]
NOTICE = ("A safety inspector is coming. Rooms 303 and 404 must be empty and clean at 16:41 and stay "
          "that way for one hour. Guests in those rooms need to be moved.")


def test_event_seq_and_redelivery():
    assert event_seq({"seq": 23, "event_id": "E22"}) == 23
    assert event_seq({"event_id": "E22"}) == 22
    w = World()
    signals = [s for ev in EVENTS for s in w.apply_event(ev)]
    msgs = [s[1].message_id for s in signals if s[0] == "message"]
    assert len(msgs) == len(set(msgs)) == 9              # M104 and M106 were delivered twice
    assert sum(1 for s in signals if s[0] == "notice") == 1
    assert w.booking("B1392").arrival_time == to_minutes("12:30")   # flat booking.changed


def test_lost_status_means_gave_up():
    w = World()
    w.merge_booking_report([{"booking_id": "B1", "guest": "X", "room_type": "single", "children": 0,
                             "step_free": False, "nights": 1, "status": "lost", "room": None}])
    assert w.booking("B1").gave_up


def test_inspector_notice_times():
    assert notice_deadline(NOTICE) == to_minutes("16:41")
    assert notice_hold_until(NOTICE, to_minutes("16:41")) == to_minutes("17:41")
    assert notice_deadline("Water leak on floor 2. By 15:00 no guests on floor 2.") == to_minutes("15:00")


def test_inspector_notice_rules_plan():
    plan = rule_notice(NOTICE)
    kinds = {a.type: a for a in plan.actions}
    assert set(kinds) == {"block_rooms", "relocate_guests", "force_clean"}
    assert all(sorted(a.rooms) == [303, 404] for a in plan.actions)
    assert (plan.deadline, plan.hold_until) == ("16:41", "17:41")


def test_inspector_notice_runs_and_releases(cfg, tmp_path):
    from hotel.planners.notice import NoticeRunner
    from hotel.journal import Journal
    w = World()
    for ev in EVENTS:
        w.apply_event(ev)
    n = w.notices[0]
    assert (n.deadline, n.hold_until) == (to_minutes("16:41"), to_minutes("17:41"))
    n.plan = rule_notice(n.text)
    n.plan_source = "rules"
    runner = NoticeRunner(w, cfg, Journal(tmp_path / "d.jsonl", echo=False))
    runner.apply(n)
    assert w.rooms[303].blocked and w.rooms[404].blocked and runner.forced_clean == {303, 404}
    w.clock.now = lambda: to_minutes("17:40")
    assert runner.release_due() == [] and w.rooms[303].blocked
    w.clock.now = lambda: to_minutes("17:42")
    assert sorted(runner.release_due()) == [303, 404]
    assert not w.rooms[303].blocked and not runner.forced_clean


def test_real_messages_rule_triage():
    texts = {e["data"]["message_id"]: e["data"]["text"] for e in EVENTS if e["type"] == "message.received"}
    out = {}
    for mid, text in texts.items():
        tri, esc, _ = finalize(rule_triage(text), text)
        out[mid] = (set(tri.topics), esc)
    assert "refund" in out["M105"][0] and out["M105"][1] is True
    assert "late_arrival" in out["M107"][0] and out["M107"][1] is False
    assert "lost_property" in out["M108"][0]
    assert "noise" in out["M103"][0]
    assert "early_checkin" in out["M102"][0]
    assert "room_problem" in out["M104"][0]
    assert "question" in out["M106"][0]


# ---- practice day 2 (12 Dec 2026, 90/100): the mistakes the website reported ----------------------------
from hotel.domain.constraints import rule_parse  # noqa: E402


def test_comment_floor_limits_are_requirements():
    c = rule_parse("Street noise keeps me awake, so please put us on floor 3 or higher.", "single")
    assert c.affects_room and c.floors_allowed == [3, 4]
    c = rule_parse("I am scared of heights, nothing above the second floor please.", "single")
    assert c.floors_allowed == [1, 2]
    assert rule_parse("My father uses a wheelchair.", "double").floors_allowed == [1]


def test_bigger_bed_is_one_size_up():
    c = rule_parse("My sister is joining me now, so we need a bigger bed than I booked.", "single")
    assert c.min_room_type == "double"
    assert rule_parse("We need a bigger room than we booked.", "double").min_room_type == "family"


def test_rosa_gets_floor_3_or_higher(cfg, world):
    from tests.conftest import add
    from hotel.planners.assignment import plan_assignments
    b = add(world, "B5088", "single", comment="Street noise keeps me awake, so please put us on floor 3 or higher.",
            arrived=True)
    b.constraints = rule_parse(b.comment, b.room_type)
    acts, _ = plan_assignments(world, cfg)
    assert acts and acts[0].params["room"] // 100 >= 3


def test_floor_limit_relaxed_after_long_wait(cfg, world):
    from tests.conftest import add
    from hotel.planners.assignment import plan_assignments
    b = add(world, "B1", "single", comment="please put us on floor 3 or higher", arrived=True)
    b.constraints = rule_parse(b.comment, b.room_type)
    for r in world.rooms.values():
        if r.floor >= 3:
            r.clean = False
    b.arrived_at = world.now() - 5
    assert plan_assignments(world, cfg)[0] == []              # keeps waiting for floor 3+ at first
    b.arrived_at = world.now() - 21
    acts, _ = plan_assignments(world, cfg)
    assert acts and "waited" in acts[0].reason


def test_safety_message_does_not_move_guest(cfg, world):
    from tests.conftest import add
    from hotel.llm.schemas import Triage
    from hotel.planners.service import plan_message_followups
    from hotel.state.world import Message
    add(world, "B5021", "single", arrived=True, room=401)
    text = "There is a burning smell coming from the power socket by my bed."
    tri, esc, _ = finalize(rule_triage(text), text)
    tri.room_unusable = True
    m = Message(message_id="M106", booking_id="B5021", text=text, received_at=world.now())
    m.triage = tri
    acts = plan_message_followups(world, m, cfg)
    assert esc and tri.needs_repair
    assert not any(a.kind == "move" for a in acts)


def test_practice2_message_topics():
    def topics(t):
        return finalize(rule_triage(t), t)[0]
    t = topics("No hot water this morning. Also what time does breakfast finish?")
    assert set(t.topics) == {"room_problem", "question"} and t.needs_repair
    t = topics("La ducha no funciona, sale muy poca agua. ¿Pueden venir a arreglarla?")
    assert t.topics == ["room_problem"] and t.needs_repair
    assert topics("My flight is delayed, I'll only get to you around 11pm. Will someone be there?").topics == ["late_arrival"]


def test_notice_rules_fill_gaps_in_claude_plan():
    from hotel.llm.schemas import NoticeAction, NoticePlan
    from hotel.llm.services import merge_notice_plans
    claude = NoticePlan(summary="x", deadline=None, actions=[NoticeAction(type="block_rooms", rooms=[303, 404])],
                        success_check="")
    m = merge_notice_plans(claude, rule_notice(NOTICE))
    assert {a.type for a in m.actions} == {"block_rooms", "relocate_guests", "force_clean"}
    assert sum(a.type == "block_rooms" for a in m.actions) == 1
    assert (m.deadline, m.hold_until) == ("16:41", "17:41")


def test_backend_choice(monkeypatch):
    from hotel.llm import client
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert client.pick_backend("auto") == "api"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(client.shutil, "which", lambda _: "/usr/bin/claude")
    assert client.pick_backend("auto") == "claude_cli"
    assert client.pick_backend("api") == "api"
