import httpx, pytest
from hotel.client import HotelClient, ApiError, DayOver, UncertainPost
from hotel.config import Config
from hotel.db import Database
from hotel.ratelimit import RateLimiter

CFG = Config(api_key="test", base_url="http://x")


def make(handler, **kw):
    http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
    return HotelClient(CFG, limiter=RateLimiter(1000), http=http, sleep=lambda s: None, **kw)


def test_rate_limiter_spacing():
    t = [0.0]; sleeps = []
    def sl(s): sleeps.append(s); t[0] += s
    rl = RateLimiter(5, clock=lambda: t[0], sleep=sl)
    for _ in range(6): rl.acquire()
    assert t[0] == pytest.approx(1.0)  # 6 calls at 5/s span >= 1s


def test_get_retries_then_succeeds():
    n = {"c": 0}
    def h(req):
        n["c"] += 1
        return httpx.Response(503) if n["c"] < 3 else httpx.Response(200, json={"ok": 1})
    assert make(h).get("/status") == {"ok": 1} and n["c"] == 3


def test_get_invalid_json():
    with pytest.raises(ApiError): make(lambda r: httpx.Response(200, text="nope")).get("/status")


def test_day_over_not_retried():
    n = {"c": 0}
    def h(req): n["c"] += 1; return httpx.Response(410, json={"error": "over"})
    with pytest.raises(DayOver): make(h).get("/rooms")
    assert n["c"] == 1


def test_post_never_retried_on_failure():
    n = {"c": 0}
    def h(req): n["c"] += 1; raise httpx.ConnectTimeout("t")
    with pytest.raises(UncertainPost): make(h).post("/assign", {})
    assert n["c"] == 1


def test_undocumented_endpoints_rejected():
    c = make(lambda r: httpx.Response(200, json={}))
    with pytest.raises(ValueError): c.get("/reset")
    with pytest.raises(ValueError): c.post("/reset", {})


def test_final_mode_requires_confirmation(monkeypatch):
    with pytest.raises(PermissionError): Config.load("final")


def test_db_event_dedup_and_cursor_restart(tmp_path):
    p = str(tmp_path / "a.db"); d = Database(p)
    assert d.add_event("1", {}) and not d.add_event("1", {})
    d.set_cursor(7); d.conn.close()
    assert Database(p).get_cursor() == 7


def test_action_idempotent_across_restart(tmp_path):
    p = str(tmp_path / "a.db"); d = Database(p)
    assert d.begin_action("assign:b1", "/assign", {}, "r")
    d.conn.close()
    d2 = Database(p)
    assert not d2.begin_action("assign:b1", "/assign", {}, "r")
    assert d2.action_status("assign:b1") == "pending"


def test_tx_rolls_back():
    d = Database()
    with pytest.raises(RuntimeError):
        with d.tx() as c:
            c.execute("INSERT INTO meta VALUES('x','1')"); raise RuntimeError
    assert d.conn.execute("SELECT * FROM meta WHERE key='x'").fetchone() is None
