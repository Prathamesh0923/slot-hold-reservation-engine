import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from app import service


def test_overlap_is_rejected_but_back_to_back_is_fine(api):
    rid = api.resource()
    assert api.book(rid, 10, 11).status_code == 201
    assert api.book(rid, 10, 12).json()["error"] == "slot_taken"
    assert api.book(rid, 11, 12).status_code == 201


def test_buffers_separate_bookings(api):
    rid = api.resource(buffer_after_min=15)
    assert api.book(rid, 10, 11).status_code == 201
    assert api.book(rid, 11, 12).status_code == 409


def test_database_constraint_blocks_overlap_without_the_application(api):
    rid = api.resource()
    api.book(rid, 10, 11)
    with psycopg.connect(api.url, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.ExclusionViolation):
            conn.execute(
                "INSERT INTO bookings (resource_id, unit, customer_ref, during, blocked, status) "
                "SELECT resource_id, unit, 'x', during, blocked, 'confirmed' FROM bookings")


@pytest.mark.parametrize("capacity", [1, 3])
def test_concurrent_requests_never_exceed_capacity(api, capacity):
    rid = api.resource(capacity=capacity)
    with ThreadPoolExecutor(12) as pool:
        results = list(pool.map(lambda i: api.hold(rid, 10, 11, who=f"c{i}"), range(12)))
    codes = sorted(r.status_code for r in results)
    assert codes == [201] * capacity + [409] * (12 - capacity)
    assert sorted(r.json()["unit"] for r in results if r.status_code == 201) == list(
        range(1, capacity + 1))


def test_idempotent_retry_returns_the_same_booking(api):
    rid = api.resource(capacity=5)
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda _: api.hold(rid, 10, 11, key="retry-key-1"), range(6)))
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["id"] for r in results}) == 1
    reused = api.hold(rid, 12, 13, key="retry-key-1")
    assert reused.status_code == 422
    assert reused.json()["error"] == "idempotency_key_reused"


def test_failed_request_does_not_burn_the_key(api):
    rid = api.resource()
    first = api.book(rid, 10, 11).json()
    assert api.book(rid, 10, 11, key="retry-key-2").status_code == 409
    api.client.post(f"/bookings/{first['id']}/cancel")
    assert api.book(rid, 10, 11, key="retry-key-2").status_code == 201


def test_confirm_before_expiry(api):
    rid = api.resource()
    hold = api.hold(rid, 10, 11).json()
    assert hold["status"] == "held" and hold["expires_at"]
    for _ in range(2):  # confirming twice is harmless
        confirmed = api.client.post(f"/bookings/{hold['id']}/confirm")
        assert confirmed.json()["status"] == "confirmed"


def test_expired_hold_cannot_be_confirmed_and_frees_the_slot(api):
    rid = api.resource()
    hold = api.hold(rid, 10, 11).json()
    api.expire(hold["id"])
    assert api.client.post(f"/bookings/{hold['id']}/confirm").status_code == 410
    assert api.booking(hold["id"])["status"] == "expired"
    assert api.book(rid, 10, 11).status_code == 201


def test_cancel_promotes_waitlist_in_fifo_order(api):
    rid = api.resource()
    booked = api.book(rid, 10, 11).json()
    first = api.wait(rid, 10, 11, who="first").json()
    second = api.wait(rid, 10, 11, who="second").json()
    assert first["status"] == second["status"] == "waiting"

    api.client.post(f"/bookings/{booked['id']}/cancel")
    offered = api.entry(first["id"])
    assert offered["status"] == "offered"
    assert api.entry(second["id"])["status"] == "waiting"
    assert api.book(rid, 10, 11, who="queue-jumper").status_code == 409

    api.client.post(f"/bookings/{offered['booking_id']}/confirm")
    assert api.entry(first["id"])["status"] == "fulfilled"


def test_expiry_passes_the_offer_down_the_queue(api, client):
    rid = api.resource()
    hold = api.hold(rid, 10, 11).json()
    first = api.wait(rid, 10, 11, who="first").json()
    second = api.wait(rid, 10, 11, who="second").json()

    api.expire(hold["id"])
    assert service.sweep(client.app.state.pool) == 1
    offer = api.entry(first["id"])
    assert offer["status"] == "offered"

    api.expire(offer["booking_id"])
    service.sweep(client.app.state.pool)
    assert api.entry(first["id"])["status"] == "expired"
    assert api.entry(second["id"])["status"] == "offered"


def test_oldest_request_that_fits_is_promoted(api):
    rid = api.resource()
    early = api.book(rid, 10, 11).json()
    api.book(rid, 11, 12)
    needs_both = api.wait(rid, 10, 12).json()
    fits_now = api.wait(rid, 10, 11).json()
    api.client.post(f"/bookings/{early['id']}/cancel")
    assert api.entry(needs_both["id"])["status"] == "waiting"
    assert api.entry(fits_now["id"])["status"] == "offered"


def test_leaving_an_offer_moves_to_the_next_person(api):
    rid = api.resource()
    booked = api.book(rid, 10, 11).json()
    first = api.wait(rid, 10, 11).json()
    second = api.wait(rid, 10, 11).json()
    api.client.post(f"/bookings/{booked['id']}/cancel")
    assert api.client.delete(f"/waitlist/{first['id']}").json()["status"] == "cancelled"
    assert api.entry(second["id"])["status"] == "offered"


def test_blackouts_and_opening_hours(api):
    rid = api.resource()
    assert api.book(rid, 7, 8).json()["error"] == "closed"
    blackout = api.client.post(f"/resources/{rid}/blackouts",
                               json={"start": api.at(12), "end": api.at(13)}).json()
    assert api.book(rid, 12, 13).json()["error"] == "closed"
    queued = api.wait(rid, 12, 13)
    assert queued.status_code == 409  # cannot queue for closed time
    api.client.delete(f"/resources/{rid}/blackouts/{blackout['id']}")
    assert api.book(rid, 12, 13).status_code == 201


def test_availability_search(api):
    rid = api.resource(capacity=2)
    api.book(rid, 9, 10)
    api.book(rid, 9, 10)
    body = api.client.get("/availability", params={
        "from": api.day.date().isoformat(), "duration_min": 60, "tz": "UTC"}).json()
    result = body["results"][0]
    assert result["slots"][0]["start"] == api.at(10)
    assert result["slots"][0]["units_free"] == 2
    assert len(result["bookings"]) == 2
    assert "customer_ref" not in result["bookings"][0] and "id" not in result["bookings"][0]


def test_bad_input(api):
    rid = api.resource()
    assert api.hold(rid, 11, 10).status_code == 422
    assert api.hold(999, 10, 11).status_code == 404
    assert api.client.get(f"/bookings/{uuid.uuid4()}").status_code == 404
    assert api.client.get("/availability", params={"from": "2027-01-04", "tz": "Mars/Base"}).status_code == 422
    assert api.client.get("/availability", params={"from": "9999-12-31"}).status_code == 422
    assert api.client.get("/availability", params={"from": "2027-01-04", "resource_id": 0}).status_code == 404
    far = {"resource_id": rid, "customer_ref": "a", "start": "9999-12-31T10:00:00Z",
           "end": "9999-12-31T11:00:00Z"}
    assert api.client.post("/holds", json=far, headers={"Idempotency-Key": "k" * 8}).status_code == 422
    naive = {"resource_id": rid, "customer_ref": "a", "start": "2027-01-04T10:00:00",
             "end": "2027-01-04T11:00:00"}
    assert api.client.post("/holds", json=naive, headers={"Idempotency-Key": "k" * 8}).status_code == 422
