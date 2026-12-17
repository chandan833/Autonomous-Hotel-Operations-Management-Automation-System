from __future__ import annotations
from dataclasses import dataclass, field

TYPE_RANK = {"single": 1, "double": 2, "family": 3}


def room_type(number: int) -> str:
    """Single: ends 1/2. Double: ends 3/4. Family: ends 5. (Business rule from the brief.)"""
    d = number % 10
    if d in (1, 2): return "single"
    if d in (3, 4): return "double"
    if d == 5: return "family"
    raise ValueError(f"Room {number} has no valid type")


def room_floor(number: int) -> int:
    return number // 100 if number >= 100 else (number - 1) // 5 + 1


@dataclass
class Room:
    number: int
    clean: bool = True
    occupied: bool = False
    damaged: bool = False

    @property
    def floor(self): return room_floor(self.number)
    @property
    def type(self): return room_type(self.number)


@dataclass
class Booking:
    id: str
    guest: str = ""
    type: str | None = None          # booked room type
    step_free: bool = False
    comments: str = ""
    status: str = "confirmed"        # confirmed|arrived|checked_in|checked_out|cancelled
    room: int | None = None
    arrival: int | None = None       # minutes since midnight
    departure: int | None = None
    arrived_at: int | None = None


@dataclass
class Event:
    id: int
    kind: str                        # normalized kind, see adapter.EVENT_KINDS
    time: int | None
    data: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


@dataclass
class Message:
    id: str
    text: str
    booking_id: str | None = None
    time: int | None = None
    topic: str = "question"
    deadline: int | None = None
    replied: bool = False
