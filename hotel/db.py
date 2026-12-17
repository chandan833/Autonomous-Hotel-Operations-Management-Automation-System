from __future__ import annotations
import json, sqlite3, time
from pathlib import Path
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, raw TEXT, processed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS bookings(id TEXT PRIMARY KEY, data TEXT, status TEXT, room TEXT);
CREATE TABLE IF NOT EXISTS rooms(number TEXT PRIMARY KEY, data TEXT, needs_cleaning INTEGER DEFAULT 0, damaged INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS jobs(key TEXT PRIMARY KEY, kind TEXT, room TEXT, status TEXT, deadline TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, data TEXT, topic TEXT, deadline TEXT, replied INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS replies(message_id TEXT PRIMARY KEY, body TEXT, escalate INTEGER, at TEXT);
CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY, text TEXT, deadline TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS actions(key TEXT PRIMARY KEY, endpoint TEXT, payload TEXT, status TEXT, response TEXT, reason TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS api_errors(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, status INTEGER, message TEXT, ts REAL);
"""


class Database:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise

    # cursor
    def get_cursor(self) -> int:
        r = self.conn.execute("SELECT value FROM meta WHERE key='cursor'").fetchone()
        return int(r["value"]) if r else 0

    def set_cursor(self, v: int) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES('cursor',?)", (str(v),))

    def get_hotel_time(self) -> int | None:
        r = self.conn.execute("SELECT value FROM meta WHERE key='hotel_time'").fetchone()
        return int(r["value"]) if r else None

    def set_hotel_time(self, v: int) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES('hotel_time',?)", (str(v),))

    def reset_day(self) -> str | None:
        """Copy the database aside, then clear every table. Returns the backup path."""
        backup = None
        if self.path != ":memory:":
            p = Path(self.path)
            backup = str(p.with_name(f"{p.stem}.prev-{time.time_ns()}.db"))
            dest = sqlite3.connect(backup)
            self.conn.backup(dest)
            dest.close()
        with self.tx() as c:
            for t in ("meta", "events", "bookings", "rooms", "jobs", "messages", "replies", "notices", "actions", "api_errors"):
                c.execute(f"DELETE FROM {t}")
        return backup

    # events: returns True if new
    def add_event(self, event_id: str, raw: dict) -> bool:
        cur = self.conn.execute("INSERT OR IGNORE INTO events(id,raw) VALUES(?,?)", (str(event_id), json.dumps(raw)))
        return cur.rowcount == 1

    # idempotent action ledger. Intent is recorded BEFORE the POST so a crash leaves 'pending' (verify, don't resend).
    def begin_action(self, key: str, endpoint: str, payload: dict, reason: str) -> bool:
        cur = self.conn.execute("INSERT OR IGNORE INTO actions VALUES(?,?,?,?,?,?,?)",
                                (key, endpoint, json.dumps(payload), "pending", None, reason, time.time()))
        return cur.rowcount == 1

    def finish_action(self, key: str, status: str, response=None) -> None:
        self.conn.execute("UPDATE actions SET status=?, response=? WHERE key=?", (status, json.dumps(response), key))

    def action_status(self, key: str) -> str | None:
        r = self.conn.execute("SELECT status FROM actions WHERE key=?", (key,)).fetchone()
        return r["status"] if r else None

    def log_error(self, path, status, message) -> None:
        self.conn.execute("INSERT INTO api_errors(path,status,message,ts) VALUES(?,?,?,?)", (path, status, message, time.time()))
