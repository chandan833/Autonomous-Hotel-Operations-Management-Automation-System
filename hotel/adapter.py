"""ALL API-shape assumptions live here. The real schemas were not observable (the practice day was
already finished when probed), so every parser is alias-tolerant and every POST body is built in one place.
Once real payloads are known, only this file should need changes.
"""
from __future__ import annotations
import logging, re
from .models import Room, Booking, Event, room_type

log = logging.getLogger("hotel.adapter")

ASSUMPTIONS = [
    "GET /rooms -> list or {'rooms': [...]}; fields: number|room|room_number|id, status/clean/occupied/damaged.",
    "GET /bookings -> list or {'bookings': [...]}; fields: id|booking_id, room_type|type, step_free, comments, status, room.",
    "GET /events?after=N -> list or {'events': [...]}; each has id|event_id, type|kind, hotel_time|time.",
    "GET /status -> {'finished': bool, 'hotel_time': 'HH:MM', 'ends_at': 'HH:MM'} (observed).",
    "Hotel time strings are 'HH:MM' (or ISO with a time part).",
    "POST /assign body {'booking_id', 'room'}; /clean {'room'}; /repair {'room'}; /reply {'message_id','text','topic','escalate'}.",
    "Room numbers 101-105..401-405 (or 1-20): floor = n//100, or (n-1)//5+1.",
]


def pick(d: dict, *keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def parse_time(v) -> int | None:
    if v is None: return None
    if isinstance(v, (int, float)): return int(v)
    m = re.search(r"(\d{1,2}):(\d{2})", str(v))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def fmt_time(m: int | None) -> str:
    return "--:--" if m is None else f"{m // 60:02d}:{m % 60:02d}"


def _items(raw, key):
    if isinstance(raw, list): return raw
    if isinstance(raw, dict):
        for k in (key, "items", "data", "results"):
            if isinstance(raw.get(k), list): return raw[k]
    raise ValueError(f"Unexpected shape for {key}")


def _bool(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "y")


def _each(items, parse) -> list:
    """Parse record by record: a malformed one is logged and skipped, not fatal."""
    out = []
    for d in items:
        try: out.append(parse(d))
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            log.warning("skipped unreadable record %r: %s", d, e)
    return out


def has_step_free(d: dict) -> bool:
    return pick(d, "step_free", "stepfree", "accessible") is not None


def parse_status(raw: dict) -> dict:
    return {"finished": _bool(raw.get("finished", False)), "time": parse_time(raw.get("hotel_time")),
            "ends_at": parse_time(raw.get("ends_at")) or 22 * 60}


def parse_room(d: dict) -> Room:
    num = int(pick(d, "number", "room", "room_number", "id"))
    status = str(pick(d, "status", "state", default="")).lower()
    clean = pick(d, "clean", "is_clean")
    clean = _bool(clean) if clean is not None else status not in ("dirty", "needs_cleaning", "cleaning")
    occ = pick(d, "occupied", "is_occupied")
    occ = _bool(occ) if occ is not None else status in ("occupied", "in_use")
    dmg = pick(d, "damaged", "needs_repair")
    dmg = _bool(dmg) if dmg is not None else status in ("damaged", "maintenance", "broken", "out_of_order")
    room_type(num)   # raises for a number with no valid type
    return Room(num, clean, occ, dmg)


def parse_rooms(raw) -> list[Room]:
    return _each(_items(raw, "rooms"), parse_room)


def parse_booking(d: dict) -> Booking:
    room = pick(d, "room", "room_number", "assigned_room")
    return Booking(
        id=str(pick(d, "id", "booking_id")), guest=str(pick(d, "guest", "guest_name", default="")),
        type=(str(pick(d, "room_type", "type", "booked_type")).lower() if pick(d, "room_type", "type", "booked_type") else None),
        step_free=_bool(pick(d, "step_free", "stepfree", "accessible", default=False)),
        comments=str(pick(d, "comments", "comment", "notes", default="") or ""),
        status=str(pick(d, "status", default="confirmed")).lower().replace("-", "_").replace(" ", "_"),
        room=int(room) if room not in (None, "") else None,
        arrival=parse_time(pick(d, "arrival_time", "arrival", "check_in")),
        departure=parse_time(pick(d, "departure_time", "departure", "check_out")))


def parse_bookings(raw) -> list[Booking]:
    return _each(_items(raw, "bookings"), parse_booking)


EVENT_KINDS = [  # order matters (first substring match wins)
    ("cancel", "booking_cancelled"), ("modif", "booking_modified"), ("amend", "booking_modified"),
    ("change", "booking_modified"), ("check_out", "checkout"), ("checkout", "checkout"),
    ("depart", "checkout"), ("arriv", "arrival"), ("check_in", "arrival"),
    ("damage", "damage"), ("broken", "damage"), ("repair_done", "repair_done"),
    ("clean_done", "cleaning_done"), ("cleaned", "cleaning_done"), ("message", "message"),
    ("notice", "notice"), ("announce", "notice"), ("new", "booking_new"), ("creat", "booking_new"),
    ("book", "booking_new"),
]


def normalize_kind(t: str) -> str:
    t = str(t).lower().replace("-", "_").replace(" ", "_")
    for sub, kind in EVENT_KINDS:
        if sub in t: return kind
    return "unknown"


def parse_events(raw) -> list[Event]:
    def one(d):
        data = {k: v for k, v in d.items()}
        payload = d.get("data") if isinstance(d.get("data"), dict) else d.get("payload") if isinstance(d.get("payload"), dict) else {}
        data.update(payload)
        return Event(id=int(pick(d, "id", "event_id")), kind=normalize_kind(pick(d, "type", "kind", "event", default="")),
                         time=parse_time(pick(d, "hotel_time", "time", "timestamp")), data=data, raw=d)
    return sorted(_each(_items(raw, "events"), one), key=lambda e: e.id)


# ---- POST bodies (single place to correct) ----
def assign_payload(booking_id: str, room: int) -> dict: return {"booking_id": booking_id, "room": room}
def clean_payload(room: int) -> dict: return {"room": room}
def repair_payload(room: int) -> dict: return {"room": room}
def reply_payload(message_id: str, text: str, topic: str, escalate: bool) -> dict:
    return {"message_id": message_id, "text": text, "topic": topic, "escalate": escalate}
