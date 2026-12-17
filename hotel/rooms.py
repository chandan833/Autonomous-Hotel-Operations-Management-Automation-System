from __future__ import annotations
import re
from .models import Room, Booking, TYPE_RANK


def prefs(comments: str) -> dict:
    c = (comments or "").lower()
    return {"quiet": bool(re.search(r"quiet|noise|light sleeper", c)),
            "high": bool(re.search(r"high(er)? floor|top floor|view", c)),
            "low": bool(re.search(r"low(er)? floor|ground|first floor", c)),
            "lift": bool(re.search(r"near (the )?(lift|elevator)|close to (the )?(lift|elevator)", c))}


def eligible(booking: Booking, r: Room, taken: set[int]) -> bool:
    if r.occupied or not r.clean or r.damaged or r.number in taken: return False
    if booking.step_free and r.floor != 1: return False
    if booking.type and TYPE_RANK[r.type] < TYPE_RANK[booking.type]: return False
    return True


def allocate(booking: Booking, rooms: list[Room], taken: set[int]) -> tuple[Room | None, str]:
    """Pick the best room. Returns (room, human-readable reason)."""
    cands = [r for r in rooms if eligible(booking, r, taken)]
    if not cands:
        why = "step-free needs floor 1; " if booking.step_free else ""
        return None, f"{why}no free+clean room of type >= {booking.type}"
    p = prefs(booking.comments)

    def score(r: Room):
        up = TYPE_RANK[r.type] - TYPE_RANK.get(booking.type or "single", 1)
        pref = 0
        if p["quiet"] or p["high"]: pref -= r.floor
        if p["low"]: pref += r.floor
        if p["lift"]: pref += r.number % 10
        return (up, pref, r.number)  # exact type first, then comment preference, then stable order

    best = min(cands, key=score)
    up = TYPE_RANK[best.type] - TYPE_RANK.get(booking.type or "single", 1)
    bits = [f"{best.type} room (floor {best.floor})", "exact type" if up == 0 else f"upgrade +{up} (no {booking.type} free)"]
    if booking.step_free: bits.append("step-free -> floor 1")
    active = [k for k, v in p.items() if v]
    if active: bits.append("comment prefs: " + ",".join(active))
    return best, "; ".join(bits)
