from __future__ import annotations
import json, logging
from collections import deque
from dataclasses import asdict
from . import adapter as A, messages as M, notices as N, priority as P
from .client import HotelClient, ApiError, DayOver, UncertainPost
from .db import Database
from .models import Booking, Room, Event
from .resources import ResourcePool
from .rooms import allocate
from .models import TYPE_RANK

log = logging.getLogger("hotel.engine")
CLEAN_MIN, REPAIR_MIN, CLEAN_WINDOW, REPAIR_WINDOW = 30, 45, 240, 120
PREASSIGN_WINDOW = 60  # assign this many minutes before scheduled arrival
BATCH = 50
MAX_SENDS = 3             # total attempts for a POST the API definitively rejects
CONFIRM_AFTER = 2         # hotel minutes to wait before treating a timed-out POST as lost


class Engine:
    def __init__(self, client: HotelClient, db: Database):
        self.client, self.db = client, db
        self.now: int = 6 * 60
        self.ends_at = 22 * 60
        self.finished = False
        self.rooms: dict[int, Room] = {}
        self.report_bookings: dict[str, Booking] = {}
        self.ev_bookings: dict[str, Booking] = {}     # event-derived state overrides a stale report
        self.dirty_flags: set[int] = set()            # rooms we know need cleaning (checkout seen)
        self.cleaners = ResourcePool("cleaners", 2, CLEAN_MIN)
        self.repairer = ResourcePool("repair", 1, REPAIR_MIN)
        self.decisions: deque[str] = deque(maxlen=60)
        self.seq = 0
        self.waiting: dict[str, int] = {}             # timed-out action key -> hotel time first checked
        self.rejected: set[tuple[str, int]] = set()  # (booking, room) the API refused repeatedly
        self.recent_errors: deque[str] = deque(maxlen=10)
        client.on_error = self._on_api_error
        self._load()

    # ---------- persistence ----------
    def _load(self):
        c = self.db.conn
        for r in c.execute("SELECT data FROM bookings"):
            b = Booking(**json.loads(r["data"])); self.ev_bookings[b.id] = b
        for r in c.execute("SELECT number FROM rooms WHERE needs_cleaning=1"): self.dirty_flags.add(int(r["number"]))
        for r in c.execute("SELECT key,room,detail FROM jobs WHERE status='running'"):
            d = json.loads(r["detail"]); pool = self.cleaners if d["kind"] == "clean" else self.repairer
            pool.restore(r["key"], d["started"])

    def _on_api_error(self, path, status, msg):
        self.db.log_error(path, status, msg); self.recent_errors.append(f"{path} {status} {msg[:60]}")

    def decide(self, text: str):
        log.info("[%s] %s", A.fmt_time(self.now), text)
        self.decisions.append(f"{A.fmt_time(self.now)} {text}")

    # ---------- jobs (cleaning / repair) ----------
    def _job(self, key): 
        r = self.db.conn.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone()
        return (r, json.loads(r["detail"])) if r else (None, None)

    def add_job(self, key, kind, room, deadline, base_prio, reason, source="event") -> bool:
        d = {"kind": kind, "prio": base_prio, "reason": reason, "source": source, "attempt": 0, "seq": self._next()}
        cur = self.db.conn.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,?)",
                                   (key, kind, str(room), "pending", None if deadline is None else str(deadline), json.dumps(d)))
        if cur.rowcount: self.decide(f"queued {kind} room {room} ({reason}), deadline {A.fmt_time(deadline)}")
        return bool(cur.rowcount)

    def _next(self): self.seq += 1; return self.seq

    def open_job_for(self, kind, room) -> bool:
        return self.db.conn.execute("SELECT 1 FROM jobs WHERE kind=? AND room=? AND status IN ('pending','running','blocked','unverified')",
                                    (kind, str(room))).fetchone() is not None

    def set_job(self, key, status, **upd):
        _, d = self._job(key); d.update(upd)
        self.db.conn.execute("UPDATE jobs SET status=?, detail=? WHERE key=?", (status, json.dumps(d), key))

    # ---------- merged state ----------
    def merged_bookings(self) -> dict[str, Booking]:
        out = {k: Booking(**asdict(v)) for k, v in self.report_bookings.items()}
        for k, ev in self.ev_bookings.items():
            if k in out:
                b = out[k]
                reported = b.status
                for f, v in asdict(ev).items():
                    if v not in (None, "", False) or f in ("step_free",) and v: setattr(b, f, v)
                # "confirmed" is only the default: it must not undo a newer status from the report
                if ev.status == "confirmed": b.status = reported
            else:
                out[k] = Booking(**asdict(ev))
        return out

    def live_rooms(self, bookings) -> list[Room]:
        in_house = {b.room for b in bookings.values() if b.room and b.status in ("arrived", "checked_in")}
        res = []
        for n, r in sorted(self.rooms.items()):
            clean = r.clean and n not in self.dirty_flags
            res.append(Room(n, clean, r.occupied or n in in_house, r.damaged or self.open_job_for("repair", n)))
        return res

    # ---------- events ----------
    def poll_events(self) -> int:
        n = 0
        while True:
            cursor = self.db.get_cursor()
            evs = A.parse_events(self.client.get("/events", after=cursor))
            evs = [e for e in evs if e.id > cursor][:BATCH]
            if not evs: return n
            for e in evs:
                with self.db.tx():
                    if self.db.add_event(str(e.id), e.raw):
                        try:
                            self.apply_event(e)
                        except Exception as ex:   # one malformed event must not block all later ones
                            log.exception("event %s failed", e.id)
                            self.decide(f"event {e.id}: could not be processed ({type(ex).__name__}), stored")
                    self.db.set_cursor(e.id)   # cursor advances atomically with event effects
                n += 1
            if len(evs) < BATCH: return n

    def _bid(self, e: Event): return str(A.pick(e.data, "booking_id", "booking", "id", default="")) if e.kind != "booking_new" else str(A.pick(e.data, "booking_id", "id", default=""))

    def _save_booking(self, b: Booking):
        self.ev_bookings[b.id] = b
        self.db.conn.execute("INSERT OR REPLACE INTO bookings VALUES(?,?,?,?)", (b.id, json.dumps(asdict(b)), b.status, b.room))

    def apply_event(self, e: Event):
        t = e.time if e.time is not None else self.now
        d = e.data
        room = A.pick(d, "room", "room_number")
        room = int(room) if room not in (None, "") and str(room).isdigit() else None
        if e.kind in ("booking_new", "booking_modified"):
            raw = d.get("booking") if isinstance(d.get("booking"), dict) else d
            b = A.parse_booking({**raw, "id": A.pick(raw, "booking_id", "id", default=self._bid(e))})
            old = self.ev_bookings.get(b.id) or self.report_bookings.get(b.id)
            if old and e.kind == "booking_modified":   # keep fields the event doesn't carry
                for f in ("guest", "type", "arrival", "departure", "room", "comments"):
                    if getattr(b, f) in (None, "") : setattr(b, f, getattr(old, f))
                if not A.has_step_free(raw): b.step_free = old.step_free
                if old.status in ("arrived", "checked_in") and b.status == "confirmed": b.status = old.status
                b.arrived_at = old.arrived_at
            self._save_booking(b); self.decide(f"event {e.id}: booking {b.id} {e.kind.split('_')[1]}")
        elif e.kind == "booking_cancelled":
            b = self.ev_bookings.get(self._bid(e)) or self.report_bookings.get(self._bid(e)) or Booking(self._bid(e))
            b = Booking(**asdict(b)); b.status = "cancelled"; self._save_booking(b); self.decide(f"event {e.id}: booking {b.id} cancelled")
        elif e.kind == "arrival":
            b = self.ev_bookings.get(self._bid(e)) or self.report_bookings.get(self._bid(e)) or Booking(self._bid(e))
            if b.status == "cancelled":
                self.decide(f"event {e.id}: arrival for CANCELLED booking {b.id} ignored (no room assigned)")
            else:
                b = Booking(**asdict(b)); b.status = "arrived"; b.arrived_at = t; self._save_booking(b)
                self.decide(f"event {e.id}: guest {b.id} arrived, needs room")
        elif e.kind == "checkout":
            bid = self._bid(e)
            b = self.ev_bookings.get(bid) or self.report_bookings.get(bid)
            if b: b = Booking(**asdict(b)); b.status = "checked_out"; self._save_booking(b)
            elif A.pick(d, "booking_id", "booking"): self._save_booking(Booking(bid, status="checked_out"))
            room = room or (b.room if b else None)
            if room:
                self.dirty_flags.add(room)
                self.db.conn.execute("INSERT OR REPLACE INTO rooms(number,data,needs_cleaning,damaged) VALUES(?,?,1,COALESCE((SELECT damaged FROM rooms WHERE number=?),0))", (str(room), "{}", str(room)))
                self.add_job(f"clean:{room}:e{e.id}", "clean", room, t + CLEAN_WINDOW, P.P_ROUTINE, f"checkout event {e.id}")
        elif e.kind == "damage" and room:
            text = json.dumps(d).lower(); safety = bool(M.classify(text) == "safety")
            self.add_job(f"repair:{room}:e{e.id}", "repair", room, t + REPAIR_WINDOW, P.P_SAFETY if safety else P.P_URGENT,
                         "SAFETY damage" if safety else "room damage")
        elif e.kind == "message":
            mid = str(A.pick(d, "message_id", "id", default=e.id)) if A.pick(d, "message_id") else str(e.id)
            text = str(A.pick(d, "text", "message", "body", "content", default=""))
            topic = M.classify(text)
            self.db.conn.execute("INSERT OR IGNORE INTO messages VALUES(?,?,?,?,0)",
                                 (mid, json.dumps({"text": text, "booking_id": A.pick(d, "booking_id", "booking"), "time": t}), topic, str(M.deadline_for(topic, t)),))
            self.decide(f"event {e.id}: message {mid} classified {topic}, reply due {A.fmt_time(M.deadline_for(topic, t))}")
        elif e.kind == "notice":
            text = str(A.pick(d, "text", "message", "body", "content", "notice", default=""))
            self.db.conn.execute("INSERT OR IGNORE INTO notices VALUES(?,?,?,?)", (str(e.id), text, None, "new"))
        elif e.kind == "cleaning_done" and room:
            self.decide(f"event {e.id}: cleaning done room {room} (to be verified against /rooms)")
        elif e.kind == "unknown":
            self.decide(f"event {e.id}: unrecognised type {e.raw.get('type')!r} stored, no action")

    # ---------- notices ----------
    def process_notices(self, rooms: list[Room]):
        for r in self.db.conn.execute("SELECT * FROM notices WHERE status='new'").fetchall():
            a = N.analyze(r["text"], rooms, self.now)
            for act in a.actions:
                key = f"notice:{r['id']}:{act.kind}:{act.room}"
                prio = a.priority if a.priority == 1 else P.P_URGENT
                self.add_job(key, act.kind, act.room, a.deadline, prio, f"notice {r['id']}: {act.reason}", source="notice")
            for c in a.conflicts + a.unsupported: self.decide(f"notice {r['id']}: {c}")
            self.db.conn.execute("UPDATE notices SET status=?, deadline=? WHERE id=?",
                                 ("planned" if a.actions else "unsupported", None if a.deadline is None else str(a.deadline), r["id"]))
            self.decide(f"notice {r['id']} analysed: {a.summary}")

    def queue_from_rooms(self, rooms: list[Room]):
        """Dirty or damaged rooms reported by /rooms get a job even if no event announced them."""
        for r in rooms:
            raw = self.rooms[r.number]
            if not raw.clean and not r.occupied and not self.open_job_for("clean", r.number):
                self.add_job(f"clean:{r.number}:r{self.now}", "clean", r.number, None, P.P_ROUTINE, "room reported dirty", source="report")
            if raw.damaged and not self.open_job_for("repair", r.number):
                self.add_job(f"repair:{r.number}:r{self.now}", "repair", r.number, None, P.P_URGENT, "room reported damaged", source="report")

    # ---------- execution ----------
    def do_post(self, key, endpoint, payload, reason) -> str:
        """'ok' | 'skipped' | 'uncertain' | 'error' | 'exhausted'. Intent is persisted first; a pending record is
        never resent. Only a definitive rejection (4xx) is sent again, up to MAX_SENDS times."""
        base = key
        for n in range(MAX_SENDS):
            key = base if n == 0 else f"{base}~{n}"
            if self.db.action_status(key) != "failed": break
        else:
            return "exhausted"
        if not self.db.begin_action(key, endpoint, payload, reason):
            return "skipped"
        try:
            resp = self.client.post(endpoint, payload)
        except UncertainPost:
            self.decide(f"UNCERTAIN {endpoint} {key}: will verify, not retry"); return "uncertain"
        except ApiError as e:
            self.db.finish_action(key, "failed", {"error": e.message}); self.decide(f"FAILED {endpoint} {key}: {e}"); return "error"
        self.db.finish_action(key, "ok", resp); return "ok"

    # ---------- timed-out POSTs ----------
    def confirm_actions(self):
        """Settle /assign and /reply calls with no answer. (/clean and /repair are checked by verify_jobs.)
        An assignment can be looked up in /bookings. A reply cannot be looked up anywhere, so only urgent
        (escalated) ones are sent again. Either is resent at most once; after that it is flagged."""
        rows = self.db.conn.execute("SELECT key,endpoint,payload FROM actions WHERE status='pending' "
                                    "AND endpoint IN ('/assign','/reply')").fetchall()
        for r in rows:
            key, p = r["key"], json.loads(r["payload"])
            assign = r["endpoint"] == "/assign"
            reported = self.report_bookings.get(p["booking_id"]) if assign else None
            if reported and (reported.room is not None or reported.status in ("cancelled", "checked_out")):
                self.db.finish_action(key, "ok", {"confirmed": "bookings"})
                ev = self.ev_bookings.get(reported.id)
                if ev and reported.room is not None: ev.room = reported.room; self._save_booking(ev)
                continue
            if self.now - self.waiting.setdefault(key, self.now) < CONFIRM_AFTER: continue
            group = f"assign:{p['booking_id']}:" if assign else key.split("~")[0]
            resent = any(x["key"].startswith(group) if assign else x["key"].split("~")[0] == group
                         for x in self.db.conn.execute("SELECT key FROM actions WHERE response LIKE '%\"lost\"%'"))
            can_check = reported is not None if assign else bool(p.get("escalate"))
            if resent or not can_check:
                self.db.finish_action(key, "unconfirmed")
                self.decide(f"UNCONFIRMED {key}: no answer from the hotel, check by hand")
                continue
            self.db.finish_action(key, "failed", {"lost": True})     # lets do_post send it once more
            self.decide(f"NOT CONFIRMED {key}: sending again")
            if assign:
                ev = self.ev_bookings.get(p["booking_id"])
                if ev: ev.room = None; self._save_booking(ev)
            else:
                self.db.conn.execute("UPDATE messages SET replied=0 WHERE id=?", (p["message_id"],))

    def unconfirmed(self) -> list[str]:
        return [r["key"] for r in self.db.conn.execute("SELECT key FROM actions WHERE status='unconfirmed'")]

    def run_assignments(self, bookings, rooms: list[Room]):
        taken = {b.room for b in bookings.values() if b.room and b.status not in ("cancelled", "checked_out")}
        todo = []
        for b in bookings.values():
            if b.status in ("cancelled", "checked_out", "checked_in"): continue
            needs = b.room is None
            if b.room is not None and b.status == "confirmed":   # modified booking may invalidate a pre-assignment
                r = next((x for x in rooms if x.number == b.room), None)
                needs = r is not None and b.type is not None and (TYPE_RANK[r.type] < TYPE_RANK[b.type] or (b.step_free and r.floor != 1))
                if needs: taken.discard(b.room)
            if not needs: continue
            if b.status == "arrived": base, why = P.P_ARRIVAL, "guest waiting at desk"
            elif b.arrival is not None and b.arrival - self.now <= PREASSIGN_WINDOW: base, why = P.P_URGENT, "arrival within 60 min"
            else: continue
            todo.append((P.sort_key(base, b.arrival, self.now, self._next()), b, why))
        for _, b, why in sorted(todo, key=lambda x: x[0]):
            refused = {n for bid, n in self.rejected if bid == b.id}
            room, reason = allocate(b, rooms, taken | refused)
            if not room:
                self.decide(f"WAITING booking {b.id}: {reason}"); continue
            res = self.do_post(f"assign:{b.id}:{room.number}", "/assign", A.assign_payload(b.id, room.number), reason)
            if res == "exhausted": self.rejected.add((b.id, room.number))
            if res in ("ok", "uncertain", "skipped"):   # skipped: already sent before a crash, so record it locally
                taken.add(room.number); b.room = room.number
                self.decide(f"ASSIGN booking {b.id} -> room {room.number}: {reason} [{why}]")
                prev = self.ev_bookings.get(b.id) or b
                prev = Booking(**asdict(prev)); prev.room = room.number; self._save_booking(prev)

    def run_replies(self, safety_only=False):
        rows = self.db.conn.execute("SELECT * FROM messages WHERE replied=0").fetchall()
        if safety_only: rows = [r for r in rows if r["topic"] == "safety"]
        rows = sorted(rows, key=lambda r: (P.P_SAFETY if r["topic"] == "safety" else P.P_MESSAGE, float(r["deadline"]) if r["deadline"] != "None" else 1e9))
        for r in rows:
            data = json.loads(r["data"]); topic, text, esc = M.build_reply(data["text"])
            res = self.do_post(f"reply:{r['id']}", "/reply", A.reply_payload(r["id"], text, topic, esc), f"topic={topic} escalate={esc}")
            if res in ("ok", "uncertain", "skipped"):   # skipped/uncertain => never reply twice
                self.db.conn.execute("UPDATE messages SET replied=1 WHERE id=?", (r["id"],))
                if res == "ok": self.decide(f"REPLY {r['id']} topic={topic} escalate={esc}")

    def run_jobs(self, bookings, rooms: list[Room], max_prio: int = 9):
        by_num = {r.number: r for r in rooms}
        rows = self.db.conn.execute("SELECT * FROM jobs WHERE status IN ('pending','blocked','unverified')").fetchall()
        items = []
        for r in rows:
            d = json.loads(r["detail"]); dl = int(r["deadline"]) if r["deadline"] not in (None, "None") else None
            if P.effective(d["prio"], dl, self.now) <= max_prio:
                items.append((P.sort_key(d["prio"], dl, self.now, d["seq"]), r, d))
        for _, r, d in sorted(items, key=lambda x: x[0]):
            room = int(r["room"]); rm = by_num.get(room)
            pool = self.cleaners if r["kind"] == "clean" else self.repairer
            if r["kind"] == "clean":
                if rm and rm.occupied:
                    self.set_job(r["key"], "blocked"); continue       # never clean an occupied room
                if rm and rm.clean and room not in self.dirty_flags and d["source"] == "event":
                    self.set_job(r["key"], "done", note="already clean"); continue
            key = r["key"] if d["attempt"] == 0 else f"{r['key']}#{d['attempt']}"
            if pool.free(self.now) <= 0: continue                     # lower items may still fit later; higher already claimed first
            payload = A.clean_payload(room) if r["kind"] == "clean" else A.repair_payload(room)
            res = self.do_post(key, "/clean" if r["kind"] == "clean" else "/repair", payload,
                               f"{d['reason']} (prio {P.effective(d['prio'], int(r['deadline']) if r['deadline'] not in (None,'None') else None, self.now)})")
            if res in ("ok", "uncertain"):
                pool.claim(r["key"], self.now)
                self.set_job(r["key"], "running", started=self.now)
                self.decide(f"DISPATCH {r['kind']} room {room}: {d['reason']}")
            elif res == "skipped":   # a previous run sent it (restart): treat as running, verify later
                pool.claim(r["key"], self.now); self.set_job(r["key"], "running", started=self.now)

    def verify_jobs(self, rooms: list[Room]):
        by_num = {r.number: r for r in rooms}
        for r in self.db.conn.execute("SELECT * FROM jobs WHERE status='running'").fetchall():
            d = json.loads(r["detail"]); room = int(r["room"]); rm = by_num.get(room)
            end = d["started"] + (CLEAN_MIN if r["kind"] == "clean" else REPAIR_MIN)
            if self.now < end or rm is None: continue
            raw = rm and self.rooms[room]   # verify against the API's own room state, not our local dirty flag
            ok = raw.clean if r["kind"] == "clean" else not raw.damaged
            if ok:
                self.set_job(r["key"], "done", finished=self.now)
                if r["kind"] == "clean":
                    self.dirty_flags.discard(room)
                    self.db.conn.execute("UPDATE rooms SET needs_cleaning=0 WHERE number=?", (str(room),))
                self.decide(f"VERIFIED {r['kind']} room {room} complete")
            elif self.now >= end + 15:
                self.set_job(r["key"], "unverified", attempt=d["attempt"] + 1)
                self.decide(f"NOT VERIFIED {r['kind']} room {room}: requeued (attempt {d['attempt'] + 1})")

    # ---------- tick ----------
    def refresh(self):
        st = A.parse_status(self.client.get("/status"))
        if st["time"] is not None: self.now = st["time"]
        self.ends_at, self.finished = st["ends_at"], st["finished"]
        if self.finished: return False
        self._check_new_day()
        # report first, so events about bookings we only know from /bookings can be resolved
        self.report_bookings = {b.id: b for b in A.parse_bookings(self.client.get("/bookings"))}
        self.poll_events()
        self.rooms = {r.number: r for r in A.parse_rooms(self.client.get("/rooms"))}
        return True

    def _check_new_day(self):
        """Hotel time only moves backwards when a new day starts: archive and clear the old day's state."""
        last = self.db.get_hotel_time()
        if last is not None and self.now < last:
            backup = self.db.reset_day()
            self.ev_bookings.clear(); self.dirty_flags.clear(); self.rejected.clear(); self.waiting.clear()
            self.cleaners.busy.clear(); self.repairer.busy.clear()
            self.decide(f"new hotel day detected: previous state archived to {backup}")
        self.db.set_hotel_time(self.now)

    def tick(self) -> bool:
        """One decision cycle. Returns False when the hotel day is over."""
        try:
            if not self.refresh(): return False
        except DayOver:
            self.finished = True; return False
        self.confirm_actions()
        bookings = self.merged_bookings(); rooms = self.live_rooms(bookings)
        self.process_notices(rooms)
        self.queue_from_rooms(rooms)
        rooms = self.live_rooms(bookings)
        try:
            self.verify_jobs(rooms)                               # freed rooms become assignable this same tick
            rooms = self.live_rooms(bookings)
            # strict priority order: safety jobs, arrivals, then the rest. Each step is independent so a failure never blocks emergencies.
            self.run_jobs(bookings, rooms, max_prio=P.P_SAFETY)   # 1 safety work
            self.run_replies(safety_only=True)                    # 30-minute safety replies
            self.run_assignments(bookings, rooms)                 # 2 arriving guests
            self.run_jobs(bookings, rooms, max_prio=P.P_URGENT)   # 3 urgent repairs / notice work
            self.run_replies()                                    # 4 messages
            self.run_jobs(bookings, rooms)                        # 5 routine housekeeping
        except DayOver:
            self.finished = True; return False
        return True
