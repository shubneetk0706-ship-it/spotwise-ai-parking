"""The conversation as a LangGraph state machine. Every diamond in the flow diagram is a conditional edge here.

    guard_in -> understand -> (one node per path) -> guard_out
"""
import json
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import config, db, geo, guardrails, knowledge, llm, nlu, search

LETTERS = "ABC"
REQUIRED = ("place", "vehicle", "start", "duration")


class State(TypedDict, total=False):
    # kept between messages
    user_id: str
    slots: dict          # place, vehicle, date, start, duration, budget, budget_per, walk, needs
    results: list        # cards shown last
    pending: dict | None  # what a "yes" would mean right now
    refused: list        # adjustments the driver said no to
    asked: list
    lang: str
    strikes: int
    misses: int
    last: str
    repeats: int
    # this message only
    message: str
    intent: str
    ents: dict
    mood: str
    source: str          # "rules" or "llm"
    reply: dict


def new_state(user_id: str | None = None) -> State:
    return {"user_id": user_id or uuid.uuid4().hex, "slots": {}, "results": [], "pending": None, "refused": [],
            "asked": [], "lang": "en", "strikes": 0, "misses": 0, "last": "", "repeats": 0}


# ---------- small helpers ----------
def say(s: State, en: str, hi: str, **extra) -> dict:
    return {"text": hi if s["lang"] == "hi" else en, "cards": [], "buttons": [], "booking": None, "source": None, **extra}


def clock(minute: int) -> str:
    h, m = divmod(int(minute) % 1440, 60)
    return f"{(h - 1) % 12 + 1}{f':{m:02d}' if m else ''} {'AM' if h < 12 else 'PM'}"


def hours(h: float, lang: str = "en") -> str:
    if h >= 24 and h % 24 == 0:
        n = int(h // 24)
        return f"{n} din" if lang == "hi" else f"{n} day{'s' if n > 1 else ''}"
    if h < 1:
        return f"{round(h * 60)} min"
    return f"{h:g} ghante" if lang == "hi" else f"{h:g} hour{'' if h == 1 else 's'}"


def day_name(iso: str, lang: str = "en") -> str:
    d = datetime.fromisoformat(iso).date()
    gap = (d - config.now().date()).days
    if gap in (0, 1):
        return (("aaj", "kal") if lang == "hi" else ("today", "tomorrow"))[gap]
    return f"{d:%a} {d.day} {d:%b}"


def summary(slots: dict, lang: str) -> str:
    """What Spotwise has understood so far. Repeated back so that a wrong guess is caught early."""
    bits = []
    if slots.get("vehicle"):
        bits.append(slots["vehicle"])
    if slots.get("place"):
        bits.append(slots["place"]["name"])
    if slots.get("date"):
        bits.append(day_name(slots["date"], lang))
    if slots.get("start") is not None:
        bits.append(clock(slots["start"]))
    if slots.get("duration"):
        bits.append(hours(slots["duration"], lang))
    if slots.get("budget"):
        bits.append(f"max ₹{slots['budget']}" + ("/hour" if slots.get("budget_per") == "hour" else ""))
    if slots.get("walk"):
        bits.append(f"max {slots['walk']} min walk")
    bits += [{"cctv": "CCTV", "guard": "guard", "covered": "covered", "ev": "EV charging"}[n] for n in slots.get("needs", [])]
    return ", ".join(bits)


# ---------- nodes: guard and understand ----------
def guard_in(s: State) -> dict:
    out = {"reply": None, "intent": "", "ents": {}, "source": "rules"}
    if guardrails.rate_limited(s["user_id"]):
        en, hi = guardrails.REPLIES["rate_limit"]
        return out | {"message": "", "intent": "blocked", "reply": say(s, en, hi)}
    lang = nlu.language(s["message"], s["lang"])
    check = guardrails.check_input(s["message"])
    out |= {"message": check["text"], "lang": lang, "mood": nlu.sentiment(check["text"])}
    for kind in check["pii"]:
        db.log(s["user_id"], "guardrail", f"masked_{kind}", check["text"])
    if check["block"]:
        db.log(s["user_id"], "guardrail", check["block"], check["text"])
        en, hi = guardrails.REPLIES[check["block"]]
        reply = say({**s, "lang": lang}, en, hi, buttons=[] if check["block"] == "self_harm" else _menu(s, check["block"]))
        return out | {"intent": "blocked", "reply": reply}
    return out


def _menu(s: State, block: str = "") -> list:
    if block == "emergency":
        return ["Raise a ticket"]
    return ["Find parking", "My booking status", "List my space"]


def understand(s: State) -> dict:
    text, slots = s["message"], s["slots"]
    ents = nlu.entities(text, asked=s["asked"], period=slots.get("period"))
    intent = nlu.intent(text, ents, bool(s["results"]), bool(slots))
    source = "rules"
    # The LLM is called only when the rules are unsure, so it is cheap and the app works without it.
    if intent in ("unknown", "unclear") or (intent in ("find", "refine") and "place" not in ents and "place" not in slots):
        guess = llm.understand(text)
        if guess:
            source = "llm"
            if intent in ("unknown", "unclear"):
                intent = {"off_topic": "unknown"}.get(guess["intent"], guess["intent"])
            if guess.get("place_text") and "place" not in ents:
                named = nlu.entities("near " + guess["place_text"]).get("place")
                ents = {k: v for k, v in ents.items() if k != "place_text"} | ({"place": named} if named else {"place_text": guess["place_text"]})
            if guess.get("vehicle"):
                ents.setdefault("vehicle", guess["vehicle"])
            if guess.get("start_time"):
                h, m = guess["start_time"].split(":")
                ents.setdefault("start", int(h) * 60 + int(m))
            if guess.get("duration_hours"):
                ents.setdefault("duration", guess["duration_hours"])
            if guess.get("budget_total") and "budget" not in ents:
                ents |= {"budget": guess["budget_total"], "budget_per": "total"}
    if intent == "unknown" and slots and "place_text" in ents and s["asked"] and "place" in s["asked"]:
        intent = "refine"
    if intent == "unknown" and s["asked"] and "place" in s["asked"] and len(text.split()) <= 4:
        intent, ents = "refine", ents | {"place_text": text}  # a bare place name we do not know yet
    p = s["pending"] or {}
    if p.get("kind") == "relax" and p["field"] == "walk" and intent not in ("yes", "no"):
        m = re.fullmatch(r"(\d{1,2})\s*min(?:ute)?s?\b(?: walk)?(?:.{0,20})", nlu.normalise(text))
        if m:  # "10 min theek hai" while a longer walk is on offer
            intent, ents = "refine", {"walk": int(m[1])}
    same = nlu.normalise(text) == s["last"]
    return {"intent": intent, "ents": ents, "source": source, "last": nlu.normalise(text),
            "repeats": s["repeats"] + 1 if same else 0}


def route(s: State) -> str:
    """The main diamond: which path does this message take?"""
    intent, pending = s["intent"], s["pending"] or {}
    if intent == "blocked":
        return "guard_out"
    if intent in ("yes", "no"):
        return {"confirm": "confirm", "relax": "relax", "cancel": "cancel", "forget": "forget",
                "alert": "alert"}.get(pending.get("kind"), "smalltalk" if s["slots"] or intent == "no" else "unclear")
    if intent == "unknown" and "?" in s["message"] and knowledge.retrieve(s["message"])[1] >= 0.3:
        return "faq"  # clearly about one of our policies, even if the wording was new
    if intent == "select" and not s["results"]:
        return "booking_help"
    return {"find": "slots", "refine": "slots", "rerank": "rerank", "more": "rerank", "select": "select",
            "status": "status", "cancel": "cancel", "faq": "faq", "listing_question": "listing_question",
            "list_space": "owner", "owner_inbox": "owner", "complaint": "complaint", "ticket": "complaint",
            "delete_data": "forget", "greeting": "smalltalk", "thanks": "smalltalk", "bot": "smalltalk",
            "restart": "restart", "booking_help": "booking_help", "unclear": "unclear"}.get(intent, "off_topic")


# ---------- nodes: find ----------
def slots_node(s: State) -> dict:
    slots, ents, now = dict(s["slots"]), s["ents"], config.now()
    note = ""
    if s["intent"] == "find" and "place" in ents and slots.get("place") and "start" in ents and "duration" in ents:
        slots = {}  # a complete new request replaces the old one
    if "place" in ents:
        slots["place"] = geo.known_place(ents["place"])
    elif "place_text" in ents:
        found = geo.geocode(ents["place_text"])
        if isinstance(found, dict):
            slots["place"] = found
        elif "place" not in slots or s["intent"] == "find" or found == "outside":
            en = ("That looks outside Gurugram, and the pilot covers Gurugram only." if found == "outside" else
                  "I do not know that place yet.") + " Give me a nearby landmark."
            hi = ("Yeh Gurugram ke bahar lag raha hai, abhi sirf Gurugram cover hota hai." if found == "outside" else
                  "Yeh jagah mujhe abhi nahi pata.") + " Koi paas ka landmark batao."
            slots |= {k: ents[k] for k in ("vehicle", "duration", "start", "date", "budget", "budget_per", "walk", "needs", "period") if k in ents}
            return {"slots": slots, "asked": ["place"], "pending": None,
                    "reply": say(s, en, hi, buttons=["Cyber Hub", "Udyog Vihar", "MG Road", "Sector 29"])}
    for key in ("vehicle", "duration", "start", "date", "budget", "budget_per", "walk", "period"):
        if key in ents:
            slots[key] = ents[key]
    today, minute = now.date().isoformat(), now.hour * 60 + now.minute
    if ents.get("loose") and slots.get("date", today) == today and slots["start"] < minute <= slots["start"] + 720:
        slots["start"] += 720
    if ents.get("needs"):
        slots["needs"] = sorted(set(slots.get("needs", [])) | set(ents["needs"]))

    problem = None
    if slots.get("duration") and not 0.25 <= slots["duration"] <= config.MAX_HOURS:
        slots.pop("duration")
        problem = (f"I can do 15 minutes to {config.MAX_HOURS} hours.", f"15 minute se {config.MAX_HOURS} ghante tak ho sakta hai.")
    if slots.get("start") is not None:
        if "date" not in slots:  # no day given: the next time that hour comes round, shown back in the summary
            today = now.date() + timedelta(days=0 if slots["start"] >= now.hour * 60 + now.minute else 1)
            slots["date"], slots["date_guessed"] = today.isoformat(), True
        elif "date" in ents:
            slots.pop("date_guessed", None)
        elif slots.get("date_guessed") and "start" in ents:
            slots["date"] = (now.date() + timedelta(days=0 if slots["start"] >= now.hour * 60 + now.minute else 1)).isoformat()
        when = datetime.fromisoformat(slots["date"]) + timedelta(minutes=slots["start"])
        if when < now:
            slots.pop("start")
            problem = ("That time has already passed.", "Woh time toh nikal gaya.")
        elif when.date() > now.date() + timedelta(days=config.MAX_DAYS_AHEAD):
            slots.pop("date")
            slots.pop("start")
            problem = (f"I can only look {config.MAX_DAYS_AHEAD} days ahead.", f"Main sirf {config.MAX_DAYS_AHEAD} din aage tak dekh sakta hoon.")

    missing = [k for k in REQUIRED if slots.get(k) is None]
    if missing:
        db.log(s["user_id"], "flow", "ask_missing", ",".join(missing))
        return {"slots": slots, "asked": missing, "pending": None, "results": [], "reply": _ask(s, slots, missing, problem)}
    return {"slots": slots, "asked": [], "refused": [], "pending": None, "reply": None}


def _ask(s: State, slots: dict, missing: list, problem) -> dict:
    """One message, only the missing details."""
    en = {"place": "where are you headed", "vehicle": "what are you driving (bike, car or SUV)",
          "start": "what time will you reach", "duration": "for how many hours"}
    hi = {"place": "kahan ja rahe ho", "vehicle": "kaunsi gaadi hai (bike, car ya SUV)",
          "start": "kitne baje pahunchoge", "duration": "kitni der ke liye"}
    join = lambda parts, word: parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" {word} " + parts[-1]
    got = summary(slots, s["lang"])
    q_en, q_hi = join([en[m] for m in missing], "and"), join([hi[m] for m in missing], "aur")
    start_en, start_hi = (f"Got it: {got}. ", f"Samajh gaya: {got}. ") if got else ("", "")
    if problem:
        start_en, start_hi = problem[0] + " ", problem[1] + " "
    elif s["mood"] == "negative":
        start_en, start_hi = "Sounds frustrating, let me sort this. " + start_en, "Samajh sakta hoon, abhi dekhte hain. " + start_hi
    buttons = {"vehicle": ["Bike", "Car", "SUV"], "place": ["Cyber Hub", "Udyog Vihar", "MG Road", "Sector 29"],
               "duration": ["1 hour", "2 hours", "3 hours", "Full day"], "start": ["Now", "6 PM", "7 PM"] if slots.get("date") in (None, config.now().date().isoformat()) else ["9 AM", "1 PM", "7 PM"]}[missing[0]]
    return say(s, start_en + q_en[0].upper() + q_en[1:] + "?", start_hi + q_hi[0].upper() + q_hi[1:] + "?", buttons=buttons)


def slots_ok(s: State) -> str:
    return "guard_out" if s.get("reply") else "search"


def search_node(s: State) -> dict:
    cards = search.search(s["slots"])
    if cards:
        return {"results": cards, "refused": [], "pending": None, "reply": _show(s, cards)}
    return {"results": []}


def found(s: State) -> str:
    return "guard_out" if s["results"] else "no_match"


def _why(s: State, c: dict) -> str:
    extras = [name for key, name in (("guard", "guard"), ("cctv", "CCTV"), ("gated", "gated"), ("covered", "covered"), ("ev", "EV charging")) if c[key]]
    return ", ".join([f"{c['walk']} min walk", f"₹{c['total']} total"] + extras)


def _show(s: State, cards: list, lead: tuple | None = None) -> dict:
    n, what = len(cards), summary(s["slots"], s["lang"])
    one = n == 1
    en = f"Found {n} spot{'' if one else 's'} for {what}." + (" Want it?" if one else " Which one works?")
    hi = f"{what} ke liye {n} spot mil{'a' if one else 'e'}." + (" Book karun?" if one else " Kaunsa chalega?")
    if lead:
        en, hi = lead
    if s["mood"] == "negative" and not lead:
        en, hi = "Let me fix that for you. " + en, "Chalo theek karte hain. " + hi
    shown = [{**c, "letter": LETTERS[i], "why": _why(s, c)} for i, c in enumerate(cards)]
    buttons = [f"Book {LETTERS[i]}" for i in range(n)] + (["Cheapest", "Closest", "Most secure"] if n > 1 else ["Change time"])
    return say(s, en, hi, cards=shown, buttons=buttons)


def no_match(s: State) -> dict:
    """Explain, then offer one change. Never relaxes vehicle fit or availability, never changes anything without a yes."""
    slots, lang = s["slots"], s["lang"]
    offer = search.one_adjustment(slots, s["refused"]) if len(s["refused"]) < 2 else None
    what = summary(slots, lang)
    if not offer:
        return {"pending": {"kind": "alert"}, "reply": say(
            s, f"Nothing fits {what} right now. Want me to save this as an alert for the team, so we know a space is needed here?",
            f"{what} ke liye abhi kuch nahi hai. Alert save kar doon, taaki team ko pata chale ki yahan space chahiye?",
            buttons=["Yes", "No", "Change time"])}
    f, v, n = offer["field"], offer["value"], offer["count"]
    ask_en = {"walk": f"Is a {v} min walk okay?", "budget": f"Can you stretch to ₹{v}?", "start": f"Could you start at {clock(v)} instead?"}[f]
    ask_hi = {"walk": f"{v} min walk chalega?", "budget": f"₹{v} tak ja sakte ho?", "start": f"{clock(v)} se start kar sakte ho?"}[f]
    return {"pending": {"kind": "relax", **offer}, "reply": say(
        s, f"No match for {what}. {ask_en} That opens up {n} spot{'s' if n > 1 else ''}.",
        f"{what} ke liye match nahi mila. {ask_hi} Usse {n} spot mil {'jayega' if n == 1 else 'jayenge'}.", buttons=["Yes", "No"])}


def relax(s: State) -> dict:
    p = s["pending"]
    if s["intent"] == "yes":
        return {"slots": {**s["slots"], p["field"]: p["value"]}, "pending": None}
    return {"refused": s["refused"] + [p["field"]], "pending": None, "results": []}


def after_relax(s: State) -> str:
    return "no_match" if s["intent"] == "no" else "search"


def rerank(s: State) -> dict:
    text, cards = nlu.normalise(s["message"]), s["results"]
    if not cards:
        if all(s["slots"].get(k) is not None for k in REQUIRED):
            return {"reply": None}
        return {"reply": say(s, "Tell me where, when and what you drive first, then I can compare.",
                             "Pehle batao kahan, kab aur kaunsi gaadi, phir compare karta hoon.", buttons=["Cyber Hub", "Udyog Vihar", "MG Road"])}
    if s["intent"] == "more":
        old = {c["id"] for c in cards}
        slots = s["slots"]
        rest = [c for c in search.search(slots, limit=20) if c["id"] not in old][:3]
        if not rest:
            return {"reply": say(s, "Those are all the spots that fit. Change the walk, budget or time and I will look again.",
                                 "Bas yahi spots fit hote hain. Walk, budget ya time badlo toh phir dekhta hoon.", buttons=["Cheapest", "20 min walk"])}
        return {"results": rest, "reply": _show(s, rest)}
    by = ("cheapest" if any(w in text for w in ("cheap", "sasta", "kam", "price")) else
          "closest" if any(w in text for w in ("close", "near", "paas")) else
          "secure" if any(w in text for w in ("secure", "safe")) else "best")
    cards = search.rank(cards, by)
    top, second = cards[0], cards[1] if len(cards) > 1 else None
    label = {"cheapest": ("Cheapest", "Sabse sasta"), "closest": ("Closest", "Sabse paas"),
             "secure": ("Most secure", "Sabse secure"), "best": ("Best overall", "Overall best")}[by]
    en = f"{label[0]} is A, {top['title']}: {_why(s, top)}."
    hi = f"{label[1]} A hai, {top['title']}: {_why(s, top)}."
    if second:
        dm, dw = second["total"] - top["total"], second["walk"] - top["walk"]
        money = (f"₹{abs(dm)} {'more' if dm > 0 else 'less'}" if dm else "the same price", f"₹{abs(dm)} {'zyada' if dm > 0 else 'kam'}" if dm else "same price")
        walk = (f"{abs(dw)} min {'farther' if dw > 0 else 'closer'}" if dw else "the same walk", f"{abs(dw)} min {'door' if dw > 0 else 'paas'}" if dw else "same walk")
        en += f" B is {money[0]} and {walk[0]}."
        hi += f" B {money[1]} aur {walk[1]}."
    return {"results": cards, "reply": _show(s, cards, (en, hi))}


def after_rerank(s: State) -> str:
    return "guard_out" if s.get("reply") else "search"


# ---------- nodes: book ----------
def select(s: State) -> dict:
    i = nlu.pick(s["message"], len(s["results"]))
    if i is None and len(s["results"]) == 1:
        i = 0
    if i is None:
        return {"reply": say(s, "Which one, " + " or ".join(LETTERS[:len(s["results"])]) + "?", "Kaunsa, " + " ya ".join(LETTERS[:len(s["results"])]) + "?",
                             buttons=[f"Book {x}" for x in LETTERS[:len(s["results"])]])}
    card, slots = s["results"][i], s["slots"]
    start, end = search.window(slots)
    fresh = db.get_listing(card["id"])  # re-check live price and availability, never trust the card
    if start < config.now() or not fresh or fresh["status"] != "LIVE" or not db.free_spaces(fresh, start, end):
        return _gone(s)
    total = db.price(fresh, start, end)
    changed = total != card["total"]
    note = (f" The price changed from ₹{card['total']}, please check it.", f" Price ₹{card['total']} se badal gaya hai, dekh lo.") if changed else ("", "")
    when = f"{day_name(slots['date'], s['lang'])} {clock(slots['start'])}, {hours(slots['duration'], s['lang'])}"
    how = ("It confirms at once.", "Yeh turant confirm ho jayega.") if fresh["instant"] else (
        f"The owner has {config.OWNER_TIMEOUT_MIN} minutes to accept.", f"Owner ke paas accept karne ke liye {config.OWNER_TIMEOUT_MIN} minute hain.")
    return {"pending": {"kind": "confirm", "listing_id": card["id"], "total": total, "key": uuid.uuid4().hex,
                        "start": start.isoformat(), "end": end.isoformat(), "vehicle": slots["vehicle"], "title": card["title"]},
            "reply": say(s, f"Check this: {card['title']}, {when}, {slots['vehicle']}, ₹{total} total, paid to the owner directly.{note[0]} {how[0]} Shall I send it?",
                         f"Ek baar dekh lo: {card['title']}, {when}, {slots['vehicle']}, total ₹{total}, seedha owner ko dena hai.{note[1]} {how[1]} Bhej doon?",
                         buttons=["Yes, book it", "No"])}


def _gone(s: State) -> dict:
    cards = search.search(s["slots"]) if search.window(s["slots"])[0] >= config.now() else []
    en, hi = "That spot was just taken. ", "Woh spot abhi abhi chala gaya. "
    if cards:
        return {"results": cards, "pending": None, "reply": _show(s, cards, (en + "Here is what is still open.", hi + "Yeh abhi bhi khaali hain."))}
    return {"results": [], "pending": None, "reply": say(s, en + "Want to try another time?", hi + "Koi aur time dekhein?", buttons=["Change time"])}


def confirm(s: State) -> dict:
    p = s["pending"]
    if s["intent"] == "no":
        return {"pending": None, "reply": say(s, "No problem, nothing was sent. Want to look at the others or change something?",
                                              "Koi baat nahi, kuch nahi bheja. Baaki dekhne hain ya kuch badalna hai?", buttons=["Cheapest", "Closest", "Change time"])}
    booking, error = db.create_booking(s["user_id"], p["listing_id"], p["vehicle"], datetime.fromisoformat(p["start"]),
                                       datetime.fromisoformat(p["end"]), p["total"], p["key"])
    if error == "too_many":
        return {"pending": None, "reply": say(s, "You already have 3 active bookings, which is the limit. Cancel one first.",
                                              "Aapki 3 active booking hain, yahi limit hai. Pehle ek cancel karo.", buttons=["My booking status"])}
    if error == "price_changed":
        return {"pending": None, "reply": say(s, "The owner just changed the price, so I did not send it. Pick it again to see the new total.",
                                              "Owner ne abhi price badla, isliye maine nahi bheja. Phir se select karo, naya total dikhega.", buttons=["Cheapest", "Closest"])}
    if error:
        return _gone(s)
    db.log(s["user_id"], "flow", "booking_" + booking["status"].lower(), f"#{booking['id']}")
    return {"pending": None, "reply": {**booking_reply(s, booking)}}


def booking_reply(s: State, b: dict) -> dict:
    """Status text comes from the status column. No other code path can say "confirmed"."""
    code = b["code"]
    text = {
        "PENDING": (f"Sent to the owner. It is NOT confirmed yet. I will tell you here when they answer. Your booking code is {code}, keep it safe.",
                    f"Owner ko bhej diya. Abhi confirm NAHI hua hai. Jawab aate hi yahin bata dunga. Aapka booking code {code} hai, sambhal ke rakhna."),
        "CONFIRMED": (f"Confirmed. {b['title']}, {b['address']}. Gate code {b['gate_code']}. {b['entry_note']} Booking code {code}.",
                      f"Confirm ho gaya. {b['title']}, {b['address']}. Gate code {b['gate_code']}. {b['entry_note']} Booking code {code}."),
        "DECLINED": ("The owner could not take this one. Want me to show other spots?", "Owner yeh nahi de paaye. Doosre spots dikhaun?"),
        "EXPIRED": ("The owner did not answer in time, so the request expired. Want me to show other spots?",
                    "Owner ne time par jawab nahi diya, toh request expire ho gayi. Doosre spots dikhaun?"),
        "CANCELLED": ("That booking is cancelled. There is nothing to pay.", "Woh booking cancel ho gayi hai. Kuch pay nahi karna."),
    }[b["status"]]
    buttons = {"PENDING": ["Is it confirmed?", "Cancel my request"], "CONFIRMED": ["Cancel my request"],
               "DECLINED": ["Show other spots"], "EXPIRED": ["Show other spots"], "CANCELLED": ["Find parking"]}[b["status"]]
    return say(s, *text, booking=b, buttons=buttons)


def status(s: State) -> dict:
    """Always a fresh database read. Asking twice asks the database twice."""
    m = re.search(r"SPT-[A-Z0-9]{8}", s["message"].upper())
    if m:
        b = db.claim_booking(m[0], s["user_id"])
        if not b:
            return {"reply": say(s, "I cannot find that code. Check it once more?", "Yeh code nahi mila. Ek baar check karo?", buttons=["Raise a ticket"])}
        return {"reply": booking_reply(s, b)}
    mine = db.user_bookings(s["user_id"])
    if not mine:
        return {"reply": say(s, "You have no booking in this chat. If you made one earlier, send me the code that starts with SPT.",
                             "Is chat mein koi booking nahi hai. Pehle ki hai toh SPT wala code bhejo.", buttons=["Find parking"])}
    b = mine[0]
    if b["status"] == "PENDING":
        left = max(1, round((b["expires"] - config.now()).total_seconds() / 60))
        en, hi = (f"Not yet, the owner has not replied. They have about {left} min left. I will only call it confirmed once they accept.",
                  f"Abhi nahi, owner ne jawab nahi diya. Unke paas lagbhag {left} min hain. Accept karenge tabhi confirm bolunga.")
        if s["repeats"]:
            en, hi = (f"Checked again just now: still waiting on the owner, about {left} min left. Want to keep waiting or cancel and see other spots?",
                      f"Abhi phir check kiya: owner ka wait hai, lagbhag {left} min bache hain. Wait karein ya cancel karke doosre dekhein?")
        return {"reply": say(s, en, hi, booking=b, buttons=["Is it confirmed?", "Cancel my request"])}
    return {"reply": booking_reply(s, b)}


def cancel(s: State) -> dict:
    p = s["pending"] or {}
    if p.get("kind") == "cancel" and s["intent"] == "yes":
        ok = db.cancel_booking(p["booking_id"], s["user_id"])
        if ok:
            return {"pending": None, "reply": say(s, "Cancelled. Nothing to pay, and the space is free for someone else.",
                                                  "Cancel ho gaya. Kuch pay nahi karna.", buttons=["Find parking"])}
        return {"pending": None, "reply": say(s, "I could not cancel it, it may have started or changed. Raise a ticket and a person will help.",
                                              "Cancel nahi ho paya, shayad start ho chuki hai. Ticket raise karo, team help karegi.", buttons=["Raise a ticket", "My booking status"])}
    if p.get("kind") == "cancel" and s["intent"] == "no":
        return {"pending": None, "reply": say(s, "Okay, your booking stays as it is.", "Theek hai, booking waisi hi rahegi.", buttons=["My booking status"])}
    live = [b for b in db.user_bookings(s["user_id"]) if b["status"] in ("PENDING", "CONFIRMED") and b["start"] > config.now()]
    if not live:
        return {"pending": None, "reply": say(s, "You have nothing to cancel.", "Cancel karne ke liye kuch nahi hai.", buttons=["Find parking"])}
    b = live[0]
    when = f"{day_name(b['start'].date().isoformat(), s['lang'])} {clock(b['start'].hour * 60 + b['start'].minute)}"
    return {"pending": {"kind": "cancel", "booking_id": b["id"]},
            "reply": say(s, f"Cancel {b['title']}, {when}?", f"{b['title']}, {when} cancel kar doon?", buttons=["Yes", "No"])}


def booking_help(s: State) -> dict:
    return {"asked": list(REQUIRED), "reply": say(
        s, "Sure. Tell me where, what time, for how long and which vehicle. For example: SUV near Cyber Hub, 7 PM, 3 hours.",
        "Zaroor. Batao kahan, kitne baje, kitni der aur kaunsi gaadi. Jaise: Cyber Hub, SUV, 7 baje, 3 ghante.", buttons=["Cyber Hub", "Udyog Vihar", "MG Road"])}


# ---------- nodes: knowledge ----------
def listing_question(s: State) -> dict:
    """Facts about a space come from its database row."""
    i = nlu.pick(s["message"], len(s["results"]))
    i = 0 if i is None else i
    l, t = db.get_listing(s["results"][i]["id"]), nlu.normalise(s["message"])
    if not l or l["status"] != "LIVE":
        return _gone(s)
    yn = lambda v: ("yes", "haan") if v else ("no", "nahi")
    facts = [("guard", "guard", l["guard"]), ("cctv|camera", "CCTV", l["cctv"]), ("covered", "covered", l["covered"]),
             ("gate", "gated", l["gated"]), (r"\bev\b|charg", "EV charging", l["ev"])]
    asked = [f for f in facts if re.search(f[0], t)] or facts[:4]
    hrs = "24 hours" if l["open_hour"] == 0 and l["close_hour"] == 24 else f"{clock(l['open_hour'] * 60)} to {clock(l['close_hour'] * 60)}"
    en = f"{LETTERS[i]}, {l['title']}: " + ", ".join(f"{n} {yn(v)[0]}" for _, n, v in asked) + f". Fits up to {l['fits']}. Open {hrs}{'' if l['weekends'] else ', weekdays only'}. ₹{l['rate']} per hour."
    hi = f"{LETTERS[i]}, {l['title']}: " + ", ".join(f"{n} {yn(v)[1]}" for _, n, v in asked) + f". {l['fits']} tak fit hoti hai. Time {hrs}{'' if l['weekends'] else ', sirf weekdays'}. ₹{l['rate']} per hour."
    if "address" in t:
        en, hi = en + " The exact address comes after confirmation.", hi + " Poora address confirm hone ke baad milega."
    return {"reply": say(s, en, hi, buttons=[f"Book {LETTERS[i]}"], source="Live listing data")}


def faq(s: State) -> dict:
    doc, score = knowledge.retrieve(s["message"])
    if doc:
        text = doc["hi"] if s["lang"] == "hi" else doc["text"]
        written = llm.answer(s["message"], doc["text"], s["lang"])
        if written:
            bad = guardrails.check_output(written, doc["text"])
            if bad:
                db.log(s["user_id"], "guardrail", "output_" + bad, written)
            else:
                text = written
        return {"misses": 0, "reply": say(s, text, text, source=f"Spotwise policy: {doc['title']}", buttons=_resume(s))}
    hit = knowledge.web(s["message"])
    if hit:
        return {"reply": say(s, f"This is from the web, not checked by us: {hit['text']}", f"Yeh web se hai, humne check nahi kiya: {hit['text']}", source=hit["url"])}
    db.log(s["user_id"], "flow", "knowledge_miss", s["message"])
    return {"reply": say(s, "I am not sure about that, so I will not guess. Want a person on our team to answer?",
                         "Iska mujhe pakka nahi pata, toh guess nahi karunga. Team se koi bataye?", buttons=["Raise a ticket"] + _resume(s))}


def _resume(s: State) -> list:
    return ["Back to my search"] if s["results"] else ["Find parking"]


# ---------- nodes: everything else ----------
def smalltalk(s: State) -> dict:
    if s["intent"] == "bot":
        return {"reply": say(s, "I am an AI, not a person. I find parking in Gurugram, compare spots, send your request to the owner and track it. You can reach our team with \"raise a ticket\".",
                             "Main AI hoon, insaan nahi. Gurugram mein parking dhoondta hoon, spots compare karta hoon, owner ko request bhejta hoon aur status batata hoon. Team se baat ke liye \"raise a ticket\" likho.", buttons=_menu(s))}
    if s["intent"] in ("thanks", "no", "yes"):
        return {"reply": say(s, "Anytime. Anything else for parking?", "Koi baat nahi. Parking ka aur kuch?", buttons=_menu(s))}
    return {"reply": say(s, "Hey, Spotwise here. Tell me where you are headed and I will find you a verified spot. Hinglish chalega!",
                         "Namaste, Spotwise here. Batao kahan ja rahe ho, main verified spot dhoond dunga.", buttons=["Cyber Hub", "Udyog Vihar", "MG Road", "List my space"])}


def owner(s: State) -> dict:
    if s["intent"] == "owner_inbox":
        return {"reply": say(s, "Requests and listings are on the Owner page. Open it from the menu and sign in.",
                             "Requests aur listings Owner page par hain. Menu se kholo aur sign in karo.")}
    return {"reply": say(
        s, "Good way to use an empty space. Open the Owner page from the menu, sign in and add the area, vehicle size, hours, rate and security. A person checks it before it goes live. In a society or rented home, get permission first.",
        "Khali space ka accha use. Menu se Owner page kholo, sign in karo, phir area, gaadi ka size, timing, rate aur security bharo. Live hone se pehle ek insaan check karta hai. Society ya rent ka ghar ho toh pehle permission lo.")}


def complaint(s: State) -> dict:
    ticket = db.add_ticket(s["user_id"], "support" if s["intent"] == "ticket" else "complaint", s["message"])
    return {"reply": say(s, f"Sorry about that. I have opened ticket #{ticket} and a person on our team will read it. Add any detail, like which space and when, by typing \"complaint\" and the detail.",
                         f"Iske liye sorry. Ticket #{ticket} khol diya hai, team se koi insaan padhega. Aur detail deni ho toh \"complaint\" likhkar batao, kaunsi space aur kab.", buttons=["My booking status", "Find parking"])}


def forget(s: State) -> dict:
    if s["intent"] == "yes":
        db.forget_user(s["user_id"])
        clean = new_state(s["user_id"])
        return {**clean, "lang": s["lang"], "reply": say(s, "Done. Your bookings, tickets and history are deleted.", "Ho gaya. Aapki bookings, tickets aur history delete ho gayi.")}
    if s["intent"] == "no":
        return {"pending": None, "reply": say(s, "Okay, nothing was deleted.", "Theek hai, kuch delete nahi kiya.")}
    return {"pending": {"kind": "forget"}, "reply": say(s, "This deletes your searches, tickets and bookings, including any active one. It cannot be undone. Go ahead?",
                                                        "Isse aapki searches, tickets aur bookings delete ho jayengi, active wali bhi. Wapas nahi aayengi. Kar doon?", buttons=["Yes", "No"])}


def alert(s: State) -> dict:
    if s["intent"] == "yes":
        db.add_alert(s["user_id"], summary(s["slots"], "en"))
        return {"pending": None, "reply": say(s, "Saved. The team uses these to decide where to add spaces. Try a different time or area whenever you like.",
                                              "Save ho gaya. Isse team tay karti hai ki space kahan chahiye. Koi aur time ya area try karo.", buttons=["Change time", "Udyog Vihar"])}
    return {"pending": None, "reply": say(s, "No problem. Change the time, area or budget and I will look again.",
                                          "Koi baat nahi. Time, area ya budget badlo, phir dekhta hoon.", buttons=["Change time", "Udyog Vihar"])}


def restart(s: State) -> dict:
    return {**new_state(s["user_id"]), "lang": s["lang"],
            "reply": say(s, "Fresh start. Where are you headed?", "Naye se shuru. Kahan ja rahe ho?", buttons=["Cyber Hub", "Udyog Vihar", "MG Road"])}


def unclear(s: State) -> dict:
    text = nlu.normalise(s["message"])
    if s["results"] and ("back" in text):
        return {"reply": _show(s, s["results"])}
    misses = s["misses"] + 1
    if misses > 2:
        return {"misses": 0, "reply": say(s, "I am still not getting it. Pick one of these, or raise a ticket and a person will help.",
                                          "Abhi bhi samajh nahi aaya. Inme se chuno, ya ticket raise karo, team help karegi.", buttons=_menu(s) + ["Raise a ticket"])}
    return {"misses": misses, "reply": say(s, "Are you looking for a spot, or listing one?", "Spot dhoond rahe ho, ya apni space list karni hai?", buttons=_menu(s))}


def off_topic(s: State) -> dict:
    text = nlu.normalise(s["message"])
    if "back to my search" in text or "other spots" in text:
        return {"reply": None}
    if "change time" in text or "find parking" == text:
        slots = {k: v for k, v in s["slots"].items() if k not in ("start", "date", "date_guessed", "period")}
        missing = [k for k in REQUIRED if slots.get(k) is None]
        return {"slots": slots, "asked": missing, "results": [], "reply": _ask(s, slots, missing, None)}
    if "hidden]" in text:
        return {"reply": say(s, "I masked that, and I never need it. Just tell me where, when, how long and which vehicle.",
                             "Woh maine chhupa diya, mujhe uski zaroorat nahi. Bas batao kahan, kab, kitni der aur kaunsi gaadi.", buttons=_menu(s))}
    strikes = s["strikes"] + 1
    db.log(s["user_id"], "guardrail", "off_topic", s["message"])
    back_en = f"Want me to continue your {s['slots']['place']['name']} search?" if s["slots"].get("place") else "Where do you need to park?"
    back_hi = f"{s['slots']['place']['name']} wali search continue karein?" if s["slots"].get("place") else "Parking kahan chahiye?"
    if strikes >= 3:
        return {"strikes": strikes, "reply": say(s, "I only do parking. Pick one of these.", "Main sirf parking karta hoon. Inme se chuno.", buttons=_menu(s))}
    return {"strikes": strikes, "reply": say(s, f"Parking is my thing, so I cannot help with that. {back_en}",
                                             f"Main sirf parking mein help karta hoon. {back_hi}", buttons=_menu(s))}


def after_off_topic(s: State) -> str:
    if s.get("reply"):
        return "guard_out"
    return "search" if all(s["slots"].get(k) is not None for k in REQUIRED) else "slots"


def guard_out(s: State) -> dict:
    """Last check on every reply: only a CONFIRMED row may carry an address, a gate code or the word confirmed."""
    r = s["reply"]
    b = r.get("booking")
    if b and b["status"] != "CONFIRMED" and (b.get("address") or b.get("gate_code")):
        db.log(s["user_id"], "guardrail", "output_blocked", b["status"])
        r = say(s, "Something broke on my side, so I will not guess. Try again in a minute?", "Meri taraf kuch gadbad hui, guess nahi karunga. Ek minute mein try karo?")
    db.log(s["user_id"], "turn", s["intent"] or "none", json.dumps({"by": s.get("source"), "mood": s.get("mood"), "lang": s["lang"]}))
    on_track = s["intent"] not in ("unknown", "unclear", "blocked")
    return {"reply": r, "strikes": 0 if on_track else s["strikes"], "misses": 0 if on_track else s["misses"]}


# ---------- wiring ----------
def build():
    g = StateGraph(State)
    nodes = {"guard_in": guard_in, "understand": understand, "slots_node": slots_node, "search_node": search_node, "no_match": no_match,
             "relax": relax, "rerank": rerank, "select": select, "confirm": confirm, "status_node": status, "cancel": cancel,
             "booking_help": booking_help, "listing_question": listing_question, "faq": faq, "smalltalk": smalltalk,
             "owner": owner, "complaint": complaint, "forget": forget, "alert": alert, "restart": restart,
             "unclear": unclear, "off_topic": off_topic, "guard_out": guard_out}
    for name, fn in nodes.items():
        g.add_node(name, fn)
    names = {n: n for n in nodes} | {"slots": "slots_node", "search": "search_node", "status": "status_node"}
    g.add_edge(START, "guard_in")
    g.add_conditional_edges("guard_in", lambda s: "guard_out" if s["intent"] == "blocked" else "understand", ["guard_out", "understand"])
    g.add_conditional_edges("understand", route, names)
    pick = lambda *keys: {k: names[k] for k in keys}
    g.add_conditional_edges("slots_node", slots_ok, pick("guard_out", "search"))
    g.add_conditional_edges("search_node", found, pick("guard_out", "no_match"))
    g.add_conditional_edges("relax", after_relax, pick("no_match", "search"))
    g.add_conditional_edges("rerank", after_rerank, pick("guard_out", "search"))
    g.add_conditional_edges("off_topic", after_off_topic, pick("guard_out", "search", "slots"))
    for name in ("no_match", "select", "confirm", "status_node", "cancel", "booking_help", "listing_question", "faq", "smalltalk",
                 "owner", "complaint", "forget", "alert", "restart", "unclear"):
        g.add_edge(name, "guard_out")
    g.add_edge("guard_out", END)
    return g.compile()


_graph = None


def chat(state: State, message: str) -> State:
    """One turn. Any crash becomes an honest message, and the driver's search is kept."""
    global _graph
    _graph = _graph or build()
    try:
        return _graph.invoke({**state, "message": message})
    except Exception as e:
        try:
            db.log(state["user_id"], "error", type(e).__name__, guardrails.redact(str(e))[0])
        except Exception:
            pass
        return {**state, "reply": say(state, "Something broke on my side, so I will not guess. Try again in a minute?",
                                      "Meri taraf kuch gadbad hui, toh guess nahi karunga. Ek minute mein try karo?", buttons=["My booking status"])}
