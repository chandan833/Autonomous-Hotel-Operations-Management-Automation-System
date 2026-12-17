"""Bugs found during the end-to-end verification. Mocked API only."""
import json
import httpx
import pytest
from hotel.db import Database
from hotel.client import HotelClient
from hotel.config import Config
from hotel.engine import Engine
from hotel.ratelimit import RateLimiter
from hotel import messages as M
from tests.fake_hotel import FakeHotel


class Rejecting(FakeHotel):
    """Rejects the first `reject` POSTs with a definitive 429."""
    reject = 0

    def handler(self, req):
        if req.method == "POST" and self.reject:
            self.reject -= 1
            self.posts.append((req.url.path, {}))
            return httpx.Response(429, json={"error": "slow down"})
        return super().handler(req)


def mk(h=None, db=None):
    h = h or FakeHotel()
    cfg = Config(api_key="k", base_url="http://fake")
    http = httpx.Client(base_url="http://fake", transport=httpx.MockTransport(h.handler))
    client = HotelClient(cfg, limiter=RateLimiter(100000), http=http, sleep=lambda s: None)
    return h, Engine(client, db or Database(":memory:"))


def test_dirty_room_without_checkout_event_is_cleaned():
    h, e = mk(); h.set_room(203, "dirty"); e.tick(); e.tick()
    assert h.posts_to("/clean") == [{"room": 203}]


def test_damaged_room_without_damage_event_is_repaired():
    h, e = mk(); h.set_room(203, "damaged"); e.tick(); e.tick()
    assert h.posts_to("/repair") == [{"room": 203}]


@pytest.mark.parametrize("kind,data,path", [
    ("guest_message", {"text": "hello"}, "/reply"),
    ("room_damage", {"room": 201}, "/repair"),
])
def test_rejected_post_is_sent_again(kind, data, path):
    h = Rejecting(); h.reject = 1; _, e = mk(h); h.add_event(kind, **data)
    e.tick(); e.tick()
    assert len(h.posts_to(path)) == 2          # rejected + accepted resend


def test_rejected_assignment_is_sent_again():
    h = Rejecting(); h.reject = 1; _, e = mk(h)
    h.add_event("booking_created", booking_id="B1", room_type="single"); h.add_event("guest_arrived", booking_id="B1")
    e.tick(); e.tick(); e.tick()
    assert len(h.posts_to("/assign")) == 2


def test_permanent_rejection_is_capped():
    h = Rejecting(); h.reject = 99; _, e = mk(h); h.add_event("guest_message", text="hello")
    for _ in range(10): e.tick()
    assert len(h.posts) == 3


def test_modification_keeps_step_free_and_comments():
    h, e = mk()
    h.add_event("booking_created", booking_id="B1", room_type="single", step_free=True, comments="quiet")
    h.add_event("booking_modified", booking_id="B1", room_type="double")
    h.add_event("guest_arrived", booking_id="B1"); e.tick()
    assert h.posts_to("/assign")[0]["room"] // 100 == 1
    assert e.merged_bookings()["B1"].comments == "quiet"


def test_checkout_of_report_only_booking_on_first_tick_queues_cleaning():
    h, e = mk(); h.bookings = [{"id": "B1", "room_type": "single", "status": "checked_in", "room": 101}]
    h.set_room(101, "dirty"); h.add_event("guest_checkout", booking_id="B1"); e.tick()
    assert h.posts_to("/clean") == [{"room": 101}]
    assert e.merged_bookings()["B1"].status == "checked_out"


def test_report_cancellation_not_overridden_by_default_status():
    h, e = mk(); h.add_event("booking_created", booking_id="B1", room_type="single", arrival_time="10:00"); e.tick()
    h.bookings = [{"id": "B1", "room_type": "single", "status": "cancelled"}]; h.now = 9 * 60 + 30; e.tick()
    assert not h.posts_to("/assign")


@pytest.mark.parametrize("text", ["Is breakfast at 8 o'clock?", "We are flying in from Las Vegas"])
def test_words_inside_other_words_do_not_classify(text):
    assert M.classify(text) == "question"


def test_new_day_is_not_skipped_because_of_old_cursor(tmp_path):
    p = str(tmp_path / "d.db")
    h, e = mk(db=Database(p)); h.now = 21 * 60; h.add_event("guest_message", text="day one"); e.tick()
    e.db.conn.close()
    h2 = FakeHotel(6 * 60 + 5); h2.add_event("guest_message", text="day two")
    _, e2 = mk(h2, Database(p)); e2.tick()
    assert len(h2.posts_to("/reply")) == 1
    assert list(tmp_path.glob("d.prev-*.db"))     # previous day preserved


def test_one_bad_record_does_not_stall_the_agent():
    h, e = mk()
    h.rooms[999] = {"number": 110, "status": "clean"}       # not a valid room number
    h.bookings = [{"room_type": "single", "room": "n/a", "id": "X"}]
    h.events.append({"id": "9x", "type": "guest_message"})   # unreadable id
    h.add_event("guest_message", text="hello")
    assert e.tick() is True
    assert len(h.posts_to("/reply")) == 1


# ---- timed-out POSTs ----
class Timeouts(FakeHotel):
    """The first `lose` POSTs time out. `applied` = the hotel acted on them anyway."""
    lose, applied = 1, False

    def handler(self, req):
        if req.method == "POST" and self.lose:
            self.lose -= 1
            if self.applied:
                body = json.loads(req.content)
                for b in self.bookings:
                    if b["id"] == body.get("booking_id"): b["room"] = body["room"]
            self.posts.append((req.url.path, json.loads(req.content)))
            raise httpx.ReadTimeout("timeout")
        return super().handler(req)


def run(h, e, ticks=6):
    for _ in range(ticks):
        e.tick(); h.now += 3


def arrived(h):
    h.bookings = [{"id": "B1", "room_type": "single", "status": "arrived"}]


def test_lost_assignment_is_sent_again():
    h = Timeouts(); arrived(h); _, e = mk(h); run(h, e)
    assert len(h.posts_to("/assign")) == 2 and e.unconfirmed() == []


def test_assignment_that_landed_is_not_sent_again():
    h = Timeouts(); h.applied = True; arrived(h); _, e = mk(h); run(h, e)
    assert len(h.posts_to("/assign")) == 1 and e.unconfirmed() == []


def test_assignment_resent_only_once_then_flagged():
    h = Timeouts(); h.lose = 99; arrived(h); _, e = mk(h); run(h, e, 12)
    assert len(h.posts_to("/assign")) == 2 and len(e.unconfirmed()) == 1


@pytest.mark.parametrize("text", ["There is smoke in my room", "I want a refund"])
def test_lost_urgent_reply_is_sent_again_once(text):
    h = Timeouts(); h.lose = 99; _, e = mk(h); h.add_event("guest_message", text=text); run(h, e, 12)
    assert len(h.posts_to("/reply")) == 2 and len(e.unconfirmed()) == 1


def test_lost_routine_reply_is_flagged_not_resent():
    h = Timeouts(); _, e = mk(h); h.add_event("guest_message", text="Where is the gym?"); run(h, e)
    assert len(h.posts_to("/reply")) == 1 and e.unconfirmed() == ["reply:1"]


@pytest.mark.parametrize("kind,path", [("clean", "/clean"), ("damaged", "/repair")])
def test_lost_job_is_sent_again_when_room_does_not_change(kind, path):
    h = Timeouts(); h.set_room(203, "dirty" if kind == "clean" else kind); _, e = mk(h)
    for _ in range(4):
        e.tick(); h.now += 35
    assert len(h.posts_to(path)) >= 2
