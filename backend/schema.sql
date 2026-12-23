CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE IF NOT EXISTS resources (
    id                integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name              text    NOT NULL,
    timezone          text    NOT NULL,
    capacity          integer NOT NULL DEFAULT 1 CHECK (capacity BETWEEN 1 AND 100),
    buffer_before_min integer NOT NULL DEFAULT 0 CHECK (buffer_before_min BETWEEN 0 AND 1440),
    buffer_after_min  integer NOT NULL DEFAULT 0 CHECK (buffer_after_min BETWEEN 0 AND 1440),
    slot_step_min     integer NOT NULL DEFAULT 30 CHECK (slot_step_min BETWEEN 5 AND 1440),
    hold_ttl_seconds  integer NOT NULL DEFAULT 600 CHECK (hold_ttl_seconds BETWEEN 1 AND 86400)
);

-- Weekly recurring hours in the resource's local time. weekday: 0 = Monday.
-- Minutes are counted from local midnight; close_minute > 1440 runs past midnight.
CREATE TABLE IF NOT EXISTS opening_hours (
    id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    resource_id  integer  NOT NULL REFERENCES resources (id) ON DELETE CASCADE,
    weekday      smallint NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    open_minute  integer  NOT NULL CHECK (open_minute BETWEEN 0 AND 1439),
    close_minute integer  NOT NULL,
    CHECK (close_minute > open_minute AND close_minute <= open_minute + 1440)
);

CREATE TABLE IF NOT EXISTS blackouts (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    resource_id integer   NOT NULL REFERENCES resources (id) ON DELETE CASCADE,
    period      tstzrange NOT NULL CHECK (NOT isempty(period)),
    reason      text      NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS blackouts_period_idx ON blackouts USING gist (resource_id, period);

CREATE TABLE IF NOT EXISTS bookings (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    resource_id  integer     NOT NULL REFERENCES resources (id) ON DELETE CASCADE,
    unit         integer     NOT NULL CHECK (unit >= 1),
    customer_ref text        NOT NULL,
    during       tstzrange   NOT NULL CHECK (NOT isempty(during)),
    blocked      tstzrange   NOT NULL CHECK (blocked @> during),  -- during plus buffers
    status       text        NOT NULL CHECK (status IN ('held', 'confirmed', 'cancelled', 'expired')),
    expires_at   timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now(),
    CHECK (status <> 'held' OR expires_at IS NOT NULL),
    -- The last line of defence against double booking.
    CONSTRAINT bookings_no_overlap EXCLUDE USING gist (
        resource_id WITH =, unit WITH =, blocked WITH &&
    ) WHERE (status IN ('held', 'confirmed'))
);
CREATE INDEX IF NOT EXISTS bookings_expiry_idx ON bookings (expires_at) WHERE status = 'held';

CREATE TABLE IF NOT EXISTS waitlist (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seq          bigint GENERATED ALWAYS AS IDENTITY,  -- FIFO order
    resource_id  integer     NOT NULL REFERENCES resources (id) ON DELETE CASCADE,
    customer_ref text        NOT NULL,
    during       tstzrange   NOT NULL CHECK (NOT isempty(during)),
    status       text        NOT NULL DEFAULT 'waiting'
                 CHECK (status IN ('waiting', 'offered', 'fulfilled', 'cancelled', 'expired')),
    booking_id   uuid REFERENCES bookings (id) ON DELETE SET NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS waitlist_queue_idx ON waitlist (resource_id, seq) WHERE status = 'waiting';

CREATE TABLE IF NOT EXISTS idempotency_keys (
    key          text PRIMARY KEY,
    request_hash text        NOT NULL,
    response     jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);
