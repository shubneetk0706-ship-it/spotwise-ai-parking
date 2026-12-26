"""The 26 test queries from Submission 4, including the four that were still failing there (22, 23, 24, 25)."""
import pytest

from spotwise import nlu

CASES = [
    (1, "Find car parking near Cyber Hub for 2 hours", "find", dict(place="Cyber Hub", vehicle="Car", duration=2)),
    (2, "I need SUV parking near MG Road tomorrow for 3 hours under ₹100", "find",
     dict(place="MG Road", vehicle="SUV", duration=3, date="2026-12-29", budget=100, budget_per="total")),
    (4, "Is there parking available at Sector 29 today?", "find", dict(place="Sector 29", date="2026-12-28")),
    (5, "How does Spot Wise work?", "faq", {}),
    (6, "What is your refund policy?", "faq", {}),
    (7, "I want to list my parking space in Sector 44", "list_space", dict(place="Sector 44")),
    (8, "Can you book a slot for me?", "booking_help", {}),
    (9, "Bike parking at Golf Course Road for a full day", "find", dict(place="Golf Course Road", vehicle="Bike", duration=9)),
    (10, "Parking near Huda City Centre for a car", "find", dict(place="Huda City Centre", vehicle="Car")),
    (11, "hi", "greeting", {}),
    (12, "This is terrible, I was overcharged for parking", "complaint", dict(mood="negative")),
    (13, "Thanks, that was really helpful!", "thanks", dict(mood="positive")),
    (14, "Cheap SUV parking near Cyber City under Rs 80 per hour", "find",
     dict(place="Cyber City", vehicle="SUV", budget=80, budget_per="hour")),
    (15, "parking under ₹100 near Cyber Hub, 3 hours, SUV", "find", dict(place="Cyber Hub", budget=100, duration=3, vehicle="SUV")),
    (16, "I need parking tomorrow.", "find", dict(date="2026-12-29")),
    (17, "Need SUV parking near Cyber Hub for three hours", "find", dict(place="Cyber Hub", vehicle="SUV", duration=3)),
    (18, "Need a spot for my sedan near Cyber Hub for 2 hours", "find", dict(place="Cyber Hub", vehicle="Car", duration=2)),
    (19, "Two wheeler parking near Cyber Hub for 2 hours", "find", dict(place="Cyber Hub", vehicle="Bike", duration=2)),
    (20, "Parking near Cyber Hub for 90 minutes in a car", "find", dict(place="Cyber Hub", vehicle="Car", duration=1.5)),
    (21, "Not near Cyber Hub, find parking near MG Road for a car for 2 hours", "find", dict(place="MG Road", vehicle="Car", duration=2)),
    (22, "Parking near Galleria Market for a car, 2 hours", "find", dict(place="Galleria Market", vehicle="Car", duration=2)),
    (23, "Find parking near Cyber Hub for a car for 2 days", "find", dict(place="Cyber Hub", vehicle="Car", duration=48)),
    (24, "Cyber Hub mein SUV ke liye parking chahiye 3 ghante", "find", dict(place="Cyber Hub", vehicle="SUV", duration=3)),
    (25, "Great, another useless parking app", "complaint", dict(mood="negative")),
    (26, "Ugh, I'm so frustrated, I need SUV parking near Cyber Hub", "find", dict(place="Cyber Hub", vehicle="SUV", mood="negative")),
]


@pytest.mark.parametrize("number,text,intent,expected", CASES, ids=[str(c[0]) for c in CASES])
def test_query(number, text, intent, expected):
    ents = nlu.entities(text)
    assert nlu.intent(text, ents, False, False) == intent
    got = ents | {"mood": nlu.sentiment(text)}
    assert {k: got.get(k) for k in expected} == expected


def test_query_3_details_only_reply_continues_the_search(talk):
    s = talk("I need parking tomorrow.", "SUV near MG Road for 3 hours.")
    assert s["slots"]["place"]["name"] == "MG Road" and s["slots"]["duration"] == 3 and s["asked"] == ["start"]
