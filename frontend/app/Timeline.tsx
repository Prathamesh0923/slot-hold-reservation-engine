"use client";

import { Span, ResourceView } from "../lib/api";
import { formatTime, place, ticks } from "../lib/timeline.mjs";

type Props = {
  view: ResourceView;
  window: Span;
  tz: string;
  onHold: (slot: Span) => void;
  onWait: (slot: Span) => void;
};

export default function Timeline({ view, window, tz, onHold, onWait }: Props) {
  const { resource } = view;
  const label = (s: Span) => `${formatTime(s.start, tz)}–${formatTime(s.end, tz)}`;

  function block(span: Span, className: string, key: string, title: string) {
    const style = place(span, window);
    return style && (
      <div key={key} className={className} title={title} style={{ left: `${style.left}%`, width: `${style.width}%` }} />
    );
  }

  return (
    <section className="card">
      <h2>{resource.name}</h2>
      <div className="muted">
        {resource.timezone} · capacity {resource.capacity} · click a booking to join its waitlist
      </div>
      <div className="axis">
        {ticks(window, tz).map((t) => (
          <span key={t.left} style={{ left: `${t.left}%` }}>{t.label}</span>
        ))}
      </div>
      {Array.from({ length: resource.capacity }, (_, i) => i + 1).map((unit) => {
        const mine = view.bookings.filter((b) => b.unit === unit);
        return (
          <div className="row" key={unit}>
            <span>Unit {unit}</span>
            <div className="track">
              {view.open.map((s) => block(s, "open", `o${s.start}`, `Open ${label(s)}`))}
              {mine.map((b) => block(b.blocked, "buffer", `u${b.start}`, "Buffer"))}
              {mine.map((b) => {
                const style = place(b, window);
                return style && (
                  <button
                    key={b.start}
                    className={`booking ${b.status}`}
                    title={`${b.status} ${label(b)}`}
                    style={{ left: `${style.left}%`, width: `${style.width}%` }}
                    onClick={() => onWait({ start: b.start, end: b.end })}
                  >
                    {label(b)}
                  </button>
                );
              })}
              {view.blackouts.map((s) => block(s, "blackout", `x${s.start}`, `Blackout ${label(s)} ${s.reason}`))}
            </div>
          </div>
        );
      })}
      <div className="slots">
        {view.slots.length === 0 && <span className="muted">No free slots on this day.</span>}
        {view.slots.map((s) => (
          <button key={s.start} onClick={() => onHold({ start: s.start, end: s.end })}>
            {label(s)}
            {resource.capacity > 1 && ` (${s.units_free} left)`}
          </button>
        ))}
      </div>
    </section>
  );
}
