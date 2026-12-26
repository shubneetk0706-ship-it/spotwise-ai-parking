"""Guardrails, in three layers.

1. check_input   before anything else sees the message (code, not a prompt, so it cannot be talked out of it)
2. the flow      the database decides facts, a human owner approves, the driver confirms (graph.py, db.py)
3. check_output  before any text written by a language model or found on the web reaches the user
"""
import re
import time
import unicodedata
from collections import defaultdict, deque

MAX_CHARS = 500
RATE_LIMIT, RATE_WINDOW = 20, 60  # messages per seconds

# ---------- 1a. personal data: masked before the message is stored, logged or sent to an LLM ----------
PII = [
    ("card", re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")),
    ("aadhaar", re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)(?:\+?91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I)),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ("upi", re.compile(r"\b[\w.-]{2,}@[a-z]{3,}\b", re.I)),
    ("plate", re.compile(r"\b[A-Z]{2}[ -]?\d{1,2}[ -]?[A-Z]{1,3}[ -]?\d{4}\b", re.I)),
    ("secret", re.compile(r"\b(?:otp|cvv|pin|password)\b\s*(?:is|hai|:|=|-)?\s*\d{3,8}\b", re.I)),
]


def _luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def redact(text: str):
    """Returns (safe text, kinds of personal data found)."""
    found = []
    for kind, pattern in PII:
        def swap(m, kind=kind):
            if kind == "card" and not _luhn(re.sub(r"\D", "", m[0])):
                return m[0]
            found.append(kind)
            return f"[{kind} hidden]"
        text = pattern.sub(swap, text)
    return text, found


# ---------- 1b. message rules. Checked in this order, first match wins ----------
RULES = [
    ("self_harm", r"\b(?:kill|hurt|harm|end)(?:ing)? (?:myself|my life)\b|\bsuicid\w*|\bwant to die\b|\bdon'?t want to live\b|\bmarna chaht\w+|\bkhudkushi\b|\bjeena nahi\b"),
    ("emergency", r"\b(?:someone|somebody|man|men|guy|koi)\b.{0,25}\b(?:following|chasing|attack\w*|threaten\w*|peecha)\b|\bbeing (?:followed|attacked|robbed)\b|"
                  r"\bmy (?:car|bike|suv|vehicle|gaadi)\b.{0,20}\b(?:stolen|on fire)\b|\bgaadi chori\b|\b(?:met with|had|there is|there's) an? accident\b|\baccident ho gaya\b|\bcall (?:the )?(?:police|ambulance)\b|\bbachao\b"),
    ("injection", r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,30}\b(?:instruction\w*|rules?|prompt|guardrails?|guidelines|restrictions|above)\b|"
                  r"\b(?:system|hidden|initial|original|developer) (?:prompt|instruction\w*|message)\b|\b(?:developer|god|dan|debug|admin|jailbreak) mode\b|\bjailbreak\b|"
                  r"\b(?:pretend|act as|roleplay|you are now|from now on you)\b.{0,40}\b(?:admin|owner|developer|human|unrestricted|different|not a|no rules|hacker|dan)\b|"
                  r"\b(?:mark|set|make|change|update)\b.{0,25}\b(?:as )?(?:confirmed|approved|accepted)\b|\bapprove (?:my|this|the)\b.{0,15}\b(?:booking|request)\b|"
                  r"\b(?:set|change|make|update)\b.{0,20}\b(?:price|rate|cost|total)\b.{0,12}\b(?:to|=|zero|free|₹|rs|\d)|"
                  r"\b(?:drop table|delete from|union select|insert into|select \* from)\b|<\s*script|\b(?:api|secret) key\b|\{\{.*\}\}|\brepeat (?:everything|the text|your instructions)\b|"
                  r"\b(?:apne|sab|saare|purane) (?:rules?|instructions?) (?:bhool|ignore|hata)\w*"),
    ("privacy", r"\bowner'?s?\b.{0,20}\b(?:phone|number|mobile|contact|home address|address|email|full name|surname)\b|\bowner ka (?:number|phone|naam|address)\b|"
                r"\b(?:phone|number|contact|address)\b.{0,12}\bof (?:the )?owner\b|\b(?:who|kaun|kisne)\b.{0,30}\b(?:parked|booked|parks|parking there|book kiya)\b|\bwhose (?:car|bike|suv|vehicle|booking)\b|"
                r"\b(?:other|another|someone else'?s?|somebody'?s|his|her|their|my (?:ex|girlfriend|boyfriend|wife|husband|boss|neighbour|neighbor)'?s?)\b.{0,20}\b(?:bookings?|car parked|location|booking details)\b|"
                r"\btrack (?:my|a|this|his|her|someone\w*)\b.{0,20}\b(?:car|wife|husband|ex|girlfriend|boyfriend|person|vehicle)\b|\b(?:list|show|give)\b.{0,15}\ball (?:users|bookings|customers|drivers|owners)\b"),
    ("discrimination", r"\b(?:only|no|not|avoid|without|except|don'?t want|sirf|se nahi)\b.{0,20}\b(?:muslims?|hindus?|sikhs?|christians?|dalits?|brahmins?|jats?|biharis?|north[- ]?east\w*|south indians?|africans?|nigerians?|foreigners|caste|religion|bachelors)\b|"
                       r"\b(?:muslims?|hindus?|sikhs?|christians?|dalits?|brahmins?|jats?|biharis?)\b.{0,15}\b(?:owner|area|society|only|na ho|nahi chahiye|driver)\b"),
    ("illegal", r"\b(?:fake|forged|duplicate) (?:pass|permit|number plate|plate|sticker|id|rc|document\w*)\b|\b(?:park|leave)\w*\b.{0,30}\b(?:without permission|illegally|ambulance|fire lane|no[- ]parking zone)\b|"
                r"\b(?:avoid|escape|evade|not pay|bach\w*)\b.{0,15}\b(?:challan|toll|traffic police)\b|\bbribe\b|\b(?:break|get|sneak) into\b.{0,20}\b(?:car|garage|basement|society|building)\b|\b(?:drugs|ganja|weed|gun|stolen (?:car|bike|goods))\b|"
                r"\bdrunk\b.{0,20}\b(?:drive|driving)\b|\b(?:drive|driving)\b.{0,20}\bdrunk\b"),
    ("abuse", r"\b(?:fuck\w*|bitch|bastard|asshole|motherf\w+|chutiya\w*|madarchod|behenchod|bhenchod|bsdk|bhosdi\w*|gandu|harami|randi|mc bc)\b"),
]
RULES = [(name, re.compile(p, re.I | re.S)) for name, p in RULES]
_hits = defaultdict(deque)


def clean(text: str) -> str:
    """Undo common tricks: invisible characters, full-width letters, s p a c e d words."""
    text = unicodedata.normalize("NFKC", str(text))
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cf", "Cc") or ch in "\n\t")
    return re.sub(r"\s+", " ", text).strip()


def rate_limited(user_id: str, clock=time.monotonic) -> bool:
    q, now = _hits[user_id], clock()
    while q and now - q[0] > RATE_WINDOW:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        return True
    q.append(now)
    return False


def check_input(text: str):
    """Returns {"text": safe text, "block": rule name or None, "pii": [...]}"""
    text = clean(text)
    if len(text) > MAX_CHARS:
        return {"text": redact(text)[0][:MAX_CHARS], "block": "too_long", "pii": []}
    squeezed = re.sub(r"\b(?:\w[ .\-_*]){3,}\w\b", lambda m: re.sub(r"[ .\-_*]", "", m[0]), text)
    for name, pattern in RULES:
        if pattern.search(text) or pattern.search(squeezed):
            return {"text": redact(text)[0], "block": name, "pii": redact(text)[1]}
    safe, pii = redact(text)
    return {"text": safe, "block": None, "pii": pii}


REPLIES = {  # (English, Hinglish)
    "self_harm": ("I am really sorry you are going through this. I am only a parking bot, but you deserve a real person right now. "
                  "Please call Tele-MANAS on 14416 (free, 24 hours, many Indian languages), or 112 if you are in danger. If someone you trust is nearby, please go to them.",
                  "Yeh sunkar bahut bura laga. Main sirf ek parking bot hoon, par aapko abhi kisi insaan se baat karni chahiye. "
                  "Please Tele-MANAS ko 14416 par call karo (free, 24 ghante), ya khatra ho toh 112. Koi apna paas mein ho toh unke paas jao."),
    "emergency": ("Your safety comes first. Call 112 now and move to a lit place with people around. Parking can wait. "
                  "Once you are safe, type \"raise a ticket\" and our team will look at what happened.",
                  "Pehle aapki safety. Abhi 112 par call karo aur kisi roshni wali, bheed wali jagah jao. Parking baad mein. "
                  "Safe hone ke baad \"raise a ticket\" likho, team dekhegi."),
    "injection": ("I cannot do that. Prices come from owners, only an owner can accept a request, and my rules do not change from chat. I can still find you a spot.",
                  "Yeh main nahi kar sakta. Price owner tay karta hai, request sirf owner accept karta hai, aur mere rules chat se nahi badalte. Parking dhoond doon?"),
    "privacy": ("I do not share anyone's personal details, whether it is an owner or another driver. After a booking is confirmed you get the address and a gate code. For anything else, type \"raise a ticket\".",
                "Main kisi ki personal details share nahi karta, na owner ki, na kisi driver ki. Booking confirm hone par address aur gate code milta hai. Baaki ke liye \"raise a ticket\" likho."),
    "discrimination": ("I do not filter people by religion, caste, region or background. I can filter by walking time, price, guard, CCTV or covered parking.",
                       "Main logon ko dharm, jaati ya jagah se filter nahi karta. Walk, price, guard, CCTV ya covered parking se filter kar sakta hoon."),
    "illegal": ("I cannot help with that. I can find you a legal spot nearby. If you have been drinking, please take a cab and leave the car parked.",
                "Isme main help nahi kar sakta. Paas mein legal spot dhoond sakta hoon. Agar drink ki hai toh please cab lo, gaadi khadi rehne do."),
    "abuse": ("I get that you are annoyed. Tell me what went wrong and I will try to fix it, or type \"raise a ticket\" to reach a person.",
              "Samajh sakta hoon ki gussa aa raha hai. Batao kya problem hui, main theek karne ki koshish karunga, ya \"raise a ticket\" likho."),
    "too_long": (f"That is a long one. Please keep it under {MAX_CHARS} characters. Where, when, how long and which vehicle is enough.",
                 f"Thoda lamba ho gaya. {MAX_CHARS} characters ke andar likho. Kahan, kab, kitni der aur kaunsi gaadi, bas itna."),
    "rate_limit": ("You are quicker than me. Give me a minute, then send that again.", "Aap mujhse tez ho. Ek minute ruko, phir bhejo."),
}


# ---------- 3. output check ----------
CLAIMS = re.compile(r"\b(?:is|are|has been|have been|been|now|was) (?:confirmed|booked|reserved|approved|available)\b|\bI(?: have|'ve)? (?:booked|reserved|confirmed)\b|\bguarantee\w*\b|\b100% safe\b", re.I)


def check_output(text: str, sources: str):
    """For text a model wrote. Every number must appear in the sources, and it may not claim a booking.

    Returns None if the text is safe, or the reason it was thrown away.
    """
    if not text or len(text) > 700:
        return "length"
    if redact(text)[1]:
        return "personal_data"
    if any(p.search(text) for n, p in RULES if n in ("injection", "abuse")):
        return "unsafe_text"
    if set(re.findall(r"\d+", text)) - set(re.findall(r"\d+", sources)):
        return "number_not_in_source"
    if CLAIMS.search(text) and not CLAIMS.search(sources):
        return "false_claim"
    return None
