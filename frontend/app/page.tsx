"use client";

import { useCallback, useEffect, useState } from "react";
import { api, Availability, Booking, create, Span, WaitlistEntry } from "../lib/api";
import { countdown, formatTime } from "../lib/timeline.mjs";
import Timeline from "./Timeline";

type Saved = { kind: "booking" | "waitlist"; id: string };
type Mine = { kind: "booking"; data: Booking } | { kind: "waitlist"; data: WaitlistEntry; offer?: Booking };

const STORE = "slot-hold:mine";
const readSaved = (): Saved[] => JSON.parse(localStorage.getItem(STORE) ?? "[]");

export default function Page() {
  const [tz, setTz] = useState("");
  const [day, setDay] = useState("");
  const [duration, setDuration] = useState(60);
  const [customer, setCustomer] = useState("guest-1");
  const [data, setData] = useState<Availability | null>(null);
  const [mine, setMine] = useState<Mine[]>([]);
  const [notice, setNotice] = useState("");
  const [now, setNow] = useState(0);

  // Browser-only defaults, set after mount so server and client markup agree.
  useEffect(() => {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    setTz(zone);
    setDay(new Intl.DateTimeFormat("en-CA", { timeZone: zone }).format(new Date()));
  }, []);

  const refresh = useCallback(async () => {
    if (!tz || !day) return;
    try {
      const query = new URLSearchParams({ from: day, tz, duration_min: String(duration) });
      setData(await api<Availability>(`/availability?${query}`));
      const items = await Promise.all(
        readSaved().map(async (s): Promise<Mine | null> => {
          try {
            if (s.kind === "booking") return { kind: "booking", data: await api<Booking>(`/bookings/${s.id}`) };
            const entry = await api<WaitlistEntry>(`/waitlist/${s.id}`);
            const offer = entry.booking_id ? await api<Booking>(`/bookings/${entry.booking_id}`) : undefined;
            return { kind: "waitlist", data: entry, offer };
          } catch {
            return null;
          }
        }),
      );
      setMine(items.filter((i): i is Mine => i !== null));
    } catch (error) {
      setNotice(`Cannot reach the API: ${(error as Error).message}`);
    }
  }, [tz, day, duration]);

  useEffect(() => {
    refresh();
    const poll = setInterval(refresh, 5000);
    return () => clearInterval(poll);
  }, [refresh]);

  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, []);

  async function run(action: () => Promise<string>) {
    try {
      setNotice(await action());
    } catch (error) {
      setNotice((error as Error).message);
    }
    refresh();
  }

  function remember(item: Saved) {
    localStorage.setItem(STORE, JSON.stringify([item, ...readSaved().filter((s) => s.id !== item.id)].slice(0, 20)));
  }

  const request = (resourceId: number, slot: Span) => ({ resource_id: resourceId, customer_ref: customer, ...slot });

  const hold = (resourceId: number, slot: Span) =>
    run(async () => {
      const booking = await create<Booking>("/holds", request(resourceId, slot));
      remember({ kind: "booking", id: booking.id });
      return "Held. Confirm it before the timer runs out.";
    });

  const wait = (resourceId: number, slot: Span) =>
    run(async () => {
      const entry = await create<WaitlistEntry>("/waitlist", request(resourceId, slot));
      remember({ kind: "waitlist", id: entry.id });
      return entry.status === "offered" ? "A unit is free: confirm your offer." : "Added to the waitlist.";
    });

  const act = (path: string, method: string, done: string) =>
    run(async () => {
      await api(path, { method });
      return done;
    });

  const name = (id: number) => data?.results.find((r) => r.resource.id === id)?.resource.name ?? `Resource ${id}`;
  const when = (s: Span) =>
    `${new Intl.DateTimeFormat("en-GB", { timeZone: tz, day: "numeric", month: "short" }).format(new Date(s.start))} ${formatTime(s.start, tz)}–${formatTime(s.end, tz)}`;

  function bookingButtons(b: Booking) {
    return (
      <>
        {b.status === "held" && b.expires_at && (
          <>
            {" "}(expires in {countdown(b.expires_at, now)})
            <button onClick={() => act(`/bookings/${b.id}/confirm`, "POST", "Confirmed.")}>Confirm</button>
          </>
        )}
        {(b.status === "held" || b.status === "confirmed") && (
          <button onClick={() => act(`/bookings/${b.id}/cancel`, "POST", "Cancelled.")}>Cancel</button>
        )}
      </>
    );
  }

  return (
    <main>
      <h1>Slot Hold</h1>
      <div className="controls">
        <label>Day<input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} /></label>
        <label>
          Show times in
          <select value={tz} onChange={(e) => setTz(e.target.value)}>
            {tz && [...new Set([tz, "UTC", ...Intl.supportedValuesOf("timeZone")])].map((z) => <option key={z}>{z}</option>)}
          </select>
        </label>
        <label>
          Duration
          <select value={duration} onChange={(e) => setDuration(Number(e.target.value))}>
            {[30, 60, 90, 120, 240].map((m) => <option key={m} value={m}>{m} min</option>)}
          </select>
        </label>
        <label>Your reference<input value={customer} maxLength={100} onChange={(e) => setCustomer(e.target.value)} /></label>
      </div>

      {notice && <div className="notice" role="status">{notice}</div>}

      {mine.length > 0 && (
        <section className="card mine">
          <h2>My reservations</h2>
          <ul>
            {mine.map((m) => (
              <li key={m.data.id}>
                {name(m.data.resource_id)}, {when(m.data)}:{" "}
                <strong>{m.kind === "waitlist" ? `waitlist ${m.data.status}` : m.data.status}</strong>
                {m.kind === "booking" && bookingButtons(m.data)}
                {m.kind === "waitlist" && m.offer && m.data.status !== "cancelled" && bookingButtons(m.offer)}
                {m.kind === "waitlist" && m.data.status === "waiting" && (
                  <button onClick={() => act(`/waitlist/${m.data.id}`, "DELETE", "Left the waitlist.")}>Leave</button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {data?.results.length === 0 && <p>No resources yet. Run <code>python -m app.seed</code>.</p>}
      {data?.results.map((view) => (
        <Timeline
          key={view.resource.id}
          view={view}
          window={data.window}
          tz={tz}
          onHold={(slot) => hold(view.resource.id, slot)}
          onWait={(slot) => wait(view.resource.id, slot)}
        />
      ))}
    </main>
  );
}
