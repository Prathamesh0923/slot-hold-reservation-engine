"""Connection pool and schema setup. Run ``python -m app.db`` to apply schema.sql."""
from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

SCHEMA = Path(__file__).resolve().parent.parent / "schema.sql"


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set (see .env.example)")
    return url


def make_pool(url: str, max_size: int = 20) -> ConnectionPool:
    return ConnectionPool(
        url, min_size=1, max_size=max_size, open=True,
        kwargs={"row_factory": dict_row, "autocommit": True, "options": "-c timezone=UTC"},
    )


def apply_schema(url: str) -> None:
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(SCHEMA.read_text())


if __name__ == "__main__":
    apply_schema(database_url())
    print("Schema applied.")
