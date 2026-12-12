import os

import pytest

from hotel.config import Settings
from hotel.domain.clock import HotelClock
from hotel.state.world import World

os.environ.setdefault("HOTEL_API_KEY", "test-key")


class FixedClock(HotelClock):
    def __init__(self, t: float = 600.0):
        super().__init__()
        self.t = t

    def now(self) -> float:
        return self.t


@pytest.fixture
def cfg():
    return Settings("practice", overrides={"llm.enabled": False})


@pytest.fixture
def world():
    w = World(FixedClock(600.0))
    return w


def add(w: World, bid: str, room_type="single", step_free=False, children=0, comment=None, arrival=600.0,
        arrived=False, room=None):
    b, _ = w.upsert_booking({"booking_id": bid, "room_type": room_type, "step_free": step_free, "children": children,
                             "comment": comment, "arrival_time": arrival, "room": room}, source="event")
    if arrived:
        b.arrived_at = w.now()
    return b
