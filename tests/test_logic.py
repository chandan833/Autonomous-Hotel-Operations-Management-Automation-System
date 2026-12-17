import pytest
from hotel.db import Database
from hotel.engine import Engine
from hotel.models import Room, Booking, room_type, room_floor
from hotel.rooms import allocate
from hotel import messages as M, notices as N
from tests.fake_hotel import FakeHotel, make_client


def mk(tmp=None, now=8 * 60):
    h = FakeHotel(now); db = Database(tmp or ":memory:")
    return h, db, Engine(make_client(h), db)


def rooms(over=None):
    over = over or {}
    rs = [Room(f * 100 + i) for f in range(1, 5) for i in range(1, 6)]
    for r in rs:
        for k, v in over.get(r.number, {}).items(): setattr(r, k, v)
    return rs


# ---- allocation ----
@pytest.mark.parametrize("n,t", [(101, "single"), (202, "single"), (303, "double"), (404, "double"), (105, "family"), (405, "family")])
def test_room_types(n, t): assert room_type(n) == t
def test_floor(): assert room_floor(305) == 3 and room_floor(7) == 2


@pytest.mark.parametrize("t,expect", [("single", {101, 102}), ("double", {103, 104}), ("family", {105})])
def test_exact_type_preferred(t, expect):
    r, _ = allocate(Booking("b", type=t), rooms(), set())
    assert r.number in expect and r.floor == 1


def test_upgrade_allowed_never_downgrade():
    busy = {n: {"occupied": True} for n in (101, 102, 201, 202, 301, 302, 401, 402)}
    r, why = allocate(Booking("b", type="single"), rooms(busy), set())
    assert room_type(r.number) == "double" and "upgrade" in why
    all_busy = {n: {"occupied": True} for n in (103, 104, 203, 204, 303, 304, 403, 404, 105, 205, 305, 405)}
    r, _ = allocate(Booking("b", type="double"), rooms(all_busy), set())
    assert r is None   # only singles left: never downgrade


def test_step_free_floor_one_only():
    f1 = {n: {"occupied": True} for n in (101, 102, 103, 104, 105)}
    r, why = allocate(Booking("b", type="single", step_free=True), rooms(f1), set())
    assert r is None and "floor 1" in why
    r, _ = allocate(Booking("b", type="double", step_free=True), rooms(), set())
    assert r.floor == 1


def test_dirty_and_occupied_rejected():
    ov = {101: {"clean": False}, 102: {"occupied": True}}
    r, _ = allocate(Booking("b", type="single"), rooms(ov), set())
    assert r.number not in (101, 102)


def test_taken_rooms_not_reused():
    r, _ = allocate(Booking("b", type="family"), rooms(), {105, 205})
    assert r.number in (305, 405)


def test_comment_preference_quiet_high_floor():
    r, why = allocate(Booking("b", type="single", comments="quiet room please"), rooms(), set())
    assert r.floor == 4 and "comment" in why


# ---- engine flows ----
def test_assign_arrived_guest_once_even_over_many_ticks():
    h, db, e = mk()
    h.add_event("booking_created", booking_id="B1", room_type="double", guest="A")
    h.add_event("guest_arrived", booking_id="B1")
    for _ in range(4): e.tick()
    posts = h.posts_to("/assign")
    assert len(posts) == 1 and posts[0]["booking_id"] == "B1" and posts[0]["room"] % 10 in (3, 4)


def test_no_double_assignment_between_guests():
    h, db, e = mk()
    for i in range(3):
        h.add_event("booking_created", booking_id=f"B{i}", room_type="family"); h.add_event("guest_arrived", booking_id=f"B{i}")
    e.tick()
    rooms_ = [p["room"] for p in h.posts_to("/assign")]
    assert len(rooms_) == len(set(rooms_)) == 3


def test_waiting_guest_when_no_room_then_assigned_when_clean():
    h, db, e = mk()
    for n in h.rooms: h.set_room(n, "occupied")
    h.add_event("booking_created", booking_id="B1", room_type="single"); h.add_event("guest_arrived", booking_id="B1")
    e.tick(); assert not h.posts_to("/assign")
    h.set_room(201, "clean"); e.tick()
    assert h.posts_to("/assign")[0]["room"] == 201


def test_cancelled_booking_not_assigned():
    h, db, e = mk()
    h.add_event("booking_created", booking_id="B1", room_type="single")
    h.add_event("booking_cancelled", booking_id="B1"); h.add_event("guest_arrived", booking_id="B1")
    e.tick(); assert not h.posts_to("/assign")


def test_stale_report_overridden_by_events():
    h, db, e = mk()
    h.bookings = [{"id": "B1", "room_type": "single", "status": "confirmed"}]   # stale: still confirmed
    h.add_event("booking_cancelled", booking_id="B1"); h.add_event("guest_arrived", booking_id="B1")
    e.tick(); assert not h.posts_to("/assign")


def test_modified_booking_changes_room_type():
    h, db, e = mk()
    h.add_event("booking_created", booking_id="B1", room_type="single")
    h.add_event("booking_modified", booking_id="B1", room_type="family")
    h.add_event("guest_arrived", booking_id="B1"); e.tick()
    assert h.posts_to("/assign")[0]["room"] % 10 == 5


def test_modified_preassigned_room_reassigned_when_too_small():
    h, db, e = mk()
    h.add_event("booking_created", booking_id="B1", room_type="single", arrival_time="08:30"); e.tick()
    first = h.posts_to("/assign")[0]["room"]
    h.add_event("booking_modified", booking_id="B1", room_type="family", arrival_time="08:30"); e.tick()
    posts = h.posts_to("/assign"); assert len(posts) == 2 and posts[1]["room"] % 10 == 5 and posts[1]["room"] != first


def test_duplicate_events_processed_once():
    h, db, e = mk()
    h.add_event("booking_created", booking_id="B1", room_type="single")
    e.tick(); h.events.append(dict(h.events[0]))   # replayed id 1
    e.tick()
    assert db.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"] == 1


def test_batches_of_50_and_cursor():
    h, db, e = mk()
    for i in range(120): h.add_event("booking_created", booking_id=f"B{i}", room_type="single")
    e.tick(); assert db.get_cursor() == 120


# ---- housekeeping ----
def checkout(h, room, bid):
    h.add_event("booking_created", booking_id=bid, room_type="single"); h.set_room(room, "dirty")
    h.add_event("guest_checkout", booking_id=bid, room=room)


def test_checkout_triggers_one_cleaning_not_duplicates():
    h, db, e = mk(); checkout(h, 101, "B1")
    for _ in range(3): e.tick()
    assert h.posts_to("/clean") == [{"room": 101}]


def test_two_cleaners_only_two_concurrent_then_third_after_30min():
    h, db, e = mk()
    for i, r in enumerate((101, 102, 103)): checkout(h, r, f"B{i}")
    e.tick(); assert len(h.posts_to("/clean")) == 2
    h.now += 29; e.tick(); assert len(h.posts_to("/clean")) == 2
    h.now += 2
    for r in (101, 102): h.set_room(r, "clean")
    e.tick(); assert {p["room"] for p in h.posts_to("/clean")} == {101, 102, 103}


def test_cleaning_verified_and_flag_cleared():
    h, db, e = mk(); checkout(h, 101, "B1"); e.tick()
    h.now += 31; h.set_room(101, "clean"); e.tick()
    assert db.conn.execute("SELECT status FROM jobs").fetchone()["status"] == "done" and 101 not in e.dirty_flags


def test_unverified_cleaning_requeued():
    h, db, e = mk(); checkout(h, 101, "B1"); e.tick()
    h.now += 50; e.tick()
    assert db.conn.execute("SELECT status FROM jobs").fetchone()["status"] in ("unverified", "running")
    e.tick(); assert len(h.posts_to("/clean")) == 2


def test_never_clean_occupied_room():
    h, db, e = mk(); checkout(h, 101, "B1"); h.set_room(101, "occupied"); e.tick()
    assert not h.posts_to("/clean")


def test_dirty_room_not_assigned_until_cleaned():
    h, db, e = mk()
    for n in h.rooms:
        if n != 101: h.set_room(n, "occupied")
    checkout(h, 101, "B0")
    h.add_event("booking_created", booking_id="B9", room_type="single"); h.add_event("guest_arrived", booking_id="B9")
    e.tick(); assert not h.posts_to("/assign")
    h.now += 31; h.set_room(101, "clean"); e.tick()
    assert h.posts_to("/assign")[0]["room"] == 101


# ---- maintenance ----
def test_one_repair_person_and_safety_first():
    h, db, e = mk()
    h.add_event("room_damage", room=201, description="broken lamp")
    h.add_event("room_damage", room=202, description="sparking socket, danger of fire")
    e.tick()
    assert h.posts_to("/repair") == [{"room": 202}]   # safety first, only one worker
    h.now += 46; e.tick()
    assert [p["room"] for p in h.posts_to("/repair")] == [202, 201]  # repairer free again -> next job


def test_repair_second_job_after_45_min_and_no_duplicates():
    h, db, e = mk()
    h.add_event("room_damage", room=201, description="tap leaking"); h.add_event("room_damage", room=202, description="tv broken")
    e.tick(); assert len(h.posts_to("/repair")) == 1
    h.now += 46; e.tick(); e.tick()
    assert sorted(p["room"] for p in h.posts_to("/repair")) == [201, 202]


def test_damaged_room_not_allocated():
    h, db, e = mk(); h.set_room(101, "damaged")
    h.add_event("booking_created", booking_id="B1", room_type="single"); h.add_event("guest_arrived", booking_id="B1"); e.tick()
    assert h.posts_to("/assign")[0]["room"] != 101


# ---- messages ----
@pytest.mark.parametrize("text,topic,esc", [
    ("There is smoke coming from the socket", "safety", True), ("I demand a refund", "refund", True),
    ("The music next door is too loud", "noise", False), ("The shower is not working", "room_problem", False),
    ("I will arrive late at midnight", "late_arrival", False), ("Can we check in early?", "early_checkin", False),
    ("I left my phone in the room", "lost_property", False), ("What time is breakfast?", "question", False)])
def test_message_topics_and_escalation(text, topic, esc):
    h, db, e = mk(); h.add_event("guest_message", text=text); e.tick()
    body = h.posts_to("/reply")[0]
    assert body["topic"] == topic and body["escalate"] is esc and topic in M.TOPICS


def test_reply_once_even_after_restart(tmp_path):
    p = str(tmp_path / "x.db"); h, db, e = mk(p)
    h.add_event("guest_message", text="where is the gym?"); e.tick(); e.tick()
    db.conn.close(); e2 = Engine(make_client(h), Database(p)); e2.tick()
    assert len(h.posts_to("/reply")) == 1


def test_no_refund_promise():
    _, text, _ = M.build_reply("I want my money back")
    assert "will refund" not in text.lower() and "guarantee" not in text.lower()


def test_message_deadlines():
    assert M.deadline_for("safety", 600) == 630 and M.deadline_for("noise", 600) == 720


def test_safety_reply_sent_before_other_work():
    h, db, e = mk(); checkout(h, 101, "B1")
    h.add_event("guest_message", text="where is breakfast"); h.add_event("guest_message", text="fire alarm and smoke in room")
    e.tick()
    order = [p for p, _ in h.posts]
    assert order[0] == "/reply" and h.posts[0][1]["escalate"] is True


# ---- notices ----
def test_notice_analysis_generic():
    a = N.analyze("Health inspection: rooms 101, 102 and 203 must be deep cleaned by 14:30.", rooms(), 600)
    assert a.deadline == 870 and a.priority == 1 and {x.room for x in a.actions} == {101, 102, 203}


def test_notice_floor_and_relative_deadline():
    a = N.analyze("Please clean all rooms on floor 2 within 2 hours", rooms(), 600)
    assert a.deadline == 720 and len(a.actions) == 5


def test_notice_unsupported_action_not_invented():
    a = N.analyze("Evict all guests by 11:00", rooms(), 600)
    assert not a.actions and a.unsupported


def test_notice_skips_occupied_rooms():
    a = N.analyze("Deep clean rooms 101 by 15:00", rooms({101: {"occupied": True}}), 600)
    assert not a.actions and a.conflicts


def test_notice_end_to_end_cleans_rooms_with_priority():
    h, db, e = mk()
    h.add_event("notice", text="Inspectors arrive soon. Rooms 301 and 302 must be cleaned by 11:00.")
    e.tick()
    assert {p["room"] for p in h.posts_to("/clean")} == {301, 302}
    e.tick(); assert len(h.posts_to("/clean")) == 2


def test_notice_repair_action():
    h, db, e = mk(); h.add_event("notice", text="Fix the broken window in room 204 by 12:00"); e.tick()
    assert h.posts_to("/repair") == [{"room": 204}]


# ---- reliability ----
def test_uncertain_post_not_resent():
    h, db, e = mk(); h.fail_post = True
    h.add_event("guest_message", text="hello?"); e.tick(); e.tick()
    assert len(h.posts_to("/reply")) == 1


def test_get_failure_retried_transparently():
    h, db, e = mk(); h.fail_next_get = 2; assert e.tick()


def test_day_end_stops_engine():
    h, db, e = mk(); h.finished = True; assert e.tick() is False


def test_restart_recovery_no_duplicate_assign_or_clean(tmp_path):
    p = str(tmp_path / "r.db"); h, db, e = mk(p)
    checkout(h, 101, "B1")
    h.add_event("booking_created", booking_id="B2", room_type="double"); h.add_event("guest_arrived", booking_id="B2")
    e.tick(); n_assign, n_clean = len(h.posts_to("/assign")), len(h.posts_to("/clean"))
    db.conn.close(); e2 = Engine(make_client(h), Database(p)); e2.tick(); e2.tick()
    assert (len(h.posts_to("/assign")), len(h.posts_to("/clean"))) == (n_assign, n_clean)
    assert e2.db.get_cursor() == len(h.events)


def test_event_cursor_persists(tmp_path):
    p = str(tmp_path / "c.db"); h, db, e = mk(p); h.add_event("guest_message", text="hi"); e.tick(); db.conn.close()
    assert Database(p).get_cursor() == 1


def test_api_errors_recorded():
    h, db, e = mk(); h.fail_next_get = 1; e.tick()
    assert db.conn.execute("SELECT COUNT(*) c FROM api_errors").fetchone()["c"] >= 1


def test_dashboard_renders():
    from hotel import dashboard
    h, db, e = mk(); checkout(h, 101, "B1"); e.tick()
    out = dashboard.render(e); assert "Dirty" in out and "DISPATCH clean room 101" in out
