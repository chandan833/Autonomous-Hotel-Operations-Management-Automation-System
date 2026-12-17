from __future__ import annotations
import re

TOPICS = ["room_problem", "noise", "late_arrival", "early_checkin", "refund", "lost_property", "safety", "question"]
NORMAL_DEADLINE, SAFETY_DEADLINE = 120, 30
ESCALATE = {"refund", "safety"}

_RULES = [  # safety first, then refund, then specifics
    ("safety", r"fire|smoke|gas\b|flood|danger|unsafe|injur|emergency|threat|assault|electric(al)? (shock|spark)|sparking|carbon monoxide|smell of gas|locked in|security|stuck|medical|ambulance"),
    ("refund", r"refund|money back|reimburs|compensat|charge back|chargeback"),
    ("lost_property", r"lost|left (behind|my|the|a|an|our)|forgot|misplaced|missing (my|bag|phone|wallet)"),
    ("late_arrival", r"late arriv|arrive late|arriving late|after (10|11|midnight)|delayed flight|will be late"),
    ("early_checkin", r"early check.?in|check.?in early|early arriv|arrive early|arriving early|before check.?in|earlier than"),
    ("noise", r"noise|noisy|loud|music|party|shouting"),
    ("room_problem", r"broken|not working|leak|dirty|no hot water|air.?con|heating|toilet|shower|tv |wifi|lock|unlock|cockroach|bed|smell|mould|mold"),
]
REPLIES = {
    "safety": "Thank you for alerting us. Your safety is our top priority. Our duty manager has been alerted and the situation is being treated as urgent. If you are in immediate danger please call emergency services and leave the area.",
    "refund": "Thank you for contacting us. We are sorry for the trouble. Your request has been passed to our manager, who will review it and contact you. We are not able to confirm any outcome at this stage.",
    "lost_property": "Thank you for letting us know. Our team will search for your item and contact you as soon as we have news.",
    "late_arrival": "Thank you for the notice. We have noted your late arrival and your room will be held for you.",
    "early_checkin": "Thank you for your request. We will do our best to prepare your room early, subject to availability.",
    "noise": "We are sorry about the noise. Our team is looking into it now and will take action.",
    "room_problem": "We are sorry about the problem with your room. Our maintenance team has been notified and will attend as soon as possible.",
    "question": "Thank you for your message. Our team has received your question and will help you shortly.",
}


def classify(text: str) -> str:
    t = (text or "").lower()
    for topic, pat in _RULES:
        if re.search(rf"\b(?:{pat})", t): return topic   # match at word starts only
    return "question"


def build_reply(text: str) -> tuple[str, str, bool]:
    """Returns (topic, reply_text, escalate). Escalate only for refund/safety. Never promises a refund."""
    topic = classify(text)
    return topic, REPLIES[topic], topic in ESCALATE


def deadline_for(topic: str, received: int | None) -> int | None:
    if received is None: return None
    return received + (SAFETY_DEADLINE if topic == "safety" else NORMAL_DEADLINE)
