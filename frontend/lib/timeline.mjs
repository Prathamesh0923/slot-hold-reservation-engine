/** Pure helpers for drawing the timeline. Times are ISO strings; positions are percentages. */

/**
 * Position of [start, end) inside the window, clipped to it.
 * Works from instants, so 23 and 25 hour DST days scale correctly.
 * @param {{start: string, end: string}} span
 * @param {{start: string, end: string}} view
 * @returns {{left: number, width: number} | null} null if entirely outside
 */
export function place(span, view) {
  const from = Date.parse(view.start);
  const total = Date.parse(view.end) - from;
  const left = Math.max(0, ((Date.parse(span.start) - from) / total) * 100);
  const right = Math.min(100, ((Date.parse(span.end) - from) / total) * 100);
  return right > left ? { left, width: right - left } : null;
}

/**
 * @param {string} iso
 * @param {string} timeZone
 */
export function formatTime(iso, timeZone) {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(new Date(iso));
}

/**
 * Axis labels every `everyHours` elapsed hours from the start of the window.
 * @param {{start: string, end: string}} view
 * @param {string} timeZone
 */
export function ticks(view, timeZone, everyHours = 2) {
  const from = Date.parse(view.start);
  const to = Date.parse(view.end);
  const out = [];
  for (let t = from; t < to; t += everyHours * 3600_000) {
    out.push({ left: ((t - from) / (to - from)) * 100, label: formatTime(new Date(t).toISOString(), timeZone) });
  }
  return out;
}

/** "4:05" style countdown, never negative. @param {string} iso @param {number} now */
export function countdown(iso, now) {
  const seconds = Math.max(0, Math.floor((Date.parse(iso) - now) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
