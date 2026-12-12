from tests.conftest import add

from hotel.planners.assignment import plan_assignments
from hotel.planners.housekeeping import plan_cleaning


def test_never_clean_occupied_and_respect_cleaner_count(world, cfg):
    for r in (101, 102, 103, 104):
        world.rooms[r].clean = False
        world.rooms[r].dirty_since = 500
    world.rooms[101].occupied_by = "guest"
    acts = plan_cleaning(world, cfg, [])
    rooms = [a.params["room"] for a in acts]
    assert 101 not in rooms and len(rooms) == 2


def test_waiting_guest_room_cleaned_first(world, cfg):
    for r in world.rooms.values():
        r.occupied_by = "X"
    for r in (101, 402):
        world.rooms[r].occupied_by = None
        world.rooms[r].clean = False
    world.rooms[101].dirty_since = 590      # newer
    world.rooms[402].dirty_since = 400      # older
    world.cleaners = 1
    add(world, "A", "single", step_free=True, arrived=True)
    _, needs = plan_assignments(world, cfg)
    acts = plan_cleaning(world, cfg, needs)
    assert acts[0].params["room"] == 101 and acts[0].priority == 0


def test_no_cleaning_when_all_cleaners_busy(world, cfg):
    world.rooms[101].cleaner_inside = True
    world.rooms[102].cleaning_sent_at = 590
    world.rooms[103].clean = False
    assert plan_cleaning(world, cfg, []) == []
