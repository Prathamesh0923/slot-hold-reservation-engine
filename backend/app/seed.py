"""Add demo resources to an empty database: ``python -m app.seed``."""
from . import db, service


def hours(days, opens, closes):
    return [{"weekday": d, "open_minute": opens * 60, "close_minute": closes * 60} for d in days]


DEMO = [
    dict(name="Boardroom (London)", timezone="Europe/London", capacity=1, buffer_before_min=0,
         buffer_after_min=15, slot_step_min=30, hold_ttl_seconds=300,
         opening_hours=hours(range(5), 9, 18)),
    dict(name="Projector pool (New York)", timezone="America/New_York", capacity=3,
         buffer_before_min=10, buffer_after_min=10, slot_step_min=30, hold_ttl_seconds=600,
         opening_hours=hours(range(7), 8, 20)),
    dict(name="Consultation (Kolkata)", timezone="Asia/Kolkata", capacity=1, buffer_before_min=5,
         buffer_after_min=5, slot_step_min=30, hold_ttl_seconds=120,
         opening_hours=hours(range(6), 10, 17)),
]


def main() -> None:
    pool = db.make_pool(db.database_url(), max_size=2)
    try:
        if service.list_resources(pool):
            print("Resources already exist; nothing to do.")
            return
        for item in DEMO:
            service.create_resource(pool, dict(item))
        print(f"Added {len(DEMO)} demo resources.")
    finally:
        pool.close()


if __name__ == "__main__":
    main()
