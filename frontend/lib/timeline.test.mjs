import test from "node:test";
import assert from "node:assert/strict";
import { countdown, formatTime, place, ticks } from "./timeline.mjs";

const day = { start: "2027-01-04T00:00:00Z", end: "2027-01-05T00:00:00Z" };

test("places and clips spans", () => {
  assert.deepEqual(place({ start: "2027-01-04T06:00:00Z", end: "2027-01-04T12:00:00Z" }, day), { left: 25, width: 25 });
  assert.deepEqual(place({ start: "2027-01-03T12:00:00Z", end: "2027-01-04T12:00:00Z" }, day), { left: 0, width: 50 });
  assert.equal(place({ start: "2027-01-06T00:00:00Z", end: "2027-01-06T01:00:00Z" }, day), null);
});

test("labels follow the viewer's zone across a DST change", () => {
  // London, 28 March 2027: the local day is only 23 hours long.
  const short = { start: "2027-03-28T00:00:00Z", end: "2027-03-28T23:00:00Z" };
  assert.deepEqual(ticks(short, "Europe/London").slice(0, 3).map((t) => t.label), ["00:00", "03:00", "05:00"]);
  assert.equal(formatTime("2027-01-04T00:00:00Z", "Asia/Kolkata"), "05:30");
});

test("countdown stops at zero", () => {
  const now = Date.parse("2027-01-04T00:00:00Z");
  assert.equal(countdown("2027-01-04T00:04:05Z", now), "4:05");
  assert.equal(countdown("2027-01-03T00:00:00Z", now), "0:00");
});
