"""FastAPI layer against the mocked hotel. Never touches the network."""
import time
import pytest
from fastapi.testclient import TestClient
from hotel.api import create_app
from hotel.config import Config
from tests.fake_hotel import FakeHotel, make_client


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    hotel = FakeHotel()
    cfg = Config(api_key="k", base_url="http://fake", db_path=str(tmp_path / "t.db"))
    app = create_app(lambda: cfg, lambda c, limiter=None: make_client(hotel), interval=0.01)
    with TestClient(app) as client:
        yield hotel, client


def wait_for(check):
    for _ in range(200):
        if check():
            return True
        time.sleep(0.01)
    return False


def test_health_and_preflight_are_read_only(setup):
    hotel, client = setup
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/preflight").json()["ok"] is True
    assert hotel.posts == []


def test_start_needs_confirmation(setup):
    hotel, client = setup
    assert client.post("/agent/start", json={}).status_code == 400
    assert client.get("/agent/status").json()["running"] is False
    assert hotel.posts == []


def test_start_status_stop(setup):
    _, client = setup
    assert client.post("/agent/start", json={"confirm_practice": True}).status_code == 200
    assert client.post("/agent/start", json={"confirm_practice": True}).status_code == 409
    assert wait_for(lambda: client.get("/agent/status").json()["state"])
    assert "HOTEL DASHBOARD" in client.get("/dashboard").text
    assert client.post("/agent/stop").json() == {"running": False}


def test_finished_day_cannot_start(setup):
    hotel, client = setup
    hotel.finished = True
    assert client.post("/agent/start", json={"confirm_practice": True}).status_code == 409
    assert hotel.posts == []
