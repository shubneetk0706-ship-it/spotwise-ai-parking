"""Database: listings, bookings, owners, tickets, audit log.

The database decides every fact (price, availability, status). The language model never writes here.
SQLite by default. Set DATABASE_URL to a Supabase / Postgres URL and the same code runs there.
"""
import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta

from sqlalchemy import (Boolean, Column, DateTime, Float, ForeignKey, Integer, MetaData, String, Table, Text,
                        create_engine, event, func, insert, select, update, delete)
from sqlalchemy.exc import IntegrityError

from . import config, geo

meta = MetaData()
owners = Table("owners", meta,
               Column("id", Integer, primary_key=True), Column("name", String(60), unique=True, nullable=False),
               Column("pin_hash", String(200), nullable=False), Column("fails", Integer, default=0),
               Column("locked_until", DateTime))
listings = Table("listings", meta,
                 Column("id", Integer, primary_key=True), Column("owner_id", ForeignKey("owners.id"), nullable=False),
                 Column("title", String(80), nullable=False), Column("area", String(60)),
                 Column("address", String(200)),  # private: shown only after a booking is confirmed
                 Column("entry_note", String(200)), Column("lat", Float), Column("lon", Float),
                 Column("side", String(5)), Column("rate", Integer), Column("day_rate", Integer),
                 Column("capacity", Integer), Column("fits", String(5)),  # biggest vehicle: Bike, Car or SUV
                 Column("open_hour", Integer), Column("close_hour", Integer), Column("weekends", Boolean),
                 Column("cctv", Boolean), Column("guard", Boolean), Column("covered", Boolean),
                 Column("gated", Boolean), Column("ev", Boolean), Column("instant", Boolean),
                 Column("status", String(12), default="REVIEW"),  # REVIEW, LIVE, PAUSED, REJECTED
                 Column("sample", Boolean, default=False))
bookings = Table("bookings", meta,
                 Column("id", Integer, primary_key=True), Column("code", String(16), unique=True, nullable=False),
                 Column("idem_key", String(80), unique=True, nullable=False), Column("user_id", String(40), index=True),
                 Column("listing_id", ForeignKey("listings.id"), nullable=False), Column("vehicle", String(5)),
                 Column("start", DateTime), Column("end", DateTime), Column("total", Integer),
                 Column("status", String(10)),  # PENDING, CONFIRMED, DECLINED, EXPIRED, CANCELLED
                 Column("gate_code", String(6)), Column("created", DateTime), Column("expires", DateTime))
tickets = Table("tickets", meta,
                Column("id", Integer, primary_key=True), Column("user_id", String(40)), Column("kind", String(20)),
                Column("text", Text), Column("status", String(10), default="OPEN"), Column("created", DateTime))
alerts = Table("alerts", meta,
               Column("id", Integer, primary_key=True), Column("user_id", String(40)), Column("details", Text),
               Column("created", DateTime))
events = Table("events", meta,
               Column("id", Integer, primary_key=True), Column("user_id", String(40)), Column("kind", String(20)),
               Column("name", String(40)), Column("detail", Text), Column("created", DateTime))

_engine = None
SIZE = {"Bike": 0, "Car": 1, "SUV": 2}


def connect(url: str | None = None):
    """Create the engine and tables, and load the sample listings the first time."""
    global _engine
    url = url or config.DATABASE_URL
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("sqlite"):
        _engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(_engine, "connect")
        def _pragma(conn, _):
            conn.isolation_level = None  # we issue BEGIN ourselves, see below

        @event.listens_for(_engine, "begin")
        def _begin(conn):
            conn.exec_driver_sql("BEGIN IMMEDIATE")  # one writer at a time: no double booking
    else:
        _engine = create_engine(url, pool_pre_ping=True)
    meta.create_all(_engine)
    _seed()
    return _engine


def engine():
    return _engine or connect()


def _rows(result):
    return [dict(r._mapping) for r in result]


def _seed():
    data = json.loads((config.ROOT / "data" / "listings.json").read_text(encoding="utf-8"))
    with _engine.begin() as c:
        if c.scalar(select(func.count()).select_from(listings)):
            return
        ids = {}
        for o in data["owners"]:
            ids[o["name"]] = c.execute(insert(owners).values(
                name=o["name"], pin_hash=hash_pin(o["demo_pin"]), fails=0)).inserted_primary_key[0]
        for item in data["listings"]:
            row = dict(item)
            row["owner_id"] = ids[row.pop("owner")]
            row["side"] = geo.side_of(row["lat"], row["lon"])
            c.execute(insert(listings).values(status="LIVE", sample=True, **row))


# ---------- owners ----------
def hash_pin(pin: str, salt: str | None = None) -> str:
    salt = salt or os.urandom(8).hex()
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 60000).hex()


def owner_login(name: str, pin: str):
    """Returns (owner, error). Five wrong PINs lock the account for ten minutes."""
    now = config.now()
    with engine().begin() as c:
        row = c.execute(select(owners).where(func.lower(owners.c.name) == name.strip().lower())).mappings().first()
        if not row:
            return None, "Name or PIN is wrong."
        if row["locked_until"] and row["locked_until"] > now:
            return None, "Too many wrong tries. Please wait 10 minutes."
        salt = row["pin_hash"].split("$")[0]
        if hmac.compare_digest(hash_pin(pin, salt), row["pin_hash"]):
            c.execute(update(owners).where(owners.c.id == row["id"]).values(fails=0, locked_until=None))
            return {"id": row["id"], "name": row["name"]}, None
        fails = (row["fails"] or 0) + 1
        c.execute(update(owners).where(owners.c.id == row["id"]).values(
            fails=0 if fails >= 5 else fails, locked_until=now + timedelta(minutes=10) if fails >= 5 else None))
        return None, "Name or PIN is wrong."


def owner_register(name: str, pin: str):
    name = " ".join(name.split())
    if not 2 <= len(name) <= 60 or not (pin.isdigit() and 4 <= len(pin) <= 8):
        return None, "Enter a name, and a PIN of 4 to 8 digits."
    try:
        with engine().begin() as c:
            if c.scalar(select(owners.c.id).where(func.lower(owners.c.name) == name.lower())):
                return None, "That name is taken."
            oid = c.execute(insert(owners).values(name=name, pin_hash=hash_pin(pin), fails=0)).inserted_primary_key[0]
        return {"id": oid, "name": name}, None
    except IntegrityError:
        return None, "That name is taken."


# ---------- listings ----------
def live_listings():
    with engine().connect() as c:
        return _rows(c.execute(select(listings).where(listings.c.status == "LIVE")))


def get_listing(listing_id: int):
    with engine().connect() as c:
        rows = _rows(c.execute(select(listings).where(listings.c.id == listing_id)))
    return rows[0] if rows else None


def owner_listings(owner_id: int):
    with engine().connect() as c:
        return _rows(c.execute(select(listings).where(listings.c.owner_id == owner_id).order_by(listings.c.id)))


def add_listing(owner_id: int, **fields):
    fields["side"] = geo.side_of(fields["lat"], fields["lon"])
    with engine().begin() as c:
        return c.execute(insert(listings).values(owner_id=owner_id, status="REVIEW", sample=False,
                                                 **fields)).inserted_primary_key[0]


def set_listing_status(listing_id: int, status: str, owner_id: int | None = None) -> bool:
    """An owner can pause or resume a space that was already checked. Only an admin can take it out of REVIEW."""
    q = update(listings).where(listings.c.id == listing_id).values(status=status)
    if owner_id is not None:
        if status not in ("LIVE", "PAUSED"):
            return False
        q = q.where(listings.c.owner_id == owner_id, listings.c.status.in_(["LIVE", "PAUSED"]))
    with engine().begin() as c:
        return c.execute(q).rowcount == 1


def listings_in_review():
    with engine().connect() as c:
        return _rows(c.execute(select(listings, owners.c.name.label("owner_name"))
                               .join(owners).where(listings.c.status == "REVIEW")))


# ---------- availability and price ----------
def is_open(l: dict, start: datetime, end: datetime) -> bool:
    day = start
    while not l["weekends"] and day.date() <= (end - timedelta(minutes=1)).date():
        if day.weekday() >= 5:
            return False
        day += timedelta(days=1)
    if l["open_hour"] == 0 and l["close_hour"] == 24:
        return True
    midnight = start.replace(hour=0, minute=0)
    return midnight + timedelta(hours=l["open_hour"]) <= start and end <= midnight + timedelta(hours=l["close_hour"])


def price(l: dict, start: datetime, end: datetime) -> int:
    """Hourly rate, capped by the day rate for every 24 hours."""
    hours = (end - start).total_seconds() / 3600
    days, rest = divmod(hours, 24)
    return round(days * min(l["day_rate"], 24 * l["rate"]) + min(rest * l["rate"], l["day_rate"]))


def _taken(c, listing_id: int, start: datetime, end: datetime, ignore: int = 0) -> int:
    """Most spaces in use at any one moment of the window. Pending requests hold their space."""
    rows = c.execute(select(bookings.c.start, bookings.c.end).where(
        bookings.c.listing_id == listing_id, bookings.c.id != ignore,
        bookings.c.status.in_(["PENDING", "CONFIRMED"]), bookings.c.start < end, bookings.c.end > start)).all()
    points = [start] + [r.start for r in rows if r.start > start]
    return max(sum(r.start <= p < r.end for r in rows) for p in points)


def free_spaces(l: dict, start: datetime, end: datetime) -> int:
    expire_stale()
    if not is_open(l, start, end):
        return 0
    with engine().connect() as c:
        return max(0, l["capacity"] - _taken(c, l["id"], start, end))


# ---------- bookings ----------
def expire_stale():
    """Requests the owner never answered become EXPIRED. Runs before every read."""
    now = config.now()
    with engine().connect() as c:
        stale = c.scalar(select(func.count()).where(bookings.c.status == "PENDING", bookings.c.expires <= now))
    if stale:
        with engine().begin() as c:
            c.execute(update(bookings).where(bookings.c.status == "PENDING", bookings.c.expires <= now)
                      .values(status="EXPIRED"))


def create_booking(user_id: str, listing_id: int, vehicle: str, start: datetime, end: datetime,
                   expected_total: int, idem_key: str):
    """Returns (booking, error). Safe to call twice with the same key: the second call returns the first booking.

    error is one of: price_changed, unavailable, too_many
    """
    expire_stale()
    now = config.now()
    try:
        with engine().begin() as c:
            old = c.execute(select(bookings).where(bookings.c.idem_key == idem_key)).mappings().first()
            if old:
                return _full(c, old["id"]), None
            row = c.execute(select(listings).where(listings.c.id == listing_id).with_for_update()).mappings().first()
            if (not row or row["status"] != "LIVE" or SIZE[vehicle] > SIZE[row["fits"]] or start < now
                    or not is_open(row, start, end) or _taken(c, listing_id, start, end) >= row["capacity"]):
                return None, "unavailable"
            if price(row, start, end) != expected_total:
                return None, "price_changed"
            active = c.scalar(select(func.count()).where(
                bookings.c.user_id == user_id, bookings.c.status.in_(["PENDING", "CONFIRMED"]), bookings.c.end > now))
            if active >= 3:
                return None, "too_many"
            status = "CONFIRMED" if row["instant"] else "PENDING"
            bid = c.execute(insert(bookings).values(
                code="SPT-" + "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(8)),
                idem_key=idem_key, user_id=user_id, listing_id=listing_id, vehicle=vehicle, start=start, end=end,
                total=expected_total, status=status, gate_code=_gate_code() if status == "CONFIRMED" else None,
                created=now, expires=min(now + timedelta(minutes=config.OWNER_TIMEOUT_MIN), max(start, now + timedelta(minutes=2))),
            )).inserted_primary_key[0]
            return _full(c, bid), None
    except IntegrityError:  # two identical requests at the same instant
        with engine().connect() as c:
            old = c.execute(select(bookings).where(bookings.c.idem_key == idem_key)).mappings().first()
            return (_full(c, old["id"]), None) if old else (None, "unavailable")


def _gate_code() -> str:
    return f"{secrets.randbelow(10000):04d}"


def _full(c, booking_id: int):
    """Booking joined to its space. The address leaves the database only when the booking is CONFIRMED."""
    row = c.execute(select(bookings, listings.c.title, listings.c.area, listings.c.address, listings.c.entry_note,
                           listings.c.lat, listings.c.lon, listings.c.owner_id)
                    .join(listings).where(bookings.c.id == booking_id)).mappings().first()
    if not row:
        return None
    out = dict(row)
    if out["status"] != "CONFIRMED":
        out["address"] = out["entry_note"] = out["gate_code"] = None
    return out


def user_bookings(user_id: str):
    expire_stale()
    with engine().connect() as c:
        ids = c.scalars(select(bookings.c.id).where(bookings.c.user_id == user_id).order_by(bookings.c.id.desc())).all()
        return [_full(c, i) for i in ids]


def claim_booking(code: str, user_id: str):
    """The booking code is the driver's key: it reopens a booking on another phone or after a refresh."""
    expire_stale()
    with engine().begin() as c:
        bid = c.scalar(select(bookings.c.id).where(bookings.c.code == code.upper()))
        if not bid:
            return None
        c.execute(update(bookings).where(bookings.c.id == bid).values(user_id=user_id))
        return _full(c, bid)


def cancel_booking(booking_id: int, user_id: str) -> bool:
    with engine().begin() as c:
        return c.execute(update(bookings).where(
            bookings.c.id == booking_id, bookings.c.user_id == user_id, bookings.c.start > config.now(),
            bookings.c.status.in_(["PENDING", "CONFIRMED"])).values(status="CANCELLED", gate_code=None)).rowcount == 1


def owner_bookings(owner_id: int):
    expire_stale()
    with engine().connect() as c:
        ids = c.scalars(select(bookings.c.id).join(listings).where(listings.c.owner_id == owner_id)
                        .order_by(bookings.c.id.desc()).limit(50)).all()
        return [_full(c, i) for i in ids]


def owner_decide(booking_id: int, owner_id: int, accept: bool):
    """The human step. Returns the new status, or None if the request can no longer be answered."""
    expire_stale()
    with engine().begin() as c:
        row = c.execute(select(bookings).join(listings).where(
            bookings.c.id == booking_id, listings.c.owner_id == owner_id, bookings.c.status == "PENDING")
            .with_for_update()).mappings().first()
        if not row:
            return None
        status = "DECLINED"
        if accept:
            l = c.execute(select(listings).where(listings.c.id == row["listing_id"])).mappings().first()
            free = l["capacity"] - _taken(c, l["id"], row["start"], row["end"], ignore=booking_id)
            status = "CONFIRMED" if free > 0 and l["status"] == "LIVE" else "DECLINED"
        c.execute(update(bookings).where(bookings.c.id == booking_id).values(
            status=status, gate_code=_gate_code() if status == "CONFIRMED" else None))
        return status


# ---------- support, alerts, log, privacy ----------
def add_ticket(user_id: str, kind: str, text: str) -> int:
    with engine().begin() as c:
        return c.execute(insert(tickets).values(user_id=user_id, kind=kind, text=text[:600], status="OPEN",
                                                created=config.now())).inserted_primary_key[0]


def open_tickets():
    with engine().connect() as c:
        return _rows(c.execute(select(tickets).where(tickets.c.status == "OPEN").order_by(tickets.c.id.desc()).limit(50)))


def close_ticket(ticket_id: int):
    with engine().begin() as c:
        c.execute(update(tickets).where(tickets.c.id == ticket_id).values(status="CLOSED"))


def add_alert(user_id: str, details: str):
    with engine().begin() as c:
        c.execute(insert(alerts).values(user_id=user_id, details=details[:300], created=config.now()))


def log(user_id: str, kind: str, name: str, detail: str = ""):
    """Audit log. Callers pass text that has already been redacted."""
    with engine().begin() as c:
        c.execute(insert(events).values(user_id=user_id, kind=kind, name=name, detail=detail[:300], created=config.now()))


def recent_events(kind: str | None = None, limit: int = 100):
    q = select(events).order_by(events.c.id.desc()).limit(limit)
    if kind:
        q = q.where(events.c.kind == kind)
    with engine().connect() as c:
        return _rows(c.execute(q))


def stats():
    expire_stale()
    with engine().connect() as c:
        count = lambda t, *w: c.scalar(select(func.count()).select_from(t).where(*w)) or 0
        by_status = dict(c.execute(select(bookings.c.status, func.count()).group_by(bookings.c.status)).all())
        return {"turns": count(events, events.c.kind == "turn"), "guardrail": count(events, events.c.kind == "guardrail"),
                "live": count(listings, listings.c.status == "LIVE"), "tickets": count(tickets, tickets.c.status == "OPEN"),
                "up": count(events, events.c.name == "helpful"), "down": count(events, events.c.name == "not_helpful"),
                "bookings": by_status}


def forget_user(user_id: str) -> int:
    """Right to erasure. Live bookings are cancelled, then every row about this person goes."""
    with engine().begin() as c:
        return sum(c.execute(delete(t).where(t.c.user_id == user_id)).rowcount
                   for t in (bookings, tickets, alerts, events))
