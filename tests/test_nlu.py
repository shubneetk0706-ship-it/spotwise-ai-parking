"""New phrasings that are not in the Submission 4 list."""
import pytest

from spotwise import nlu

PM = lambda h, m=0: (h + 12) * 60 + m


@pytest.mark.parametrize("text,expected", [
    ("Find parking near Cyber Hub today 6 to 9 PM, SUV, budget ₹100", dict(start=PM(6), duration=3, budget=100, vehicle="SUV")),
    ("9 am to 6 pm", dict(start=540, duration=9)),
    ("11 to 2 pm", dict(start=660, duration=3)),
    ("10 pm to 2 am", dict(start=PM(10), duration=4)),
    ("subah 9 baje se 5 baje tak", dict(start=540, duration=8)),
    ("kal shaam saade 7 baje, do ghante", dict(start=PM(7, 30), duration=2, date="2026-12-29")),
    ("raat 9 baje", dict(start=PM(9))),
    ("7:30 pm for 2.5 hours", dict(start=PM(7, 30), duration=2.5)),
    ("dhai ghante ke liye", dict(duration=2.5)),
    ("in 30 minutes for 2 hours", dict(start=14 * 60 + 30, duration=2)),
    ("abhi chahiye", dict(start=14 * 60, date="2026-12-28")),
    ("make it 8 pm", dict(start=PM(8))),
    ("max 5 min walk", dict(walk=5)),
    ("under 150", dict(budget=150)),
    ("100 rupees ke andar", dict(budget=100)),
    ("under 2 hours", dict(duration=2)),
    ("1st jan 5pm", dict(date="2027-01-01", start=PM(5))),
    ("friday evening", dict(date="2027-01-01", period="pm")),
    ("parso", dict(date="2026-12-30")),
    ("meri Creta ke liye", dict(vehicle="SUV")),
    ("activa park karni hai udyog vihar phase iv", dict(vehicle="Bike", place="Udyog Vihar Phase 4")),
    ("covered parking with cctv", dict(needs=["cctv", "covered"])),
    ("साइबर हब के पास पार्किंग चाहिए, कार, 3 घंटे", dict(place="Cyber Hub", vehicle="Car", duration=3)),
])
def test_details(text, expected):
    got = nlu.entities(text)
    assert {k: got.get(k) for k in expected} == expected


@pytest.mark.parametrize("text", ["max 5 min walk", "10 min walk chalega"])
def test_walk_is_not_a_duration(text):
    assert "duration" not in nlu.entities(text)


@pytest.mark.parametrize("text", ["for 3 hours", "at 7 pm", "2 days"])
def test_other_numbers_are_not_a_budget(text):
    assert "budget" not in nlu.entities(text)


@pytest.mark.parametrize("text,lang", [("Yaar Cyber Hub ke paas parking chahiye", "hi"), ("Find parking near Cyber Hub", "en")])
def test_language(text, lang):
    assert nlu.language(text) == lang


@pytest.mark.parametrize("messages,start,day", [
    (["car near MG Road 7 baje 2 ghante"], 19 * 60, "2026-12-28"),
    (["car near MG Road kal 7 baje 2 ghante"], 7 * 60, "2026-12-29"),
    (["car near MG Road 7 am 2 hours"], 7 * 60, "2026-12-29"),
    (["car near MG Road", "8", "2"], 20 * 60, "2026-12-28")])
def test_time_without_am_or_pm(talk, messages, start, day):
    s = talk(*messages)
    assert (s["slots"]["start"], s["slots"]["date"], s["slots"]["duration"]) == (start, day, 2)


@pytest.mark.parametrize("text,index", [("the second one", 1), ("dusra wala book karo", 1), ("book option c", 2), ("Book A", 0), ("b", 1)])
def test_choosing_a_card(talk, text, index):
    s = talk("SUV near Cyber Hub 7 PM 3 hours")
    ids = [c["id"] for c in s["results"]]
    assert talk(text, state=s)["pending"]["listing_id"] == ids[index]
