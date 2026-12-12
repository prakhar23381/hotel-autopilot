"""The hotel's fixed facts: 20 rooms, 4 floors, room type from the last digit."""
from __future__ import annotations

ROOMS: list[int] = [floor * 100 + n for floor in range(1, 5) for n in range(1, 6)]
TYPES = ("single", "double", "family")
SIZE = {"single": 1, "double": 2, "family": 3}


def floor_of(room: int) -> int:
    return room // 100


def type_of(room: int) -> str:
    last = room % 10
    if last in (1, 2):
        return "single"
    if last in (3, 4):
        return "double"
    return "family"


def norm_type(value) -> str | None:
    """Turn whatever the API sends ('Double', 'FAMILY', 'twin') into single/double/family."""
    if value is None:
        return None
    s = str(value).strip().lower()
    if "fam" in s:
        return "family"
    if "doub" in s or "twin" in s:
        return "double"
    if "sing" in s:
        return "single"
    return None


def size(room_type: str | None) -> int:
    return SIZE.get(norm_type(room_type) or "single", 1)


def bigger(a: str | None, b: str | None) -> str:
    a, b = norm_type(a) or "single", norm_type(b) or "single"
    return a if SIZE[a] >= SIZE[b] else b


def fits(room: int, needed_type: str | None) -> bool:
    """A guest may get a bigger room than booked, never a smaller one."""
    return SIZE[type_of(room)] >= size(needed_type)


def valid_room(value) -> int | None:
    try:
        r = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return r if r in ROOMS else None
