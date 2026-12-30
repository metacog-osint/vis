// View-time checks for site/locdetail.js, run by tests/test_vis.py when Node is installed:
// the METAR's age and the TAF's validity come from the reader's clock, not from the build.
import assert from "node:assert/strict";
import { ageMin, ago, tafState, METAR_OLD_MIN, modelAxis, alignTo, tonight, trendText } from "../site/locdetail.js";

const obs = "2026-11-26T21:50:00Z";
const at = (s) => Date.parse(s);

// A Vilnius report of 21:50Z read at 22:09Z, then the next morning (the build was at 22:08Z).
assert.equal(ageMin(obs, at("2026-11-26T22:09:00Z")), 19);
assert.equal(ageMin(obs, at("2026-11-27T09:10:00Z")), 680);
assert.ok(ageMin(obs, at("2026-11-27T09:10:00Z")) > METAR_OLD_MIN, "an 11-hour-old report reads as old");
assert.ok(ageMin(obs, at("2026-11-26T23:00:00Z")) <= METAR_OLD_MIN);
assert.equal(ago(19), "19 min ago");
assert.equal(ago(680), "11 h ago");
assert.equal(ago(150), "2.5 h ago");
assert.equal(ago(3 * 1440), "3 days ago");
assert.equal(ageMin(null), null);
assert.equal(ageMin("2026-11-26T21:50Z", at("2026-11-26T22:50:00Z")), 60); // the short form the files also use

// A TAF valid to 27 Nov 06Z: current the evening before, ended once 06Z passes, even with no new build.
const taf = { raw: "TAF EYVI 261700Z 2618/2706 ...", issued: "2026-11-26T17:00:00Z",
  valid_from: "2026-11-26T18:00:00Z", valid_to: "2026-11-27T06:00:00Z" };
assert.equal(tafState(taf, at("2026-11-26T22:09:00Z")), "current");
assert.equal(tafState(taf, at("2026-11-27T06:00:00Z")), "ended");
assert.equal(tafState(taf, at("2026-11-27T09:10:00Z")), "ended");
assert.equal(tafState(null), "none");
assert.equal(tafState({ raw: "TAF X" }), "ended"); // no validity: never shown as current

// Model by model: the two models' 3-hourly series on one time axis; a step one model lacks is a gap.
const series = { ncep_gefs025: { temperature_2m: { time: ["2026-11-01T03:00Z", "2026-11-01T06:00Z"], p50: [1, 2] } },
  ecmwf_ifs025: { temperature_2m: { time: ["2026-11-01T06:00Z", "2026-11-01T09:00Z"], p50: [5, 6] } } };
const axis = modelAxis(series);
assert.deepEqual(axis, ["2026-11-01T03:00Z", "2026-11-01T06:00Z", "2026-11-01T09:00Z"]);
assert.deepEqual(alignTo(axis, series.ecmwf_ifs025.temperature_2m, "p50"), [null, 5, 6]);
assert.deepEqual(alignTo(axis, series.ncep_gefs025.temperature_2m, "p50"), [1, 2, null]);
assert.deepEqual(alignTo(axis, undefined, "p50"), [null, null, null]);

// Tonight is the night under way or the next one, by the reader's clock. Taipei: the first night ended at 21:31Z.
const nights = [null, { day: "2026-12-29", nautical_dawn: "2026-12-29T21:31Z" },
  { day: "2026-12-30", nautical_dawn: "2026-12-30T21:31Z" }];
assert.equal(tonight(nights, at("2026-12-29T12:00:00Z")).day, "2026-12-29");
assert.equal(tonight(nights, at("2026-12-29T22:07:00Z")).day, "2026-12-30");
assert.equal(tonight(nights, at("2026-12-31T22:07:00Z")), null);
// No nautical dawn (a white night or a polar night): the night ends at the next local solar noon.
const white = [{ day: "a", nautical_dawn: null, local_noon_utc: "2026-06-21T10:00Z" },
  { day: "b", nautical_dawn: null, local_noon_utc: "2026-06-22T10:00Z" }];
assert.equal(tonight(white, at("2026-06-22T09:00:00Z")).day, "a");
assert.equal(tonight(white, at("2026-06-22T11:00:00Z")).day, "b");

// The forecast models and the ERA5 records differ by degrees, so the trends name no broken record, even from an
// older file that lists some.
const trend = trendText({ past_7_days: { days: 7, tmean_c: 15.1, tmean_anomaly_c: -1.6, above_record_high: ["2026-12-23"],
  below_record_low: ["2026-12-24"] } });
assert.ok(!/record (high|low)/.test(trend), trend);
assert.match(trend, /colder than normal/);
assert.match(trend, /differ/);

console.log("locdetail view-time checks: ok");
