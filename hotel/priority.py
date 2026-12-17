from __future__ import annotations

P_SAFETY, P_ARRIVAL, P_URGENT, P_MESSAGE, P_ROUTINE = 1, 2, 3, 4, 5
LABELS = {1: "safety/emergency", 2: "arriving guest at risk", 3: "urgent repair/room problem", 4: "guest message", 5: "housekeeping/routine"}


def effective(base: int, deadline: int | None, now: int) -> int:
    """Deadline-aware: closer deadlines raise priority, but only safety (1) outranks arriving guests (2)."""
    if base <= P_ARRIVAL or deadline is None: return base
    slack = deadline - now
    bump = 0 if slack > 60 else 1 if slack > 30 else 2 if slack > 0 else 3
    return max(P_ARRIVAL, base - bump)


def sort_key(base: int, deadline: int | None, now: int, seq: int):
    return (effective(base, deadline, now), deadline if deadline is not None else 10**6, seq)
