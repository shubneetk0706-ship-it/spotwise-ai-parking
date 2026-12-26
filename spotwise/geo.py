"""Places, distance and geocoding (OpenStreetMap Nominatim)."""
import functools
import math
import re

import requests

from . import config

# name: (lat, lon, side of NH-48, aliases). Pins are approximate: check them on openstreetmap.org.
PLACES = {
    "Cyber Hub": (28.4953, 77.0890, "east", ["cyberhub", "cyber hub"]),
    "Cyber City": (28.4944, 77.0906, "east", ["cybercity", "cyber city"]),
    "Udyog Vihar Phase 1": (28.5085, 77.0860, "west", []),
    "Udyog Vihar Phase 2": (28.5065, 77.0790, "west", []),
    "Udyog Vihar Phase 3": (28.5060, 77.0880, "west", []),
    "Udyog Vihar Phase 4": (28.4995, 77.0835, "west", []),
    "Udyog Vihar Phase 5": (28.4985, 77.0790, "west", []),
    "Udyog Vihar": (28.5020, 77.0840, "west", ["udyog vihar", "udhyog vihar"]),
    "MG Road": (28.4796, 77.0801, "east", ["mg road", "m g road", "mahatma gandhi road"]),
    "Sikanderpur": (28.4812, 77.0930, "east", ["sikanderpur", "sikandarpur"]),
    "IFFCO Chowk": (28.4720, 77.0724, "east", ["iffco chowk", "iffco"]),
    "Huda City Centre": (28.4593, 77.0726, "east", ["huda city centre", "huda city center", "huda metro",
                                                     "millennium city centre", "millennium city center"]),
    "Sector 29": (28.4690, 77.0640, "east", ["leisure valley"]),
    "Sector 44": (28.4520, 77.0700, "east", []),
    "Golf Course Road": (28.4470, 77.0990, "east", ["golf course road", "golf course rd"]),
    "Galleria Market": (28.4675, 77.0815, "east", ["galleria market", "galleria"]),
}
# Gurugram only: south, west, north, east
BOX = (28.33, 76.90, 28.54, 77.16)


def _phrases():
    out = []
    for name, (_, _, _, aliases) in PLACES.items():
        for alias in {name.lower(), *aliases}:
            out.append((alias, name))
    return sorted(out, key=lambda x: -len(x[0]))


PHRASES = _phrases()


def known_place(name: str):
    lat, lon, side, _ = PLACES[name]
    return {"name": name, "lat": lat, "lon": lon, "side": side}


def in_box(lat: float, lon: float) -> bool:
    return BOX[0] <= lat <= BOX[2] and BOX[1] <= lon <= BOX[3]


def side_of(lat: float, lon: float) -> str:
    """Which side of NH-48 a pin is on, taken from the nearest place we know."""
    nearest = min(PLACES.values(), key=lambda p: metres(lat, lon, p[0], p[1]))
    return nearest[2]


def metres(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


def walk_minutes(a: dict, b: dict) -> int:
    """Estimated walk: straight line x 1.3 at 80 m/min, plus 10 min if NH-48 has to be crossed."""
    minutes = metres(a["lat"], a["lon"], b["lat"], b["lon"]) * 1.3 / 80
    if a.get("side") and b.get("side") and a["side"] != b["side"]:
        minutes += 10
    return max(1, round(minutes))


OUTSIDE = re.compile(r"\b(?:noida|delhi|dwarka|faridabad|ghaziabad|saket|connaught|cp|aerocity|vasant|hauz khas|karol bagh|"
                     r"mumbai|bangalore|bengaluru|pune|jaipur|chandigarh|hyderabad|sonipat|rohtak)\b", re.I)


@functools.lru_cache(maxsize=256)
def geocode(text: str):
    """Look a place up on OpenStreetMap. Returns a place dict, "outside" or None (not found / offline)."""
    text = re.sub(r"[^\w\s,.-]", " ", text).strip()[:80]
    if OUTSIDE.search(text):
        return "outside"
    if not config.USE_GEOCODER or len(text) < 3:
        return None
    for query in (f"{text}, Gurugram, Haryana", text):
        try:
            res = requests.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "json", "limit": 1, "countrycodes": "in"},
                headers={"User-Agent": "Spotwise student project (Masters Union, Gurugram)"},
                timeout=4,
            )
            res.raise_for_status()
            hits = res.json()
        except (requests.RequestException, ValueError):
            return None
        if hits:
            lat, lon = float(hits[0]["lat"]), float(hits[0]["lon"])
            if in_box(lat, lon):
                return {"name": text.title(), "lat": lat, "lon": lon, "side": side_of(lat, lon)}
            return "outside"
    return None
