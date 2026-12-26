"""Understanding a message: language, intent, details, mood. Rules first, the LLM fills gaps (see llm.py)."""
import re
from datetime import date, datetime, timedelta

from . import config, geo

# Devanagari words we meet most, mapped to Latin so that the same rules work.
DEVANAGARI = {
    "पार्किंग": "parking", "चाहिए": "chahiye", "घंटे": "ghante", "घंटा": "ghanta", "बजे": "baje", "कल": "kal",
    "आज": "aaj", "परसों": "parso", "शाम": "shaam", "सुबह": "subah", "रात": "raat", "गाड़ी": "gaadi", "कार": "car",
    "बाइक": "bike", "स्कूटर": "scooter", "के पास": "ke paas", "साइबर हब": "cyber hub", "उद्योग विहार": "udyog vihar",
    "हाँ": "haan", "हां": "haan", "नहीं": "nahi", "एक": "ek", "दो": "do", "तीन": "teen", "चार": "char", "पांच": "paanch",
    "रुपये": "rupees", "रद्द": "cancel", "नमस्ते": "namaste", "से": "se", "में": "mein",
}
HINGLISH = set("chahiye ghante ghanta ghanton baje kal aaj parso shaam subah raat dopahar gaadi yaar paas mein kya hai hain "
               "kaise kahan kab kitna kitne kitni kar karo karna karni do dedo dikhao batao nahi nahin haan theek thik "
               "accha acha sasta saste isko iska wala wali aur kuch abhi bhai mujhe mera meri hoga jayega milega chalega "
               "rakhna lagani khadi ke ka ki ko se tak andar wahan yahan bata bolo".split())
STRONG = set("chahiye ghante baje shaam subah gaadi yaar kaise kahan kitna karo dikhao batao nahi haan theek sasta mujhe chalega abhi".split())
NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
       "eleven": 11, "twelve": 12, "ek": 1, "do": 2, "teen": 3, "tin": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5,
       "chhe": 6, "che": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10, "dedh": 1.5, "dhai": 2.5, "adhai": 2.5,
       "aadha": 0.5, "half an": 0.5, "an": 1, "a": 1}
NUM_RE = r"(\d+(?:\.\d+)?|" + "|".join(sorted(NUM, key=len, reverse=True)) + r")"
HOUR = r"(?:hours?|hrs?|hr|h|ghante|ghanta|ghanton|ghnte)\b"
MIN = r"(?:minutes?|mins?|min)\b"
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
VEHICLES = {
    "SUV": r"suv|fortuner|creta|scorpio|thar|xuv\s?\d*|seltos|innova|crysta|harrier|safari|endeavour|brezza|nexon|venue|ertiga|hector|jeep",
    "Bike": r"bike|motor\s?cycle|two[\s-]?wheeler|2[\s-]?wheeler|scooty|scooter|activa|bullet|splendor|pulsar",
    "Car": r"car|sedan|hatchback|swift|dzire|baleno|i10|i20|wagon\s?r|city zx|verna|alto|tiago|gaadi|gadi|four[\s-]?wheeler|4[\s-]?wheeler|taxi|cab",
}
NEEDS = {"cctv": r"cctv|camera", "guard": r"guard|watchman|security guard", "covered": r"covered|basement|shade|chhaya|underground",
         "ev": r"ev charg\w*|ev|charging|charger|electric"}
NEG = (r"terrible|horrible|worst|useless|pathetic|bad|awful|angry|frustrat\w*|annoy\w*|overcharged|scam|fraud|cheat\w*|"
       r"disappoint\w*|waste|hate|ridiculous|bekaar|bakwas|ghatiya|ugh|fed up|not working|rude|broken|stupid|damaged|ganda")
POS = r"thanks|thank you|thankyou|thx|great|awesome|perfect|love|helpful|nice|good|amazing|shukriya|dhanyavaad|badhiya|mast|cool"


def normalise(text: str) -> str:
    for hi, en in sorted(DEVANAGARI.items(), key=lambda x: -len(x[0])):
        text = text.replace(hi, f" {en} ")
    text = text.lower().replace("’", "'").replace("₹", " ₹")
    return re.sub(r"\s+", " ", text).strip()


def language(text: str, previous: str = "en") -> str:
    words = re.findall(r"[a-z]+", normalise(text))
    hits = sum(w in HINGLISH for w in words)
    if any(w in STRONG for w in words) or hits >= 2:
        return "hi"
    return previous if len(words) <= 3 else "en"  # "SUV" or "yes" does not switch the language


def sentiment(text: str) -> str:
    t = normalise(text)
    if re.search(rf"\b({NEG})\b", t) and not re.search(rf"\bnot (?:{NEG})\b|\bno problem\b|\bnot bad\b", t):
        return "negative"  # negative words win, so "Great, another useless app" is read as sarcasm
    return "positive" if re.search(rf"\b({POS})\b", t) else "neutral"


def _num(s: str) -> float:
    return float(NUM.get(s, s) if s in NUM else s)


# ---------- entities ----------
def _place(t: str):
    """Returns (known place name | None, unknown place text | None)."""
    t = re.sub(r"\b(?:not|except|other than|avoid|nahi|nahin)\s+(?:near|in|at|around)?\s*(?:"
               + "|".join(re.escape(p) for p, _ in geo.PHRASES) + r"|sector\s?-?\d+)\b", " ", t)
    t = re.sub(r"\bphase\s+(iv|v|iii|ii|i)\b", lambda m: "phase " + str(["i", "ii", "iii", "iv", "v"].index(m[1]) + 1), t)
    hits = [(m.start(), -len(p), name) for p, name in geo.PHRASES if (m := re.search(rf"\b{re.escape(p)}\b", t))]
    if hits:
        return min(hits)[2], None
    if m := re.search(r"\bsec(?:tor)?\s?-?(\d{1,3})\b", t):
        name = f"Sector {int(m[1])}"
        return (name, None) if name in geo.PLACES else (None, name)
    stop = (r"(?=\s+(?:for|from|today|tomorrow|tonight|at|by|under|below|within|with|on|in|around|kal|aaj|parso|before|after|"
            r"this|next|and|my|ke|mein|\d)\b|[,.?!]|$)")
    for pattern in (rf"\b(?:near|around|close to|next to|outside|going to|headed to|reach)\s+(?:the\s+)?([a-z][\w\s'-]{{2,40}}?){stop}",
                    r"([a-z][\w'-]*(?:\s+[\w'-]+){0,3}?)\s+(?:ke paas|ke pass|ke aas paas|ke nazdeek|ke bahar|mein"
                    + (r"|me" if set(t.split()) & STRONG else "") + r")\b"):
        if m := re.search(pattern, t):
            words = [w for w in m[1].split() if w not in HINGLISH and not re.fullmatch(
                r"parking|spot|space|slot|me|my|here|there|a|an|the|it|this|that|by|need|want|find|closest|office|home|work|"
                r"location|you|which|sorry|please|again|confused|confusing", w)]
            if words and len(" ".join(words)) > 2:
                return None, " ".join(words)
    return None, None


def _duration(t: str):
    if re.search(r"\bhalf[\s-]?day|aadha din\b", t):
        return 4.0
    if re.search(r"\b(?:full|whole|entire|pura|poora)[\s-]?(?:day|din)\b", t):
        return 9.0
    if re.search(r"\bovernight|puri raat|poori raat\b", t):
        return 12.0
    if m := re.search(rf"\b{NUM_RE}\s*(?:days?|din)\b", t):
        return _num(m[1]) * 24
    if m := re.search(rf"\b(\d+)\s*(?:-|to|se)\s*(\d+)\s*{HOUR}", t):
        return float(max(int(m[1]), int(m[2])))  # "2-3 hours": hold the longer one
    if m := re.search(rf"\b{NUM_RE}\s+and\s+a\s+half\s+{HOUR}", t):
        return _num(m[1]) + 0.5
    if m := re.search(rf"\b(?:saade|sadhe)\s+{NUM_RE}\s*{HOUR}", t):
        return _num(m[1]) + 0.5
    total = 0.0
    if m := re.search(rf"(?<![\w.]){NUM_RE}\s*-?\s*{HOUR}", t):
        total = _num(m[1])
    if m := re.search(rf"(?<![\w.])(\d+)\s*{MIN}(?!\s*(?:ka |ki |ke )?(?:walk|away|paidal|door|chal|ok|theek|thik|fine|works))", t):
        if not re.search(r"\bwalk|paidal", t) or total:
            if not re.search(rf"\bwalk\w*\D{{0,12}}{m[1]}\s*min|{m[1]}\s*min\w*\D{{0,8}}walk", t):
                total += int(m[1]) / 60
    return round(total, 2) or None


def _walk(t: str):
    for p in (rf"(\d+)\s*-?\s*(?:{MIN})?\s*(?:ka |ki |ke )?(?:walk|walking|paidal|away|door)", rf"walk\w*\s*(?:of|within|max|under|upto|up to|limit)?\s*(\d+)\s*{MIN}"):
        if m := re.search(p, t):
            return max(1, min(60, int(m[1])))
    return None


def _budget(t: str):
    """Returns (amount, "total" | "hour")."""
    no_unit = rf"(?!\s*-?\s*(?:{HOUR}|{MIN}|km|k\b|am\b|pm\b|baje|days?|din|%|\d|:|\.\d))"
    for p in (r"(?:₹|\brs\.?|\binr)\s*(\d{1,5})" + no_unit.replace(r"\.\d", r"\.\d"),
              r"\b(\d{1,5})\s*(?:₹|/-|rs\b|rupees?\b|rupaye\b|bucks\b|inr\b)",
              r"\b(?:under|below|less than|max|maximum|upto|up to|within|budget(?: is| of| hai| around| ab)?|not more than)\s*:?\s*(\d{2,5})\b" + no_unit,
              r"\b(\d{2,5})\s*(?:ke andar|se kam|tak ka|tak\b)"):
        if m := re.search(p, t):
            per = bool(re.search(r"(?:per|/|an|a)\s*-?\s*(?:hour|hr|ghanta|ghante)\b|hourly|ghante ka", t[m.start():m.end() + 14]))
            return int(m[1]), "hour" if per else "total"
    return None, None


def _date(t: str, today: date):
    if re.search(r"\b(?:day after tomorrow|parso|parson)\b", t):
        return today + timedelta(days=2)
    if re.search(r"\b(?:tomorrow|tmrw|tmr|kal)\b", t):
        return today + timedelta(days=1)
    if re.search(r"\b(?:today|tonight|aaj|now|abhi|right away|immediately)\b", t):
        return today
    mon = "|".join(MONTHS)
    m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:of\s+)?({mon})[a-z]*\b", t)
    d, mo = (int(m[1]), MONTHS.index(m[2]) + 1) if m else (None, None)
    if not m and (m := re.search(rf"\b({mon})[a-z]*\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", t)):
        d, mo = int(m[2]), MONTHS.index(m[1]) + 1
    if not m and (m := re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-]\d{2,4})?\b(?!\s*(?:h|min|ghant|am|pm|baje))", t)) and "/" in m[0]:
        d, mo = int(m[1]), int(m[2])
    if d:
        try:
            out = date(today.year, mo, d)
            return out if out >= today or (today - out).days < 30 else date(today.year + 1, mo, d)
        except ValueError:
            return None
    for i, name in enumerate(DAYS):
        if re.search(rf"\b(?:{name}|{name[:3]}|{name[:4]})\b", t) and not re.search(rf"\bsat\b(?! )", t):
            return today + timedelta(days=(i - today.weekday()) % 7)
    if re.search(r"\bweekend\b", t):
        return today + timedelta(days=(5 - today.weekday()) % 7)
    return None


def _period(t: str):
    if re.search(r"\b(?:morning|subah|savere)\b", t):
        return "am"
    if re.search(r"\b(?:afternoon|dopahar|evening|shaam|sham|tonight|night|raat|lunch|dinner)\b", t):
        return "pm"
    return None


def _to24(hour: int, minute: int, ampm: str | None, period: str | None):
    if hour > 23 or minute > 59:
        return None
    if ampm:
        hour = hour % 12 + (12 if ampm.startswith("p") else 0)
    elif hour <= 12:
        if period == "am":
            hour %= 12
        elif period == "pm":
            hour = hour % 12 + 12
        elif 1 <= hour <= 6:  # nobody means 4 in the morning; the summary shows the time before booking
            hour += 12
    return hour * 60 + minute


def _time(t: str, period: str | None, now: datetime):
    """Returns (start minute of day, duration from a range, date shift or None)."""
    if m := re.search(rf"\bin\s+(\d+)\s*({MIN}|{HOUR})|\b(\d+)\s*{MIN}\s*(?:mein|me)\b", t):
        n = int(m[1] or m[3])
        when = now + timedelta(minutes=n if (m[3] or m[2].startswith("m")) else n * 60)
        return when.hour * 60 + when.minute, None, when.date()
    ap = r"(am|pm|a\.m\.?|p\.m\.?)"
    m = re.search(rf"\b(\d{{1,2}})(?::(\d{{2}}))?\s*{ap}?\s*(?:baje\s*)?(?:to|-|–|till|until|se)\s*(\d{{1,2}})(?::(\d{{2}}))?\s*(?:{ap}|baje)?(?!\s*(?:{HOUR}|{MIN}|/|\d))", t)
    if m and (m[3] or m[6] or m[2] or "baje" in m[0] or re.search(r"\bfrom\b|\bse\b", t)):
        end_ap = m[6]
        start_ap = m[3]
        if end_ap and not start_ap:  # "6 to 9 PM", but "11 to 2 PM" starts in the morning
            start_ap = end_ap if int(m[1]) % 12 < int(m[4]) % 12 or int(m[4]) == 12 and int(m[1]) != 12 and end_ap[0] == "a" else ("am" if end_ap[0] == "p" else "pm")
        a = _to24(int(m[1]), int(m[2] or 0), start_ap, period)
        b = _to24(int(m[4]), int(m[5] or 0), end_ap, None)
        if a is not None and b is not None:
            if b <= a and not end_ap and b + 720 > a:
                b += 720
            return a, ((b - a) % 1440) / 60 or None, None
    half = 30 if re.search(r"\b(?:saade|sadhe)\s+\w+\s*baje", t) else 0
    for p in (rf"\b(\d{{1,2}})(?::(\d{{2}}))?\s*{ap}(?![a-z])", rf"\b{NUM_RE}()\s*()baje", r"\b(\d{1,2}):(\d{2})()\b",
              rf"\b(?:at|by|from|around|after|make it|start)\s+(\d{{1,2}})(?::(\d{{2}}))?()\b(?!\s*(?:{HOUR}|{MIN}|₹|rs|rupees|km|/|days?))"):
        if m := re.search(p, t):
            return _to24(int(_num(m[1])), int(m[2] or 0) + half, m[3] or None, period), None, None
    if re.search(r"\b(?:noon)\b", t):
        return 720, None, None
    if re.search(r"\b(?:now|abhi|right away|immediately)\b", t):
        when = now + timedelta(minutes=(15 - now.minute % 15) % 15)
        return when.hour * 60 + when.minute, None, when.date()
    return None, None, None


def entities(text: str, now: datetime | None = None, asked: list | None = None, period: str | None = None) -> dict:
    """Pull every detail out of one message. `asked` holds the fields Spotwise just asked for."""
    now = now or config.now()
    t = normalise(text)
    out = {}
    known, unknown = _place(t)
    if known:
        out["place"] = known
    elif unknown:
        out["place_text"] = unknown
    for name, pattern in VEHICLES.items():
        if re.search(rf"\b(?:{pattern})s?\b", t):
            out["vehicle"] = name
            break
    said = _period(t)
    if said:
        out["period"] = said
    start, span, shift = _time(t, said or period, now)
    if start is not None:
        out["start"] = start
        if not (span or said or period or shift) and 420 <= start < 720 and not re.search(r"\d\s*(?:am|a\.m)", t):
            out["loose"] = True  # "7 baje" without subah or shaam: the flow picks the next 7 o'clock
    duration = span or _duration(re.sub(rf"\bin\s+\d+\s*(?:{MIN}|{HOUR})|\b\d+\s*{MIN}\s*(?:mein|me)\b", " ", t))
    if duration:
        out["duration"] = duration
    walk = _walk(t)
    if walk:
        out["walk"] = walk
    budget, per = _budget(t)
    if budget:
        out["budget"], out["budget_per"] = budget, per
    day = shift or _date(t, now.date())
    if day:
        out["date"] = day.isoformat()
    needs = [k for k, p in NEEDS.items() if re.search(rf"\b(?:{p})\b", t)]
    if needs:
        out["needs"] = needs
    # A bare number answers the question just asked: "kitne baje?" -> "7", "how many hours?" -> "3"
    bare = re.fullmatch(rf"(?:around |about |for )?{NUM_RE}(?: ok| only| bas)?", t)
    if bare and asked and bare[1] not in ("a", "an"):
        n = _num(bare[1])
        if "start" in asked and "duration" not in asked:
            out["start"] = _to24(int(n), 0, None, period)
            out["loose"] = not period and 7 <= n <= 11
            out.pop("budget", None)
        elif "start" in asked and n == int(n):  # both asked: the time was asked first
            out["start"] = _to24(int(n), 0, None, period)
            out["loose"] = not period and 7 <= n <= 11
            out.pop("budget", None)
        elif "duration" in asked:
            out["duration"] = n
    return out


# ---------- intent ----------
YES = r"yes|yeah|yep|yup|ya|ok|okay|sure|confirm|confirm it|book it|go ahead|haan|han|haa|ji|theek hai|thik hai|theek|done|kar do|karo|chalega|proceed|please do|sahi hai|that works|works|fine"
NO = r"no|nope|nah|nahi|nahin|don't|dont|not now|leave it|rehne do|mat karo|skip|stop"
RULES = [  # first match wins
    ("delete_data", r"(?:delete|erase|remove|clear|forget)\s+(?:all\s+)?(?:my|mera|about me)\s*(?:data|info\w*|history|account|details)|data (?:delete|hata)"),
    ("ticket", r"raise (?:a )?(?:support )?ticket|support ticket|talk to (?:a )?(?:human|person|someone)|real person|customer care|kisi se baat|contact support|human support|^support$"),
    ("complaint", r"complain\w*|overcharged|shikayat|extra (?:paisa|money|charge)|owner (?:was|is) rude|guard (?:did not|didn't|not|nahi)|(?:car|bike|gaadi|suv) (?:got |was |is )?(?:damaged|scratched)"),
    ("cancel_policy", r"cancel\w*\s+(?:policy|charge\w*|fee|rule\w*)|(?:policy|charge|fee)\w*.*cancel|(?:can|could|if) i cancel"),
    ("cancel", r"\bcancel\b|cancel kar|radd"),
    ("status", r"(?:is it|is my \w+|booking|request|has it|was it).{0,12}(?:confirm\w*|accept\w*|approved)|status|confirm hua|confirm ho gaya|(?:owner|he|she).{0,12}(?:repl\w+|respon\w+|accept\w*)|my bookings?|any update|kya hua|\bspt-[a-z0-9]{8}\b"),
    ("owner_inbox", r"new requests?|any requests?|my listings?|my spaces?\b|owner (?:login|page|inbox)"),
    ("list_space", r"\blist (?:my|a|our|out)\b|rent out|(?:want|like) to list|list kar|(?:meri|mera|my|our) .{0,30}(?:khali|empty|unused|vacant)|kiraye (?:pe|par) (?:dena|de)|become an? (?:owner|host)|earn (?:money )?(?:from|with)|listing (?:a|my) space"),
    ("rerank", r"\bcheapest|sasta|sabse kam|closest|nearest|sabse paas|most secure|safest|which (?:one )?is (?:better|best)|best one|kaunsa (?:better|best|accha)|compare|better one|konsa"),
    ("select", r"\b(?:book|select|choose|take|reserve|pick|go with|want)\s+(?:the\s+)?(?:option\s*|number\s*)?(?:[abc]|1|2|3|first|second|third|pehla|dusra|doosra|teesra|this one|this|it|isko)\b(?!\s+(?:slot|spot|space|parking|place|park|hours?|ghante))|\b(?:option|number)\s*[abc123]\b(?!.*\?)|\b(?:isko|yeh|ye|pehla|dusra|a|b|c)\s*(?:wala |wali )?(?:book )(?:kar|karo|kardo)|^[abc]$"),
    ("select", r"^(?:the )?(?:first|second|third|pehla|dusra|doosra|teesra)(?: (?:one|wala|option))?(?: please)?$"),
    ("rerank", r"\bcheaper\b"),
    ("more", r"none of (?:these|them|those)|(?:don't|dont|do not) like (?:these|any|them)|kuch aur|show more|more options|other options|anything else|something else|koi aur|aur dikhao"),
    ("restart", r"^(?:start over|restart|reset|new search|start again|naya search)$"),
    ("bot", r"what (?:all )?can you do|what do you do|kya kar sakte ho|are you (?:a |an )?(?:bot|human|ai|robot|real)|who (?:are|made) you|kaun ho|insaan ho"),
]
FAQ = (r"\b(?:policy|refund|how does|how do|how is|how are|what is spot|what information|kaise kaam|payment|pay|upi|verified|verify|genuine|insurance|"
       r"damage|theft|responsible|overstay|extend|privacy|my data|which areas|do you work|rank|sponsored|commission|gate (?:pass|entry|code)|"
       r"enter the|society gate|ev charg\w+ (?:available|kya)|is it safe|safe hai|kitna time|how long (?:will|does|do)|vehicle allowed|surge|late)\b")
ABOUT_LISTING = r"\b(?:this one|that one|option [abc]|is wale|iska|isme|ismein|there|wahan|yahan|does it|is it|first one|second one)\b"
FEATURES = r"\b(?:guard|cctv|camera|covered|gated?|ev|charg\w+|open|timing\w*|address|safe|secure|price|rate|fit)\b"
PARKING = r"\b(?:park\w*|spot|space|slot|jagah|lagani|lagana|khadi|garage|leave my (?:car|bike|suv))\b"
SEARCHY = r"\b(?:find|need|want|looking|search|chahiye|dhund\w*|available|availability|show|milegi|milega|check|somewhere)\b"


def intent(text: str, ents: dict, has_results: bool, has_slots: bool) -> str:
    t = normalise(text)
    core = re.sub(r"[^\w\s'-]", "", t).strip()
    question = "?" in text or bool(re.search(r"^(?:is|are|can|does|do|what|how|why|will|kya|when|where)\b", core))
    if re.fullmatch(rf"(?:{YES})(?:\s+(?:{YES}|please|bro|yaar|bhai|do it))*", core):
        return "yes"
    if re.fullmatch(rf"(?:{NO})(?:\s+(?:{NO}|thanks|thank you|bro|yaar|bhai|please))*", core):
        return "no"
    if has_results and re.search(ABOUT_LISTING, t) and re.search(FEATURES, t) and question:
        return "listing_question"
    for name, pattern in RULES:
        if re.search(pattern, t):
            return name if name != "cancel_policy" else "faq"
    detail = any(k in ents for k in ("place", "place_text", "vehicle", "start", "duration", "budget", "walk", "date", "needs", "period"))
    if re.search(FAQ, t) and not (re.search(SEARCHY, t) and ("place" in ents or "duration" in ents)):
        return "faq"
    if re.search(r"can you book|want to reserve|book (?:a|me|parking|kar)|reserve", t) and not detail:
        return "booking_help"
    if re.search(PARKING, t) and (detail or re.search(SEARCHY, t)):
        return "find"
    if re.fullmatch(r"(?:hi+|hello+|hey+|namaste|namaskar|hola|yo|good (?:morning|evening|afternoon)|salaam)(?:\s+(?:there|spotwise|spot wise|bro|bhai|yaar))*", core):
        return "greeting"
    solid = [k for k in ("place", "vehicle", "start", "duration", "budget", "walk", "date") if k in ents]
    if solid == ["vehicle"] and not has_slots and len(core.split()) > 3:
        return "unknown"  # "my car won't start" is not a parking request
    if solid and (has_slots or len(solid) >= 2 or len(core.split()) <= 5):
        return "refine" if has_slots else "find"
    if has_slots and detail and "place_text" not in ents and len(core.split()) <= 8:
        return "refine"
    if re.search(rf"\b(?:{POS})\b", t) and sentiment(text) == "positive" and len(core.split()) <= 8:
        return "thanks"
    if re.search(r"^(?:bye|goodbye|alvida|see you)", core):
        return "thanks"
    if sentiment(text) == "negative":
        return "complaint"
    if re.fullmatch(r"(?:help|parking|park|menu|options|\?+|hmm+|what|kya|)", core) or len(core.split()) <= 2:
        return "unclear"
    return "unknown"


def pick(text: str, count: int):
    """Which card did they mean? Returns an index or None."""
    t = normalise(text)
    for i, p in enumerate([r"\ba\b(?!\s+(?:spot|space|slot|booking))|\b1\b|first|pehla", r"\bb\b|\b2\b|second|dusra|doosra", r"\bc\b|\b3\b|third|teesra"]):
        if i < count and re.search(p, t):
            return i
    return None
