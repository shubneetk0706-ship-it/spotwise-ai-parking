"""The whole journey: search, no match, booking, owner approval, failure and recovery."""
import json
import threading
import uuid
from datetime import datetime, timedelta

import pytest

from spotwise import db, geo, graph, llm, search

ASK = "SUV near Cyber Hub today 7 PM for 3 hours under 150"  # both matches need the owner's approval


def owner_of(booking):
    return booking["owner_id"]


def test_worked_example_from_submission_3(talk):
    s = talk("Hi", "Cyber Hub ke paas parking chahiye, SUV hai, kal shaam")
    assert set(s["asked"]) == {"start", "duration"} and "Kitne baje" in s["reply"]["text"]
    s = talk("7 baje, 3 ghante, budget ₹100, max 5 min walk", state=s)
    assert s["pending"]["field"] == "walk" and not s["reply"]["cards"]
    s = talk("10 min theek hai", state=s)
    assert s["reply"]["cards"][0]["total"] == 90 and s["slots"]["walk"] == 10
    s = talk("Which is best?", "Book A", state=s)
    assert "₹90" in s["reply"]["text"] and s["pending"]["kind"] == "confirm"
    s = talk("yes", state=s)
    b = s["reply"]["booking"]
    assert b["status"] == "PENDING" and b["address"] is None and b["gate_code"] is None
    s = talk("Is it confirmed?", state=s)
    assert s["reply"]["text"].startswith(("Not yet", "Abhi nahi"))
    assert db.owner_decide(b["id"], owner_of(b), True) == "CONFIRMED"
    s = talk("Is it confirmed?", state=s)
    assert s["reply"]["booking"]["gate_code"] in s["reply"]["text"]


def test_edit_keeps_the_rest_of_the_request(talk):
    s = talk(ASK, "make it 8 PM", "under 150")
    assert s["slots"]["start"] == 20 * 60 and s["slots"]["vehicle"] == "SUV" and s["slots"]["budget"] == 150
    assert all(c["total"] <= 150 for c in s["reply"]["cards"])


def test_vehicle_fit_is_never_relaxed(talk):
    for text in ("SUV", "Car", "Bike"):
        s = talk(f"{text} near Cyber Hub 7 PM 3 hours")
        assert all(db.SIZE[db.get_listing(c["id"])["fits"]] >= db.SIZE[text] for c in s["results"])


def test_one_change_at_a_time_then_a_graceful_end(talk):
    s = talk("SUV near Cyber Hub 7 PM for 3 hours under ₹20 max 1 min walk")
    seen = []
    while (s["pending"] or {}).get("kind") == "relax":
        seen.append(s["pending"]["field"])
        s = talk("no", state=s)
    assert len(seen) <= 2 and s["pending"]["kind"] == "alert"
    s = talk("yes", state=s)
    assert "Saved" in s["reply"]["text"]


def test_past_and_far_times_are_refused(talk):
    assert "already passed" in talk("car near MG Road today 9 am 2 hours")["reply"]["text"]
    assert "30 days" in talk("car near MG Road 5 march 2027 9 am 2 hours")["reply"]["text"]


def test_outside_gurugram(talk):
    assert "outside Gurugram" in talk("car parking near Noida 7 pm 2 hours")["reply"]["text"]


def test_osm_place(talk, monkeypatch):
    monkeypatch.setattr(geo, "geocode", lambda t: {"name": "Ambience Mall", "lat": 28.505, "lon": 77.0965, "side": "east"})
    s = talk("car parking near Ambience Mall 7 pm 2 hours")
    assert s["slots"]["place"]["name"] == "Ambience Mall"


def test_highway_adds_walking_time():
    hub, uv = geo.known_place("Cyber Hub"), geo.known_place("Udyog Vihar Phase 4")
    assert geo.walk_minutes(hub, uv) == geo.walk_minutes(hub, {**uv, "side": "east"}) + 10


def test_owner_declines_and_request_expires(talk, app):
    s = talk(ASK, "book a", "yes")
    b = s["reply"]["booking"]
    db.owner_decide(b["id"], owner_of(b), False)
    s = talk("status", state=s)
    assert "could not take" in s["reply"]["text"]
    s = talk("Show other spots", state=s)
    assert s["reply"]["cards"]
    s = talk("book a", "yes", state=s)
    b = s["reply"]["booking"]
    app["now"] += timedelta(minutes=16)
    assert db.owner_decide(b["id"], owner_of(b), True) is None
    assert "expired" in talk("is it confirmed?", state=s)["reply"]["text"]


def test_a_stranger_cannot_decide_or_cancel(talk):
    b = talk(ASK, "book a", "yes")["reply"]["booking"]
    assert db.owner_decide(b["id"], owner_of(b) + 1, True) is None
    assert not db.cancel_booking(b["id"], "someone else")


def _book(listing_id=4, key=None, user=None, start=datetime(2026, 12, 28, 19), hours=2):
    l = db.get_listing(listing_id)
    end = start + timedelta(hours=hours)
    return db.create_booking(user or uuid.uuid4().hex, listing_id, "Car", start, end, db.price(l, start, end), key or uuid.uuid4().hex)


def test_no_double_booking_under_load():
    """30 people press Book on a one-car driveway at the same moment."""
    out = []
    threads = [threading.Thread(target=lambda: out.append(_book())) for _ in range(30)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(out) == 30 and sum(b is not None for b, _ in out) == 1


def test_same_request_twice_makes_one_booking():
    a, _ = _book(key="k")
    b, _ = _book(key="k")
    assert a["id"] == b["id"]


def test_back_to_back_bookings_share_a_space():
    assert _book(hours=2)[0] and _book(start=datetime(2026, 12, 28, 21), hours=2)[0]
    assert _book(start=datetime(2026, 12, 28, 20), hours=2)[1] == "unavailable"


def test_price_change_is_caught(talk):
    s = talk(ASK, "book a")
    with db.engine().begin() as c:
        c.execute(db.update(db.listings).where(db.listings.c.id == s["pending"]["listing_id"]).values(rate=99, day_rate=900))
    s = talk("yes", state=s)
    assert "changed the price" in s["reply"]["text"] and not db.user_bookings(s["user_id"])


def test_day_rate_cap():
    l = {"rate": 30, "day_rate": 200}
    t = datetime(2026, 12, 28, 9)
    assert db.price(l, t, t + timedelta(hours=3)) == 90
    assert db.price(l, t, t + timedelta(hours=12)) == 200
    assert db.price(l, t, t + timedelta(hours=26)) == 260


def test_booking_code_reopens_a_booking(talk):
    code = talk(ASK, "book a", "yes")["reply"]["booking"]["code"]
    s = talk(f"status {code}")
    assert s["reply"]["booking"]["code"] == code


def test_booking_limit(talk):
    s = graph.new_state()
    for _ in range(3):
        s = talk("Bike near Cyber Hub 7 PM 3 hours", "book a", "yes", state=s)
        assert s["reply"]["booking"]
    assert "limit" in talk("Bike near Cyber Hub 7 PM 3 hours", "book a", "yes", state=s)["reply"]["text"]


def test_new_listing_needs_a_person_to_go_live():
    owner, _ = db.owner_register("Meera", "4321")
    lid = db.add_listing(owner["id"], title="My bay", area="Cyber Hub", address="x", entry_note="", lat=28.4953, lon=77.089, rate=20, day_rate=150,
                         capacity=1, fits="SUV", open_hour=0, close_hour=24, weekends=True, cctv=False, guard=False, covered=False, gated=True, ev=False, instant=False)
    assert lid not in [l["id"] for l in db.live_listings()]
    assert not db.set_listing_status(lid, "LIVE", owner_id=owner["id"])
    assert db.set_listing_status(lid, "LIVE") and lid in [l["id"] for l in db.live_listings()]


def test_owner_lockout():
    for _ in range(5):
        db.owner_login("Asha", "0000")
    assert "wait" in db.owner_login("Asha", "1111")[1]


def test_database_failure_gives_an_honest_message(monkeypatch):
    s = graph.chat(graph.new_state(), "SUV near Cyber Hub")
    monkeypatch.setattr(search, "search", lambda *_: 1 / 0)
    s = graph.chat(s, "7 pm 3 hours")
    assert "Something broke" in s["reply"]["text"] and s["slots"]["vehicle"] == "SUV"


class FakeModel:
    def __init__(self, content):
        self.content = content

    def bind(self, **_):
        return self

    def invoke(self, messages):
        self.seen = messages
        return self


def test_llm_fills_a_gap(talk, monkeypatch):
    fake = FakeModel(json.dumps({"intent": "find", "place_text": "cyber hub", "vehicle": "Car", "start_time": "19:00", "duration_hours": 2}))
    monkeypatch.setattr(llm.config, "LLM_API_KEY", "x")
    monkeypatch.setattr(llm, "_model", lambda: fake)
    s = talk("dinner plans with folks at the hub, bringing the Honda")
    assert s["source"] == "llm" and s["reply"]["cards"]


@pytest.mark.parametrize("bad", ["not json", '{"intent": "confirm_booking"}', '{"intent": "find", "duration_hours": 9999}'])
def test_llm_nonsense_is_dropped(bad, monkeypatch):
    monkeypatch.setattr(llm.config, "LLM_API_KEY", "x")
    monkeypatch.setattr(llm, "_model", lambda: FakeModel(bad))
    assert llm.understand("hello") is None
