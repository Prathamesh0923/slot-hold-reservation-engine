"""Tests run against a throwaway PostgreSQL cluster created in a temp directory."""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402
from app.main import create_app  # noqa: E402


def pg_bin() -> Path:
    found = os.environ.get("PG_BIN") or shutil.which("pg_ctl")
    if found:
        path = Path(found)
        return path if path.is_dir() else path.parent
    candidates = sorted(glob.glob("/usr/lib/postgresql/*/bin"))
    if not candidates:
        pytest.exit("PostgreSQL binaries not found; set PG_BIN or TEST_DATABASE_URL", 2)
    return Path(candidates[-1])


@pytest.fixture(scope="session")
def database_url():
    # DATABASE_URL is deliberately ignored so tests cannot touch a real database.
    if url := os.environ.get("TEST_DATABASE_URL"):
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS waitlist, bookings, blackouts, opening_hours, "
                         "resources, idempotency_keys")
        db.apply_schema(url)
        yield url
        return
    binaries = pg_bin()
    with tempfile.TemporaryDirectory(prefix="shpg-") as tmp:
        data = f"{tmp}/data"
        subprocess.run([binaries / "initdb", "-D", data, "-U", "slot", "--auth=trust"],
                       check=True, capture_output=True)
        subprocess.run([binaries / "pg_ctl", "-D", data, "-l", f"{tmp}/log", "-w", "-o",
                        f"-k {tmp} -c listen_addresses='' -c fsync=off", "start"],
                       check=True, capture_output=True)
        try:
            url = f"postgresql://slot@/postgres?host={tmp}"
            db.apply_schema(url)
            yield url
        finally:
            subprocess.run([binaries / "pg_ctl", "-D", data, "-m", "immediate", "stop"],
                           check=True, capture_output=True)


@pytest.fixture
def client(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("TRUNCATE resources, idempotency_keys RESTART IDENTITY CASCADE")
    with TestClient(create_app(database_url, sweep_interval=0)) as c:
        yield c


class Api:
    """Small helpers around the HTTP client."""

    def __init__(self, client, url):
        self.client, self.url = client, url
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=2)).date()
        self.day = datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=timezone.utc)

    def resource(self, **overrides) -> int:
        body = {"name": "Room", "timezone": "UTC", "capacity": 1, "hold_ttl_seconds": 600,
                "opening_hours": [{"weekday": d, "open_minute": 9 * 60, "close_minute": 17 * 60}
                                  for d in range(7)], **overrides}
        response = self.client.post("/resources", json=body)
        assert response.status_code == 201, response.text
        return response.json()["id"]

    def at(self, hour, minute=0) -> str:
        return (self.day + timedelta(hours=hour, minutes=minute)).isoformat()

    def post(self, path, rid, start, end, who="cust", key=None):
        return self.client.post(
            path, headers={"Idempotency-Key": key or str(uuid.uuid4())},
            json={"resource_id": rid, "customer_ref": who, "start": self.at(start),
                  "end": self.at(end)})

    def hold(self, rid, start, end, **kw):
        return self.post("/holds", rid, start, end, **kw)

    def book(self, rid, start, end, **kw):
        return self.post("/bookings", rid, start, end, **kw)

    def wait(self, rid, start, end, **kw):
        return self.post("/waitlist", rid, start, end, **kw)

    def booking(self, bid):
        return self.client.get(f"/bookings/{bid}").json()

    def entry(self, wid):
        return self.client.get(f"/waitlist/{wid}").json()

    def expire(self, booking_id):
        """Move a hold's deadline into the past instead of sleeping."""
        with psycopg.connect(self.url, autocommit=True) as conn:
            conn.execute("UPDATE bookings SET expires_at = now() - interval '1 second' WHERE id = %s",
                         (booking_id,))


@pytest.fixture
def api(client, database_url):
    return Api(client, database_url)
