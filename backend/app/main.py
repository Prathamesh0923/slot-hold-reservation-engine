"""HTTP API."""
from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from . import availability as av
from . import db, service

log = logging.getLogger("slot_hold")

IdemKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=200)]


def valid_zone(name: str) -> str:
    try:
        ZoneInfo(name)
    except Exception as exc:  # ZoneInfo raises several types for bad names
        raise ValueError(f"unknown time zone: {name}") from exc
    return name


class OpeningHours(BaseModel):
    weekday: int = Field(ge=0, le=6)
    open_minute: int = Field(ge=0, le=1439)
    close_minute: int = Field(gt=0, le=2879)

    @model_validator(mode="after")
    def check_order(self):
        if not self.open_minute < self.close_minute <= self.open_minute + 1440:
            raise ValueError("close_minute must be within 24h after open_minute")
        return self


class ResourceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    timezone: str
    capacity: int = Field(1, ge=1, le=100)
    buffer_before_min: int = Field(0, ge=0, le=1440)
    buffer_after_min: int = Field(0, ge=0, le=1440)
    slot_step_min: int = Field(30, ge=5, le=1440)
    hold_ttl_seconds: int = Field(600, ge=1, le=86400)
    opening_hours: list[OpeningHours]

    _zone = field_validator("timezone")(valid_zone)


class Period(BaseModel):
    start: AwareDatetime
    end: AwareDatetime

    @field_validator("start", "end")
    @classmethod
    def sane_year(cls, value: datetime) -> datetime:
        if not 2000 <= value.year <= 2100:
            raise ValueError("year must be between 2000 and 2100")
        return value


class BookingIn(Period):
    resource_id: int
    customer_ref: str = Field(min_length=1, max_length=100)


class BlackoutIn(Period):
    reason: str = Field("", max_length=200)


async def sweeper(app: FastAPI, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(service.sweep, app.state.pool)
        except Exception:
            log.exception("sweep failed")


def create_app(database_url: str | None = None, sweep_interval: float | None = None) -> FastAPI:
    interval = sweep_interval if sweep_interval is not None else float(
        os.environ.get("SWEEP_INTERVAL_SECONDS", "5"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = db.make_pool(database_url or db.database_url())
        task = asyncio.create_task(sweeper(app, interval)) if interval > 0 else None
        yield
        if task:
            task.cancel()
        app.state.pool.close()

    app = FastAPI(title="Slot Hold", lifespan=lifespan)

    @app.exception_handler(service.DomainError)
    async def domain_error(_: Request, exc: service.DomainError):
        return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status)

    def pool():
        return app.state.pool

    @app.get("/resources")
    def resources():
        return service.list_resources(pool())

    @app.post("/resources", status_code=201)
    def new_resource(body: ResourceIn):
        return service.create_resource(pool(), body.model_dump())

    @app.post("/resources/{resource_id}/blackouts", status_code=201)
    def new_blackout(resource_id: int, body: BlackoutIn):
        return service.add_blackout(pool(), resource_id, body.start, body.end, body.reason)

    @app.delete("/resources/{resource_id}/blackouts/{blackout_id}", status_code=204)
    def delete_blackout(resource_id: int, blackout_id: int):
        service.remove_blackout(pool(), resource_id, blackout_id)
        return Response(status_code=204)

    @app.get("/availability")
    def search(
        day: Annotated[date, Query(alias="from")],
        duration_min: Annotated[int, Query(ge=5, le=1440)] = 60,
        days: Annotated[int, Query(ge=1, le=31)] = 1,
        tz: str = "UTC",
        resource_id: int | None = None,
    ):
        """Search one or all resources. Dates are calendar days in the viewer's ``tz``."""
        try:
            zone = ZoneInfo(valid_zone(tz))
        except ValueError as exc:
            raise service.DomainError(422, "bad_timezone", str(exc)) from exc
        try:
            start = av.resolve_local(datetime.combine(day, time()), zone, closing=False)
            end = av.resolve_local(datetime.combine(day + timedelta(days=days), time()), zone,
                                   closing=False)
            if not 2000 <= day.year <= 2100:
                raise OverflowError
        except OverflowError as exc:
            raise service.DomainError(422, "invalid_range", "date out of range") from exc
        ids = [resource_id] if resource_id is not None else [r["id"] for r in service.list_resources(pool())]
        return {
            "tz": tz,
            "window": {"start": start.isoformat(), "end": end.isoformat()},
            "results": [service.availability(pool(), i, start, end, duration_min) for i in ids],
        }

    @app.post("/holds", status_code=201)
    def new_hold(body: BookingIn, key: IdemKey):
        return service.create_booking(pool(), body.resource_id, body.customer_ref,
                                      body.start, body.end, key, hold=True)

    @app.post("/bookings", status_code=201)
    def new_booking(body: BookingIn, key: IdemKey):
        return service.create_booking(pool(), body.resource_id, body.customer_ref,
                                      body.start, body.end, key, hold=False)

    @app.get("/bookings/{booking_id}")
    def booking(booking_id: UUID):
        return service.get_booking(pool(), booking_id)

    @app.post("/bookings/{booking_id}/confirm")
    def confirm(booking_id: UUID):
        return service.confirm(pool(), booking_id)

    @app.post("/bookings/{booking_id}/cancel")
    def cancel(booking_id: UUID):
        return service.cancel(pool(), booking_id)

    @app.post("/waitlist", status_code=201)
    def join(body: BookingIn, key: IdemKey):
        return service.join_waitlist(pool(), body.resource_id, body.customer_ref,
                                     body.start, body.end, key)

    @app.get("/waitlist/{entry_id}")
    def waitlist_entry(entry_id: UUID):
        return service.get_waitlist(pool(), entry_id)

    @app.delete("/waitlist/{entry_id}")
    def leave(entry_id: UUID):
        return service.leave_waitlist(pool(), entry_id)

    return app


app = create_app()
