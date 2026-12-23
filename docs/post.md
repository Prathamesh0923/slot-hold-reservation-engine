An expired checkout hold shouldn't depend on a background job to free its slot.

I built Slot Hold, a booking backend for rooms, equipment and appointments using FastAPI and PostgreSQL, with a Next.js timeline view. It has expiring holds, idempotent retries, a waitlist, and opening hours that handle DST.

Double booking is blocked by a range exclusion constraint on each resource unit. The part I found more interesting is what happens around it.

Every operation on a resource first locks its row, then "settles": expires stale holds and offers freed capacity to the oldest waitlisted request that fits. Only then does the requested work run. A new request can't jump the queue just because the sweeper hasn't run yet. The sweeper only makes promotions happen sooner when the system is idle.

One detail: the requested work runs in a savepoint. If it fails, for example with "slot taken", its writes roll back, but the expiries and promotions still commit.

#PostgreSQL #Python #FastAPI #BackendEngineering
