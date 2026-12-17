"""FastAPI front end for the agent. Practice mode only: the final run stays CLI-only."""
from __future__ import annotations
import logging, os, threading
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Callable
from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from . import adapter as A, dashboard
from .cli import preflight
from .client import HotelClient
from .config import Config
from .db import Database
from .engine import Engine
from .ratelimit import RateLimiter

log = logging.getLogger("hotel")


class StartRequest(BaseModel):
    confirm_practice: bool = False


def snapshot(e: Engine) -> dict:
    """Plain-data copy of the engine state, safe to hand to other threads."""
    return {
        "hotel_time": A.fmt_time(e.now),
        "ends_at": A.fmt_time(e.ends_at),
        "finished": e.finished,
        "rooms": [asdict(r) for r in e.live_rooms(e.merged_bookings())],
        "decisions": list(e.decisions),
        "recent_errors": list(e.recent_errors),
        "unconfirmed": e.unconfirmed(),
    }


class AgentRunner:
    """Runs one Engine loop in a background thread. The thread owns its SQLite connection."""

    def __init__(self, load_config: Callable[[], Config], make_client: Callable[..., HotelClient],
                 interval: float = 2.0):
        self.load_config, self.make_client, self.interval = load_config, make_client, interval
        self.limiter: RateLimiter | None = None   # shared so preflight + agent stay under one limit
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.lock = threading.Lock()
        self.state: dict | None = None
        self.text = ""
        self.error: str | None = None

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def _client(self, cfg: Config) -> HotelClient:
        self.limiter = self.limiter or RateLimiter(cfg.max_rps)
        return self.make_client(cfg, limiter=self.limiter)

    def preflight(self) -> tuple[bool, list[str]]:
        cfg = self.load_config()
        db = Database(cfg.db_path)
        try:
            return preflight(cfg, self._client(cfg), db)
        finally:
            db.conn.close()

    def start(self) -> list[str]:
        with self.lock:
            if self.running:
                raise HTTPException(409, "Agent is already running.")
            ok, report = self.preflight()
            if not ok:
                raise HTTPException(409, {"message": "Preflight failed.", "report": report})
            cfg = self.load_config()
            self.stop_flag.clear()
            self.state, self.text, self.error = None, "", None
            self.thread = threading.Thread(target=self._loop, args=(cfg,), daemon=True)
            self.thread.start()
            return report

    def _loop(self, cfg: Config):
        db = None
        try:
            db = Database(cfg.db_path)
            engine = Engine(self._client(cfg), db)
            while not self.stop_flag.is_set():
                try:
                    alive = engine.tick()
                    self.error = None
                except Exception as e:   # keep the agent alive; report the problem in /agent/status
                    log.exception("tick failed: %s", e); alive = True
                    self.error = f"{type(e).__name__}: {e}"
                self.state, self.text = snapshot(engine), dashboard.render(engine)
                if not alive:
                    break
                self.stop_flag.wait(self.interval)
        except Exception as e:
            log.exception("agent stopped by an error")
            self.error = f"{type(e).__name__}: {e}"
        finally:
            if db:
                db.conn.close()

    def stop(self) -> None:
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=30)


def create_app(load_config: Callable[[], Config] | None = None,
               make_client: Callable[..., HotelClient] = HotelClient,
               interval: float = 2.0) -> FastAPI:
    runner = AgentRunner(load_config or (lambda: Config.load("practice")), make_client, interval)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        os.makedirs("logs", exist_ok=True)
        handler = logging.FileHandler("logs/api.log")
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
        log.addHandler(handler); log.setLevel(logging.INFO)
        yield
        runner.stop()
        log.removeHandler(handler); handler.close()

    app = FastAPI(title="Hotel Operations Agent", lifespan=lifespan)
    app.state.runner = runner

    @app.exception_handler(ValueError)
    def config_error(_, exc: ValueError):
        return PlainTextResponse(str(exc), status_code=500)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/preflight")
    def run_preflight():
        ok, report = runner.preflight()
        return {"ok": ok, "report": report}

    @app.post("/agent/start")
    def start(req: StartRequest):
        if not req.confirm_practice:
            raise HTTPException(400, "Set confirm_practice to true to act on the active practice day.")
        return {"started": True, "report": runner.start()}

    @app.post("/agent/stop")
    def stop():
        runner.stop()
        return {"running": runner.running}

    @app.get("/agent/status")
    def status():
        return {"running": runner.running, "error": runner.error, "state": runner.state}

    @app.get("/dashboard", response_class=PlainTextResponse)
    def show_dashboard():
        return runner.text or "Agent has not produced a dashboard yet. POST /agent/start first."

    return app


app = create_app()
