![Slot Hold: Resource Reservation Engine](docs/ui.png)

![Slot Hold: Resource Reservation Engine](docs/card.png)

# Slot Hold: Resource Reservation Engine

A booking backend for rooms, equipment and appointments, with a timeline UI.

- **No double booking.** A `tstzrange` exclusion constraint per resource unit, plus a row lock
  on the resource while capacity is assigned.
- **Safe retries.** Creating a hold, booking or waitlist entry requires an `Idempotency-Key`.
- **Expiring holds.** A hold must be confirmed before `expires_at`.
- **Fair waitlist.** Cancellation or expiry offers the freed time to the next eligible request.
- **Availability search.** Weekly opening hours in each resource's time zone (DST aware),
  setup and cleanup buffers, and blackout periods.
- **Timeline view.** Next.js page showing units, buffers, blackouts and free slots in any time zone.

## Tech stack

Python 3.12, FastAPI, psycopg 3, PostgreSQL 16 (`btree_gist`), Next.js 15, React 19, TypeScript.

## Setup

Needs Python 3.11+, Node 20+ and PostgreSQL 14+ (server binaries, including the contrib
extensions). Nothing paid or external.

```bash
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
(cd frontend && npm install)
```

### Database

Either start a private local cluster (no root, stored in `./.pgdata`, Unix socket only):

```bash
eval "$(scripts/dev_db.sh start)"      # sets DATABASE_URL; stop with: scripts/dev_db.sh stop
```

or point `DATABASE_URL` at an empty database of your own (see `.env.example`; the app reads
environment variables and does not load `.env` files itself). The role needs permission to
create the `btree_gist` extension.

Then create the tables and, optionally, demo resources:

```bash
cd backend
../.venv/bin/python -m app.db      # applies schema.sql
../.venv/bin/python -m app.seed    # three demo resources
```

`schema.sql` only creates what is missing. It is not a migration tool: it will not alter
existing tables.

## Run

```bash
# terminal 1, in backend/ (with DATABASE_URL set)
../.venv/bin/uvicorn app.main:app --port 8000

# terminal 2, in frontend/
npm run dev                        # http://localhost:3000
```

The browser calls `/api/*`, which Next.js proxies to `API_URL` (default `http://127.0.0.1:8000`).
For `npm run build`, set `API_URL` at build time. Interactive API docs: <http://127.0.0.1:8000/docs>.

## Example usage

Times must include an offset. Use a future weekday (the demo boardroom opens Monday to Friday).

```bash
API=http://127.0.0.1:8000
SLOT='{"resource_id":1,"customer_ref":"alice","start":"2027-01-11T10:00:00Z","end":"2027-01-11T11:00:00Z"}'

# Free 60 minute slots on a day, as seen from India
curl "$API/availability?from=2027-01-11&tz=Asia/Kolkata&duration_min=60&resource_id=1"

# Hold it (repeating this exact command returns the same hold)
curl -X POST $API/holds -H 'Idempotency-Key: alice-0001' -H 'Content-Type: application/json' -d "$SLOT"

# Someone else queues for the same time
curl -X POST $API/waitlist -H 'Idempotency-Key: bob-00001' -H 'Content-Type: application/json' \
     -d "${SLOT/alice/bob}"

# Confirm before expires_at, using the id returned by /holds
curl -X POST $API/bookings/BOOKING_ID/confirm

# Cancel: the waitlisted request becomes "offered" and gets a booking_id to confirm
curl -X POST $API/bookings/BOOKING_ID/cancel
curl $API/waitlist/ENTRY_ID

# Add your own resource (open 09:00-17:00 on Mondays)
curl -X POST $API/resources -H 'Content-Type: application/json' -d '{
  "name": "3D printer", "timezone": "Europe/Berlin", "capacity": 2, "buffer_after_min": 20,
  "opening_hours": [{"weekday": 0, "open_minute": 540, "close_minute": 1020}]}'
```

| Method | Path | Purpose |
|---|---|---|
| GET, POST | `/resources` | list or create resources |
| POST, DELETE | `/resources/{id}/blackouts[/{blackout_id}]` | manage blackouts |
| GET | `/availability` | `from`, `days` (1-31), `duration_min`, `tz`, optional `resource_id` |
| POST | `/holds`, `/bookings` | temporary hold, or immediate booking |
| GET | `/bookings/{id}` | status |
| POST | `/bookings/{id}/confirm`, `/cancel` | |
| POST | `/waitlist` | join the queue |
| GET, DELETE | `/waitlist/{id}` | status, or leave |

Errors look like `{"error": "slot_taken", "message": "..."}`. Common codes: `409 slot_taken`,
`409 closed`, `410 hold_expired`, `422 idempotency_key_reused`.

## Behaviour notes

- **Locking.** Every change locks the resource row, first expires stale holds and serves the
  waitlist, then does the requested work. So a new request cannot jump the queue, and
  correctness does not depend on the background sweeper (`SWEEP_INTERVAL_SECONDS`), which only
  makes promotions happen promptly when nobody is using the system.
- **Waitlist fairness.** Oldest first among the requests that *fit now*. A newer, shorter request
  can be served while an older, longer one still cannot fit.
- **Offers** are ordinary holds. If not confirmed in time, the entry expires and the next one is
  offered. Holds never last past the slot's start. There are no notifications: clients poll.
- **Pooled capacity.** A booking keeps one unit for its whole duration, so a long request can be
  refused even when a *different* unit is free at each moment.
- **Buffers** may fall outside opening hours but never overlap a blackout. Adjacent bookings are
  separated by "after" plus "before".
- **Blackouts** added over existing bookings do not cancel them; the response reports how many
  are affected.
- **Idempotency** stores successful responses only, so a failed request can be retried with the
  same key. A replay returns the original response, even if the status has since changed. Keys
  are global and are not purged automatically.

## Security

This is a demo with **no authentication**. Anyone who can reach the API can create resources
and blackouts, and a booking or waitlist id is enough to manage it. Use opaque values for
`customer_ref`, not names or emails, and add authentication before exposing it.

## Tests

```bash
.venv/bin/python -m pytest backend/tests     # availability maths and API against real PostgreSQL
(cd frontend && npm test && npm run typecheck)
```

The Python tests create a temporary PostgreSQL cluster and delete it afterwards. They ignore
`DATABASE_URL`. Set `PG_BIN` if the binaries are not found, or `TEST_DATABASE_URL` to use a
disposable database (**its app tables are dropped**).