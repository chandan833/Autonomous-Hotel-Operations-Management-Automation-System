from __future__ import annotations
from . import adapter as A
from .engine import Engine


def render(e: Engine) -> str:
    c = e.db.conn
    b = e.merged_bookings(); rooms = e.live_rooms(b)
    occ = [r.number for r in rooms if r.occupied]
    dirty = [r.number for r in rooms if not r.clean and not r.occupied]
    avail = [r.number for r in rooms if r.clean and not r.occupied and not r.damaged]
    pend_arr = [x.id for x in b.values() if x.status in ("confirmed", "arrived") and x.room is None]
    pend_out = [x.id for x in b.values() if x.status in ("arrived", "checked_in") and x.departure is not None and x.departure >= e.now]
    jobs = lambda kind: c.execute("SELECT room,deadline,status FROM jobs WHERE kind=? AND status IN ('pending','blocked','running','unverified')", (kind,)).fetchall()
    msgs = c.execute("SELECT id,topic,deadline FROM messages WHERE replied=0").fetchall()
    esc_n = c.execute("SELECT COUNT(*) n FROM actions WHERE endpoint='/reply' AND payload LIKE '%\"escalate\": true%'").fetchone()["n"]
    dl = []
    for r in c.execute("SELECT kind,room,deadline FROM jobs WHERE status!='done' AND deadline NOT IN ('None')"): dl.append((int(r["deadline"]), f"{r['kind']} room {r['room']}"))
    for r in msgs:
        if r["deadline"] != "None": dl.append((int(r["deadline"]), f"reply {r['id']} ({r['topic']})"))
    dl.sort()
    errs = c.execute("SELECT COUNT(*) n FROM api_errors").fetchone()["n"]
    L = [f"=== HOTEL DASHBOARD  hotel time {A.fmt_time(e.now)} (ends {A.fmt_time(e.ends_at)}) ===",
         f"Occupied ({len(occ)}): {occ}", f"Available ({len(avail)}): {avail}", f"Dirty ({len(dirty)}): {dirty}",
         f"Pending arrivals/unassigned ({len(pend_arr)}): {pend_arr}", f"Pending checkouts ({len(pend_out)}): {pend_out}",
         f"Cleaning jobs ({len(jobs('clean'))}): {[(r['room'], r['status']) for r in jobs('clean')]}  cleaners free: {e.cleaners.free(e.now)}/2",
         f"Repair jobs ({len(jobs('repair'))}): {[(r['room'], r['status']) for r in jobs('repair')]}  repairer free: {e.repairer.free(e.now)}/1",
         f"Unanswered messages ({len(msgs)}): {[(r['id'], r['topic']) for r in msgs]}",
         f"Escalated incidents sent: {esc_n}",
         f"Unconfirmed (check by hand): {e.unconfirmed()}",
         "Upcoming deadlines: " + ", ".join(f"{A.fmt_time(t)} {w}" for t, w in dl[:6]),
         f"Event cursor: {e.db.get_cursor()}   API errors: {errs}  recent: {list(e.recent_errors)[-2:]}",
         "--- recent decisions (why) ---"] + list(e.decisions)[-12:]
    return "\n".join(L)
