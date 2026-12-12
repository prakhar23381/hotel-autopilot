from tests.conftest import add

from hotel.domain.constraints import rule_parse
from hotel.planners.assignment import choose_room, plan_assignments


def occupy(w, *rooms):
    for r in rooms:
        w.rooms[r].occupied_by = f"X{r}"


def test_step_free_goes_to_floor_1(world, cfg):
    b = add(world, "A", "double", step_free=True, arrived=True)
    room, _, _ = choose_room(world, b, cfg)
    assert room // 100 == 1 and room % 10 in (3, 4, 5)


def test_never_smaller_room(world, cfg):
    occupy(world, *[r for r in world.rooms if r % 10 in (3, 4, 5)])
    b = add(world, "A", "double", arrived=True)
    assert choose_room(world, b, cfg) is None


def test_dirty_or_cleaner_inside_rooms_are_not_given(world, cfg):
    for r in world.rooms.values():
        if r.number != 101 and r.number != 102:
            r.occupied_by = "X"
    world.rooms[101].clean = False
    world.rooms[102].cleaner_inside = True
    b = add(world, "A", "single", arrived=True)
    actions, needs = plan_assignments(world, cfg)
    assert actions == [] and needs[0].dirty_candidates == [101] and needs[0].cleaning_candidates == [102]


def test_floor_1_kept_for_step_free_guests(world, cfg):
    add(world, "S1", "single", step_free=True, arrival=700)
    add(world, "S2", "single", step_free=True, arrival=720)
    b = add(world, "A", "single", arrived=True)
    room, _, why = choose_room(world, b, cfg)
    assert room // 100 != 1


def test_family_room_kept_for_family(world, cfg):
    add(world, "F", "family", arrival=700)
    occupy(world, *[r for r in world.rooms if r % 10 in (1, 2, 3, 4)])
    b = add(world, "A", "single", arrived=True)
    room, _, _ = choose_room(world, b, cfg)      # only family rooms left: allowed, but not 105-on-floor-1 first
    assert room % 10 == 5


def test_comment_hard_floor_is_respected(world, cfg):
    b = add(world, "A", "single", comment="I use crutches, no stairs please", arrived=True)
    b.constraints = rule_parse(b.comment)
    room, _, _ = choose_room(world, b, cfg)
    assert room // 100 == 1


def test_comment_soft_preference(world, cfg):
    b = add(world, "A", "double", comment="High floor with a view please", arrived=True)
    b.constraints = rule_parse(b.comment)
    room, _, _ = choose_room(world, b, cfg)
    assert room // 100 in (3, 4)


def test_two_waiting_guests_never_get_the_same_room(world, cfg):
    occupy(world, *[r for r in world.rooms if r not in (101, 203)])
    add(world, "A", "single", step_free=True, arrived=True)
    add(world, "B", "single", arrived=True)
    actions, needs = plan_assignments(world, cfg)
    rooms = [a.params["room"] for a in actions]
    assert sorted(rooms) == [101, 203] and not needs
    assert {a.params["booking_id"]: a.params["room"] for a in actions}["A"] == 101


def test_blocked_rooms_are_not_used(world, cfg):
    for r in world.rooms.values():
        if r.floor != 2:
            r.occupied_by = "X"
    world.rooms[201].blocked = "notice"
    b = add(world, "A", "single", arrived=True)
    assert choose_room(world, b, cfg)[0] == 202
