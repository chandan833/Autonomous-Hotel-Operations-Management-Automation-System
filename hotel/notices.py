"""Generic notice engine: free text -> deadline + supported actions + affected resources. Nothing is hardcoded to a specific notice.
Only actions backed by documented endpoints (clean, repair) are executable; everything else is recorded as unsupported."""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from .models import Room

SAFETY_WORDS = r"fire|smoke|gas|flood|danger|unsafe|hazard|emergency|evacuat|inspection|health and safety|authority|authorities"


@dataclass
class NoticeAction:
    kind: str            # clean | repair
    room: int
    reason: str


@dataclass
class NoticeAnalysis:
    deadline: int | None
    priority: int
    actions: list[NoticeAction] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    summary: str = ""


def extract_deadline(text: str, now: int | None) -> int | None:
    t = text.lower()
    m = re.search(r"(?:by|before|until|no later than|deadline(?: is)?|at)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", t)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if ap == "pm" and h < 12: h += 12
        if ap == "am" and h == 12: h = 0
        if ap is None and h < 6 and not m.group(2): h += 12  # hotel opens 06:00; "by 3" means 15:00
        return h * 60 + mi
    m = re.search(r"within\s+(?:the next\s+)?(\d+(?:\.\d+)?)\s*(hour|hr|minute|min)", t)
    if m and now is not None:
        n = float(m.group(1))
        return now + int(n * (60 if m.group(2).startswith("h") else 1))
    return None


def _rooms_mentioned(text: str, rooms: list[Room]) -> tuple[list[int], str]:
    t = text.lower(); nums = {r.number for r in rooms}
    found: list[int] = []
    for m in re.finditer(r"rooms?\s+((?:\d{1,3}\s*(?:,|and|&|/)?\s*)+)", t):
        found += [int(x) for x in re.findall(r"\d{1,3}", m.group(1)) if int(x) in nums]
    for m in re.finditer(r"floors?\s+(\d)", t):
        found += [r.number for r in rooms if r.floor == int(m.group(1))]
    scoped = bool(re.search(r"floors?\s+\d", t)) or bool(found)
    if re.search(r"\bwhole hotel\b|\bentire hotel\b", t) or (not scoped and re.search(r"\b(all|every|each)\s+(the\s+)?rooms?\b", t)):
        found += list(nums)
    seen = []
    for n in found:
        if n not in seen: seen.append(n)
    return seen, ("explicit rooms/floors" if seen else "")


def analyze(text: str, rooms: list[Room], now: int | None) -> NoticeAnalysis:
    t = text.lower()
    deadline = extract_deadline(text, now)
    safety = bool(re.search(rf"\b(?:{SAFETY_WORDS})", t))
    a = NoticeAnalysis(deadline=deadline, priority=1 if safety else 3)
    targets, _ = _rooms_mentioned(text, rooms)
    by_num = {r.number: r for r in rooms}
    wants_clean = bool(re.search(r"clean|housekeep|sanit|disinfect|tidy|turn ?over|linen|inspect", t))
    wants_repair = bool(re.search(r"repair|fix|maintenance|broken|leak|replace|faulty|damag", t))
    if not targets and wants_clean and re.search(r"\b(dirty|unclean|uncleaned)\b", t):
        targets = [r.number for r in rooms if not r.clean]
    for n in targets:
        r = by_num[n]
        if wants_clean:
            if r.occupied: a.conflicts.append(f"room {n} occupied: not cleaned")
            elif not r.clean or re.search(r"deep|inspect|sanit|disinfect|all|every|whole|entire|floor", t):
                a.actions.append(NoticeAction("clean", n, "notice requires cleaning/inspection"))
        if wants_repair:
            a.actions.append(NoticeAction("repair", n, "notice requires repair/maintenance"))
    if not a.actions:
        a.unsupported.append("no supported action (clean/repair) with identifiable rooms found")
    for verb in ("refund", "evict", "relocate", "move guests", "close", "call", "email"):
        if verb in t: a.unsupported.append(f"'{verb}' has no documented endpoint")
    a.summary = f"deadline={deadline}, prio={a.priority}, actions={[(x.kind, x.room) for x in a.actions]}"
    return a
