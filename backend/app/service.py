"""Booking rules.

Concurrency model: every change to a resource's bookings or waitlist happens in a
transaction that first locks the resource row (``SELECT ... FOR UPDATE``). Inside
that lock we always *settle* first (expire stale holds, promote the waitlist), so
a new request can never jump the queue. The exclusion constraint on
``bookings`` backs this up at the database level.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Callable
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from psycopg.types.range import Range
from psycopg_pool import ConnectionPool

from . import availability as av

MAX_DURATION = timedelta(days=7)


class DomainError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def not_found(what: str) -> DomainError:
    return DomainError(404, "not_found", f"{what} not found")


def rng(interval: av.Interval) -> Range:
    return Range(interval[0], interval[1], "[)")


def pair(r: Range) -> av.Interval:
    return r.lower, r.upper


def clock(conn: psycopg.Connection) -> datetime:
    # clock_timestamp(), not now(): the transaction may have waited for a lock.
    return conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"]


# ---------------------------------------------------------------- loading

def load_rules(conn, resource_id: int) -> list[av.WeeklyRule]:
    rows = conn.execute(
        "SELECT weekday, open_minute, close_minute FROM opening_hours WHERE resource_id = %s "
        "ORDER BY weekday, open_minute", (resource_id,))
    return [av.WeeklyRule(**r) for r in rows]


def load_blackouts(conn, resource_id: int, span: av.Interval) -> list[dict]:
    return conn.execute(
        "SELECT id, period, reason FROM blackouts WHERE resource_id = %s AND period && %s ORDER BY period",
        (resource_id, rng(span))).fetchall()


def load_active(conn, resource_id: int, span: av.Interval) -> list[dict]:
    return conn.execute(
        "SELECT unit, during, blocked, status FROM bookings WHERE resource_id = %s "
        "AND status IN ('held', 'confirmed') AND blocked && %s ORDER BY during, unit",
        (resource_id, rng(span))).fetchall()


# ---------------------------------------------------------------- core

def _blocked(resource: dict, during: av.Interval) -> av.Interval:
    return av.blocked_range(*during, resource["buffer_before_min"], resource["buffer_after_min"])


def _bookable(conn, resource: dict, during: av.Interval) -> bool:
    blocked = _blocked(resource, during)
    windows = av.open_windows(load_rules(conn, resource["id"]), resource["timezone"], *during)
    blackouts = [pair(b["period"]) for b in load_blackouts(conn, resource["id"], blocked)]
    return av.is_bookable(during, blocked, windows, blackouts)


def _insert_booking(conn, resource: dict, customer_ref: str, during: av.Interval,
                    status: str, now: datetime) -> dict | None:
    """Claim the lowest free unit, or return None if the pool is full."""
    blocked = _blocked(resource, during)
    busy = [(b["unit"], pair(b["blocked"])) for b in load_active(conn, resource["id"], blocked)]
    units = av.free_units(blocked, resource["capacity"], busy)
    if not units:
        return None
    expires_at = None
    if status == "held":
        # A hold never outlives the start of the thing being held.
        expires_at = min(now + timedelta(seconds=resource["hold_ttl_seconds"]), during[0])
    return conn.execute(
        "INSERT INTO bookings (resource_id, unit, customer_ref, during, blocked, status, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (resource["id"], units[0], customer_ref, rng(during), rng(blocked), status, expires_at),
    ).fetchone()


def settle(conn, resource: dict) -> None:
    """Expire stale holds and offer freed capacity to the waitlist. Caller holds the lock."""
    now = clock(conn)
    rid = resource["id"]
    conn.execute(
        "UPDATE bookings SET status = 'expired' "
        "WHERE resource_id = %s AND status = 'held' AND expires_at <= %s", (rid, now))
    # An offer that lapsed loses its place; so does a request whose time has come.
    conn.execute(
        "UPDATE waitlist w SET status = 'expired' FROM bookings b "
        "WHERE w.booking_id = b.id AND w.resource_id = %s AND w.status = 'offered' "
        "AND b.status = 'expired'", (rid,))
    conn.execute(
        "UPDATE waitlist SET status = 'expired' "
        "WHERE resource_id = %s AND status = 'waiting' AND lower(during) <= %s", (rid, now))

    # FIFO: the oldest request that fits wins; ones that do not fit keep their place.
    waiting = conn.execute(
        "SELECT * FROM waitlist WHERE resource_id = %s AND status = 'waiting' ORDER BY seq",
        (rid,)).fetchall()
    for entry in waiting:
        during = pair(entry["during"])
        if not _bookable(conn, resource, during):
            continue
        booking = _insert_booking(conn, resource, entry["customer_ref"], during, "held", now)
        if booking:
            conn.execute("UPDATE waitlist SET status = 'offered', booking_id = %s WHERE id = %s",
                         (booking["id"], entry["id"]))


def with_resource(pool: ConnectionPool, resource_id: int,
                  operation: Callable[[psycopg.Connection, dict], Any]) -> Any:
    """Lock the resource, settle it, then run ``operation``.

    The operation runs in a savepoint: if it fails, its writes are undone but the
    expiries and promotions done by ``settle`` are still committed.
    """
    error: DomainError | None = None
    result = None
    with pool.connection() as conn:
        with conn.transaction():
            resource = conn.execute(
                "SELECT * FROM resources WHERE id = %s FOR UPDATE", (resource_id,)).fetchone()
            if resource is None:
                raise not_found("resource")
            settle(conn, resource)
            try:
                with conn.transaction():
                    result = operation(conn, resource)
            except DomainError as exc:
                error = exc
            except psycopg.errors.ExclusionViolation:
                error = DomainError(409, "slot_taken", "that time is no longer available")
    if error:
        raise error
    return result


def idempotent(conn, key: str, payload: dict, produce: Callable[[], dict]) -> dict:
    """Run ``produce`` once per key; later calls with the same payload replay the result.

    Only successes are stored (a failure rolls back the key), so a failed request
    can be retried with the same key.
    """
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    claimed = conn.execute(
        "INSERT INTO idempotency_keys (key, request_hash) VALUES (%s, %s) "
        "ON CONFLICT (key) DO NOTHING RETURNING key", (key, digest)).fetchone()
    if not claimed:
        row = conn.execute("SELECT * FROM idempotency_keys WHERE key = %s", (key,)).fetchone()
        if row["request_hash"] != digest:
            raise DomainError(422, "idempotency_key_reused",
                              "this Idempotency-Key was used for a different request")
        return row["response"]
    response = produce()
    conn.execute("UPDATE idempotency_keys SET response = %s WHERE key = %s", (Jsonb(response), key))
    return response


# ---------------------------------------------------------------- serialisation

def booking_json(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "resource_id": row["resource_id"],
        "unit": row["unit"],
        "customer_ref": row["customer_ref"],
        "start": row["during"].lower.isoformat(),
        "end": row["during"].upper.isoformat(),
        "status": row["status"],
        "expires_at": row["expires_at"].isoformat() if row["status"] == "held" else None,
    }


def waitlist_json(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "resource_id": row["resource_id"],
        "customer_ref": row["customer_ref"],
        "start": row["during"].lower.isoformat(),
        "end": row["during"].upper.isoformat(),
        "status": row["status"],
        "booking_id": str(row["booking_id"]) if row["booking_id"] else None,
    }


# ---------------------------------------------------------------- operations

def _validate_request(conn, resource: dict, during: av.Interval) -> None:
    start, end = during
    if end <= start:
        raise DomainError(422, "invalid_range", "end must be after start")
    if end - start > MAX_DURATION:
        raise DomainError(422, "invalid_range", "bookings are limited to 7 days")
    if start <= clock(conn):
        raise DomainError(422, "in_the_past", "start must be in the future")
    if not _bookable(conn, resource, during):
        raise DomainError(409, "closed", "outside opening hours or during a blackout")


def create_booking(pool, resource_id: int, customer_ref: str, start: datetime, end: datetime,
                   key: str, *, hold: bool) -> dict:
    status = "held" if hold else "confirmed"
    payload = {"op": status, "resource": resource_id, "customer": customer_ref,
               "start": start.timestamp(), "end": end.timestamp()}

    def operation(conn, resource):
        def produce():
            _validate_request(conn, resource, (start, end))
            row = _insert_booking(conn, resource, customer_ref, (start, end), status, clock(conn))
            if row is None:
                raise DomainError(409, "slot_taken", "no capacity left for that time")
            return booking_json(row)
        return idempotent(conn, key, payload, produce)

    return with_resource(pool, resource_id, operation)


def _resource_of(pool, table: str, item_id: UUID, what: str) -> int:
    assert table in ("bookings", "waitlist")
    with pool.connection() as conn:
        row = conn.execute(f"SELECT resource_id FROM {table} WHERE id = %s", (item_id,)).fetchone()
    if row is None:
        raise not_found(what)
    return row["resource_id"]


def _get(conn, table: str, item_id: UUID) -> dict:
    return conn.execute(f"SELECT * FROM {table} WHERE id = %s", (item_id,)).fetchone()


def get_booking(pool, booking_id: UUID) -> dict:
    rid = _resource_of(pool, "bookings", booking_id, "booking")
    return with_resource(pool, rid, lambda c, _: booking_json(_get(c, "bookings", booking_id)))


def get_waitlist(pool, entry_id: UUID) -> dict:
    rid = _resource_of(pool, "waitlist", entry_id, "waitlist entry")
    return with_resource(pool, rid, lambda c, _: waitlist_json(_get(c, "waitlist", entry_id)))


def confirm(pool, booking_id: UUID) -> dict:
    """Turn a live hold into a booking. Confirming twice is harmless."""
    rid = _resource_of(pool, "bookings", booking_id, "booking")

    def operation(conn, _):
        row = _get(conn, "bookings", booking_id)
        if row["status"] == "expired":
            raise DomainError(410, "hold_expired", "the hold expired before it was confirmed")
        if row["status"] == "cancelled":
            raise DomainError(409, "cancelled", "this booking was cancelled")
        if row["status"] == "held":
            row = conn.execute("UPDATE bookings SET status = 'confirmed' WHERE id = %s RETURNING *",
                               (booking_id,)).fetchone()
            conn.execute("UPDATE waitlist SET status = 'fulfilled' WHERE booking_id = %s", (booking_id,))
        return booking_json(row)

    return with_resource(pool, rid, operation)


def cancel(pool, booking_id: UUID) -> dict:
    """Release a hold or booking and promote the waitlist. Cancelling twice is harmless."""
    rid = _resource_of(pool, "bookings", booking_id, "booking")

    def operation(conn, resource):
        row = _get(conn, "bookings", booking_id)
        if row["status"] in ("held", "confirmed"):
            row = conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = %s RETURNING *",
                               (booking_id,)).fetchone()
            conn.execute("UPDATE waitlist SET status = 'cancelled' WHERE booking_id = %s", (booking_id,))
            settle(conn, resource)
        return booking_json(row)

    return with_resource(pool, rid, operation)


def join_waitlist(pool, resource_id: int, customer_ref: str, start: datetime, end: datetime,
                  key: str) -> dict:
    """Queue for a time. If capacity is already free the offer is made immediately."""
    payload = {"op": "waitlist", "resource": resource_id, "customer": customer_ref,
               "start": start.timestamp(), "end": end.timestamp()}

    def operation(conn, resource):
        def produce():
            _validate_request(conn, resource, (start, end))
            entry = conn.execute(
                "INSERT INTO waitlist (resource_id, customer_ref, during) VALUES (%s, %s, %s) RETURNING id",
                (resource_id, customer_ref, rng((start, end)))).fetchone()
            settle(conn, resource)
            return waitlist_json(_get(conn, "waitlist", entry["id"]))
        return idempotent(conn, key, payload, produce)

    return with_resource(pool, resource_id, operation)


def leave_waitlist(pool, entry_id: UUID) -> dict:
    rid = _resource_of(pool, "waitlist", entry_id, "waitlist entry")

    def operation(conn, resource):
        row = _get(conn, "waitlist", entry_id)
        if row["status"] in ("waiting", "offered"):
            conn.execute("UPDATE waitlist SET status = 'cancelled' WHERE id = %s", (entry_id,))
            if row["booking_id"]:
                conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = %s AND status = 'held'",
                             (row["booking_id"],))
                settle(conn, resource)
        return waitlist_json(_get(conn, "waitlist", entry_id))

    return with_resource(pool, rid, operation)


def sweep(pool) -> int:
    """Settle every resource with an expired hold or a lapsed request. Returns how many."""
    with pool.connection() as conn:
        ids = [r["resource_id"] for r in conn.execute(
            "SELECT resource_id FROM bookings WHERE status = 'held' AND expires_at <= clock_timestamp() "
            "UNION SELECT resource_id FROM waitlist WHERE status = 'waiting' "
            "AND lower(during) <= clock_timestamp()")]
    for rid in ids:
        with_resource(pool, rid, lambda c, r: None)
    return len(ids)


# ---------------------------------------------------------------- resources

def resource_json(conn, row: dict) -> dict:
    return {**row, "opening_hours": [vars(r) for r in load_rules(conn, row["id"])]}


def create_resource(pool, data: dict) -> dict:
    hours = data.pop("opening_hours")
    with pool.connection() as conn, conn.transaction():
        row = conn.execute(
            "INSERT INTO resources (name, timezone, capacity, buffer_before_min, buffer_after_min, "
            "slot_step_min, hold_ttl_seconds) VALUES (%(name)s, %(timezone)s, %(capacity)s, "
            "%(buffer_before_min)s, %(buffer_after_min)s, %(slot_step_min)s, %(hold_ttl_seconds)s) "
            "RETURNING *", data).fetchone()
        for rule in hours:
            conn.execute(
                "INSERT INTO opening_hours (resource_id, weekday, open_minute, close_minute) "
                "VALUES (%s, %s, %s, %s)",
                (row["id"], rule["weekday"], rule["open_minute"], rule["close_minute"]))
        return resource_json(conn, row)


def list_resources(pool) -> list[dict]:
    with pool.connection() as conn:
        rows = conn.execute("SELECT * FROM resources ORDER BY id").fetchall()
        return [resource_json(conn, r) for r in rows]


def add_blackout(pool, resource_id: int, start: datetime, end: datetime, reason: str) -> dict:
    """Block out time. Existing bookings are kept and counted so staff can follow up."""
    if end <= start:
        raise DomainError(422, "invalid_range", "end must be after start")

    def operation(conn, _):
        row = conn.execute(
            "INSERT INTO blackouts (resource_id, period, reason) VALUES (%s, %s, %s) RETURNING id",
            (resource_id, rng((start, end)), reason)).fetchone()
        return {"id": row["id"], "affected_bookings": len(load_active(conn, resource_id, (start, end)))}

    return with_resource(pool, resource_id, operation)


def remove_blackout(pool, resource_id: int, blackout_id: int) -> None:
    def operation(conn, resource):
        cur = conn.execute("DELETE FROM blackouts WHERE id = %s AND resource_id = %s",
                           (blackout_id, resource_id))
        if cur.rowcount == 0:
            raise not_found("blackout")
        settle(conn, resource)

    with_resource(pool, resource_id, operation)


# ---------------------------------------------------------------- availability

def availability(pool, resource_id: int, start: datetime, end: datetime, duration_min: int) -> dict:
    """Free slots starting in [start, end), plus what a timeline needs to draw them.

    Deliberately omits booking ids and customer refs: an id lets you cancel.
    """
    def operation(conn, resource):
        rules = load_rules(conn, resource_id)
        # Wide enough for slots that start before `end` and run past it, plus buffers.
        span = (start - timedelta(days=2), end + MAX_DURATION + timedelta(days=2))
        blackouts = load_blackouts(conn, resource_id, span)
        active = load_active(conn, resource_id, span)
        slots = av.free_slots(
            rules=rules, tz_name=resource["timezone"], start=start, end=end,
            duration_min=duration_min, step_min=resource["slot_step_min"],
            capacity=resource["capacity"],
            buffer_before_min=resource["buffer_before_min"],
            buffer_after_min=resource["buffer_after_min"],
            blackouts=[pair(b["period"]) for b in blackouts],
            busy=[(b["unit"], pair(b["blocked"])) for b in active],
            now=clock(conn))
        view = (start, end)

        def span_json(interval):
            return {"start": interval[0].isoformat(), "end": interval[1].isoformat()}

        return {
            "resource": {k: resource[k] for k in
                         ("id", "name", "timezone", "capacity", "buffer_before_min",
                          "buffer_after_min", "slot_step_min")},
            "slots": [{**span_json((s.start, s.end)), "units_free": s.units_free} for s in slots],
            "open": [span_json(w) for w in av.open_windows(rules, resource["timezone"], start, end)],
            "blackouts": [{**span_json(pair(b["period"])), "reason": b["reason"]}
                          for b in blackouts if av.overlaps(pair(b["period"]), view)],
            "bookings": [{**span_json(pair(b["during"])), "unit": b["unit"], "status": b["status"],
                          "blocked": span_json(pair(b["blocked"]))}
                         for b in active if av.overlaps(pair(b["blocked"]), view)],
        }

    return with_resource(pool, resource_id, operation)
