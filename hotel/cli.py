from __future__ import annotations
import argparse, logging, os, sys, time
from .client import HotelClient, DayOver
from .config import Config
from .db import Database
from .engine import Engine
from . import adapter as A, dashboard


def preflight(cfg: Config, client: HotelClient, db: Database) -> tuple[bool, list[str]]:
    rep, ok = [], True
    def step(name, fn):
        nonlocal ok
        try: rep.append(f"[ OK ] {name}: {fn()}")
        except DayOver: rep.append(f"[FAIL] {name}: hotel day is over (cannot start; a new day needs your explicit authorization)"); ok = False
        except Exception as e: rep.append(f"[FAIL] {name}: {e}"); ok = False
    step("API key configured", lambda: "present" if cfg.api_key else (_ for _ in ()).throw(ValueError("missing")))
    st = {}
    step("Connectivity + /status", lambda: st.update(A.parse_status(client.get("/status"))) or f"hotel_time={A.fmt_time(st['time'])} finished={st['finished']}")
    if st.get("finished"): rep.append("[FAIL] Day already finished"); ok = False; return ok, rep
    step("Rooms", lambda: f"{len(A.parse_rooms(client.get('/rooms')))} rooms")
    step("Bookings", lambda: f"{len(A.parse_bookings(client.get('/bookings')))} bookings")
    step("Event cursor", lambda: f"cursor={db.get_cursor()} (persisted)")
    step("Database", lambda: db.conn.execute("PRAGMA integrity_check").fetchone()[0])
    return ok, rep


def main(argv=None):
    ap = argparse.ArgumentParser(prog="hotel")
    ap.add_argument("command", choices=["preflight", "practice", "final"])
    ap.add_argument("--confirm-practice", action="store_true", help="authorize connecting to the ACTIVE practice day")
    ap.add_argument("--confirm-final", default="", help="type RUN FINAL to authorize the final run")
    ap.add_argument("--interval", type=float, default=2.0)
    a = ap.parse_args(argv)
    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s",
                        handlers=[logging.FileHandler(f"logs/{a.command}.log")])
    if a.command == "final":
        if a.confirm_final != "RUN FINAL":
            sys.exit("Final mode is disabled. Re-run with --confirm-final 'RUN FINAL' only when you are ready.")
        cfg = Config.load("final", final_confirmed=True)
    else:
        cfg = Config.load("practice")
    db = Database(cfg.db_path); client = HotelClient(cfg)
    ok, report = preflight(cfg, client, db)
    print("\n".join(["READINESS REPORT"] + report))
    if a.command == "preflight" or not ok:
        sys.exit(0 if ok else 1)
    if a.command == "practice" and not a.confirm_practice:
        sys.exit("Preflight passed. Add --confirm-practice to run against the active practice day.")
    eng = Engine(client, db)
    while True:
        try: alive = eng.tick()
        except Exception as e: logging.getLogger("hotel").exception("tick failed: %s", e); alive = True
        print("\033[2J\033[H" + dashboard.render(eng), flush=True)
        if not alive: print("Hotel day finished."); break
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
