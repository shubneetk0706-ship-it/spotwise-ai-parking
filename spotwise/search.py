"""Search and ranking. Plain code, no language model: the same request always gives the same answer."""
from datetime import datetime, timedelta

from . import db, geo

DEFAULT_WALK = 15


def window(s: dict):
    start = datetime.fromisoformat(s["date"]) + timedelta(minutes=s["start"])
    return start, start + timedelta(hours=s["duration"])


def _within_budget(card: dict, s: dict) -> bool:
    if not s.get("budget"):
        return True
    return (card["rate"] if s.get("budget_per") == "hour" else card["total"]) <= s["budget"]


def _security(l: dict) -> int:
    return sum((l["guard"], l["cctv"], l["gated"]))


def candidates(s: dict):
    """Every space that fits the vehicle, is free for the whole window and has the needed features."""
    start, end = window(s)
    out = []
    for l in db.live_listings():
        if any(l.get(k) is None for k in ("lat", "lon", "rate", "day_rate", "capacity", "fits")):
            continue  # incomplete listings are left out, never filled in
        if db.SIZE[l["fits"]] < db.SIZE[s["vehicle"]] or any(not l[n] for n in s.get("needs", [])):
            continue
        walk = geo.walk_minutes(s["place"], l)
        if walk > 60:
            continue
        free = db.free_spaces(l, start, end)
        if free:
            card = {k: l[k] for k in ("id", "title", "area", "lat", "lon", "rate", "day_rate", "fits", "cctv", "guard",
                                      "covered", "gated", "ev", "instant", "sample", "open_hour", "close_hour")}
            out.append(card | {"walk": walk, "total": db.price(l, start, end), "free": free, "security": _security(l)})
    return out


def rank(cards: list, by: str = "best") -> list:
    """Score = walk (45%), price (35%), security (20%). Owner identity and payment are never inputs."""
    if not cards:
        return []
    if by == "cheapest":
        return sorted(cards, key=lambda c: (c["total"], c["walk"]))
    if by == "closest":
        return sorted(cards, key=lambda c: (c["walk"], c["total"]))
    if by == "secure":
        return sorted(cards, key=lambda c: (-c["security"], c["walk"]))
    max_walk, max_total = max(c["walk"] for c in cards), max(c["total"] for c in cards)
    return sorted(cards, key=lambda c: 0.45 * c["walk"] / max_walk + 0.35 * c["total"] / max_total - 0.20 * c["security"] / 3)


def search(s: dict, limit: int = 3) -> list:
    limit_walk = s.get("walk") or DEFAULT_WALK
    return rank([c for c in candidates(s) if c["walk"] <= limit_walk and _within_budget(c, s)])[:limit]


def one_adjustment(s: dict, refused: list):
    """No match: find the ONE smallest change that works. Order: walk, budget, time. Vehicle fit and
    availability are never relaxed. Returns {"field", "value", "count"} or None."""
    cards = candidates(s)
    limit_walk = s.get("walk") or DEFAULT_WALK
    if "walk" not in refused:
        ok = [c["walk"] for c in cards if _within_budget(c, s)]
        if ok and min(ok) <= 30:
            value = -(-min(ok) // 5) * 5
            return {"field": "walk", "value": value, "count": sum(w <= value for w in ok)}
    if "budget" not in refused and s.get("budget"):
        hourly = s.get("budget_per") == "hour"
        ok = [c["rate"] if hourly else c["total"] for c in cards if c["walk"] <= limit_walk]
        if ok:
            value = -(-min(ok) // 10) * 10
            return {"field": "budget", "value": value, "count": sum(p <= value for p in ok)}
    if "start" not in refused:
        for shift in (-30, 30, -60, 60, 90, 120, -120):
            moved = {**s, "start": s["start"] + shift}
            if 0 <= moved["start"] < 1440 and window(moved)[0] >= db.config.now():
                found = [c for c in candidates(moved) if c["walk"] <= limit_walk and _within_budget(c, moved)]
                if found:
                    return {"field": "start", "value": moved["start"], "count": len(found)}
    return None
