from hotel.state.world import World


def ev(i, etype, data, at="10:00"):
    return {"seq": i, "event_id": f"E{i}", "type": etype, "occurred_at": at, "data": data}


def test_event_flow(world):
    world.apply_event(ev(1, "booking.created", {"booking_id": "B1", "room_type": "Double", "step_free": False,
                                                "arrival_time": "11:00", "comment": "quiet please"}))
    assert world.booking("B1").room_type == "double"
    sig = world.apply_event(ev(2, "guest.arrived", {"booking_id": "B1"}, "11:02"))
    assert world.booking("B1").waiting and sig[0][0] == "arrived"
    world.booking("B1").room = 203
    world.apply_event(ev(3, "guest.checked_out", {"booking_id": "B1", "room": 203}, "15:00"))
    r = world.rooms[203]
    assert not r.clean and r.dirty_since == 900 and not world.booking("B1").active
    world.apply_event(ev(4, "cleaning.finished", {"room": 203}, "15:30"))
    assert world.rooms[203].clean


def test_duplicate_events_are_applied_once(world):
    e = ev(7, "message.received", {"message_id": "M1", "booking_id": "B1", "text": "There is smoke!"})
    assert world.apply_event(e)
    assert world.apply_event(e) == []
    assert world.messages["M1"].urgent_hint


def test_booking_changed_formats(world):
    world.apply_event(ev(1, "booking.created", {"booking_id": "B1", "room_type": "single"}))
    world.apply_event(ev(2, "booking.changed", {"booking_id": "B1", "changes": {"step_free": True}}))
    assert world.booking("B1").step_free
    world.apply_event(ev(3, "booking.changed", {"booking_id": "B1", "changes": [{"field": "room_type", "new": "family"}]}))
    assert world.booking("B1").room_type == "family"
    world.apply_event(ev(4, "booking.changed", {"booking_id": "B1", "comment": "wheelchair user"}))
    assert world.booking("B1").comment == "wheelchair user"


def test_stale_report_does_not_override_events(world):
    world.apply_event(ev(1, "booking.created", {"booking_id": "B1", "room_type": "family", "step_free": True}))
    world.merge_booking_report([{"booking_id": "B1", "room_type": "single", "step_free": False, "status": "booked"}])
    b = world.booking("B1")
    assert b.room_type == "family" and b.step_free


def test_rooms_snapshot_links_occupant(world):
    world.merge_booking_report([{"booking_id": "B9", "room_type": "single", "status": "in_house"}])
    world.apply_rooms([{"room": 101, "floor": 1, "type": "single", "occupied_by": "B9", "clean": True,
                        "cleaner_inside": False}])
    assert world.booking("B9").room == 101 and world.booking("B9").in_house


def test_notice_deadline_parsed(world):
    world.apply_event(ev(1, "notice", {"text": "Close floor 2 by 15:00 because of a leak"}))
    assert world.notices[0].deadline == 900
