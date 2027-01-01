"""Offline unit tests for Vis (Operational weather & illumination): astro, forecast scoring, doctrine registers,
contract v2 feed, and static site build."""
import json
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))

import astro  # noqa: E402
import archive  # noqa: E402
import build_site  # noqa: E402
import feed_v2  # noqa: E402
import forecast  # noqa: E402
import gefs  # noqa: E402
import climate  # noqa: E402
import history  # noqa: E402
import locations  # noqa: E402
import metar  # noqa: E402
import release_cache  # noqa: E402
import verify  # noqa: E402
import gfs  # noqa: E402
import wxmap  # noqa: E402
import wxobs  # noqa: E402
from tic_doctrine import contract, registers  # noqa: E402


def _synthetic_model(hours=72, members=4, gust=40.0, cloud=50.0, vis=10000.0, rain=0.0, temp=18.0, snow=0.0, cape=0.0):
    t0 = datetime(2026, 11, 1, 0, tzinfo=timezone.utc)
    times = [(t0.replace(day=1 + h // 24, hour=h % 24)).strftime("%Y-%m-%dT%H:%M") for h in range(hours)]
    hourly = {"time": times}
    for m in range(members):
        sfx = f"_member{m + 1:02d}"
        hourly["wind_gusts_10m" + sfx] = [gust] * hours
        hourly["cloud_cover_low" + sfx] = [cloud] * hours
        hourly["visibility" + sfx] = [vis] * hours
        hourly["precipitation" + sfx] = [rain] * hours
        hourly["temperature_2m" + sfx] = [temp] * hours
        hourly["snowfall" + sfx] = [snow] * hours
        hourly["cape" + sfx] = [cape] * hours
    return {"hourly": hourly}


class VisTests(unittest.TestCase):
    def test_doctrine_registers_pass(self):
        self.assertEqual(registers.check(ROOT / "doctrine"), [])

    def test_points_catalog_has_icao_stations_for_all_16_zones(self):
        zones = forecast.load_zones()
        self.assertEqual(len(zones), 16)
        for z in zones:
            self.assertRegex(z["icao"], r"^[A-Z]{4}$")
            self.assertTrue(z["countries"] and all(len(c) == 2 for c in z["countries"]))

    def test_duration_rule_filters_single_hour_spike_and_flags_sustained_hazard(self):
        # 1 hour of 75 km/h gusts does NOT trigger Amber (needs two consecutive 3-hourly model steps)
        m_spike = _synthetic_model(hours=24, members=4, gust=30.0)
        for m in range(1, 5):
            m_spike["hourly"][f"wind_gusts_10m_member{m:02d}"][5] = 75.0
        d_spike = forecast.score_zone_days([m_spike, m_spike], days=1)[0]
        self.assertEqual(d_spike["hazards"]["wind"]["amber_hits"], 0)
        self.assertEqual(d_spike["colour"], "green")

        # 3 interpolated hours around one step (05-07, one step at 06) is a single step: not Amber
        m_one = _synthetic_model(hours=24, members=4, gust=30.0)
        for m in range(1, 5):
            for h in (5, 6, 7):
                m_one["hourly"][f"wind_gusts_10m_member{m:02d}"][h] = 75.0
        self.assertEqual(forecast.score_zone_days([m_one, m_one], days=1)[0]["hazards"]["wind"]["amber_hits"], 0)

        # Steps 06 and 09 both over the line across all members: Amber
        m_sust = _synthetic_model(hours=24, members=4, gust=30.0)
        for m in range(1, 5):
            for h in (6, 7, 8, 9):
                m_sust["hourly"][f"wind_gusts_10m_member{m:02d}"][h] = 75.0
        d_sust = forecast.score_zone_days([m_sust, m_sust], days=1)[0]
        self.assertEqual(d_sust["hazards"]["wind"]["p_amber"], 1.0)
        self.assertEqual(d_sust["colour"], "amber")

    def test_feed_v2_and_site_build_pass_kit_linter(self):
        zones = forecast.load_zones()[:3]
        # Give zone 0 sustained strong wind (Amber) and zones 1-2 quiet weather (Green)
        m_amber = _synthetic_model(hours=72, members=4, gust=70.0, cloud=85.0)
        m_green = _synthetic_model(hours=72, members=4, gust=25.0, cloud=20.0)
        by_model = {
            "ncep_gefs025": [m_amber, m_green, m_green],
            "ecmwf_ifs025": [m_amber, m_green, m_green],
        }
        ok = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 120.0, "station_elevation_m": 127.0,
              "diff_m": -7.0, "ok": True}
        doc = forecast.build_forecast_doc(zones, by_model, days=3, generated_at="2026-10-31T18:00:00Z",
                                          grids=[ok, ok, ok])
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        self.assertEqual(fc["program"], "vis")
        self.assertEqual(len(fc["features"]), 4)  # 1 summary + 3 zone forecasts
        regs = registers.ids(ROOT / "doctrine")
        for f in fc["features"]:
            errs = [p for p in contract.check(f, regs) if p[1] == "error"]
            self.assertEqual(errs, [], f["properties"]["id"])
        z0 = fc["features"][1]["properties"]
        self.assertEqual((z0["kind"], z0["tier"], z0["confidence"]), ("forecast", "warning", "moderate"))
        # Contract 2.1: the subject carries no date, so the same zone on another day is the same subject.
        self.assertEqual((fc["contract_rev"], fc["kit"]), ("2.2", feed_v2.KIT_VERSION))
        self.assertEqual(z0["subject_id"], f"vis:zone:{zones[0]['id']}")
        self.assertNotIn("2026", z0["subject_id"])
        self.assertEqual(fc["features"][0]["properties"]["subject_id"], "vis:summary:daily")
        for f in fc["features"]:
            self.assertTrue(f["properties"]["event_start"].endswith("Z"))
        self.assertLessEqual(z0["event_start"], z0["event_end"])
        self.assertEqual(set(fc["health"]), {"open-meteo-gefs", "open-meteo-ecmwf", "noaa-gefs-aws", "astro-meeus"})
        self.assertEqual(fc["health"]["noaa-gefs-aws"]["state"], "stale")   # this doc read no ceiling
        self.assertIn("UKBB", z0["resolution"]["rule"])

        files = build_site.build(doc)
        self.assertIn("index.html", files)
        self.assertIn("Vis", files["index.html"])

    def test_models_weigh_equally_and_warnings_need_two_models_and_a_checked_cell(self):
        # GEFS 4 of 4 members over the wind line, ECMWF 0 of 8: equal weight gives 50%, not 4 of 12.
        gefs = _synthetic_model(hours=72, members=4, gust=70.0)
        ecmwf = _synthetic_model(hours=72, members=8, gust=20.0)
        d = forecast.score_zone_days([gefs, ecmwf], days=1, model_ids=["ncep_gefs025", "ecmwf_ifs025"])[0]
        w = d["hazards"]["wind"]
        self.assertEqual(w["p_amber"], 0.5)
        self.assertEqual(w["by_model"]["ncep_gefs025"]["amber_hits"], 4)
        self.assertEqual(w["by_model"]["ecmwf_ifs025"]["members"], 8)

        zones = forecast.load_zones()[:1]
        both = {"ncep_gefs025": [gefs], "ecmwf_ifs025": [_synthetic_model(hours=72, members=8, gust=70.0)]}
        off = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 936.0, "station_elevation_m": 57.0,
               "diff_m": 879.0, "ok": False}
        p = feed_v2.build_feed(forecast.build_forecast_doc(zones, both, days=3, generated_at="2026-10-31T18:00:00Z",
                                                             grids=[off]))["features"][1]["properties"]
        self.assertEqual(p["tier"], "routine")
        self.assertIn("grid cell sits 879 m above the station", p["summary"])
        self.assertIn("GEFS 4 of 4, ECMWF 8 of 8, weighted equally", p["summary"])
        p = feed_v2.build_feed(forecast.build_forecast_doc(zones, both, days=3, generated_at="2026-10-31T18:00:00Z"))[
            "features"][1]["properties"]
        self.assertIn("could not be checked", p["summary"])   # no grid record: no warning

    def test_grid_check_compares_cell_and_station_elevation(self):
        class R:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(self.body).encode()
        zones = [{"lat": 10.601, "lon": -66.991, "icao": "SVMI"}, {"lat": 50.345, "lon": 30.895, "icao": "UKBB"}]
        answers = [{"latitude": 10.5, "longitude": -67.0}, {"latitude": 50.25, "longitude": 31.0}]
        seen = []
        def opener(req, timeout=None):
            seen.append(req.full_url)
            return R({"elevation": [57.0, 127.0, 936.0, 120.0]})
        g = forecast.grid_check(zones, answers, opener=opener)
        self.assertEqual((g[0]["diff_m"], g[0]["ok"]), (879.0, False))
        self.assertEqual((g[1]["diff_m"], g[1]["ok"]), (-7.0, True))
        self.assertEqual(len(seen), 1)

    def test_low_cloud_cover_shows_at_most_yellow(self):
        m = _synthetic_model(hours=24, members=4, cloud=100.0)
        d = forecast.score_zone_days([m, m], days=1)[0]
        self.assertEqual(d["hazards"]["lowcloud"]["p_red"], 1.0)
        self.assertEqual(d["hazards"]["lowcloud"]["colour"], "yellow")
        self.assertEqual(d["colour"], "yellow")
        # Another hazard can still make the day Red
        m["hourly"] = {k: ([95.0] * 24 if k.startswith("wind_gusts_10m") else v) for k, v in m["hourly"].items()}
        self.assertEqual(forecast.score_zone_days([m, m], days=1)[0]["colour"], "red")

    def test_alternates_are_forecast_as_their_own_rows(self):
        zones = forecast.load_zones()
        rows = forecast.expand_points(zones)
        self.assertEqual(len(rows), len(zones) + sum(len(z.get("alternates", [])) for z in zones))
        self.assertEqual(len(rows), 31)
        self.assertEqual(len({r["id"] for r in rows}), len(rows))
        zone_ids = {z["id"] for z in zones}
        for r in rows:
            self.assertIn(r["zone_id"], zone_ids)
            self.assertIn(r["role"], ("reference", "alternate"))
            self.assertRegex(r["icao"], r"^[A-Z]{4}$")
            self.assertTrue(r["countries"] and all(len(c) == 2 for c in r["countries"]))
            self.assertNotIn("alternates", r)
        odesa = next(r for r in rows if r["icao"] == "UKOO")
        self.assertEqual((odesa["id"], odesa["role"], odesa["countries"]), ("01_Ukraine_Conflict-UKOO", "alternate", ["UA"]))

    def test_every_point_names_its_time_zone(self):
        # Dusk and dawn are shown in the point's own clock, so every row needs a real IANA zone.
        try:
            from zoneinfo import ZoneInfo
        except ImportError:  # pragma: no cover
            ZoneInfo = None
        rows = forecast.expand_points(forecast.load_zones())
        for r in rows:
            self.assertRegex(r.get("tz") or "", r"^[A-Z][A-Za-z_]+/[A-Za-z_]+$", r["icao"])
            if ZoneInfo:
                ZoneInfo(r["tz"])
        self.assertEqual(next(r for r in rows if r["icao"] == "UKOO")["tz"], "Europe/Kyiv")
        m = _synthetic_model(hours=24, members=2, gust=10.0)
        doc = forecast.build_forecast_doc(rows[:2], {"ncep_gefs025": [m, m]}, days=1,
                                          generated_at="2026-10-31T18:00:00Z")
        self.assertEqual([z["tz"] for z in doc["zones"]], ["Europe/Kyiv", "Europe/Kyiv"])

    def test_feed_counts_zones_not_points(self):
        rows = forecast.expand_points(forecast.load_zones()[:1])  # Kyiv Boryspil and Odesa
        m_amber = _synthetic_model(hours=72, members=4, gust=70.0)
        by_model = {"ncep_gefs025": [m_amber, m_amber], "ecmwf_ifs025": [m_amber, m_amber]}
        doc = forecast.build_forecast_doc(rows, by_model, days=3, generated_at="2026-10-31T18:00:00Z")
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        head = fc["features"][0]["properties"]
        self.assertIn("1 of 1 conflict zones", head["title"])
        self.assertIn("2 forecast points", head["title"])
        ids = [f["properties"]["id"] for f in fc["features"]]
        self.assertEqual(len(set(ids)), len(ids))
        alt = fc["features"][2]["properties"]
        self.assertIn("alternate point", alt["title"])
        self.assertEqual(alt["measures"]["watchfloor_zone"], "01_Ukraine_Conflict")
        self.assertIn("AGPL-3.0", fc["licence"])

    def test_low_cloud_resolution_rule_uses_metar_cloud_layers(self):
        h = next(h for h in forecast.HAZARDS if h["id"] == "lowcloud")
        self.assertIn("BKN or OVC", feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", h, "amber", "2026-11-09"))
        self.assertIn("(OVC)", feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", h, "red", "2026-11-09"))

    def test_items_stay_valid_for_their_window_and_resolve_on_the_driving_day(self):
        # Amber wind on every day: the driving day is day 0, so the old valid_until (end of the driving day) would
        # have expired the item two days before its window ended.
        zones = forecast.load_zones()[:2]
        m = _synthetic_model(hours=72, members=4, gust=70.0)
        ok = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 120.0, "station_elevation_m": 127.0,
              "diff_m": -7.0, "ok": True}
        doc = forecast.build_forecast_doc(zones, {"ncep_gefs025": [m, m], "ecmwf_ifs025": [m, m]}, days=3,
                                          generated_at="2026-10-31T18:00:00Z", grids=[ok, ok])
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        items = [f["properties"] for f in fc["features"] if f["properties"]["kind"] == "forecast"]
        self.assertEqual(len(items), 2)
        for p in items:
            day = p["measures"]["driver_day"]
            self.assertEqual(p["valid_until"], p["event_end"])
            self.assertEqual(p["event_end"], f"{doc['zones'][0]['days'][2]['day']}T23:59:59Z")
            self.assertEqual(day, doc["zones"][0]["days"][0]["day"])
            self.assertEqual(p["resolution"]["known_at"], f"{day}T23:59:59Z")
            self.assertLess(p["resolution"]["known_at"], p["valid_until"])
            self.assertIn(f"on {day}", p["title"])

    def test_resolution_rule_states_the_persistence_verify_scores(self):
        for h in forecast.HAZARDS:
            for lvl in ("amber", "red"):
                rule = feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", h, lvl, "2026-11-28")
                self.assertNotIn("hours", rule, (h["id"], rule))
                if h.get("min_steps") == 2:
                    self.assertIn("on two consecutive 3-hourly steps (00, 03 ... 21 UTC), the first of them on "
                                  "2026-11-28 UTC", rule)
                if h["id"] in verify.SCORED:
                    self.assertIn(f"within {verify.NEAR_MIN} minutes", rule)
                    self.assertIn("otherwise unresolved", rule)
                else:
                    self.assertIn("Vis does not score this from METARs", rule)
        # verify scores the same step count the rule states (thunderstorms need one step and any report).
        self.assertTrue(all(h.get("min_steps") == 2 for h in forecast.HAZARDS
                            if h["id"] in verify.SCORED and h["id"] != "tstorm"))
        wind = next(h for h in forecast.HAZARDS if h["id"] == "wind")
        self.assertIn("a mean wind or gust >= 65 km/h (about 35 kt)",
                      feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", wind, "amber", "2026-11-28"))
        # Day 0 opens at the build hour: the rule counts only the steps from there, as verify does.
        rule = feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", wind, "amber", "2026-11-27", "2026-11-27T03:00Z")
        self.assertIn("the first of them from 03:00 on 2026-11-27 UTC", rule)
        self.assertEqual(verify.steps_for("2026-11-27", "2026-11-27T03:00Z")[0].hour, 3)
        # A forecast file from before runs carried across 00 UTC keeps the rule it was scored by.
        self.assertIn("steps (00, 03 ... 21 UTC) on 2026-11-28 UTC",
                      feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", wind, "amber", "2026-11-28", carry=False))
        ceiling = next(h for h in forecast.HAZARDS if h["id"] == "ceiling")
        self.assertIn("at or below 305 m (1,000 ft or lower in the report's 100 ft steps) above the aerodrome",
                      feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", ceiling, "amber", "2026-11-28"))
        # 500 ft is 152.4 m, over the 152 m line, so the Red rule names 400 ft as verify scores it.
        self.assertIn("at or below 152 m (400 ft or lower",
                      feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", ceiling, "red", "2026-11-28"))
        self.assertGreater(verify.ceiling_m({"raw": "METAR UKBB 280600Z 00000KT 9999 OVC005 01/01 Q1000"}), 152.0)
        self.assertLessEqual(verify.ceiling_m({"raw": "METAR UKBB 280600Z 00000KT 9999 OVC004 01/01 Q1000"}), 152.0)
        self.assertLessEqual(verify.ceiling_m({"raw": "METAR UKBB 280600Z 00000KT 9999 OVC010 01/01 Q1000"}), 305.0)

    def test_fetch_waits_and_retries_when_open_meteo_refuses(self):
        import io
        import urllib.error
        calls, waits = [], []

        def fake_urlopen(req, timeout=60):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"{}"))
            return io.BytesIO(b'[{"hourly": {"time": []}}]')

        real = forecast.urllib.request.urlopen
        forecast.urllib.request.urlopen = fake_urlopen
        try:
            out = forecast.fetch_model([{"lat": 1.0, "lon": 2.0}], "ecmwf_ifs025", 7, wait=waits.append)
        finally:
            forecast.urllib.request.urlopen = real
        self.assertEqual((len(calls), waits, out), (2, [65], [{"hourly": {"time": []}}]))

    def _fetch_with(self, failures):
        """fetch_model against a fake urlopen that raises each of `failures` in turn, then answers."""
        import io
        calls, waits = [], []

        def fake_urlopen(req, timeout=60):
            calls.append(req.full_url)
            if len(calls) <= len(failures):
                raise failures[len(calls) - 1]
            return io.BytesIO(b'[{"hourly": {"time": []}}]')

        real = forecast.urllib.request.urlopen
        forecast.urllib.request.urlopen = fake_urlopen
        try:
            out = forecast.fetch_model([{"lat": 1.0, "lon": 2.0}], "ecmwf_ifs025", 7, wait=waits.append)
        finally:
            forecast.urllib.request.urlopen = real
        return len(calls), waits, out

    def test_fetch_retries_a_network_failure_or_timeout(self):
        import urllib.error
        got = self._fetch_with([urllib.error.URLError(TimeoutError("_ssl.c:983: The handshake operation timed out")),
                                TimeoutError("The read operation timed out")])
        self.assertEqual(got, (3, [65, 65], [{"hourly": {"time": []}}]))

    def test_fetch_gives_up_after_three_network_failures(self):
        import urllib.error
        with self.assertRaises(urllib.error.URLError):
            self._fetch_with([urllib.error.URLError("down")] * 3)

    def test_fetch_raises_other_http_errors_at_once(self):
        import io
        import urllib.error
        err = urllib.error.HTTPError("u", 500, "Server Error", {}, io.BytesIO(b"{}"))
        with self.assertRaises(urllib.error.HTTPError):
            self._fetch_with([err])

    def test_stale_model_run_is_judged_from_open_meteo_metadata(self):
        import io
        now = datetime(2026, 11, 16, 6, 0, tzinfo=timezone.utc)

        def opener_for(init_ts):
            def fake(req, timeout=30):
                self.assertIn("ecmwf_ifs025_ensemble/static/meta.json", req.full_url)
                return io.BytesIO(json.dumps({"last_run_initialisation_time": init_ts,
                                              "last_run_availability_time": init_ts + 9 * 3600}).encode())
            return fake

        old = int(datetime(2026, 11, 13, 12, tzinfo=timezone.utc).timestamp())  # 66 h before `now`
        r = forecast.model_run("ecmwf_ifs025", now, opener_for(old))
        self.assertEqual((r["state"], r["age_hours"], r["run_time"]), ("stale", 66.0, "2026-11-13T12:00:00Z"))
        fresh = int(datetime(2026, 11, 15, 18, tzinfo=timezone.utc).timestamp())
        self.assertEqual(forecast.model_run("ecmwf_ifs025", now, opener_for(fresh))["state"], "used")

        def broken(req, timeout=30):
            raise OSError("down")
        self.assertEqual(forecast.model_run("ecmwf_ifs025", now, broken)["state"], "unknown")

    def test_left_out_model_is_named_and_not_cited(self):
        zones = forecast.load_zones()[:1]
        m = _synthetic_model(hours=72, members=4, gust=70.0)
        runs = {"ncep_gefs025": {"run_time": "2026-10-31T12:00:00Z", "age_hours": 6.0, "state": "used"},
                "ecmwf_ifs025": {"run_time": "2026-10-29T12:00:00Z", "age_hours": 54.0, "state": "stale"}}
        doc = forecast.build_forecast_doc(zones, {"ncep_gefs025": [m]}, days=3,
                                          generated_at="2026-10-31T18:00:00Z", runs=runs)
        self.assertEqual(doc["members_used"], 31)
        self.assertEqual([x["used"] for x in doc["models"]], [True, False])
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        head = fc["features"][0]["properties"]
        self.assertIn("31-member GEFS ensemble; ecmwf_ifs025 left out", head["title"])
        self.assertNotIn("open-meteo-ecmwf", [s["id"] for s in head["sources"]])
        self.assertIn("ecmwf_ifs025", [r["id"] for r in head["measures"]["model_runs"]])

    def test_first_day_counts_only_hours_still_ahead(self):
        # Gusts of 70 km/h for the first 12 hours of 1 Nov only. Issued at 18:00 UTC that day, those hours are past.
        m = _synthetic_model(hours=72, members=4, gust=25.0)
        for k in m["hourly"]:
            if k.startswith("wind_gusts_10m"):
                m["hourly"][k] = [70.0] * 12 + [25.0] * 60
        before = forecast.score_zone_days([m, m], days=3)[0]
        self.assertEqual(before["colour"], "amber")
        now = datetime(2026, 11, 1, 18, 20, tzinfo=timezone.utc)
        after = forecast.score_zone_days([m, m], days=3, now=now)
        self.assertEqual((after[0]["day"], after[0]["from"], after[0]["hours"]), ("2026-11-01", "2026-11-01T18:00Z", 6))
        self.assertEqual(after[0]["colour"], "green")
        self.assertEqual((after[1]["hours"], len(after)), (24, 3))

    @staticmethod
    def _gusts(model, hours, value=70.0):
        for k in model["hourly"]:
            if k.startswith("wind_gusts_10m"):
                for h in hours:
                    model["hourly"][k][h] = value
        return model

    def test_evening_build_today_shows_a_hazard_and_runs_cross_00z(self):
        # A gale on every member at every hour. The 20:25 UTC build has one model step left in the day (21Z). The
        # run finishes on the next day's 00Z step, so today is Red; it used to read Green at 0%.
        gale = _synthetic_model(hours=72, members=4, gust=120.0)
        evening = datetime(2026, 11, 1, 20, 25, tzinfo=timezone.utc)
        d0 = forecast.score_zone_days([gale, gale], days=3, now=evening)[0]
        self.assertEqual((d0["from"], d0["hours"], d0["colour"]), ("2026-11-01T20:00Z", 4, "red"))
        self.assertEqual(d0["hazards"]["wind"]["p_red"], 1.0)
        # 21Z and the next day's 00Z only: the run counts for the day its first step falls in, and only there.
        m = self._gusts(_synthetic_model(hours=72, members=4, gust=25.0), (21, 24))
        self.assertEqual([d["hazards"]["wind"]["amber_hits"] for d in forecast.score_zone_days([m, m], days=3)],
                         [8, 0, 0])
        self.assertEqual(forecast.score_zone_days([m, m], days=3, now=evening)[0]["colour"], "amber")
        # The last day of the data has no later step to finish on: 21Z alone is one step, and nothing past the end
        # of the data is read.
        last = self._gusts(_synthetic_model(hours=24, members=4, gust=25.0), (21,))
        self.assertEqual(forecast.score_zone_days([last, last], days=1)[0]["hazards"]["wind"]["amber_hits"], 0)
        self.assertTrue(forecast.build_forecast_doc(forecast.load_zones()[:1], {"ncep_gefs025": [gale]}, days=3,
                                                    generated_at="2026-11-01T20:25:00Z")["carry_across_00z"])

    def test_a_first_day_too_short_to_judge_is_grey_never_green(self):
        # 22:10 UTC: no model step is left in the day, so nothing can be judged. Grey, with no hazards; not Green.
        gale = _synthetic_model(hours=72, members=4, gust=120.0)
        days = forecast.score_zone_days([gale, gale], days=3, now=datetime(2026, 11, 1, 22, 10, tzinfo=timezone.utc))
        self.assertEqual((days[0]["hours"], days[0]["colour"], days[0].get("short"), days[0]["hazards"]),
                         (2, "none", True, {}))
        self.assertEqual((days[1]["colour"], days[1].get("short")), ("red", None))
        self.assertEqual(verify.steps_for("2026-11-01", days[0]["from"]), [])
        # The feed forecasts the point from the days that can be judged, and the page says why today is grey.
        doc = forecast.build_forecast_doc(forecast.load_zones()[:1], {"ncep_gefs025": [gale], "ecmwf_ifs025": [gale]},
                                          days=3, generated_at="2026-11-01T22:10:00Z")
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        item = [f["properties"] for f in fc["features"] if f["properties"]["kind"] == "forecast"][0]
        self.assertEqual((item["measures"]["stoplight_72h"], item["measures"]["driver_day"]), ("red", "2026-11-02"))
        self.assertIn("if (d.short) return", build_site.VIS_JS)
        self.assertLess(build_site.VIS_JS.index("if (d.short) return"), build_site.VIS_JS.index("NO DATA"))
        self.assertIn("TOO SHORT", build_site.VIS_JS)

    def test_feed_window_is_72_hours_from_the_first_scored_hour(self):
        zones = forecast.load_zones()[:1]
        ok = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 120.0, "station_elevation_m": 127.0,
              "diff_m": -7.0, "ok": True}
        gen = "2026-11-01T08:25:00Z"

        def doc(model, at=gen):
            return forecast.build_forecast_doc(zones, {"ncep_gefs025": [model], "ecmwf_ifs025": [model]}, days=7,
                                               generated_at=at, grids=[ok])

        def item(d):
            fc = feed_v2.build_feed(d)
            self.assertEqual(fc["dropped"], [])
            return [f["properties"] for f in fc["features"] if f["properties"]["kind"] == "forecast"][0]

        calm = _synthetic_model(hours=168, members=4, gust=25.0)
        d = doc(calm)
        end = d["zones"][0]["window_end"]
        self.assertEqual((end["day"], end["from"], end["until"], end["hours"]),
                         ("2026-11-04", "2026-11-04T00:00Z", "2026-11-04T08:00Z", 8))
        p = item(d)
        # Three day rows from 08:00 are 64 hours; with the fourth day's first 8 hours the window is the 72 it names.
        self.assertEqual((p["event_start"], p["event_end"]), ("2026-11-01T08:00:00Z", "2026-11-04T07:59:59Z"))
        self.assertEqual(p["valid_until"], p["event_end"])
        self.assertEqual(p["method_version"], "vis-ensemble-1.4")
        # A gale on the fourth day's 03Z and 06Z steps is inside the window and drives the item.
        p = item(doc(self._gusts(_synthetic_model(hours=168, members=4, gust=25.0), (75, 78))))
        self.assertEqual((p["measures"]["stoplight_72h"], p["measures"]["driver_day"], p["measures"]["driver_day_until"],
                          p["tier"]), ("amber", "2026-11-04", "2026-11-04T08:00Z", "warning"))
        self.assertIn("the first of them before 08:00 on 2026-11-04 UTC", p["resolution"]["rule"])
        self.assertEqual(p["resolution"]["known_at"], "2026-11-04T09:00:00Z")   # the step that can finish a 06Z run
        self.assertLessEqual(p["resolution"]["known_at"], p["resolution"]["resolve_by"])
        # A run that begins inside the window (06Z) and finishes just after it (09Z) counts.
        p = item(doc(self._gusts(_synthetic_model(hours=168, members=4, gust=25.0), (78, 81))))
        self.assertEqual(p["measures"]["stoplight_72h"], "amber")
        # One that begins after the 72 hours (12Z and 15Z) is outside the window, though its day row shows it.
        late = doc(self._gusts(_synthetic_model(hours=168, members=4, gust=25.0), (84, 87)))
        self.assertEqual(late["zones"][0]["days"][3]["colour"], "amber")
        self.assertEqual(item(late)["measures"]["stoplight_72h"], "green")
        # A build in the first hour of the UTC day: three whole days are the 72 hours, and nothing is added.
        whole = doc(calm, "2026-11-01T00:10:00Z")
        self.assertIsNone(whole["zones"][0]["window_end"])
        self.assertEqual(item(whole)["event_end"], "2026-11-03T23:59:59Z")

    def test_confidence_counts_only_models_that_supply_the_hazard(self):
        # Visibility below 1 km in every member of one model, while the other model has no visibility series.
        zones = forecast.load_zones()[:1]
        gefs = _synthetic_model(hours=72, members=4, vis=500.0)
        ecmwf = _synthetic_model(hours=72, members=4)
        ecmwf["hourly"] = {k: v for k, v in ecmwf["hourly"].items() if not k.startswith("visibility")}
        doc = forecast.build_forecast_doc(zones, {"ncep_gefs025": [gefs], "ecmwf_ifs025": [ecmwf]}, days=3,
                                          generated_at="2026-10-31T18:00:00Z")
        self.assertEqual(doc["zones"][0]["days"][0]["hazards"]["vis"]["models"], 1)
        z0 = feed_v2.build_feed(doc)["features"][1]["properties"]
        self.assertEqual((z0["measures"]["driver_hazard"], z0["measures"]["models_for_hazard"]), ("vis", 1))

    def _two_models(self, gefs_hits, ecmwf_hits):
        """The feed item of a point where these numbers of GEFS (31) and ECMWF (51) members reach storm conditions."""
        def model(members, hits):
            m = _synthetic_model(hours=72, members=members, gust=20.0, cloud=0.0, rain=0.9, cape=0.0)
            for k in range(1, hits + 1):
                m["hourly"][f"cape_member{k:02d}"] = [1500.0] * 72
                m["hourly"][f"precipitation_member{k:02d}"] = [1.0] * 72
            return m
        zones = forecast.load_zones()[:1]
        doc = forecast.build_forecast_doc(zones, {"ncep_gefs025": [model(31, gefs_hits)],
                                                  "ecmwf_ifs025": [model(51, ecmwf_hits)]}, days=3,
                                          generated_at="2026-10-31T18:00:00Z")
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        self.assertEqual([e for e in contract.check(fc["features"][1], registers.ids(ROOT / "doctrine"))
                          if e[1] == "error"], [])
        return fc["features"][1]["properties"]

    def test_models_more_than_35_points_apart_contradict_each_other(self):
        # The shares of the forecast for Goma on 3 Jan 2027: GEFS 65%, ECMWF 18%.
        apart = self._two_models(20, 9)
        self.assertEqual(apart["measures"]["driver_hazard"], "tstorm")
        self.assertEqual(apart["measures"]["model_spread_pts"], 46.9)
        self.assertEqual((apart["confidence_basis"]["factors"]["contradicted"], apart["confidence"]), (True, "low"))
        self.assertIn("GEFS 65% and ECMWF 18%", apart["alternatives"][1]["hypothesis"])
        self.assertIn("47 percentage points apart", apart["summary"])
        close = self._two_models(20, 20)   # 65% and 39%
        self.assertEqual(close["measures"]["model_spread_pts"], 25.3)
        self.assertEqual((close["confidence_basis"]["factors"]["contradicted"], close["confidence"]), (False, "moderate"))
        self.assertNotIn("percentage points apart", close["summary"])
        self.assertNotEqual(apart["alternatives"], close["alternatives"])
        # Exactly 35 points is not above the line (0.65 - 0.30 is 0.35000000000000003 in floating point).
        exact = {"by_model": {"a": {"members": 20, "amber_hits": 13}, "b": {"members": 20, "amber_hits": 6}}}
        self.assertEqual(feed_v2.model_spread(exact, "amber"), 35.0)

    def test_alternatives_name_the_opposite_outcome_and_the_right_side_of_the_line(self):
        hz = {h["id"]: h for h in forecast.HAZARDS}
        one = {"by_model": {"ncep_gefs025": {"members": 31, "amber_hits": 26, "red_hits": 0}}}
        low = feed_v2.alternatives(hz["ceiling"], "amber", one, 0.84, "UKOO", "2027-01-02")
        self.assertIn("does not reach the amber threshold", low[0]["hypothesis"])
        self.assertIn("a 16% chance", low[0]["hypothesis"])
        self.assertIn("METARs at UKOO do not report a ceiling", low[0]["tell_apart"])
        self.assertIn("on two consecutive 3-hourly steps on 2027-01-02 UTC", low[0]["tell_apart"])
        self.assertIn("GEFS is wrong", low[1]["hypothesis"])
        # Low cloud cover is not scored, so its item points to no score.
        self.assertNotIn("skill", feed_v2.alternatives(hz["lowcloud"], "amber", one, 0.84, "UKOO", "2027-01-02")[1]["tell_apart"])
        quiet = feed_v2.alternatives(hz["wind"], "amber", one, 0.01, "UKOO", "2027-01-02")
        self.assertIn("Strong wind reaches the amber threshold", quiet[0]["hypothesis"])
        self.assertIn("a 1% chance", quiet[0]["hypothesis"])
        self.assertIsNone(feed_v2.model_spread(one, "amber"))
        self.assertEqual([feed_v2.alternatives_rejected(*a) for a in ((0.84, None), (0.99, None), (0.5, 10.0), (0.99, 10.0), (0.4, 47.0))],
                         [0, 1, 1, 2, 0])
        self.assertEqual((feed_v2.assumption_status("vis"), feed_v2.assumption_status("wind")), ("strained", "untested"))

    def test_a_model_without_paired_values_is_left_out_and_never_a_zero(self):
        # GEFS has storms in every member; ECMWF sends CAPE and no precipitation for the day.
        gefs = _synthetic_model(hours=24, members=4, cape=1500.0, rain=1.0)
        ecmwf = _synthetic_model(hours=24, members=8, cape=1500.0, rain=1.0)
        for m in range(1, 9):
            ecmwf["hourly"][f"precipitation_member{m:02d}"] = [None] * 23 + [1.0]   # one hour, so the series exists
            ecmwf["hourly"][f"cape_member{m:02d}"] = [1500.0] * 23 + [None]
        day = forecast.score_zone_days([gefs, ecmwf], days=1, model_ids=["ncep_gefs025", "ecmwf_ifs025"])[0]
        ts = day["hazards"]["tstorm"]
        self.assertEqual((ts["p_amber"], ts["members"], ts["models"], list(ts["by_model"])), (1.0, 4, 1, ["ncep_gefs025"]))
        self.assertEqual(day["hazards"]["wind"]["models"], 2)
        # A model whose series ends before the day supplies nothing for it, so it is not a second line of evidence.
        short = _synthetic_model(hours=48, members=4, gust=70.0)
        for m in range(1, 5):
            short["hourly"][f"wind_gusts_10m_member{m:02d}"][24:] = [None] * 24
        days = forecast.score_zone_days([_synthetic_model(hours=48, members=4, gust=70.0), short], days=2)
        self.assertEqual([d["hazards"]["wind"]["models"] for d in days], [2, 1])

    def test_page_carries_the_house_layer(self):
        html = build_site.INDEX_HTML
        for needle in ('id="about"', 'id="sources"', "https://github.com/metacog-osint/vis", "GNU AGPL-3.0",
                       "Not an official forecast", 'id="vis-stale"', 'id="vis-asof"', 'data-current="vis"'):
            self.assertIn(needle, html)
        self.assertNotIn("in <b>Verdict</b>", html)  # scoring against METARs is not built yet

    def test_tonight_is_never_a_night_that_has_ended(self):
        points = forecast.expand_points(forecast.load_zones())
        z = [next(p for p in points if p["icao"] == i) for i in ("RCTP", "UKBB")]
        m = [_synthetic_model(hours=96) for _ in z]
        for x in m:
            x["hourly"]["time"] = [(datetime(2026, 12, 29) + timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(96)]
        doc = forecast.build_forecast_doc(z, {"ncep_gefs025": m, "ecmwf_ifs025": m}, days=3,
                                          generated_at="2026-12-29T22:07:41Z")
        taipei, kyiv = doc["zones"]
        self.assertLess(taipei["days"][0]["night"]["nautical_dawn"], doc["generated_at"])   # that night is over
        items = {f["properties"]["measures"]["icao"]: f["properties"] for f in feed_v2.build_feed(doc)["features"][1:]}
        for icao, zone, i, day in (("RCTP", taipei, 1, "2026-12-30"), ("UKBB", kyiv, 0, "2026-12-29")):
            got, night = items[icao]["measures"], zone["days"][i]["night"]
            self.assertEqual((got["night_date"], got["dark_low_light_min"], got["moon_lit"]),
                             (day, night["dark_low_light_min"], night["moon_lit"]), icao)
            self.assertIn(f"tonight {night['dark_low_light_min'] / 60:.1f} h low-light dark", items[icao]["title"])
            self.assertEqual((got["sun_date"], got["sunrise"]), ("2026-12-30", zone["days"][1]["sun"]["sunrise"]), icao)
        self.assertAlmostEqual(items["RCTP"]["measures"]["dark_low_light_min"], 350, delta=5)
        # A feed stands for about 12 hours. The morning build runs minutes before nautical dawn in Caracas, so it names
        # the coming night; two hours after midnight there, the night under way.
        caracas = [next(p for p in points if p["icao"] == "SVMI")]
        for built, want in (("2026-12-29T09:53:11Z", "2026-12-29"), ("2026-12-29T06:00:00Z", "2026-12-28")):
            d = forecast.build_forecast_doc(caracas, {"ncep_gefs025": m[:1], "ecmwf_ifs025": m[:1]}, days=3, generated_at=built)
            got = feed_v2.build_feed(d)["features"][1]["properties"]["measures"]
            self.assertEqual(got["night_date"], want, built)
        # The night before the first UTC day is kept, because it is still under way in the Americas as that day begins.
        self.assertEqual(taipei["night_before"]["day"], "2026-12-28")

    def test_a_night_without_nautical_dawn_ends_in_the_morning(self):
        z = next(p for p in forecast.expand_points(forecast.load_zones()) if p["icao"] == "UMKK")
        rows = [{"night": astro.night(z["lat"], z["lon"], datetime(2026, 6, d, tzinfo=timezone.utc))} for d in (20, 21)]
        self.assertIsNone(rows[0]["night"]["nautical_dawn"])
        for hour, minute, want in ((0, 30, "2026-06-20"), (1, 30, "2026-06-21")):   # civil dawn is 01:01 UTC
            now = datetime(2026, 6, 21, hour, minute, tzinfo=timezone.utc)
            self.assertEqual(astro.tonight({"days": rows}, now)["day"], want)

    def test_the_table_picks_tonight_by_the_readers_clock(self):
        src = (ROOT / "tools" / "build_site.py").read_text(encoding="utf-8")
        self.assertIn("nightCell(tonight([z.night_before, ...(z.days || []).map((d) => d.night)]), z.tz)", src)
        self.assertNotIn("days?.[0]?.night", src)

    def test_the_table_says_when_no_night_is_current(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        cell = re.search(r"^function nightCell.*?^}$", build_site.VIS_JS, re.S | re.M).group(0)
        r = subprocess.run([node, "-e", cell + "\nconsole.log(nightCell(null, 'UTC'))"], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("No current night in this forecast", r.stdout)
        self.assertNotIn("0% lit", r.stdout)

    def test_the_visibility_note_matches_the_limits_and_makes_no_undated_score_claim(self):
        h = next(h for h in forecast.HAZARDS if h["id"] == "vis")
        self.assertNotIn("<", h["why"])                        # a value equal to the limit counts
        self.assertTrue(forecast.hit(h["amber"], h["amber"], h["dir"]) and forecast.hit(h["red"], h["red"], h["dir"]))
        self.assertIn("at or below 3,000 m (amber) or 1,000 m (red)", h["why"])
        self.assertNotIn("currently", h["why"])                # the text is fixed and the scores move with each build

    def test_astro_night_returns_twilight_and_dark_minutes(self):
        n = astro.night(50.345, 30.895, datetime(2026, 11, 1, tzinfo=timezone.utc))
        self.assertIn("civil_dusk", n)
        self.assertIn("civil_dawn", n)
        self.assertTrue(0.0 <= n["moon_lit"] <= 1.0)
        self.assertTrue(0 <= n["dark_low_light_min"] <= n["dark_min"])


class ModelSpreadTests(unittest.TestCase):
    """each model's 10th, 50th and 90th percentile every 3 hours, kept apart, for the pop-up."""

    def _model(self, temps, rain=0.0, hours=24):
        m = _synthetic_model(hours=hours, members=len(temps), rain=rain)
        for k, t in enumerate(temps):
            m["hourly"][f"temperature_2m_member{k + 1:02d}"] = [t] * hours
        return m

    def test_quantiles_on_model_steps_from_the_current_hour(self):
        m = self._model([0.0, 10.0, 20.0, 30.0, 40.0])
        now = datetime(2026, 11, 1, 4, 20, tzinfo=timezone.utc)
        s = forecast.spread_series(m, now, "temperature_2m", "step")
        self.assertEqual(s["time"][:2], ["2026-11-01T06:00Z", "2026-11-01T09:00Z"])
        self.assertEqual(len(s["time"]), 6)          # 06, 09, ... 21Z
        self.assertEqual((s["p10"][0], s["p50"][0], s["p90"][0]), (4.0, 20.0, 36.0))
        self.assertEqual(s["n"][0], 5)

    def test_precipitation_is_the_three_hour_total_ending_at_the_step(self):
        m = self._model([1.0], rain=0.5)
        s = forecast.spread_series(m, datetime(2026, 11, 1, 0, tzinfo=timezone.utc), "precipitation", "sum3")
        self.assertIsNone(s["p50"][0])               # 00Z has no three hours before it in the file
        self.assertEqual(s["p50"][1], 1.5)

    def test_models_doc_keeps_models_apart_and_leaves_out_missing_ones(self):
        zones = forecast.expand_points(forecast.load_zones())[:2]
        gefs, ecmwf = self._model([1.0, 2.0, 3.0]), self._model([11.0, 12.0])
        doc = forecast.build_models_doc(zones, {"ncep_gefs025": [gefs, gefs], "ecmwf_ifs025": [ecmwf, ecmwf]},
                                        "2026-11-01T00:00:00Z")
        p = doc["points"][zones[0]["id"]]
        self.assertEqual(set(p), {"ncep_gefs025", "ecmwf_ifs025"})
        self.assertEqual(p["ncep_gefs025"]["temperature_2m"]["p50"][0], 2.0)
        self.assertEqual(p["ecmwf_ifs025"]["temperature_2m"]["p50"][0], 11.5)
        one = forecast.build_models_doc(zones, {"ncep_gefs025": [gefs, gefs]}, "2026-11-01T00:00:00Z")
        self.assertEqual([m["id"] for m in one["models"]], ["ncep_gefs025"])
        self.assertEqual(set(one["points"][zones[1]["id"]]), {"ncep_gefs025"})

    def test_location_file_carries_the_point_spread(self):
        doc = {"generated_at": "2026-11-01T00:00:00Z", "step_hours": 3, "vars": {}, "models": [
            {"id": "ncep_gefs025"}, {"id": "ecmwf_ifs025"}],
            "points": {"a": {"ncep_gefs025": {"temperature_2m": {"time": ["x"]}}}}}
        v = locations.models_view(doc, "a")
        self.assertEqual([m["id"] for m in v["models"]], ["ncep_gefs025"])
        self.assertIn("ncep_gefs025", v["series"])
        self.assertIsNone(locations.models_view(doc, "b"))
        self.assertIsNone(locations.models_view(None, "a"))


class ArchiveTests(unittest.TestCase):
    DOC = {"generated_at": "2026-11-18T20:25:12Z", "models": [
        {"id": "gfs", "used": True, "run_time": "2026-11-18T12:00Z"},
        {"id": "ecmwf", "used": True, "run_time": "2026-11-18T06:00Z"},
        {"id": "old", "used": False, "run_time": "2026-11-20T00:00Z"}]}

    def test_name_and_tag(self):
        self.assertEqual(archive.asset_name(self.DOC), "20261118T1200Z.forecast.gen-20261118T202512Z.json.gz")
        self.assertEqual(archive.tag_for(self.DOC), "vis-data-2026-11")

    def test_no_used_run_raises(self):
        with self.assertRaises(ValueError):
            archive.run_stamp({"generated_at": "2026-11-18T20:25:12Z", "models": [{"used": False, "run_time": "x"}]})

    def test_gzip_is_deterministic_and_lossless(self):
        import gzip
        raw = json.dumps(self.DOC).encode()
        self.assertEqual(archive.pack(raw), archive.pack(raw))
        self.assertEqual(gzip.decompress(archive.pack(raw)), raw)

    def test_prepare_writes_unchanged_forecast_and_site_output_is_unaffected(self):
        import gzip
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "forecast.json"
            src.write_text(json.dumps(self.DOC), encoding="utf-8")
            before = src.read_bytes()
            tag, name, p = archive.prepare(src, Path(d) / "archive")
            self.assertEqual(src.read_bytes(), before)  # the live input is untouched
            self.assertEqual(gzip.decompress(p.read_bytes()), before)
            self.assertEqual(p.name, name)
            tag2, name2, p2 = archive.prepare(src, Path(d) / "archive")  # same input -> same name and bytes
            self.assertEqual((tag, name, p.read_bytes()), (tag2, name2, p2.read_bytes()))


class VerifyTests(unittest.TestCase):
    """Plan step W3: METAR store, resolution and scores (tools/metar.py, tools/verify.py)."""
    HZ = {h["id"]: h for h in forecast.HAZARDS}

    @staticmethod
    def rep(t, **kw):
        r = {"icao": "TEST", "obs_time": t, "type": "METAR", "temp_c": 10, "wspd_kt": 5, "wgst_kt": None,
             "visib": "6+"}
        r.update(kw)
        gust = "" if r["wgst_kt"] is None else f"G{r['wgst_kt']:02d}"   # the raw text and the decoded wind agree
        r.setdefault("raw", f"METAR TEST 000000Z 000{r['wspd_kt'] or 0:02d}{gust}KT 9999 FEW030 10/05 Q1015")
        return r

    def test_store_is_append_only_and_never_duplicates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            a = self.rep("2026-11-20T00:00:00Z")
            self.assertEqual(metar.append(d, [a]), 1)
            path = metar.day_path(d, a["obs_time"])
            first = path.read_bytes()
            self.assertEqual(metar.append(d, [a, a]), 0)  # already stored: nothing written
            b = self.rep("2026-11-20T00:30:00Z")
            self.assertEqual(metar.append(d, [b]), 1)
            self.assertTrue(path.read_bytes().startswith(first))  # earlier lines untouched
            self.assertEqual(len(metar.load_range(d, ["2026-11-20"])["TEST"]), 2)

    def test_visibility_reads_the_metric_group_before_awc_miles(self):
        self.assertEqual(verify.visib_m(self.rep("x", visib=1.86, raw="METAR VISR 200230Z VRB02KT 3000 BR BKN200 01/M01 Q1031 TEMPO 1500")), 3000.0)
        self.assertEqual(verify.visib_m(self.rep("x", raw="METAR X 200230Z 00000KT 9999 NSC 10/05 Q1015")), 10000.0)
        self.assertEqual(verify.visib_m(self.rep("x", raw="METAR X 200230Z 00000KT CAVOK 10/05 Q1015")), 10000.0)
        self.assertAlmostEqual(verify.visib_m(self.rep("x", visib="1 1/2", raw="METAR KXXX 200230Z 00000KT 1 1/2SM BR")), 1.5 * verify.SM_M)

    def test_wind_is_read_from_the_raw_report(self):
        kmh = lambda raw, **kw: verify.value("wind", self.rep("x", raw=raw, **kw))  # noqa: E731
        # Real reports: AWC decoded 80 kt from a malformed time group, and 0 kt from a garbled wind group.
        self.assertAlmostEqual(kmh("METAR HAAB 1908000 07005KT 9999 BKN024 21/10 Q1029 NOSIG", wspd_kt=80), 5 * 1.852)
        self.assertIsNone(kmh(" SVMC 211100Z 004501KT 9999 FEW010 BKN013 27/25 Q1011", wspd_kt=0))
        self.assertIsNone(kmh("METAR HAAB 200000Z 170047KT 9999 FEW026 13/09 Q1028 NOSIG", wspd_kt=47))
        self.assertAlmostEqual(kmh("METAR X 200230Z 180105G120KT 9999 NSC 10/05 Q1015"), 120 * 1.852)
        self.assertAlmostEqual(kmh("METAR X 200230Z 18020G41KT 9999 NSC 10/05 Q1015"), 41 * 1.852)
        self.assertAlmostEqual(kmh("METAR X 200230Z 18010G15MPS 9999 NSC 10/05 Q1015"), 15 * 3.6, places=2)
        self.assertIsNone(kmh("METAR X 200230Z /////KT 9999 NSC 10/05 Q1015", wspd_kt=12))   # never filled
        self.assertAlmostEqual(kmh("METAR X 200230Z 18010KT 9999 NSC 10/05 Q1015 BECMG 18040KT"), 10 * 1.852)
        self.assertAlmostEqual(verify.value("wind", {"wspd_kt": 9, "wgst_kt": None}), 9 * 1.852)   # no raw text kept
        self.assertEqual(metar.wind({"raw": "METAR X 200230Z VRB02KT 3000 BR"}), {"dir": "VRB", "kt": 2.0, "gust": None})
        view = locations.metar_view(self.rep("x", raw="METAR HAAB 1908000 07005KT 9999 BKN024 21/10 Q1029", wspd_kt=80))
        self.assertEqual((view["wind_dir_deg"], view["wind_kt"], view["gust_kt"]), (70, 5, None))

    def _steps(self, vals, hazard, field):
        steps = verify.steps_for("2026-11-20", "2026-11-20T00:00Z")
        reps = [self.rep(s.strftime("%Y-%m-%dT%H:%M:%SZ"), **{field: v}) for s, v in zip(steps, vals) if v is not None]
        return verify.resolve_level(self.HZ[hazard], self.HZ[hazard]["amber"], steps, reps)

    def test_two_consecutive_steps_make_an_event_and_one_does_not(self):
        self.assertEqual(self._steps([5, 5, 40, 40, 5, 5, 5, 5], "wind", "wgst_kt")[0], 1)  # 74 km/h twice
        self.assertEqual(self._steps([5, 5, 40, 5, 40, 5, 5, 5], "wind", "wgst_kt")[0], 0)
        self.assertEqual(self._steps([-20, -20, 0, 0, 0, 0, 0, 0], "cold", "temp_c")[0], 1)

    def test_missing_reports_are_counted_never_filled(self):
        o, seen, _, why = self._steps([5, None, None, None, 5, 5, 5, 5], "wind", "wgst_kt")
        self.assertIsNone(o)
        self.assertEqual((seen, why), (5, "too few reports in the window"))
        o, _, _, why = self._steps([5, 40, None, 5, 5, 5, 5, 5], "wind", "wgst_kt")
        self.assertIsNone(o)  # a hit beside a gap could have been an event
        self.assertEqual(why, "a hit sits next to a missing report")
        steps = verify.steps_for("2026-11-20", None)
        self.assertEqual(verify.resolve_level(self.HZ["wind"], 65.0, steps, [])[3], "no reports from the station")

    def test_a_run_begun_at_21z_finishes_on_the_next_days_00z_when_the_forecast_carried(self):
        hz, day = self.HZ["wind"], "2026-11-20"
        steps, more = verify.steps_for(day, None), verify.carried_steps(day, 1)
        self.assertEqual([s.strftime("%d %H") for s in more], ["21 00"])

        def reps(vals):   # gusts in knots at the day's eight steps, then at the next day's 00Z
            return [self.rep(s.strftime("%Y-%m-%dT%H:%M:%SZ"), wgst_kt=v) for s, v in zip(steps + more, vals)
                    if v is not None]

        straddle = reps([5] * 7 + [40, 40])
        self.assertEqual(verify.resolve_level(hz, 65.0, steps, straddle)[0], 0)         # a file scored inside the day
        self.assertEqual(verify.resolve_level(hz, 65.0, steps, straddle, more)[0], 1)   # a file that carried the run
        # The next day's 00Z alone begins nothing on this day; a 21Z hit beside a missing 00Z is unresolved.
        self.assertEqual(verify.resolve_level(hz, 65.0, steps, reps([5] * 8 + [40]), more)[0], 0)
        o, _, _, why = verify.resolve_level(hz, 65.0, steps, reps([5] * 7 + [40, None]), more)
        self.assertEqual((o, why), (None, "a hit sits next to a missing report"))
        # An evening build's day 0 holds one step: unresolvable inside the day, resolved with the carried step.
        eve = verify.steps_for(day, "2026-11-20T20:00Z")
        self.assertEqual(len(eve), 1)
        self.assertEqual(verify.resolve_level(hz, 65.0, eve, straddle)[3], "window shorter than the persistence rule")
        self.assertEqual(verify.resolve_level(hz, 65.0, eve, straddle, more)[:2], (1, 1))
        self.assertEqual(verify.resolve_level(hz, 65.0, eve, reps([5] * 9), more)[0], 0)
        self.assertEqual(verify.resolve_level(hz, 65.0, [], straddle, more)[3],
                         "window shorter than the persistence rule")

    def test_each_forecast_file_is_resolved_by_its_own_run_rule(self):
        # Two builds forecast the same point, day and window; only the second carried runs across 00 UTC. The
        # station had a gale at 21Z and at the next day's 00Z: an event for the second file, not for the first.
        import gzip
        import tempfile
        day, start = "2026-11-28", "2026-11-28T00:00Z"

        def doc(gen, carry):
            d = {"generated_at": gen, "hazards": forecast.HAZARDS,
                 "zones": [{"id": "eyvi", "icao": "EYVI", "days": [{
                     "day": day, "from": start, "hazards": {"wind": {"p_amber": 0.5, "p_red": 0.0, "members": 82}}}]}]}
            if carry:
                d["carry_across_00z"] = True
            return d

        with tempfile.TemporaryDirectory() as d:
            fdir, mdir, vdir = Path(d) / "fc", Path(d) / "metar", Path(d) / "verify"
            fdir.mkdir()
            for name, body in (
                    ("20261126T1800Z.forecast.gen-20261127T013200Z.json.gz", doc("2026-11-27T01:32:00Z", False)),
                    ("20261127T0000Z.forecast.gen-20261127T032700Z.json.gz", doc("2026-11-27T03:27:00Z", True))):
                (fdir / name).write_bytes(gzip.compress(json.dumps(body).encode("utf-8")))
            times = [f"{day}T{h:02d}:00:00Z" for h in range(0, 24, 3)] + ["2026-11-29T00:00:00Z"]
            metar.append(mdir, [self.rep(t, icao="EYVI", wgst_kt=40 if t[11:13] in ("21", "00") and t > f"{day}T20" else 5)
                                for t in times])
            now = datetime(2026, 11, 29, 7, 0, tzinfo=timezone.utc)
            obs, pairs = verify.resolve(fdir, mdir, vdir, now=now)
            self.assertEqual([o.get("carry") for o in obs], [None, True])   # one line per run rule
            self.assertEqual([p.get("carry") for p in pairs], [None, True])
            got = {(r["forecast"][:13], r["level"]): r["outcome"] for r in verify.joined(vdir) if r["hazard"] == "wind"}
            self.assertEqual((got[("20261126T1800", "amber")], got[("20261127T0000", "amber")]), (0, 1))
            self.assertEqual(verify.resolve(fdir, mdir, vdir, now=now), ([], []))

    def test_test_levels_are_forecast_apart_from_the_hazards(self):
        zones = forecast.load_zones()[:1]
        windy, calm = (_synthetic_model(hours=72, members=4, gust=g) for g in (45.0, 20.0))
        doc = forecast.build_forecast_doc(zones, {"ncep_gefs025": [windy], "ecmwf_ifs025": [calm]}, days=3,
                                          generated_at="2026-10-31T18:00:00Z")
        day = doc["zones"][0]["days"][0]
        self.assertEqual(day["tests"], {"wind": {"members": 8, "p": 0.5}, "heat": {"members": 8, "p": 0.0},
                                        "cold": {"members": 8, "p": 0.0}})
        self.assertEqual((day["hazards"]["wind"]["p_amber"], day["hazards"]["wind"]["colour"]), (0.0, "green"))
        self.assertEqual(doc["tests"], forecast.TESTS)
        self.assertNotIn("35", json.dumps([h for h in doc["hazards"] if h["id"] == "wind"]))
        # The same weather without the test levels gives the same feed: nothing of them reaches an item.
        plain = json.loads(json.dumps(doc))
        del plain["tests"]
        for d in plain["zones"][0]["days"]:
            del d["tests"]
        self.assertEqual(feed_v2.build_feed(doc), feed_v2.build_feed(plain))
        for t in forecast.TESTS:            # each test level is milder than the hazard's own amber line
            h = self.HZ[t["hazard"]]
            self.assertTrue(forecast.hit(h["amber"], t["level"], h["dir"]) and not forecast.hit(t["level"], h["amber"], h["dir"]))
            self.assertEqual(t["unit"], h["unit"])

    def test_test_levels_are_resolved_and_scored_apart(self):
        import gzip
        import tempfile
        day = "2026-11-28"

        def doc(gen, tests):
            d = {"day": day, "from": f"{day}T00:00Z", "hazards": {"wind": {"p_amber": 0.1, "p_red": 0.0, "members": 82}}}
            if tests:
                d["tests"] = {"wind": {"members": 82, "p": 0.9}}
            return {"generated_at": gen, "hazards": forecast.HAZARDS, **({"tests": forecast.TESTS} if tests else {}),
                    "zones": [{"id": "eyvi", "icao": "EYVI", "days": [d]}]}

        with tempfile.TemporaryDirectory() as d:
            fdir, mdir, vdir = Path(d) / "fc", Path(d) / "metar", Path(d) / "verify"
            fdir.mkdir()
            for name, body in (      # the first file was built before the tests existed
                    ("20261126T1800Z.forecast.gen-20261127T013200Z.json.gz", doc("2026-11-27T01:32:00Z", False)),
                    ("20261127T0000Z.forecast.gen-20261127T032700Z.json.gz", doc("2026-11-27T03:27:00Z", True))):
                (fdir / name).write_bytes(gzip.compress(json.dumps(body).encode("utf-8")))
            metar.append(mdir, [self.rep(f"{day}T{h:02d}:00:00Z", icao="EYVI", wgst_kt=22 if h in (9, 12) else 5)
                                for h in range(0, 24, 3)])     # 41 km/h on two steps: over the test level, under amber
            obs, pairs = verify.resolve(fdir, mdir, vdir, now=datetime(2026, 11, 29, 7, 0, tzinfo=timezone.utc))
            self.assertEqual([("t" in p) for p in pairs], [False, True])
            self.assertEqual(obs[0]["tests"]["wind"], {"outcome": 1, "threshold": 35.0, "why": None})
            rows = verify.join_tests(obs, pairs)
            self.assertEqual([(r["hazard"], r["level"], r["p"], r["outcome"]) for r in rows], [("wind", "test", 0.9, 1)])
            other = [{**pairs[1], "t": {"wind": [0.9, 82, 40.0]}}]    # made for another level than the one observed
            self.assertEqual([(r["outcome"], r["why"]) for r in verify.join_tests(obs, other)],
                             [(None, "observed at another test level")])
            old = [{k: v for k, v in o.items() if k != "tests"} for o in obs]   # a line stored before the tests
            self.assertEqual([r["why"] for r in verify.join_tests(old, pairs)], ["no observation line"])

            both = verify.score(verify.join_rows(obs, pairs), tests=rows)
            alone = verify.score(verify.join_rows(obs, pairs))
            self.assertEqual({k: v for k, v in both.items() if k not in ("tests", "generated_at")},
                             {k: v for k, v in alone.items() if k not in ("tests", "generated_at")})
            wind = next(c for c in both["tests"] if c["hazard"] == "wind" and c["lead_days"] == "all")
            self.assertEqual((wind["n"], wind["events"], wind["threshold"], wind["unit"]), (1, 1, 35.0, "km/h"))
            self.assertEqual([(c["hazard"], c["n"]) for c in alone["tests"]], [("wind", 0), ("heat", 0), ("cold", 0)])
            with_rows, empty = build_site.verification_html(both), build_site.verification_html(alone)
            self.assertIn("Wind gusts (test)</td><td>≥ 35 km/h</td>", with_rows)
            self.assertNotIn("No test forecast has been checked yet", with_rows)
            self.assertIn("gusts of 35 km/h or more, a temperature of 34 °C or more and a temperature of −2 °C or lower", empty)
            self.assertIn("No test forecast has been checked yet", empty)
            self.assertNotIn("Test thresholds", build_site.verification_html({**alone, "tests": []}))

    def test_score_counts_one_forecast_per_run_and_marks_small_samples(self):
        rows = []
        for i in range(120):
            for gen in ("2026-11-20T08:25:00Z", "2026-11-20T09:00:00Z"):  # two builds of one run
                rows.append({"forecast": f"f{gen}", "run": "20261120T0000Z", "generated_at": gen, "zone": f"z{i % 5}",
                             "day": f"d{i}", "lead_days": 1, "hazard": "vis", "level": "amber",
                             "p": 0.9 if i < 12 else 0.0, "outcome": 1 if i < 12 else 0, "why": None,
                             "threshold": 3000.0, "unit": "m"})
        doc = verify.score(rows)
        cell = [c for c in doc["scores"] if c["hazard"] == "vis" and c["level"] == "amber" and c["lead_days"] == "all"][0]
        self.assertEqual((cell["n"], cell["events"], cell["points_with_events"]), (120, 12, 5))
        self.assertTrue(cell["readable"])
        self.assertAlmostEqual(cell["brier"], 12 * 0.01 / 120, places=4)
        wind = [c for c in doc["scores"] if c["hazard"] == "wind" and c["lead_days"] == "all"][0]
        self.assertFalse(wind["readable"])
        html = build_site.verification_html(doc)
        self.assertIn("too few to read", html)
        self.assertIn("indicative", html)
        self.assertNotIn("<script", html)

    def test_skill_against_each_stations_own_rate_can_differ_in_sign_from_the_pooled_skill(self):
        # Station A sees the event on 8 of 10 days, B on 0 of 10. A forecast of 0.75 at A and 0.0 at B knows only that.
        rows = []
        for z, p, ev in (("A", 0.75, 8), ("B", 0.0, 0)):
            for i in range(10):
                rows.append({"forecast": f"f{z}{i}", "run": f"r{z}{i}", "generated_at": "2026-11-20T08:00:00Z",
                             "zone": z, "day": f"d{i}", "lead_days": 1, "hazard": "vis", "level": "amber", "p": p,
                             "outcome": 1 if i < ev else 0, "why": None, "threshold": 3000.0, "unit": "m"})
        cell = [c for c in verify.score(rows)["scores"]
                if c["hazard"] == "vis" and c["level"] == "amber" and c["lead_days"] == "all"][0]
        self.assertGreater(cell["brier_skill_vs_sample_climatology"], 0.4)
        self.assertLess(cell["brier_skill_vs_station_base_rates"], 0)
        self.assertIn("Skill vs each station", build_site.verification_html(verify.score(rows)))

    @staticmethod
    def _rows(spec, hazard="vis", level="red"):
        """Rows from (zone, day, probability, outcome, copies): the copies are model runs for one station-day."""
        return [{"forecast": f"f{z}{d}{k}", "run": f"r{d}-{k}", "generated_at": "2026-11-20T08:00:00Z", "zone": z, "day": d,
                 "lead_days": 1, "hazard": hazard, "level": level, "p": p, "outcome": o, "why": None,
                 "threshold": 1000.0, "unit": "m"} for z, d, p, o, n in spec for k in range(n)]

    def _clustered(self):
        # Station A holds most events and is forecast well; B and C are forecast at 0.9 and seldom see the event.
        spec = [("07_Russia_NATO-EYVI", f"2026-12-{d:02d}", 0.9, 1, 2) for d in range(1, 11)]
        spec += [("02_Taiwan_Strait", f"2026-12-{d:02d}", 0.9, int(d <= 2), 2) for d in range(1, 21)]
        spec += [("03_Korea_Peninsula", f"2026-12-{d:02d}", 0.0, int(d == 1), 2) for d in range(1, 21)]
        return self._rows(spec)

    def _cell(self, rows):
        return next(c for c in verify.score(rows)["scores"]
                    if (c["hazard"], c["level"], c["lead_days"]) == ("vis", "red", "all"))

    def test_rows_and_bands_count_stations_and_station_days(self):
        c = self._cell(self._clustered())
        self.assertEqual((c["n"], c["station_days"], c["station_days_with_events"]), (100, 50, 13))
        b = {x["band"]: x for x in c["reliability"]}["Very likely"]
        self.assertEqual((b["n"], b["events"], b["stations"], b["station_days"], b["observed"]), (60, 24, 2, 30, 0.4))

    def test_the_split_leaves_out_the_station_with_most_events(self):
        c = self._cell(self._clustered())
        w = c["without_top_station"]
        self.assertEqual((w["station_left_out"], w["its_events"], w["n"], w["events"], w["station_days"]),
                         ("07_Russia_NATO-EYVI", 20, 80, 6, 40))
        b = {x["band"]: x for x in w["reliability"]}["Very likely"]
        self.assertEqual((b["n"], b["observed"], b["station_days"]), (40, 0.1, 20))
        rest = self._cell([r for r in self._clustered() if r["zone"] != "07_Russia_NATO-EYVI"])
        self.assertEqual(w["brier_skill_vs_sample_climatology"], rest["brier_skill_vs_sample_climatology"])

    def test_the_interval_redraws_whole_days_and_repeats(self):
        rows = self._clustered()
        c = self._cell(rows)
        iv = c["interval"]
        self.assertEqual((iv["level"], iv["days"]), (0.95, 20))
        lo, hi = iv["skill_vs_sample_climatology"]
        self.assertLess(lo, c["brier_skill_vs_sample_climatology"])
        self.assertGreater(hi, c["brier_skill_vs_sample_climatology"])
        self.assertEqual(iv, self._cell(list(reversed(rows)))["interval"])        # same stores, same interval
        # More runs of the same days add forecasts and no evidence: the interval stays as wide.
        more = verify.skill_interval([r for r in rows for _ in range(5)])
        self.assertEqual(more["skill_vs_sample_climatology"], iv["skill_vs_sample_climatology"])
        self.assertIsNone(verify.skill_interval([r for r in rows if r["day"] == "2026-12-01"]))   # one day: none

    def test_only_readable_rows_carry_the_interval_and_the_split(self):
        for c in verify.score(self._clustered())["scores"]:
            self.assertEqual("interval" in c, c["readable"])
            self.assertEqual("without_top_station" in c, c["readable"])

    def test_the_card_states_the_result_with_its_counts_and_folds_the_empty_rows(self):
        doc = verify.score(self._clustered() + self._rows([("02_Taiwan_Strait", "2026-12-01", 0.0, 0, 3)], "wind", "amber"))
        html = build_site.verification_html(doc)
        c = self._cell(self._clustered())
        result = html[html.index("skill-result"):html.index("</ul>")]
        self.assertIn("Visibility at or below 1,000 m.", result)
        self.assertIn("40% of the time, in 60 forecasts at 2 stations on 30 station-days", result)
        self.assertIn("research/visibility-fog.md", result)
        self.assertIn("no event has tested these forecasts (3 for wind)", result)
        self.assertIn("worse than giving every day" if c["brier_skill_vs_sample_climatology"] < 0 else "better than giving", result)
        self.assertIn("Diamonds leave out Vilnius, which had 20 of the 26 events", html)
        self.assertEqual(html.count('class="rel-rest"'), 2)
        self.assertIn("rows with no observed event</summary>", html)
        self.assertLess(html.index("skill-result"), html.index("How the forecasts are scored</summary>"))
        self.assertNotIn("style=", html)

    def test_the_result_follows_the_figures(self):
        good = self._rows([(z, f"2026-12-{d:02d}", 0.9 if d <= 5 else 0.05, int(d <= 5), 1)
                           for z in ("A", "B", "C") for d in range(1, 36)])
        html = build_site.verification_html(verify.score(good))
        self.assertIn("scored better than giving every day the average rate", html)
        self.assertNotIn("worse than giving every day", html)
        # Scores kept from an older build have no counts, split or interval: the card still draws.
        old = {"rules": {}, "scores": [{"hazard": "vis", "level": "red", "lead_days": "all", "threshold": 1000.0, "unit": "m",
                                        "n": 400, "events": 20, "points": 9, "points_with_events": 4, "brier": 0.05,
                                        "brier_skill_vs_sample_climatology": -0.1, "readable": True, "reliability": [
                                            {"band": "Very likely", "n": 25, "mean_p": 0.87, "observed": 0.1}]}]}
        self.assertIn("(skill −0.10)", build_site.verification_html(old))


GIBS_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<Capabilities xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1" version="1.0.0">
 <Contents>
  <Layer>
   <ows:Identifier>GOES-East_ABI_Band13_Clean_Infrared</ows:Identifier>
   <Format>image/png</Format>
   <Dimension><ows:Identifier>Time</ows:Identifier><Default>2026-11-22T01:50:00Z</Default>
    <Value>2026-11-21T00:00:00Z/2026-11-22T01:50:00Z/PT10M</Value></Dimension>
   <TileMatrixSetLink><TileMatrixSet>GoogleMapsCompatible_Level7</TileMatrixSet></TileMatrixSetLink>
   <ResourceURL format="image/png" resourceType="tile" template="https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/GOES-East_ABI_Band13_Clean_Infrared/default/{Time}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"/>
  </Layer>
  <Layer>
   <ows:Identifier>GOES-East_ABI_Band8_6.2um_Upper_Level_Water_Vapor</ows:Identifier>
   <Dimension><ows:Identifier>Time</ows:Identifier><Value>2026-11-22T00:00:00Z/2026-11-22T02:00:00Z/PT10M</Value></Dimension>
   <TileMatrixSetLink><TileMatrixSet>GoogleMapsCompatible_Level7</TileMatrixSet></TileMatrixSetLink>
   <ResourceURL format="image/png" resourceType="tile" template="https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/WV/default/{Time}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"/>
  </Layer>
  <Layer>
   <ows:Identifier>BlueMarble_NextGeneration</ows:Identifier>
   <TileMatrixSetLink><TileMatrixSet>GoogleMapsCompatible_Level7</TileMatrixSet></TileMatrixSetLink>
   <ResourceURL format="image/jpeg" resourceType="tile" template="https://example.invalid/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.jpg"/>
  </Layer>
  <TileMatrixSet><ows:Identifier>GoogleMapsCompatible_Level7</ows:Identifier>
   <TileMatrix><ows:Identifier>0</ows:Identifier></TileMatrix><TileMatrix><ows:Identifier>7</ows:Identifier></TileMatrix>
  </TileMatrixSet>
 </Contents>
</Capabilities>"""

EUMETVIEW_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities xmlns="http://www.opengis.net/wms" version="1.3.0"><Capability><Layer>
 <Layer><Name>ir105_hrfi</Name><Dimension name="time" default="2026-11-22T02:00:00Z" units="ISO8601">2024-09-23T00:00:00.000Z/2026-11-22T02:00:00.000Z/PT10M</Dimension></Layer>
 <Layer><Name>li_afa</Name><Dimension name="time" units="ISO8601">2026-11-22T01:50:00.000Z,2026-11-22T01:55:00.000Z,2026-11-22T02:00:00.000Z</Dimension></Layer>
 <Layer><Name>rgb_airmass</Name></Layer>
</Layer></Capability></WMS_Capabilities>"""


NCEP_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms"><Capability><Layer><Title>conus</Title>
<Layer queryable="1"><Name>conus_bref_qcd</Name><Title>radar_reflectivity</Title>
<Dimension name="time" default="2026-11-22T02:20:04Z" units="ISO8601" nearestValue="1">2026-11-22T02:16:10.000Z,2026-11-22T02:18:06.000Z,2026-11-22T02:20:04.000Z</Dimension>
</Layer></Layer></Capability></WMS_Capabilities>"""

GEOMET_CAPS = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms"><Capability><Layer><Title>MSC GeoMet</Title>
<Layer><Name>RADAR</Name><Title>Radar</Title>
<Layer queryable="1"><Name>RADAR_1KM_RRAI</Name><Title>Radar precipitation rate for rain</Title>
<Dimension name="time" units="ISO8601" default="2026-11-22T02:24:00Z" nearestValue="0">2026-11-21T23:24:00Z/2026-11-22T02:24:00Z/PT6M</Dimension>
</Layer></Layer></Layer></Capability></WMS_Capabilities>"""


class GfsTests(unittest.TestCase):
    NOW = datetime(2026, 11, 22, 3, 0, tzinfo=timezone.utc)

    @staticmethod
    def field(short, level, fn, ni=360, nj=181):
        return {"short": short, "level": level, "ni": ni, "nj": nj, "lat0": 90.0, "lon0": 0.0, "dlat": -1.0,
                "dlon": 1.0, "values": [float(fn(90 - j, i)) for j in range(nj) for i in range(ni)]}

    def test_candidates_try_the_newest_run_first_at_the_nearest_three_hours(self):
        got = list(gfs.candidates(self.NOW))[:3]
        self.assertEqual([(c.hour, f) for c, f in got], [(0, 3), (18, 9), (12, 15)])

    def test_grid_thins_to_two_degrees_and_rounds_to_whole_metres_per_second(self):
        msgs = [self.field("u", 250, lambda la, lo: 40.4 if la == 40 else 5.0),
                self.field("v", 250, lambda la, lo: -3.6), self.field("u", 500, lambda la, lo: 99)]
        g = gfs.grid(msgs)
        self.assertEqual((g["nx"], g["ny"], g["dlat"], g["dlon"]), (180, 91, -2.0, 2.0))
        self.assertEqual(g["u"][25 * 180], 40)     # row 25 is 40 N
        self.assertEqual(g["u"][0], 5)
        self.assertEqual(set(g["v"]), {-4})
        with self.assertRaises(ValueError):
            gfs.grid(msgs[:1])

    def test_build_tries_older_runs_and_writes_snow_depth_in_centimetres(self):
        msgs = [self.field("u", 250, lambda la, lo: 30), self.field("v", 250, lambda la, lo: 0),
                self.field("sde", 0, lambda la, lo: 0.42 if la > 60 else 0.0)]
        msgs[2]["values"][-1] = None                  # masked (sea) point
        calls = []

        def get(url):
            calls.append(url)
            if "gfs.20261122/00" in url:
                raise OSError("not yet published")
            return b":UGRD:250 mb:\n:VGRD:250 mb:" if url.endswith(".idx") else b"GRIB"
        wind, snow = gfs.build(self.NOW, get=get, decoder=lambda raw: msgs, log=lambda *_: None)
        self.assertTrue(wind["ok"] and snow["ok"])
        self.assertEqual((wind["run"], wind["lead_h"], wind["valid"]), ("2026-11-21T18:00:00Z", 9, "2026-11-22T03:00:00Z"))
        self.assertIn("var_SNOD=on", calls[-1])
        self.assertEqual(max(snow["cm"]), 42)
        self.assertEqual(snow["cm"][-1], 0)

    def test_build_without_a_decoder_says_so_and_does_not_raise(self):
        def no_decoder(raw):
            raise ModuleNotFoundError("No module named 'eccodes'")
        wind, snow = gfs.build(self.NOW, get=lambda url: b":UGRD:250 mb:\n:VGRD:250 mb:", decoder=no_decoder,
                               log=lambda *_: None)
        self.assertFalse(wind["ok"] or snow["ok"])
        self.assertIn("eccodes", wind["error"])


SMOKE_KML = b"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>HMS Smoke Mapping-20261121</name>
<Folder><name>Smoke (Light)</name>
<Placemark><description><![CDATA[Start Time: 2026325 1300UTC<br>Density: Light<br>Satellite: GOES-WEST]]></description>
<styleUrl>#Smoke_Light_style</styleUrl><Polygon><outerBoundaryIs><LinearRing><coordinates>
-64.615070,42.945717,0 -67.484865,45.230924,0 -70.354662,47.037833,0 -64.615070,42.945717,0
</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Folder>
<Folder><name>Smoke (Heavy)</name><Placemark><styleUrl>#Smoke_Heavy_style</styleUrl><Polygon><outerBoundaryIs><LinearRing>
<coordinates>-120,40,0 -121,41,0 -119,41,0 -120,40,0</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Folder>
</Document></kml>"""


class WxObsTests(unittest.TestCase):
    def test_hail_reports_carry_inches_and_times_across_midnight(self):
        day = wxobs.convective_day(datetime(2026, 5, 21, 3, 0, tzinfo=timezone.utc), 0)
        self.assertEqual(wxobs.iso(day), "2026-05-20T12:00:00Z")
        rows = wxobs.parse_hail("Time,Size,Location,County,State,Lat,Lon,Comments\n"
                                "1824,200,JACKSONVILLE,Morgan,IL,39.73,-90.23,(ILX)\n"
                                "0105,125,South Jacksonville,Morgan,IL,39.71,-90.23,Largest stone 1.18 in\n"
                                "bad,row\n", day)
        self.assertEqual([(r["in"], r["time"], r["place"]) for r in rows],
                         [(2.0, "2026-05-20T18:24:00Z", "Jacksonville, IL"), (1.25, "2026-05-21T01:05:00Z", "South Jacksonville, IL")])

    def test_smoke_polygons_by_density(self):
        polys = wxobs.parse_smoke(SMOKE_KML)
        self.assertEqual([p["density"] for p in polys], ["Light", "Heavy"])
        self.assertEqual(polys[0]["ring"][0], [-64.62, 42.95])

    def test_smoke_falls_back_to_yesterday(self):
        def get(url):
            if "20261122" in url:
                raise OSError("404")
            return SMOKE_KML
        doc = wxobs.smoke(datetime(2026, 11, 22, 3, tzinfo=timezone.utc), get=get, log=lambda *_: None)
        self.assertEqual((doc["ok"], doc["date"], len(doc["polygons"])), (True, "2026-11-21", 2))


class WxMapTests(unittest.TestCase):
    NOW = datetime(2026, 11, 22, 2, 30, tzinfo=timezone.utc)

    def test_durations_and_time_extents(self):
        self.assertEqual(wxmap.duration_s("PT10M"), 600)
        self.assertEqual(wxmap.duration_s("PT1H30M"), 5400)
        self.assertEqual(wxmap.duration_s("P1D"), 86400)
        self.assertIsNone(wxmap.duration_s(""))
        latest, step = wxmap.time_extent(["2026-11-20T00:00:00Z/2026-11-21T00:00:00Z/PT30M",
                                          "2026-11-21T06:00:00Z/2026-11-22T01:30:00Z/PT30M"])
        self.assertEqual((wxmap.iso(latest), step), ("2026-11-22T01:30:00Z", 1800))
        latest, step = wxmap.time_extent(["2026-11-22T01:50:00Z,2026-11-22T01:55:00Z"])
        self.assertEqual((wxmap.iso(latest), step), ("2026-11-22T01:55:00Z", 300))

    def test_manifest_resolves_layers_and_names_what_it_left_out(self):
        doc = wxmap.build_manifest(wxmap.gibs_layers(GIBS_CAPS), wxmap.wms_layers(EUMETVIEW_CAPS), now=self.NOW)
        self.assertTrue(doc["ok"])
        ir = next(p for p in doc["products"] if p["id"] == "ir")
        by = {l["sector"]: l for l in ir["layers"]}
        self.assertEqual(sorted(by), ["goes_east", "meteosat"])   # GOES-West and Himawari absent from the fixture
        ge = by["goes_east"]
        self.assertEqual(ge["url"], "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/GOES-East_ABI_Band13_Clean_Infrared"
                                    "/default/{time}/GoogleMapsCompatible_Level7/{z}/{y}/{x}.png")
        self.assertEqual((ge["max_zoom"], ge["step_s"], ge["lag_s"]), (7, 600, 2400))
        self.assertEqual((by["meteosat"]["layer"], by["meteosat"]["lag_s"]), ("mtg_fd:ir105_hrfi", 1800))
        wv = next(p for p in doc["products"] if p["id"] == "wv")
        self.assertEqual(wv["layers"][0]["name"], "GOES-East_ABI_Band8_6.2um_Upper_Level_Water_Vapor")  # by pattern
        lt = next(p for p in doc["products"] if p["id"] == "lightning")
        self.assertEqual([(l["sector"], l["step_s"]) for l in lt["layers"]], [("meteosat", 300)])
        why = {(d["product"], d["sector"]): d["why"] for d in doc["dropped"]}
        self.assertIn("no usable time dimension", why[("airmass", "meteosat")])   # listed, but no time
        self.assertEqual(why[("ir", "himawari")], "no gibs layer matched")
        self.assertEqual(why[("ir", "iodc")], "no eumetview layer matched")
        self.assertIn("Contains modified EUMETSAT Meteosat data 2026", [c["text"] for c in doc["credits"]])

    def test_night_light_products_resolve_as_single_daily_frames(self):
        def layer(name, values):
            return (f'<Layer><ows:Identifier>{name}</ows:Identifier><Dimension><ows:Identifier>Time</ows:Identifier>'
                    + "".join(f"<Value>{v}</Value>" for v in values) + '</Dimension><TileMatrixSetLink><TileMatrixSet>'
                    'GoogleMapsCompatible_Level8</TileMatrixSet></TileMatrixSetLink><ResourceURL format="image/png" '
                    f'resourceType="tile" template="https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/{name}/default/'
                    '{Time}/{TileMatrixSet}/{TileMatrix}/{TileRow}/{TileCol}.png"/></Layer>')
        caps = ('<Capabilities xmlns="http://www.opengis.net/wmts/1.0" xmlns:ows="http://www.opengis.net/ows/1.1">'
                '<Contents>'
                + layer("VIIRS_NOAA20_DayNightBand_At_Sensor_Radiance", ["2024-03-25/2026-11-22/P1D"])
                + layer("VIIRS_SNPP_DayNightBand_At_Sensor_Radiance", ["2020-11-18/2026-11-02/P1D"])
                # The gap-filled layer lists several spans (days with no data are left out); NOAA-20's is absent
                # here, so the next candidate is taken.
                + layer("VIIRS_NOAA21_GapFilled_BRDF_Corrected_DayNightBand_Radiance",
                        ["2023-02-10/2023-09-29/P1D", "2023-10-01/2026-11-21/P1D"])
                + '<TileMatrixSet><ows:Identifier>GoogleMapsCompatible_Level8</ows:Identifier><TileMatrix>'
                  '<ows:Identifier>8</ows:Identifier></TileMatrix></TileMatrixSet></Contents></Capabilities>')
        doc = wxmap.build_manifest(wxmap.gibs_layers(caps.encode("utf-8")), None, now=self.NOW)
        by = {p["id"]: p for p in doc["products"]}
        band, lights = by["nightband"], by["nightlights"]
        for p in (band, lights):
            self.assertEqual((p["group"], p["frames"], len(p["layers"])), ("imagery", 1, 1))
            self.assertEqual((p["layers"][0]["sector"], p["layers"][0]["step_s"], p["layers"][0]["max_zoom"]),
                             ("global", 86400, 8))
        self.assertEqual(band["layers"][0]["name"], "VIIRS_NOAA20_DayNightBand_At_Sensor_Radiance")
        self.assertEqual(band["layers"][0]["latest"], "2026-11-22T00:00:00Z")
        self.assertEqual(lights["layers"][0]["name"], "VIIRS_NOAA21_GapFilled_BRDF_Corrected_DayNightBand_Radiance")
        self.assertEqual((lights["layers"][0]["first"], lights["layers"][0]["latest"]),
                         ("2023-02-10T00:00:00Z", "2026-11-21T00:00:00Z"))
        self.assertEqual(doc["gibs_suppliers"], ["NASA VIIRS day/night band (Black Marble)"])
        self.assertIn("NASA VIIRS day/night band (Black Marble)", doc["credits"][0]["text"])
        # Both notes say what the layer is not: the band is measured, not tonight's computed light, and the
        # gap-filled lights can show an earlier clear night.
        self.assertIn("computed from the sun and moon", band["note"])
        self.assertIn("most recent clear night", lights["note"])

    def test_manifest_without_services_is_not_ok_and_never_raises(self):
        doc = wxmap.build_manifest(None, None, now=self.NOW)
        self.assertFalse(doc["ok"])
        self.assertEqual(doc["products"], [])
        self.assertTrue(all("capabilities not read" in d["why"] for d in doc["dropped"]))

    def _site_doc(self):
        return forecast.build_forecast_doc(forecast.load_zones()[:1], {
            "ncep_gefs025": [_synthetic_model(hours=72)], "ecmwf_ifs025": [_synthetic_model(hours=72)]},
            days=3, generated_at="2026-10-31T18:00:00Z")

    def test_gibs_credit_and_sources_name_only_the_layers_resolved(self):
        # The fixture, like GIBS when read on 27 Nov 2026, lists no GOES GLM layer: lightning's GOES sectors are
        # dropped, so neither the map credit nor the page's Sources list may name GLM.
        doc = wxmap.build_manifest(wxmap.gibs_layers(GIBS_CAPS), wxmap.wms_layers(EUMETVIEW_CAPS), now=self.NOW)
        why = {(d["product"], d["sector"]): d["why"] for d in doc["dropped"]}
        self.assertEqual(why[("lightning", "goes_east")], "no gibs layer matched")
        self.assertEqual(doc["gibs_suppliers"], ["NOAA GOES-East"])
        self.assertIn("Imagery: NASA GIBS (ESDIS), NOAA GOES-East", [c["text"] for c in doc["credits"]])
        html = build_site.build(self._site_doc(), wxmap_doc=doc)["index.html"]
        sources = html[html.index('id="sources"'):]
        self.assertIn('<span id="wx-gibs-layers">NOAA GOES-East</span>', sources)
        self.assertNotIn("GLM", html)
        self.assertNotIn("Himawari, NASA GPM IMERG", html)
        # A GLM layer, if GIBS lists one, is credited because it is drawn; an unknown layer is named as itself.
        products = [{"layers": [{"source": "gibs", "name": "GOES-West_GLM_Flash_Extent_Density"},
                                {"source": "gibs", "name": "IMERG_Precipitation_Rate_30min"},
                                {"source": "gibs", "name": "New_Layer"},
                                {"source": "eumetview", "name": "mtg_fd:li_afa"}]}]
        self.assertEqual(wxmap.gibs_suppliers(products), ["NOAA GOES GLM lightning", "NASA GPM IMERG", "New_Layer"])
        self.assertEqual(wxmap.gibs_sources_span({"products": products}),
                         '<span id="wx-gibs-layers">NOAA GOES GLM lightning, NASA GPM IMERG and New_Layer</span>')
        self.assertEqual(wxmap.gibs_sources_span(wxmap.build_manifest(None, None, now=self.NOW)),
                         '<span id="wx-gibs-layers">no layer in this build</span>')
        # The doctrine source registry credits no GLM layer either.
        reg = json.loads((ROOT / "doctrine" / "sources.json").read_text(encoding="utf-8"))
        gibs = next(s for s in (reg["sources"] if isinstance(reg, dict) else reg) if s["id"] == "nasa-gibs")
        self.assertNotIn("GLM", gibs["descriptor"] + gibs["licence"])

    def test_wxmap_rewrites_the_built_pages_gibs_sources(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp) / "site"
            build_site.build(self._site_doc(), site)   # built before the manifest exists, as in the CI build
            page = (site / "index.html").read_text(encoding="utf-8")
            self.assertIn('<span id="wx-gibs-layers">the layers listed in this build’s '
                          '<a href="data/wxmap.json">map manifest</a></span>', page)
            (Path(tmp) / "gibs.xml").write_bytes(GIBS_CAPS)
            (Path(tmp) / "eum.xml").write_bytes(EUMETVIEW_CAPS)
            from contextlib import redirect_stdout
            from io import StringIO
            with redirect_stdout(StringIO()):
                wxmap.main(["--out", str(site / "data" / "wxmap.json"), "--gibs", str(Path(tmp) / "gibs.xml"),
                            "--eumetview", str(Path(tmp) / "eum.xml"), "--offline"])
            page = (site / "index.html").read_text(encoding="utf-8")
            self.assertEqual(page.count('id="wx-gibs-layers"'), 1)
            self.assertIn('<span id="wx-gibs-layers">NOAA GOES-East</span>', page)
            # A later local build reads the manifest beside it and writes the same list.
            manifest = json.loads((site / "data" / "wxmap.json").read_text(encoding="utf-8"))
            self.assertEqual(build_site.build(self._site_doc(), wxmap_doc=manifest)["index.html"].count(
                '<span id="wx-gibs-layers">NOAA GOES-East</span>'), 1)
            self.assertFalse(wxmap.stamp_page(Path(tmp) / "missing.html", manifest))

    def test_skill_table_box_takes_focus_and_a_name(self):
        html = build_site.verification_html({"scores": [{"hazard": "wind", "level": "amber", "lead_days": "all",
                                                         "threshold": 65.0, "unit": "km/h", "n": 1, "events": 0}],
                                              "rules": {}})
        self.assertIn('<div class="table-wrap" tabindex="0" role="region" aria-label="Measured skill scores', html)

    def test_reliability_chart_is_drawn_for_readable_rows_only(self):
        bands = [{"band": "Almost no chance", "n": 400, "mean_p": 0.01, "observed": 0.02},
                 {"band": "Likely", "n": 25, "mean_p": 0.7, "observed": 0.4},
                 {"band": "Almost certain", "n": 1, "mean_p": 1.0, "observed": 1.0}]
        row = {"hazard": "vis", "level": "amber", "lead_days": "all", "threshold": 3000.0, "unit": "m", "n": 426,
               "events": 19, "points": 9, "points_with_events": 4, "brier": 0.05,
               "brier_skill_vs_sample_climatology": 0.1, "reliability": bands}
        doc = {"rules": {}, "scores": [
            {**row, "readable": True},
            {**row, "lead_days": 2, "readable": True},              # a lead-day row: listed, not charted
            {**row, "hazard": "wind", "readable": False}]}          # too few to read: not charted
        html = build_site.verification_html(doc)
        self.assertEqual(html.count('<svg class="rel-svg"'), 1)
        self.assertEqual(html.count('<circle class="rel-dot"'), 3)
        self.assertIn("Poor visibility (trial) (amber, ≤ 3000 m), 426 forecasts", html)
        self.assertIn("<title>Likely: forecast 70%, observed 40% (25 forecasts)</title>", html)
        self.assertIn("<title>Almost certain: forecast 100%, observed 100% (1 forecast)</title>", html)
        self.assertIn('role="img" aria-label="Reliability chart, Poor visibility (trial) (amber): ', html)
        # The page's CSP allows no script and no inline style, so the chart uses neither.
        self.assertNotIn("<script", html)
        self.assertNotIn("style=", html)
        # A dot sits at (mean probability, observed frequency) inside the plot box; the largest band has the largest dot.
        x0, y0, side = build_site.REL_X0, build_site.REL_Y0, build_site.REL_SIDE
        self.assertIn(f'cx="{x0 + side * 0.7:.1f}" cy="{y0 + side * 0.6:.1f}"', html)
        radii = [float(r) for r in re.findall(r'<circle class="rel-dot"[^>]* r="([\d.]+)"', html)]
        self.assertEqual(max(radii), radii[0])
        self.assertGreaterEqual(min(radii), 4.0)
        # No readable row: no chart and no heading.
        none = build_site.verification_html({"rules": {}, "scores": [{**row, "readable": False}]})
        self.assertNotIn("rel-svg", none)
        self.assertNotIn(">Reliability</h3>", none)
        self.assertEqual(build_site.reliability_svg({**row, "reliability": []}), "")

    def test_reliability_chart_styles_are_in_the_stylesheet(self):
        for cls in (".rel-charts", ".rel-fig", ".rel-svg", ".rel-grid", ".rel-perfect", ".rel-line", ".rel-dot",
                    ".rel-tick", ".rel-axis", ".rel-head"):
            self.assertIn(cls + " ", build_site.STYLE_CSS)

    def test_limits_list_names_every_hazard_verify_scores(self):
        for h in verify.SCORED:
            self.assertIn(h, build_site.CHECKED_NAMES, f"{h} is scored but the limits list has no name for it")
        html = build_site.build(self._site_doc())["index.html"]
        self.assertIn("<li>Only wind, visibility, heat, cold, the low ceiling trial and the thunderstorm trial can "
                      "be checked against METARs,", html)
        self.assertEqual(build_site.checked_text(("wind", "vis")), "wind and visibility")
        self.assertNotIn("<!--VIS-", html)

    def test_lightning_strike_density_from_nowcoast_is_credited_and_has_a_legend(self):
        caps = b"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms"><Capability><Layer><Title>nowCOAST</Title>
<Layer><Name>ldn_lightning_strike_density</Name><Title>Lightning Strike Density Data</Title>
<Dimension name="time" default="2026-11-22T02:45:00Z" units="ISO8601">2026-11-21T20:45:00.000Z,2026-11-21T21:00:00.000Z,2026-11-22T02:30:00.000Z,2026-11-22T02:45:00.000Z</Dimension>
</Layer></Layer></Capability></WMS_Capabilities>""".replace(b"\n", b"")
        nc = wxmap.wms_layers(caps, "nowcoast", qualify=False)
        self.assertIn("ldn_lightning_strike_density", nc)
        doc = wxmap.build_manifest(None, None, now=self.NOW, nowcoast=nc)
        light = next(p for p in doc["products"] if p["id"] == "lightning")
        by = {l["sector"]: l for l in light["layers"]}
        self.assertEqual(sorted(by), ["nowcoast_east", "nowcoast_west"])
        w = by["nowcoast_west"]
        self.assertEqual((w["wms"], w["layer"], w["source"]), (wxmap.NOWCOAST_WMS, "ldn_lightning_strike_density", "nowcoast"))
        self.assertEqual((w["west"], w["east"], w["south"], w["north"]), (-180, 0, -25, 80))
        self.assertEqual((by["nowcoast_east"]["west"], by["nowcoast_east"]["east"]), (110, 180))
        self.assertEqual(w["step_s"], 900)
        self.assertIn("GetLegendGraphic", w["legend"])
        self.assertIn("Lightning strike density: NOAA nowCOAST (NWS Ocean Prediction Center)",
                      [c["text"] for c in doc["credits"]])
        self.assertIn("not individual strikes", light["note"])
        # No nowCOAST read: the layer is left out and named, and the rest of the product stands.
        none = wxmap.build_manifest(None, None, now=self.NOW, nowcoast=None)
        self.assertTrue(any(d["product"] == "lightning" and d["sector"] == "nowcoast_west" for d in none["dropped"]))

    def test_radar_from_noaa_and_eccc_takes_their_bounds_server_and_credit(self):
        ncep = wxmap.wms_layers(NCEP_CAPS, "conus")
        geomet = wxmap.wms_layers(GEOMET_CAPS, "geomet", qualify=False)
        self.assertIn("RADAR_1KM_RRAI", geomet)
        doc = wxmap.build_manifest(None, None, now=self.NOW, ncep=ncep, geomet=geomet)
        radar = next(p for p in doc["products"] if p["id"] == "radar")
        by = {l["sector"]: l for l in radar["layers"]}
        self.assertEqual(sorted(by), ["canada", "conus"])
        self.assertEqual((by["conus"]["wms"], by["conus"]["layer"]), (wxmap.NCEP_WMS, "conus:conus_bref_qcd"))
        self.assertEqual((by["conus"]["south"], by["conus"]["north"]), (20, 55))
        self.assertEqual(by["conus"]["step_s"], 118)      # irregular scans: the gap between the last two
        self.assertEqual((by["canada"]["wms"], by["canada"]["layer"], by["canada"]["step_s"]),
                         (wxmap.GEOMET_WMS, "RADAR_1KM_RRAI", 360))
        texts = [c["text"] for c in doc["credits"]]
        self.assertIn("Data Source: Environment and Climate Change Canada", texts)
        self.assertIn("Radar: NOAA MRMS", texts)
        self.assertIsNone(radar["frames"])

    def test_header_carries_the_shared_space_weather_line(self):
        doc = forecast.build_forecast_doc(forecast.load_zones()[:1], {
            "ncep_gefs025": [_synthetic_model(hours=72)], "ecmwf_ifs025": [_synthetic_model(hours=72)]},
            days=3, generated_at="2026-10-31T18:00:00Z")
        files = build_site.build(doc)
        html = files["index.html"]
        head = html.split('<header class="site-head">')[1].split("</header>")[0]
        self.assertIn('data-tic-swx data-effect="hf" hidden', head)
        self.assertIn('href="tic-swx.css"', html)
        self.assertLess(html.index('src="tic-time.js"'), html.index('src="tic-swx.js"'))
        csp = next(l for l in files["_headers"].splitlines() if "Content-Security-Policy" in l)
        self.assertIn("connect-src 'self' https://cop.theintelligence.company https://noisefloor.theintelligence.company "
                      "https://cloudflareinsights.com;", csp)
        for name, pat in (("tic-swx.js", r"^/\*! tic-swx\.js v\d+\.\d+"), ("tic-swx.css", r"^/\*! tic-swx\.css v\d+\.\d+")):
            self.assertRegex((ROOT / "site" / name).read_text(encoding="utf-8"), pat)

    def test_space_weather_credits_sit_in_the_sources_card(self):
        html = build_site.INDEX_HTML
        self.assertEqual(html.count('id="swx-credit"'), 1)
        self.assertLess(html.index('<div class="card" id="sources">'), html.index('id="swx-credit"'))
        self.assertIn("The credits for this data are in <a href=\"#sources\">Sources</a>.", html.split('id="sec-method"')[0])

    def test_a_phone_row_is_seven_colours_and_opens_to_the_days(self):
        import shutil
        import subprocess
        js, css = build_site.VIS_JS, build_site.STYLE_CSS
        phone = css.split("/* The forecast table on a phone")[1]
        self.assertIn("grid-template-columns: repeat(7, minmax(0, 1fr))", phone)
        self.assertIn(".phone-only, .row-open, .day-letter, .day-name { display: none; }", phone)   # wider than a phone
        for role in ("columnheader", "rowheader", "cell", "row"):
            self.assertIn(f'role="{role}"', js)      # a grid layout can drop a table's own roles
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        src = [re.search(pat, js, re.S | re.M).group(0) for pat in (
            r"^const MONTHS.*?;$", r"^const DAYS.*?;$", r"^function esc.*?^}$", r"^function fmtDay.*?^}$", r"^const fmtHead.*?$",
            r"^const RANK.*?$", r"^const dayHead.*?$", r"^function dayCell.*?^}$")]
        run = "\n".join(src) + """
console.log(JSON.stringify([fmtHead("2027-01-07"), dayCell({day: "2027-01-07", colour: "amber", hazards: {}}, {}),
  dayCell({day: "2027-01-07", colour: "none"}, {}), dayCell({day: "2027-01-07", colour: "none", short: true}, {})]))"""
        r = subprocess.run([node, "-e", run], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        head, amber, none, short = json.loads(r.stdout)
        self.assertEqual(head, '<span class="wd">Thu</span> 7 Jan')
        self.assertIn('<span class="day-name">Thu 7 Jan: </span><span class="day-word">AMBER</span>'
                      '<span class="day-letter" aria-hidden="true">A</span>', amber)
        for cell, word in ((none, "NO DATA"), (short, "TOO SHORT")):    # grey, and never a colour's letter
            self.assertIn("col-none", cell)
            self.assertIn(f'<span class="day-word">{word}</span><span class="day-letter" aria-hidden="true">–</span>', cell)

    def _reading(self, gusts, verification=None, days=2):
        """The page built for the first len(gusts) points, each with the same gust speed in both models."""
        points = forecast.expand_points(forecast.load_zones())[:len(gusts)]
        models = [_synthetic_model(hours=24 * days, members=4, gust=g) for g in gusts]
        doc = forecast.build_forecast_doc(points, {"ncep_gefs025": models, "ecmwf_ifs025": models}, days=days,
                                          generated_at="2026-10-31T00:00:00Z")
        for z in doc["zones"]:      # wind alone, so the synthetic weather's other hazards do not decide the reading
            for d in z["days"]:
                d["hazards"] = {"wind": d["hazards"]["wind"]}
                d["colour"] = d["hazards"]["wind"]["colour"]
        html = build_site.build(doc, verification=verification)["index.html"]
        m = re.search(r'<section class="reading".*?</section>', html, re.S)
        return doc, html, " ".join(re.sub(r"<[^>]+>", "", m.group(0)).split())

    def test_todays_reading_names_the_highest_hazard_and_counts_zones(self):
        doc, html, text = self._reading([110.0, 20.0, 75.0, 20.0, 20.0])
        zones = {z["zone_id"] for z in doc["zones"]}
        top = doc["zones"][0]
        self.assertIn(f'is strong wind at {top["station"]} ({top["name"]}) on ', text)
        self.assertIn("which is Red. The chance of gusts of 90 km/h or more that day is 100% (almost certain).", text)
        self.assertIn(f'2 of the {len(zones)} conflict zones are above Green on at least one day, and one reaches Red '
                      'and one reaches Amber.', text)
        self.assertIn(f'href="#zone-{top["id"]}"', html)
        self.assertLess(html.index('id="todays-reading"'), html.index('id="vis-table"'))
        self.assertNotIn("Vis has checked", text)          # no scores in this build, so no claim about them

    def test_todays_reading_says_when_every_zone_is_green_and_when_points_tie(self):
        _, _, text = self._reading([20.0, 20.0])
        self.assertIn("No forecast point goes above Green in the 2 days from", text)
        self.assertNotIn("highest hazard", text)
        doc, _, text = self._reading([75.0, 75.0, 75.0])
        self.assertIn(f'at {doc["zones"][0]["station"]} (', text)   # the first of the equals
        self.assertIn("2 other forecast points have the same colour and chance.", text)

    def test_todays_reading_takes_the_threshold_that_sets_the_colour(self):
        self.assertEqual(build_site.behind_colour({"colour": "amber", "p_amber": 0.3, "p_red": 0.25}), ("red", 0.25))
        self.assertEqual(build_site.behind_colour({"colour": "amber", "p_amber": 0.5, "p_red": 0.25}), ("amber", 0.5))
        self.assertEqual(build_site.behind_colour({"colour": "yellow", "p_amber": 0.1, "p_red": 0.06}), ("red", 0.06))
        for h in forecast.HAZARDS:
            for level in ("amber", "red"):
                self.assertNotIn("threshold", build_site.event_text(h, level), h["id"])
        cold = next(h for h in forecast.HAZARDS if h["id"] == "cold")
        self.assertEqual(build_site.event_text(cold, "amber"), "a temperature of −15 °C or lower")

    def test_todays_reading_reads_the_scores_and_the_time_is_in_the_page(self):
        scores = [{"hazard": "vis", "level": "amber", "lead_days": "all", "readable": True, "threshold": 3000.0,
                   "unit": "m", "n": 1000, "events": 40},
                  {"hazard": "wind", "level": "amber", "lead_days": "all", "readable": False, "threshold": 65.0,
                   "unit": "km/h", "n": 1000, "events": 0}]
        _, html, text = self._reading([75.0], {"resolved": 12345, "unresolved": 0, "first_day": "2026-11-19",
                                               "last_day": "2026-12-30", "rules": {}, "scores": scores})
        self.assertIn("Vis has checked 12,345 forecasts against airfield weather reports since 19 November 2026. "
                      "Enough events have followed to score the visibility forecasts. Measured skill gives the results.", text)
        self.assertIn('<a href="#skill">Measured skill</a>', html)
        self.assertEqual(html.count("31 October 2026, 00:00 UTC"), 2)   # the stamp and the footer, without script
        self.assertNotIn("Loading forecast", html)
        self.assertNotIn("<!--VIS-", html)

    def test_site_has_map_below_the_table_and_csp_allows_only_the_tile_hosts(self):
        doc = forecast.build_forecast_doc(forecast.load_zones()[:1], {
            "ncep_gefs025": [_synthetic_model(hours=72)], "ecmwf_ifs025": [_synthetic_model(hours=72)]},
            days=3, generated_at="2026-10-31T18:00:00Z")
        files = build_site.build(doc)
        html = files["index.html"]
        self.assertLess(html.index('id="todays-reading"'), html.index('id="vis-table"'))
        self.assertLess(html.index('id="vis-table"'), html.index('id="weather-map"'))
        # Closed, the map panel is one line: its title and its button. The notes wait in the hidden body.
        closed = html.split('id="weather-map"')[1].split('<div id="wx-body" hidden>')[0]
        self.assertNotIn("<p", closed)
        self.assertIn('src="wxmap.js"', html)
        csp = next(l for l in files["_headers"].splitlines() if "Content-Security-Policy" in l)
        self.assertIn("img-src 'self' data: https://gibs.earthdata.nasa.gov https://view.eumetsat.int "
                      "https://opengeo.ncep.noaa.gov https://geo.weather.gc.ca https://nowcoast.noaa.gov;", csp)
        self.assertIn('id="wx-overlays"', html)
        self.assertIn("script-src 'self' https://static.cloudflareinsights.com;", csp)   # the page view counter
        self.assertTrue((ROOT / "site" / "wxmap.js").exists())
        self.assertTrue((ROOT / "site" / "vendor" / "leaflet" / "leaflet.js").exists())
        outlines = json.loads((ROOT / "site" / "geo" / "outlines.json").read_text(encoding="utf-8"))
        self.assertGreater(len(outlines["land"]), 50)
        self.assertGreater(len(outlines["borders"]), 100)
        # Nothing of the map loads with the page: no Leaflet stylesheet in the head, the map body hidden until
        # "Show the map", and the caption names the UTC day the points are coloured for.
        self.assertNotIn("leaflet.css", html.split("</head>")[0])
        self.assertIn('id="wx-open"', html)
        self.assertIn('<div id="wx-body" hidden>', html)
        self.assertIn("outlook for the current UTC day", html)
        self.assertNotIn("today’s outlook", html)
        self.assertNotIn("minutes after the scan", html)

    def test_layers_record_how_far_back_each_service_keeps_frames(self):
        ncep = wxmap.wms_layers(NCEP_CAPS, "conus")
        geomet = wxmap.wms_layers(GEOMET_CAPS, "geomet", qualify=False)
        doc = wxmap.build_manifest(None, None, now=self.NOW, ncep=ncep, geomet=geomet)
        by = {l["sector"]: l for l in next(p for p in doc["products"] if p["id"] == "radar")["layers"]}
        self.assertEqual((by["conus"]["first"], by["conus"]["keep_s"]), ("2026-11-22T02:16:10Z", 234))
        self.assertEqual((by["canada"]["first"], by["canada"]["keep_s"]), ("2026-11-21T23:24:00Z", 3 * 3600))
        gibs = wxmap.build_manifest(wxmap.gibs_layers(GIBS_CAPS), None, now=self.NOW)
        ir = next(p for p in gibs["products"] if p["id"] == "ir")["layers"][0]
        self.assertEqual((ir["first"], ir["keep_s"]), ("2026-11-21T00:00:00Z", 26 * 3600 - 600))
        first, latest, step = wxmap.time_range(["2026-11-22T01:50:00Z,2026-11-22T01:55:00Z,2026-11-22T02:00:00Z"])
        self.assertEqual((wxmap.iso(first), wxmap.iso(latest), step), ("2026-11-22T01:50:00Z", "2026-11-22T02:00:00Z", 300))

    def test_page_times_come_from_the_readers_clock(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        r = subprocess.run([node, str(ROOT / "tests" / "wxmap_check.mjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_host_that_times_out_is_not_asked_again(self):
        from unittest import mock
        for mod in (wxmap, gfs, wxobs):
            calls = []

            def hang(req, timeout=None):
                calls.append((req.full_url, timeout))
                raise TimeoutError("timed out")
            mod._HUNG.clear()
            with mock.patch.object(mod.urllib.request, "urlopen", hang):
                with self.assertRaises(TimeoutError):
                    mod.fetch("https://slow.example.invalid/a")
                with self.assertRaises(TimeoutError):
                    mod.fetch("https://slow.example.invalid/b")
            self.assertEqual(calls, [("https://slow.example.invalid/a", mod.TIMEOUT_S)], mod.__name__)
            self.assertLessEqual(mod.TIMEOUT_S, 20)
            mod._HUNG.clear()

    def test_map_build_steps_cannot_stop_the_deploy(self):
        wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        steps = wf.split("\n      - ")
        for name in ("Weather map layers", "Jet stream and snow depth", "Hail reports and smoke"):
            step = next(s for s in steps if s.startswith(f"name: {name}"))
            self.assertIn("continue-on-error: true", step, name)
            self.assertRegex(step, r"timeout-minutes: [1-3]\b", name)
        self.assertLess(wf.index("Hail reports and smoke"), wf.index("Deploy site/ to Cloudflare Pages"))


class GfsDecodeTests(unittest.TestCase):
    @staticmethod
    def msg(body: bytes) -> bytes:
        n = 16 + len(body) + 4
        return b"GRIB\0\0\0\x02" + n.to_bytes(8, "big") + body + b"7777"

    def test_messages_split_on_their_own_lengths(self):
        a, b = self.msg(b"one"), self.msg(b"second")
        self.assertEqual(list(gfs.messages(a + b)), [a, b])
        self.assertEqual(list(gfs.messages(b"")), [])
        with self.assertRaises(ValueError):
            list(gfs.messages(a[:-2]))

    def test_decode_reads_from_memory_with_no_temporary_file(self):
        # eccodes keeps a file it reads open, and Windows can neither reopen nor remove an open file; decode() hands
        # each message to eccodes from memory. A stand-in for eccodes records what it was given.
        import types
        from unittest import mock
        given = []
        keys = {"latitudeOfFirstGridPointInDegrees": 90.0, "latitudeOfLastGridPointInDegrees": -90.0,
                "missingValue": 9999.0, "shortName": "u", "level": 250, "Ni": 2, "Nj": 1,
                "longitudeOfFirstGridPointInDegrees": 0.0, "jDirectionIncrementInDegrees": 1.0,
                "iDirectionIncrementInDegrees": 1.0}
        fake = types.SimpleNamespace(
            codes_new_from_message=lambda m: given.append(m) or len(given),
            codes_get=lambda gid, k: keys[k], codes_get_values=lambda gid: [3.0, 9999.0],
            codes_release=lambda gid: None)
        a, b = self.msg(b"one"), self.msg(b"two")
        with mock.patch.dict(sys.modules, {"eccodes": fake}):
            out = gfs.decode(a + b)
        self.assertEqual(given, [a, b])
        self.assertEqual([m["values"] for m in out], [[3.0, None], [3.0, None]])
        self.assertEqual(out[0]["dlat"], -1.0)


def _grib53(values, ni, nj, la1=10.0, lo1=0.0, step=0.25, group=3, order=2):
    """A tiny GRIB2 message, grid 3.0 and data template 5.3 (second-order spatial differencing, no missing values),
    holding integer `values` (R=0, E=0, D=0). Written from the WMO template layout, for the decoder's tests."""
    import struct

    def sm(v, n):   # sign and magnitude
        return ((1 << (8 * n - 1)) | -v if v < 0 else v).to_bytes(n, "big")

    def nbits(v):
        return max(1, int(v).bit_length()) if v else 0

    f = list(values)
    if order == 2:
        sd = [f[i] - 2 * f[i - 1] + f[i - 2] for i in range(2, len(f))]
    else:
        sd = [f[i] - f[i - 1] for i in range(1, len(f))]
    minsd = min(sd)
    x = [0] * order + [v - minsd for v in sd]
    groups = [x[i:i + group] for i in range(0, len(x), group)]
    refs = [min(g) for g in groups]
    widths = [nbits(max(g) - r) for g, r in zip(groups, refs)]
    lens = [len(g) for g in groups]
    rb, wb, lb = max(1, nbits(max(refs))), max(1, nbits(max(widths))), max(1, nbits(max(lens) - min(lens)))
    bits = []

    def put(v, n):
        bits.extend((v >> (n - 1 - k)) & 1 for k in range(n))

    def pad():
        while len(bits) % 8:
            bits.append(0)
    for r in refs:
        put(r, rb)
    pad()
    for w in widths:
        put(w, wb)
    pad()
    for n in lens:
        put(n - min(lens), lb)
    pad()
    for g, r, w in zip(groups, refs, widths):
        for v in g:
            put(v - r, w)
    pad()
    packed = bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))
    octs = 2
    data = b"".join(sm(v, octs) for v in f[:order]) + sm(minsd, octs) + packed
    n = len(f)
    s1 = struct.pack(">IB", 21, 1) + bytes(16)
    s3 = (struct.pack(">IBBIBBH", 72, 3, 0, n, 0, 0, 0) + bytes(16) + struct.pack(">II", ni, nj) + bytes(8)
          + sm(int(la1 * 1e6), 4) + sm(int(lo1 * 1e6), 4) + b"\x30"
          + sm(int((la1 - step * (nj - 1)) * 1e6), 4) + sm(int((lo1 + step * (ni - 1)) * 1e6), 4)
          + struct.pack(">II", int(step * 1e6), int(step * 1e6)) + b"\x00")
    s4 = struct.pack(">IBHH", 34, 4, 0, 0) + bytes(25)
    s5 = (struct.pack(">IBIH", 49, 5, n, 3) + struct.pack(">f", 0.0) + sm(0, 2) + sm(0, 2)
          + bytes([rb, 0, 1, 0]) + bytes(8) + struct.pack(">I", len(groups)) + bytes([0, wb])
          + struct.pack(">I", min(lens)) + bytes([1]) + struct.pack(">I", lens[-1]) + bytes([lb, order, octs]))
    s6 = struct.pack(">IBB", 6, 6, 255)
    s7 = struct.pack(">IB", 5 + len(data), 7) + data
    body = s1 + s3 + s4 + s5 + s6 + s7 + b"7777"
    return b"GRIB" + bytes([0, 0, 0, 2]) + struct.pack(">Q", 16 + len(body)) + body


class GefsCeilingTests(unittest.TestCase):
    """The low ceiling trial: tools/gefs.py's decoder and series, the hazard, and METAR ceilings in verify.py."""
    NI, NJ = 5, 4   # 10.00..9.25 N, 0.00..1.00 E

    def field(self, base=400):
        return [base + 37 * k - (k % 3) * 11 + (k * k) % 7 for k in range(self.NI * self.NJ)]

    def test_decoder_reads_a_template_5_3_record(self):
        vals = self.field()
        for order in (1, 2):
            msg = _grib53(vals, self.NI, self.NJ, order=order)
            dec = gefs.decode(msg)
            self.assertEqual([round(v) for v in gefs.values_at(dec, range(len(vals)))], vals)
            # Stopping early still gives the right values up to that point.
            self.assertEqual(round(gefs.values_at(gefs.decode(msg, 7), [7])[0]), vals[7])
        g = gefs.grid(gefs.sections(msg)[3])
        self.assertEqual((g["ni"], g["nj"], g["la1"], g["di"], g["scan"]), (5, 4, 10.0, 0.25, 0))
        self.assertEqual(gefs.grid_index(g, 9.52, 0.49), (2 * 5 + 2, 9.5, 0.5))
        got, cells = gefs.point_values(msg, [(9.52, 0.49), (9.26, 359.9)])
        self.assertEqual([round(v) for v in got], [vals[12], vals[15]])
        self.assertEqual(cells, [(9.5, 0.5), (9.25, 0.0)])

    def test_decoder_refuses_what_it_does_not_handle(self):
        msg = bytearray(_grib53(self.field(), self.NI, self.NJ))
        i = msg.find(bytes([0, 0, 0, 49, 5]))
        msg[i + 10] = 40   # data template 5.40 (JPEG 2000)
        with self.assertRaises(ValueError):
            gefs.decode(bytes(msg))
        with self.assertRaises(ValueError):
            gefs.sections(b"GRIB\x00\x00\x00\x01" + bytes(20))

    def test_record_range_and_agl(self):
        idx = ("1:0:d=2026112612:VIS:surface:24 hour fcst:\n28:17000000:d=2026112612:TMP:2 m above ground:24 hour fcst:\n"
               "29:18000000:d=2026112612:HGT:cloud ceiling:24 hour fcst:\n30:19000000:d=2026112612:CAPE:surface:\n")
        self.assertEqual(gefs.record_range(idx), (18000000, 18999999))
        self.assertEqual(gefs.record_range(idx, "CAPE:surface"), (19000000, None))
        with self.assertRaises(KeyError):
            gefs.record_range(idx, "CFRZR:surface")
        self.assertEqual(gefs.agl(20000.0, 120.0), gefs.NO_CEILING_M)
        self.assertEqual(gefs.agl(420.0, 120.0), 300.0)
        self.assertEqual(gefs.agl(80.0, 120.0), 0.0)
        self.assertIsNone(gefs.agl(420.0, None))

    def _bucket(self, run_ok, msgs, elev):
        """A fake opener for the bucket and the elevation API; run_ok is the set of runs whose files exist."""
        import urllib.error
        import urllib.parse
        calls = []
        idx = "1:0:d=x:VIS:surface:\n2:100:d=x:HGT:cloud ceiling:\n"

        def opener(req, timeout=0):
            url = req.full_url
            calls.append(url)
            if url.startswith(gefs.ELEVATION_URL):
                n = len(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["latitude"][0].split(","))
                return _Resp(json.dumps({"elevation": elev[:n]}).encode())
            run = url.split("gefs.")[1][:8] + url.split("/atmos")[0][-2:]
            if run not in run_ok:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if url.endswith(".idx"):
                return _Resp(idx.encode())
            member = url.rsplit("/", 1)[1].split(".")[0]
            step = int(url[-3:])
            body = msgs(member, step)
            return _Resp(body if req.get_header("Range") else b"x" * 100 + body)
        return opener, calls

    def test_ceiling_series_reads_the_newest_complete_run_and_aligns_steps(self):
        import urllib.parse  # noqa: F401
        now = datetime(2026, 11, 27, 4, 30, tzinfo=timezone.utc)
        times = [f"2026-11-27T{h:02d}:00" for h in range(24)]
        low = _grib53([20000] * 20, self.NI, self.NJ)

        def msgs(member, step):
            if member == "gep01" and step in (6, 9):     # 06Z and 09Z valid: 250 m MSL at every cell
                return _grib53([250] * 20, self.NI, self.NJ)
            return low
        opener, calls = self._bucket({"2026112700"}, msgs, [50.0, 60.0])
        pts = [{"lat": 9.52, "lon": 0.49, "icao": "TEST"}]
        series, info = gefs.ceiling_series(pts, times, now, opener=opener, procs=1)
        self.assertEqual((info["state"], info["run_time"], info["age_hours"]), ("used", "2026-11-27T00:00:00Z", 4.5))
        self.assertEqual(info["steps"], 6)    # 06Z..21Z: 03Z is before the current hour
        self.assertEqual(info["cells"][0]["diff_m"], 10.0)
        s = series[0]
        self.assertEqual(len(s), 31)
        self.assertEqual(s["ceiling_agl_member01"][6], 200.0)
        self.assertEqual(s["ceiling_agl_member01"][9], 200.0)
        self.assertEqual(s["ceiling_agl_member01"][12], gefs.NO_CEILING_M)
        self.assertIsNone(s["ceiling_agl_member01"][3])       # past
        self.assertIsNone(s["ceiling_agl_member01"][7])       # between steps
        self.assertTrue(any("gefs.20261127/00/" in c for c in calls))
        # A cell over 300 m from the station is left out and named.
        opener, _ = self._bucket({"2026112700"}, msgs, [50.0, 60.0, 50.0, 400.0])
        series, info = gefs.ceiling_series(pts + [{"lat": 9.3, "lon": 0.0, "icao": "HIGH"}], times, now,
                                           opener=opener, procs=1)
        self.assertIsNone(series[1])
        self.assertEqual((info["points_used"], info["left_out"]), (1, ["HIGH"]))

        # The hazard: one member of 31 under 305 m on two steps; GEFS only, capped at Yellow.
        hourly = {"time": times}
        hourly.update(s)
        d = forecast.score_zone_days([{"hourly": hourly}], 1, now=now, model_ids=["ncep_gefs025"])[0]
        c = d["hazards"]["ceiling"]
        self.assertEqual((c["members"], c["amber_hits"], c["red_hits"], c["models"]), (31, 1, 0, 1))

    def test_ceiling_series_falls_back_a_cycle_and_fails_soft(self):
        now = datetime(2026, 11, 27, 4, 30, tzinfo=timezone.utc)
        times = [f"2026-11-27T{h:02d}:00" for h in range(24)]
        low = _grib53([20000] * 20, self.NI, self.NJ)
        opener, _ = self._bucket({"2026112612"}, lambda m, st: low, [50.0, 60.0])
        series, info = gefs.ceiling_series([{"lat": 9.5, "lon": 0.5}], times, now, opener=opener, procs=1)
        self.assertEqual(info["run_time"], "2026-11-26T12:00:00Z")
        opener, _ = self._bucket(set(), lambda m, st: low, [50.0, 60.0])
        series, info = gefs.ceiling_series([{"lat": 9.5, "lon": 0.5}], times, now, opener=opener, procs=1)
        self.assertIsNone(series)
        self.assertEqual(info["state"], "unavailable")
        self.assertIn("no complete", info["why"])
        opener, _ = self._bucket({"2026112700"}, lambda m, st: b"not grib", [50.0, 60.0])
        series, info = gefs.ceiling_series([{"lat": 9.5, "lon": 0.5}], times, now, opener=opener, procs=1)
        self.assertIsNone(series)
        self.assertIn("ValueError", info["why"])

    def test_hazard_is_capped_yellow_and_never_a_warning(self):
        h = next(h for h in forecast.HAZARDS if h["id"] == "ceiling")
        self.assertEqual((h["amber"], h["red"], h["min_steps"], h["max_colour"], h["dir"]), (305.0, 152.0, 2, "yellow", "below"))
        times = [f"2026-11-27T{h:02d}:00" for h in range(24)]
        hourly = {"time": times}
        for k in range(31):
            hourly["ceiling_agl" if k == 0 else "ceiling_agl_member%02d" % k] = [100.0 if t % 3 == 0 else None for t in range(24)]
        d = forecast.score_zone_days([{"hourly": hourly}], 1, model_ids=["ncep_gefs025"])[0]
        self.assertEqual(d["hazards"]["ceiling"]["p_red"], 1.0)
        self.assertEqual(d["hazards"]["ceiling"]["colour"], "yellow")
        self.assertEqual(d["colour"], "yellow")

    def test_metar_ceiling(self):
        c = lambda raw: verify.ceiling_m({"raw": raw})  # noqa: E731
        # Cut from history/metar (16-18 Nov 2026).
        self.assertEqual(c("METAR EYVI 170020Z 17012KT 9999 OVC008 03/02 Q1000 NOSIG"), 243.8)
        self.assertEqual(c("METAR EYVI 170150Z 17013KT 8000 -RA OVC004 03/03 Q0999 TEMPO 3000 RA BR OVC002"), 121.9)
        self.assertEqual(c("METAR EYVI 180220Z 17004KT 130V200 0700 R01/1000D FG VV002 02/02 Q0990 NOSIG"), 61.0)
        self.assertEqual(c("METAR MUHA 161550Z 08011KT 040V110 9000 SCT030 27/19 Q1020"), verify.NO_CEILING_M)
        self.assertEqual(c("METAR DRRN 161600Z 07011KT CAVOK 38/M04 Q1011 NOSIG"), verify.NO_CEILING_M)
        self.assertEqual(c("METAR DRRN 161800Z 07005KT 8000 NSC 32/M03 Q1012 NOSIG"), verify.NO_CEILING_M)
        self.assertEqual(c("METAR TEST 010000Z AUTO 00000KT 9999 NCD 10/05 Q1015"), verify.NO_CEILING_M)
        self.assertEqual(c("METAR TEST 010000Z 00000KT 9999 FEW005 BKN012CB OVC030 10/05 Q1015"), 365.8)
        self.assertIsNone(c("METAR TEST 010000Z AUTO 00000KT 9999 BKN/// 10/05 Q1015"))
        self.assertIsNone(c("METAR TEST 010000Z AUTO 00000KT 9999 VV/// 10/05 Q1015"))
        self.assertIsNone(c("METAR TEST 010000Z 00000KT 9999 10/05 Q1015"))
        self.assertIsNone(c("METAR TEST 010000Z 00000KT 9999 10/05 Q1015 RMK BKN005"))
        self.assertEqual(verify.value("ceiling", {"raw": "METAR X 010000Z 9999 OVC008 01/01 Q1000"}), 243.8)
        self.assertIn("ceiling", verify.SCORED)

    def test_ceiling_resolves_against_metars(self):
        hz = next(h for h in forecast.HAZARDS if h["id"] == "ceiling")
        steps = [datetime(2026, 11, 17, h, tzinfo=timezone.utc) for h in range(0, 24, 3)]
        mk = lambda h, grp: {"obs_time": f"2026-11-17T{h:02d}:00:00Z", "raw": f"METAR EYVI 17{h:02d}00Z 9999 {grp} 03/02 Q1000"}  # noqa: E731
        reps = [mk(h, "OVC008" if h in (6, 9) else "SCT030") for h in range(0, 24, 3)]
        self.assertEqual(verify.resolve_level(hz, hz["amber"], steps, reps)[:3], (1, 8, 243.8))
        self.assertEqual(verify.resolve_level(hz, hz["red"], steps, reps)[0], 0)

    def test_a_forecast_built_before_a_hazard_existed_does_not_leave_it_unobserved(self):
        # The shared observation line for a point, day and window start is written once, from the first forecast file
        # (oldest name first). A build from before the ceiling trial carries no "ceiling" hazard; the line must still
        # observe the ceiling, so the later ceiling forecasts for that day resolve.
        import gzip
        import tempfile
        defs = [h for h in forecast.HAZARDS if h["id"] != "ceiling"]
        day, start = "2026-11-28", "2026-11-28T00:00Z"

        def doc(gen, hazards, with_ceiling):
            fc = {"vis": {"p_amber": 0.1, "p_red": 0.0, "members": 82}}
            if with_ceiling:
                fc["ceiling"] = {"p_amber": 0.6, "p_red": 0.2, "members": 31}
            return {"generated_at": gen, "hazards": hazards,
                    "zones": [{"id": "eyvi", "icao": "EYVI", "days": [{"day": day, "from": start, "hazards": fc}]}]}

        with tempfile.TemporaryDirectory() as d:
            fdir, mdir, vdir = Path(d) / "fc", Path(d) / "metar", Path(d) / "verify"
            fdir.mkdir()
            for name, body in (
                    ("20261126T1800Z.forecast.gen-20261127T013200Z.json.gz", doc("2026-11-27T01:32:00Z", defs, False)),
                    ("20261127T0000Z.forecast.gen-20261127T032700Z.json.gz",
                     doc("2026-11-27T03:27:00Z", forecast.HAZARDS, True))):
                (fdir / name).write_bytes(gzip.compress(json.dumps(body).encode("utf-8")))
            reps = [{"icao": "EYVI", "obs_time": f"{day}T{h:02d}:00:00Z", "type": "METAR", "temp_c": 3,
                     "wspd_kt": 5, "wgst_kt": None, "visib": "6+",
                     "raw": f"METAR EYVI 28{h:02d}00Z 00005KT 9999 {'OVC008' if h in (6, 9) else 'SCT030'} 03/02 Q1000"}
                    for h in range(0, 24, 3)]
            metar.append(mdir, reps)
            now = datetime(2026, 11, 29, 7, 0, tzinfo=timezone.utc)
            obs, pairs = verify.resolve(fdir, mdir, vdir, now=now)
            self.assertEqual(len(obs), 1)          # one shared line for the point, day and window start
            self.assertEqual(len(pairs), 2)
            self.assertEqual(set(obs[0]["obs"]), set(verify.SCORED))
            self.assertEqual(set(verify.SCORED_DEFS), set(verify.SCORED))
            rows = [r for r in verify.joined(vdir) if r["hazard"] == "ceiling"]
            self.assertEqual({(r["level"], r["outcome"]) for r in rows}, {("amber", 1), ("red", 0)})
            # A second run adds nothing and rewrites nothing.
            before = (vdir / "observed.jsonl").read_bytes()
            self.assertEqual(verify.resolve(fdir, mdir, vdir, now=now), ([], []))
            self.assertEqual((vdir / "observed.jsonl").read_bytes(), before)

    def test_ceiling_scores_count_only_the_rh_method_and_set_older_builds_aside(self):
        base = {"zone": "eyvi", "day": "2026-11-28", "lead_days": 1, "hazard": "ceiling", "level": "amber",
                "p": 0.6, "outcome": 1, "why": None, "threshold": 305.0, "unit": "m"}
        rows = [
            # An old build of one run, then a newer build of the same run with the RH method: the newer one counts.
            {**base, "forecast": "a1", "run": "R1", "generated_at": "2026-11-27T01:00:00Z", "ceiling_method": None},
            {**base, "forecast": "a2", "run": "R1", "generated_at": "2026-11-27T21:00:00Z",
             "ceiling_method": verify.CEILING_METHOD},
            # A run built only before the switch: set aside, not scored.
            {**base, "forecast": "b1", "run": "R0", "generated_at": "2026-11-26T19:00:00Z", "ceiling_method": None},
            # Other hazards are never set aside.
            {**base, "forecast": "b1", "run": "R0", "generated_at": "2026-11-26T19:00:00Z", "ceiling_method": None,
             "hazard": "vis", "threshold": 3000.0},
        ]
        doc = verify.score(rows)
        cell = [c for c in doc["scores"] if c["hazard"] == "ceiling" and c["level"] == "amber"
                and c["lead_days"] == "all"][0]
        vis = [c for c in doc["scores"] if c["hazard"] == "vis" and c["level"] == "amber"
               and c["lead_days"] == "all"][0]
        self.assertEqual((cell["n"], vis["n"]), (1, 1))
        self.assertEqual([(s["hazard"], s["n"]) for s in doc["set_aside"]], [("ceiling", 1)])
        self.assertIn("1 ceiling forecast built from the GEFS cloud-ceiling field", build_site.verification_html(doc))
        self.assertEqual(verify.score(rows[1:2])["set_aside"], [])

    def test_reach_marks_thresholds_the_model_ground_puts_out_of_reach(self):
        hz = next(h for h in forecast.HAZARDS if h["id"] == "ceiling")
        # reach() defaults are the hazard's own thresholds.
        self.assertEqual(gefs.reach(0, 0, 17)["lowest_agl_m"], 17)
        self.assertEqual((hz["amber"], hz["red"]), (305.0, 152.0))
        visr = gefs.reach(1658.0, 2175.5, 17.0)           # Srinagar: ground 518 m above the field
        self.assertEqual((visr["amber"], visr["red"], visr["lowest_agl_m"]), (False, False, 534))
        fzna = gefs.reach(1526.0, 1796.0, 17.0)           # Goma: Amber only from the lowest layer, Red never
        self.assertEqual((fzna["amber"], fzna["red"], fzna["lowest_layer_only"]), (True, False, ["amber"]))
        haab = gefs.reach(2326.0, 2424.7, 17.0)
        self.assertEqual((haab["amber"], haab["red"], haab["lowest_layer_only"]), (True, True, ["red"]))
        opis = gefs.reach(535.0, 468.8, 17.0)             # ground below the station: lowest layer reads 0
        self.assertEqual((opis["lowest_agl_m"], opis["red"], opis["ground_minus_station_m"]), (0, True, -66.2))
        self.assertIsNone(gefs.reach(None, 100.0, 17.0))

    def test_terrain_file_covers_every_point_at_its_nearest_cell(self):
        terrain, lowest = gefs.load_terrain()
        self.assertEqual(lowest, 17.0)
        doc = json.loads((ROOT / "config" / "gefs_terrain.json").read_text(encoding="utf-8"))
        pts = forecast.expand_points(forecast.load_zones(str(ROOT / "config" / "points.json")))
        self.assertEqual(set(terrain), {p["id"] for p in pts})
        for p in pts:
            cell = doc["points"][p["id"]]["cell"]
            self.assertEqual(doc["points"][p["id"]]["icao"], p["icao"])
            self.assertAlmostEqual(cell[0], round(p["lat"] * 4) / 4)
            self.assertAlmostEqual(cell[1] % 360, (round(p["lon"] * 4) / 4) % 360)

    def test_page_and_feed_state_the_rh_method_and_name_points_left_out(self):
        pts = forecast.expand_points(forecast.load_zones(str(ROOT / "config" / "points.json")))
        doc = {"zones": [{"id": p["id"], "icao": p["icao"], "station": p.get("station") or p["name"]} for p in pts],
               "ceiling": {"state": "used", "left_out": ["VISR"], "cells": []}}
        html = build_site.ceiling_limits_html(doc)
        self.assertIn("relative humidity at the model’s four lowest levels", html)
        self.assertIn("Left out in this build: Srinagar (VISR).", html)
        self.assertIn("Verdict’s independent re-score of Vis covers wind, visibility, heat and cold", html)
        self.assertNotIn("  ", html)
        self.assertIn("(VISR).", feed_v2.ceiling_limits(doc))
        self.assertNotIn("CAPE", next(h for h in forecast.HAZARDS if h["id"] == "ceiling")["why"])
        # The old field's reach marks still work for comparison runs.
        checks = [{"station_elevation_m": 1658.0, "ok": True}]
        gefs.add_reach([{"id": "x"}], checks, {"x": 2175.5}, 17.0)
        self.assertEqual((checks[0]["ok"], checks[0]["reach"]["amber"]), (True, False))

    def test_rh_base_takes_the_lowest_saturated_level(self):
        z = [22.0, 71.0, 126.0, 190.0]
        self.assertEqual(gefs.rh_base(z, [80, 96, 99, 99]), 71.0)
        self.assertEqual(gefs.rh_base(z, [95, 10, 10, 10]), 22.0)
        self.assertEqual(gefs.rh_base(z, [94.9, 90, 90, 90]), gefs.NO_CEILING_M)
        self.assertEqual(gefs.rh_base([-3.0] + z[1:], [99, 0, 0, 0]), 0.0)
        self.assertEqual(gefs.rh_base(z, [None, 97, 0, 0]), 71.0)

    def test_best_cell_is_the_one_whose_ground_is_nearest_the_station(self):
        g = {"ni": 4, "nj": 3, "la1": 10.0, "lo1": 0.0, "di": 0.5, "dj": 0.5, "scan": 0}
        ground = {k: float(100 * k) for k in range(12)}     # index j*4+i
        # A point at 9.7 N 0.7 E sits among indices 1, 2, 5, 6 (ground 100, 200, 500, 600 m).
        c = gefs.best_cells(g, ground, [(9.7, 0.7)], [480.0])[0]
        self.assertEqual((c["index"], c["ground_m"], c["lat"], c["lon"]), (5, 500.0, 9.5, 0.5))
        self.assertEqual(sorted(gefs.candidate_indices(g, [(9.7, 0.7)])), [1, 2, 5, 6])

    def test_rh_ceiling_series_reads_members_and_leaves_out_far_cells(self):
        import urllib.error
        import urllib.parse
        NI, NJ = self.NI, self.NJ
        names = ["HGT:surface"] + gefs.HGT_RECORDS + gefs.RH_RECORDS
        idx = "".join(f"{k + 1}:{1000 * k}:d=x:{n}:\n" for k, n in enumerate(names)) \
            + f"{len(names) + 1}:{1000 * len(names)}:d=x:LAND:surface:\n"
        heights = {"HGT:1 hybrid level": 22, "HGT:2 hybrid level": 71, "HGT:3 hybrid level": 126, "HGT:4 hybrid level": 190}

        def body(name, member, step):
            if name == "HGT:surface":
                return _grib53([0] * (NI * NJ - 1) + [900], NI, NJ)      # the last cell is a mountain
            if name in heights:
                return _grib53([heights[name]] * (NI * NJ - 1) + [900 + heights[name]], NI, NJ)
            lvl = int(name.split(":")[1].split()[0])
            wet = member == "gep01" and step in (6, 9) and lvl >= 2      # RH 99 from level 2 up: base 71 m
            return _grib53([99 if wet else 60] * (NI * NJ), NI, NJ)

        def opener(req, timeout=0):
            url = req.full_url
            if url.startswith(gefs.ELEVATION_URL):
                n = len(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["latitude"][0].split(","))
                return _Resp(json.dumps({"elevation": [10.0] * n}).encode())
            self.assertIn("pgrb2bp5", url)
            if "gefs.20261127/00/" not in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if url.endswith(".idx"):
                return _Resp(idx.encode())
            start = int(req.get_header("Range").split("=")[1].split("-")[0])
            member = url.rsplit("/", 1)[1].split(".")[0]
            return _Resp(body(names[start // 1000], member, int(url[-3:])))

        now = datetime(2026, 11, 27, 4, 30, tzinfo=timezone.utc)
        times = [f"2026-11-27T{h:02d}:00" for h in range(24)]
        pts = [{"lat": 9.9, "lon": 0.1, "icao": "LOW"}, {"lat": 8.6, "lon": 1.9, "icao": "HIGH"}]
        series, info = gefs.rh_ceiling_series(pts, times, now, opener=opener, procs=1, threads=4)
        self.assertEqual((info["state"], info["method"], info["left_out"]), ("used", "rh-lowest-levels", []))
        s = series[0]
        self.assertEqual(s["ceiling_agl_member01"][6], 71.0)
        self.assertEqual(s["ceiling_agl_member01"][12], gefs.NO_CEILING_M)
        self.assertEqual(s["ceiling_agl"][6], gefs.NO_CEILING_M)
        self.assertIsNone(s["ceiling_agl_member01"][7])
        # HIGH's four cells include the 900 m mountain, but its best cell is at sea level, 10 m from the station.
        self.assertEqual(info["cells"][1]["cell_elevation_m"], 0.0)
        hourly = {"time": times}
        hourly.update(s)
        d = forecast.score_zone_days([{"hourly": hourly}], 1, now=now, model_ids=["ncep_gefs025"])[0]
        self.assertEqual((d["hazards"]["ceiling"]["amber_hits"], d["hazards"]["ceiling"]["red_hits"]), (1, 1))

class _Resp:
    status = 200

    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def _fake_open_meteo_and_awc(req, timeout=0):
    """A stand-in for Open-Meteo's forecast API and AWC: 2 days back, 2 ahead, hourly, for each requested point."""
    import urllib.parse
    u = urllib.parse.urlparse(req.full_url)
    q = dict(urllib.parse.parse_qsl(u.query))
    t0 = int(datetime(2026, 11, 20, 0, tzinfo=timezone.utc).timestamp())
    if u.path.endswith("/forecast"):
        out = []
        for la, lo in zip(q["latitude"].split(","), q["longitude"].split(",")):
            hourly = {"time": [t0 + 3600 * i for i in range(96)]}
            for k in locations.HOURLY:
                hourly[k] = [5.0 + (i % 24) / 4 for i in range(96)]
            daily = {"time": [t0 + 86400 * d for d in range(4)]}
            for k in locations.DAILY:
                daily[k] = [1.0, 2.0, 3.0, 4.0]
            daily["temperature_2m_max"] = [12.0, 30.0, 11.0, 10.0]  # the 21st breaks the record below
            cur = {"time": t0 + 2 * 86400 + 4 * 3600, **{k: 1.0 for k in locations.CURRENT}}
            out.append({"latitude": float(la), "longitude": float(lo), "elevation": 120.0, "timezone": "UTC",
                        "timezone_abbreviation": "UTC", "utc_offset_seconds": 0, "hourly": hourly, "daily": daily,
                        "current": cur})
        return _Resp(json.dumps(out if len(out) > 1 else out[0]).encode())
    if "metar" in u.path:
        raise AssertionError("the pop-up reads METARs from history/metar, never from AWC directly")
    if "taf" in u.path:
        ids = q["ids"].split(",")
        rows = []
        for n, i in enumerate(ids):
            # every station's last TAF of 9 Nov, long expired (AWC still answers with it) ...
            rows.append({"icaoId": i, "issueTime": "2026-11-09T23:00:00.000Z", "validTimeFrom": t0 - 10 * 86400,
                         "validTimeTo": t0 - 9 * 86400, "rawTAF": f"TAF {i} 092300Z 1000/1024 13009KT 9999"})
            if n == 0:   # ... and, for the first station only, a current one: 22 Nov 00Z to 23 Nov 06Z
                rows.append({"icaoId": i, "issueTime": "2026-11-21T23:00:00.000Z", "validTimeFrom": t0 + 2 * 86400,
                             "validTimeTo": t0 + 3 * 86400 + 6 * 3600, "rawTAF": f"TAF {i} 212300Z 2200/2306 25012KT 9999"})
        return _Resp(json.dumps(rows).encode())
    raise AssertionError(req.full_url)


def _awc_metar(icao, t, **kw):
    """An AWC JSON METAR as the API gives it."""
    r = {"icaoId": icao, "obsTime": int(t.timestamp()), "metarType": "METAR", "temp": 8, "dewp": 4, "wdir": 250,
         "wspd": 12, "wgst": 22, "visib": "6+", "altim": 1012, "fltCat": "MVFR", "wxString": "-RA",
         "rawOb": f"METAR {icao} {t:%d%H%M}Z 25012G22KT 9999 -RA FEW012 BKN025 08/04 Q1012",
         "clouds": [{"cover": "FEW", "base": 1200}, {"cover": "BKN", "base": 2500}]}
    r.update(kw)
    return r


def _fake_climate(lat=50.0):
    from datetime import date, timedelta
    import math
    daily = {"time": [], "temperature_2m_max": [], "temperature_2m_min": [], "precipitation_sum": []}
    d = date(1991, 1, 1)
    while d <= date(2020, 12, 31):
        doy = d.timetuple().tm_yday
        base = 10 - 12 * math.cos(2 * math.pi * (doy - 15) / 365)
        daily["time"].append(d.isoformat())
        daily["temperature_2m_max"].append(base + 5 + (d.year % 5))
        daily["temperature_2m_min"].append(base - 5 - (d.year % 3))
        daily["precipitation_sum"].append(2.0 if d.day % 3 == 0 else 0.0)
        d += timedelta(1)
    return climate.summarise(daily, 1991, 2020, lat)


class LocationTests(unittest.TestCase):
    """The location pop-up's data (22 Nov 2026): sun and moon, climate summary, the per-point file and its history."""

    def test_sunrise_and_sunset_match_the_almanac_within_three_minutes(self):
        # USNO for Kyiv (50.45 N, 30.52 E), 22 Nov 2026: sunrise 05:21 UTC, sunset 14:03 UTC
        s = astro.sun_day(50.45, 30.52, datetime(2026, 11, 22, tzinfo=timezone.utc))
        rise = datetime.fromisoformat(s["sunrise"].replace("Z", "+00:00"))
        sset = datetime.fromisoformat(s["sunset"].replace("Z", "+00:00"))
        self.assertLess(abs((rise - datetime(2026, 11, 22, 5, 21, tzinfo=timezone.utc)).total_seconds()), 180)
        self.assertLess(abs((sset - datetime(2026, 11, 22, 14, 3, tzinfo=timezone.utc)).total_seconds()), 180)
        self.assertIsNone(s["polar"])

    def test_polar_night_has_no_sunrise(self):
        s = astro.sun_day(78.2, 15.6, datetime(2026, 12, 21, tzinfo=timezone.utc))  # Svalbard
        self.assertEqual((s["polar"], s["sunrise"], s["sunset"]), ("polar_night", None, None))

    def test_moon_phase_names_the_full_moon(self):
        p = astro.moon_phase(datetime(2026, 11, 24, 15, tzinfo=timezone.utc))
        self.assertEqual(p["name"], "Full moon")

    def test_koppen_classes(self):
        # Kyiv-like: cold winter, warm summer, no dry season -> Dfb; a hot desert -> BWh
        self.assertEqual(climate.koppen([-4, -3, 2, 9, 15, 18, 20, 19, 14, 8, 2, -2],
                                        [40, 40, 40, 45, 55, 70, 75, 60, 50, 40, 45, 45], 50.4), "Dfb")
        self.assertEqual(climate.koppen([20, 22, 25, 29, 33, 35, 35, 35, 33, 29, 25, 21],
                                        [5, 3, 2, 1, 0, 0, 0, 0, 0, 1, 2, 4], 25.0), "BWh")

    def test_climate_summary_has_normals_and_dated_records_for_every_day(self):
        c = _fake_climate()
        self.assertEqual(len(c["daily"]["normal_tmax_c"]), 366)
        i = climate.MD_INDEX["07-15"]
        self.assertGreater(c["daily"]["normal_tmax_c"][i], c["daily"]["normal_tmin_c"][i])
        self.assertGreaterEqual(c["daily"]["record_tmax_c"][i], c["daily"]["normal_tmax_c"][i])
        self.assertIn(c["daily"]["record_tmax_year"][i], range(1991, 2021))
        self.assertEqual(len(c["monthly"]["tmax_c"]), 12)

    def _doc(self):
        zones = forecast.load_zones()[:2]
        m = [_synthetic_model(hours=72, gust=70.0), _synthetic_model(hours=72)]
        ok = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 120.0, "station_elevation_m": 127.0,
              "diff_m": -7.0, "ok": True}
        return forecast.build_forecast_doc(zones, {"ncep_gefs025": m, "ecmwf_ifs025": m}, days=3,
                                           generated_at="2026-10-31T18:00:00Z", grids=[ok, ok])

    def _store(self, d, icaos):
        """A METAR store with two reports per station before `now` (22 Nov 04:30Z) and one after it."""
        reps = []
        for i in icaos:
            for t in (datetime(2026, 11, 22, 2, 30, tzinfo=timezone.utc), datetime(2026, 11, 22, 3, 0, tzinfo=timezone.utc),
                      datetime(2026, 11, 22, 5, 0, tzinfo=timezone.utc)):
                reps.append(metar.norm(_awc_metar(i, t)))
        metar.append(d, reps)
        return d

    def test_a_record_year_counts_only_once_era5_has_all_its_days(self):
        import contextlib
        import io
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "climate.json"
            path.write_text(json.dumps({"schema": climate.SCHEMA, "points": {}}), encoding="utf-8")
            for day, want in (("2026-12-31", 2025), ("2027-01-01", 2025), ("2027-01-10", 2025), ("2027-01-11", 2026),
                              ("2027-12-31", 2026)):
                class Clock(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime.fromisoformat(day + "T14:10:00+00:00")
                seen = []
                with mock.patch.object(climate, "datetime", Clock), contextlib.redirect_stdout(io.StringIO()), \
                        mock.patch.object(climate, "needs", lambda entry, first, last: seen.append(last) or False):
                    climate.main(["--cache", str(path)])
                self.assertEqual(set(seen), {want}, day)

    def test_the_page_names_no_fixed_end_year_for_the_records(self):
        self.assertNotRegex((ROOT / "tools" / "build_site.py").read_text(encoding="utf-8"), r"1991.20(2[1-9]|[3-9]\d)")

    def test_location_file_joins_forecast_metar_store_and_climate_and_never_raises(self):
        import tempfile
        doc = self._doc()
        clim = {"points": {doc["zones"][0]["id"]: _fake_climate()}, "updated_at": "2026-11-22T00:00:00Z"}
        now = datetime(2026, 11, 22, 4, 30, tzinfo=timezone.utc)
        icaos = [z["icao"] for z in doc["zones"]]
        with tempfile.TemporaryDirectory() as d:
            store = self._store(d, icaos)
            loc = locations.build(doc, clim, now=now, opener=_fake_open_meteo_and_awc, wait=lambda s: None,
                                  metar_dir=store)
            empty = tempfile.mkdtemp(dir=d)

            def broken(req, timeout=0):
                raise ConnectionError("down")
            bad = locations.build(doc, None, now=now, opener=broken, wait=lambda s: None, metar_dir=empty)
        self.assertEqual(loc["schema"], "vis-locations/1")
        p0, p1 = loc["points"]
        self.assertEqual(p0["schema"], "vis-location/1")
        m = p0["now"]["metar"]
        # the newest stored report at or before the build, not the 05:00 one, and no age frozen into the file
        self.assertEqual((m["obs_time"], m["flight_category"], m["ceiling_ft"], m["dewpoint_c"], m["weather"]),
                         ("2026-11-22T03:00:00Z", "MVFR", 2500, 4, "-RA"))
        self.assertNotIn("age_min", m)
        self.assertEqual(p0["today"]["date"], "2026-11-22")
        self.assertIsNotNone(p0["today"]["normal_tmax_c"])
        # The forecast models and the ERA5 records are two datasets, so no day is called above or below a record.
        self.assertFalse([k for t in p0["trends"].values() for k in t if "record" in k])
        self.assertEqual(len(p0["hourly"]["time"]), 96)
        self.assertIsNone(p0["site"]["biome"])
        self.assertEqual(p0["errors"], [])
        self.assertTrue(any(e.startswith("climate:") for e in p1["errors"]))  # not built yet for point 2
        era5 = [x for x in loc["sources"] if x["id"] == "open-meteo-era5"][0]
        self.assertIn("Copernicus Climate Change Service information 2026", era5["attribution"])
        self.assertIn("Neither the European Commission nor ECMWF", era5["disclaimer"])
        self.assertTrue(all(p["now"]["metar"] is None and p["errors"] for p in bad["points"]))

        files = build_site.location_files(loc)
        self.assertIn(f"data/locations/{p0['id']}.json", files)
        index = json.loads(files["data/locations.json"])
        self.assertEqual((index["schema"], len(index["points"])), ("vis-locations-index/1", 2))
        self.assertEqual(index["points"][0]["flight_category"], "MVFR")

        con = None
        with tempfile.TemporaryDirectory() as d:
            try:
                con = history.connect(Path(d) / "h.sqlite")
                raw = json.dumps(loc).encode()
                self.assertEqual(history.load_asset(con, "20261122T0000Z.locations.gen-x.json", raw), "8 daily rows")
                self.assertEqual(history.load_asset(con, "20261122T0000Z.locations.gen-x.json", raw), "already loaded")
                self.assertEqual(con.execute("SELECT COUNT(*) FROM taf").fetchone()[0], 1)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM metar").fetchone()[0], 0)  # not from this file
                history.load_asset(con, "20261122T0000Z.forecast.gen-x.json", json.dumps(doc).encode())
                self.assertGreater(con.execute("SELECT COUNT(*) FROM ensemble").fetchone()[0], 0)
            finally:
                if con is not None:
                    con.close()   # an open handle stops Windows removing the folder

    def test_today_carries_the_sun_of_its_own_date_and_the_night_under_way_or_next(self):
        points = forecast.expand_points(forecast.load_zones())
        now = datetime(2026, 12, 29, 22, 14, tzinfo=timezone.utc)
        # Taipei is eight hours ahead of UTC, so it is already 30 December there and that night has yet to come.
        # Kyiv is two hours ahead and still in the night that began on 29 December.
        for icao, offset, sun_day, night_day in (("RCTP", 28800, "2026-12-30", "2026-12-30"),
                                                 ("UKBB", 7200, "2026-12-30", "2026-12-29"),
                                                 ("SVMI", -14400, "2026-12-29", "2026-12-29")):
            z = next(dict(p) for p in points if p["icao"] == icao)
            z["days"] = [{"day": d, "colour": "green", "sun": astro.sun_day(z["lat"], z["lon"], day),
                          "night": astro.night(z["lat"], z["lon"], day)}
                         for d, day in ((f"2026-12-{n}", datetime(2026, 12, n, tzinfo=timezone.utc)) for n in (29, 30))]
            p = locations.build_point(z, {"utc_offset_seconds": offset}, None, None, None, now, [])
            t = p["today"]
            self.assertEqual((t["date"], t["sun"]["day"], t["night"]["day"]), (sun_day, sun_day, night_day), icao)
            row = locations.index_row(p)
            self.assertEqual((row["sun_date"], row["night_date"]), (sun_day, night_day), icao)
        # Just after 00:00 UTC the point's date can be the one before the forecast's first day: it is worked out.
        z = next(dict(p) for p in points if p["icao"] == "SVMI")
        z["days"] = [{"day": "2026-12-30", "colour": "green", "sun": {"day": "2026-12-30"},
                      "night": astro.night(z["lat"], z["lon"], datetime(2026, 12, 30, tzinfo=timezone.utc))}]
        z["night_before"] = astro.night(z["lat"], z["lon"], datetime(2026, 12, 29, tzinfo=timezone.utc))
        t = locations.build_point(z, {"utc_offset_seconds": -14400}, None, None, None,
                                  datetime(2026, 12, 30, 1, 0, tzinfo=timezone.utc), [])["today"]
        self.assertEqual((t["date"], t["sun"]["day"], t["night"]["day"]), ("2026-12-29",) * 3)
        # The file stands until the next build: two minutes before nautical dawn it names the coming night.
        t = locations.build_point(z, {"utc_offset_seconds": -14400}, None, None, None,
                                  datetime(2026, 12, 30, 9, 53, tzinfo=timezone.utc), [])["today"]
        self.assertEqual(t["night"]["day"], "2026-12-30")

    def test_an_expired_taf_is_never_shown_and_a_current_one_carries_its_times(self):
        doc = self._doc()
        now = datetime(2026, 11, 22, 4, 30, tzinfo=timezone.utc)
        icaos = [z["icao"] for z in doc["zones"]]
        tafs = metar.fetch_tafs(icaos, now, opener=_fake_open_meteo_and_awc, wait=lambda s: None)
        self.assertEqual(list(tafs), [icaos[0]])   # the second station's only TAF ended on 11 Nov
        t = tafs[icaos[0]]
        self.assertEqual((t["issued"], t["valid_from"], t["valid_to"]),
                         ("2026-11-21T23:00:00Z", "2026-11-22T00:00:00Z", "2026-11-23T06:00:00Z"))
        self.assertEqual(locations.taf_view(t, now)["issued"], "2026-11-21T23:00:00Z")
        # the same TAF read after its validity ended (the build checks against its own clock too)
        self.assertIsNone(locations.taf_view(t, datetime(2026, 11, 23, 6, 0, tzinfo=timezone.utc)))
        self.assertIsNone(locations.taf_view(None, now))

    def test_newest_metar_comes_from_the_store_within_the_lookback(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self._store(d, ["AAAA"])
            now = datetime(2026, 11, 22, 4, 30, tzinfo=timezone.utc)
            self.assertEqual(metar.newest(d, ["AAAA"], now)["AAAA"]["obs_time"], "2026-11-22T03:00:00Z")
            self.assertEqual(metar.newest(d, ["BBBB"], now), {})
            later = datetime(2026, 11, 25, 4, 30, tzinfo=timezone.utc)   # 3 days on: nothing within 48 hours
            self.assertEqual(metar.newest(d, ["AAAA"], later), {})
            row = metar.load_day(metar.day_path(d, "2026-11-22T"))[0]
            self.assertEqual((row["dewp_c"], row["wdir"], row["altim_hpa"], row["flt_cat"], row["clouds"][1]["base_ft"]),
                             (4, 250, 1012, "MVFR", 2500))

    def test_history_loads_metars_from_the_store_and_counts_local_lead_days(self):
        import tempfile
        con = None
        with tempfile.TemporaryDirectory() as d:
            try:
                self._store(d, ["AAAA", "BBBB"])
                con = history.connect(Path(d) / "h.sqlite")
                self.assertEqual(history.load_metars(con, d), 6)
                self.assertEqual(history.load_metars(con, d), 0)   # loading again changes nothing
                self.assertEqual(con.execute("SELECT ceiling_ft, flight_category FROM metar LIMIT 1").fetchone(),
                                 (2500.0, "MVFR"))
            finally:
                if con is not None:
                    con.close()
        # A 22:08Z build: in Kyiv (UTC+2) it is already the 27th, so the 27th is lead 0 and the 26th is past.
        g = "2026-11-26T22:08:00Z"
        self.assertEqual((history._lead("2026-11-27", g, 7200), history._lead("2026-11-26", g, 7200)), (0, -1))
        self.assertEqual(history._lead("2026-11-26", g, -4 * 3600), 0)   # Caracas: still the 26th
        self.assertEqual(history._lead("2026-11-27", g), 1)              # UTC days, for the ensemble
        self.assertIsNone(history._lead("2026-11-27", g, None))

    def test_feed_points_carry_sun_moon_and_the_detail_links(self):
        fc = feed_v2.build_feed(self._doc())
        ms = fc["features"][1]["properties"]["measures"]
        for k in ("sunrise", "sunset", "day_length_min", "moon_phase", "detail_url", "detail_page"):
            self.assertIn(k, ms)
        self.assertTrue(ms["detail_url"].endswith(".json"))
        self.assertIn("#loc-", ms["detail_page"])

    def test_archive_packs_the_location_file_under_the_forecast_stamps(self):
        import gzip
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "forecast.json"
            src.write_text(json.dumps(ArchiveTests.DOC), encoding="utf-8")
            extra = Path(d) / "locations.json"
            extra.write_text('{"schema": "vis-locations/1"}', encoding="utf-8")
            name, p = archive.prepare_extra(src, extra, Path(d) / "a")
            self.assertEqual(name, "20261118T1200Z.locations.gen-20261118T202512Z.json.gz")
            self.assertEqual(gzip.decompress(p.read_bytes()), extra.read_bytes())
            self.assertIsNone(archive.prepare_extra(src, Path(d) / "missing.json", Path(d) / "a"))



class _HTTPErr:
    @staticmethod
    def make(url, code):
        import urllib.error
        return urllib.error.HTTPError(url, code, "x", {}, None)


class ClimateCacheTests(unittest.TestCase):
    """A failed or cut-short download never starts the climate cache afresh, and an upload never drops points."""

    @staticmethod
    def cache(n):
        return {"schema": climate.SCHEMA, "points": {f"p{i}": {"method": climate.METHOD} for i in range(n)},
                "updated_at": "2026-11-26T14:10:00Z"}

    def opener(self, body, size=None, release=200, download=None):
        import urllib.error

        def op(req, timeout=0):
            if "api.github.com" in req.full_url:
                if release != 200:
                    raise _HTTPErr.make(req.full_url, release)
                return _Resp(json.dumps({"assets": [{"name": "climate.json", "size": len(body) if size is None else size,
                                                     "browser_download_url": "https://example.test/climate.json"}]}).encode())
            if download:
                raise download
            return _Resp(body)
        return op

    def test_download_failures_raise_and_only_a_missing_release_means_none(self):
        import urllib.error
        good = json.dumps(self.cache(31)).encode()
        self.assertEqual(release_cache.get("o/r", "vis-climate", "climate.json", climate.SCHEMA,
                                           opener=self.opener(good))[0], "ok")
        self.assertEqual(release_cache.get("o/r", "vis-climate", "climate.json", opener=self.opener(good, release=404)),
                         ("none", None))
        cases = {
            "cut short": self.opener(good[: len(good) // 2], size=len(good)),
            "cut short and listed so": self.opener(good[: len(good) // 2]),     # sizes agree, the JSON does not parse
            "download dropped": self.opener(good, download=urllib.error.URLError("TLS handshake timeout")),
            "release listing failed": self.opener(good, release=502),
            "another schema": self.opener(json.dumps({"schema": "x"}).encode()),
        }
        for why, op in cases.items():
            with self.subTest(why), self.assertRaises(release_cache.CacheError):
                release_cache.get("o/r", "vis-climate", "climate.json", climate.SCHEMA, opener=op)

    def test_climate_py_stops_on_a_missing_or_broken_cache_unless_told_to_start_fresh(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            missing = str(Path(d) / "none.json")
            with self.assertRaises(release_cache.CacheError):
                climate.load_cache(missing)
            self.assertEqual(climate.load_cache(missing, fresh=True)["points"], {})
            cut = Path(d) / "climate.json"
            whole = json.dumps(self.cache(31))
            cut.write_text(whole[: len(whole) // 2], encoding="utf-8")
            with self.assertRaises(release_cache.CacheError):
                climate.load_cache(str(cut), fresh=True)       # a broken file is never taken for an empty one
            before = cut.read_bytes()
            self.assertEqual(climate.main(["--cache", str(cut), "--max-points", "0"]), 1)
            self.assertEqual(cut.read_bytes(), before)           # nothing written over it

    def test_an_upload_never_has_fewer_points_than_the_live_cache(self):
        live = self.cache(31)
        with self.assertRaises(release_cache.CacheError):
            release_cache.check(self.cache(4), live)
        lost = self.cache(32)
        del lost["points"]["p3"]                                  # as many points, but one of the live ones gone
        with self.assertRaises(release_cache.CacheError):
            release_cache.check(lost, live)
        self.assertEqual(release_cache.check(self.cache(31), live)[0], False)   # unchanged: no upload
        self.assertEqual(release_cache.check(self.cache(33), live)[0], True)
        self.assertEqual(release_cache.check(self.cache(4), None)[0], True)     # the first upload
        self.assertEqual(release_cache.stamp(live), "20261126T1410Z")


class PopupPageTests(unittest.TestCase):
    """The pop-up's view-time checks (site/locdetail.js), run in Node when it is installed, and its labels."""
    JS = ROOT / "site" / "locdetail.js"

    def test_labels_say_indicative_and_not_for_flight_planning(self):
        js = self.JS.read_text(encoding="utf-8")
        self.assertIn("not for flight planning", js)
        self.assertIn("(indicative)", js)
        self.assertIn("Latest METAR", js)
        self.assertNotIn("Observed now", js)
        self.assertNotIn("age_min", js)

    def test_each_part_says_whether_it_is_measured_forecast_or_computed(self):
        js = self.JS.read_text(encoding="utf-8")
        for heading, key, word in (("Latest METAR ${tag}", "metar", "Measured"), ("TAF", "taf", "Official forecast"),
                                   ("Ensemble outlook", "ens", "Forecast"), ("Sun and moon", "sun", "Computed"),
                                   ("Forecast and the past week", "det", "Forecast")):
            self.assertIn(heading + '${sourceTag("' + key + '")}', js)
            self.assertIn(f'  {key}: ["{word}", "', js)
        self.assertIn("Tonight’s light is computed from the positions of the sun and the moon.", build_site.INDEX_HTML)

    def test_glossary_links_go_to_the_shared_glossary(self):
        links = re.findall(r'href="https://theintelligence\.company/glossary/(#[a-z-]+)?"', build_site.INDEX_HTML)
        self.assertEqual(set(links), {"", "#ensemble-forecast", "#gefs", "#ecmwf", "#illumination", "#indicative-limit",
                                      "#utc", "#likelihood", "#isr"})

    def test_metar_age_and_taf_validity_are_worked_out_when_the_page_is_read(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        r = subprocess.run([node, str(ROOT / "tests" / "locdetail_check.mjs")], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class VisibilityTrial(unittest.TestCase):
    """Visibility on trial (6 Dec 2026): capped at Yellow, and points no METAR can score say so."""

    def test_visibility_is_a_trial_capped_at_yellow(self):
        h = next(x for x in forecast.HAZARDS if x["id"] == "vis")
        self.assertTrue(h.get("trial"))
        self.assertEqual(h.get("max_colour"), "yellow")
        self.assertIn("(trial)", h["name"])

    def test_points_without_metars_carry_the_month_through(self):
        cfg = json.loads((ROOT / "config" / "points.json").read_text(encoding="utf-8"))
        rows = {r["icao"]: r for r in forecast.expand_points(cfg["zones"])}
        self.assertEqual(rows["UKBB"].get("no_metar_since"), "Feb 2022")   # a reference point
        self.assertEqual(rows["UKOO"].get("no_metar_since"), "Feb 2022")   # an alternate
        self.assertIsNone(rows["VISR"].get("no_metar_since"))
        self.assertEqual(sum(1 for r in rows.values() if r.get("no_metar_since")), 11)

    def test_row_head_says_not_scored(self):
        self.assertIn("Not scored: no report since", build_site.VIS_JS)


FIXTURES = ROOT / "tests" / "fixtures"


class ThunderstormTests(unittest.TestCase):
    """Method vis-ensemble-1.3 and vis-verify/2: the thunderstorm hazard, its scoring and its trial. The METAR lines
    in tests/fixtures/metar_tstorm.jsonl are cut from history/metar: Kigali (HRYR) 17 Nov 2026 with -TSRA, Incheon
    (RKSI) 23 Nov with TSRA, Kaliningrad (UMKK) 22 Nov with cumulonimbus but no thunder, and Mandalay (VYMD) 20 Nov,
    which reports by day only."""
    import tstorm_trial  # noqa: E402  (here, so the module's import block stays as it is)

    HZ = {h["id"]: h for h in forecast.HAZARDS}

    @classmethod
    def setUpClass(cls):
        cls.reports = {}
        for line in (FIXTURES / "metar_tstorm.jsonl").read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            cls.reports.setdefault(r["icao"], []).append(r)

    def test_hazard_is_cape_with_rain_at_one_step_and_on_trial(self):
        h = self.HZ["tstorm"]
        self.assertEqual((h["var"], h["with"]["var"], h["agg"], h["min_steps"]), ("cape", "precipitation", "joint", 1))
        self.assertEqual((h["amber"], h["red"], h["with"]["amber"], h["with"]["red"]), (1000.0, 2500.0, 1.0, 2.5))
        self.assertEqual((h["max_colour"], h["trial"]), ("yellow", True))
        self.assertIn("cape", forecast.VARS.split(","))

    def _model(self, cape_at, rain_at, members=4):
        """24 h of quiet weather, with CAPE and rain set at the given hours (all members)."""
        m = _synthetic_model(hours=24, members=members)
        for k in m["hourly"]:
            if k.startswith("cape"):
                m["hourly"][k] = [cape_at.get(h, 100.0) for h in range(24)]
            if k.startswith("precipitation"):
                m["hourly"][k] = [rain_at.get(h, 0.0) for h in range(24)]
        return m

    def test_one_native_step_with_both_fires_and_either_alone_does_not(self):
        both = self._model({12: 1500.0}, {12: 2.0})
        d = forecast.score_zone_days([both, both], days=1)[0]["hazards"]["tstorm"]
        self.assertEqual((d["p_amber"], d["p_red"]), (1.0, 0.0))
        self.assertEqual((d["colour"], d["capped_from"]), ("yellow", "amber"))   # Amber, shown Yellow on trial
        self.assertEqual(forecast.score_zone_days([both, both], days=1)[0]["colour"], "yellow")
        cape_only = self._model({12: 3000.0}, {})
        self.assertEqual(forecast.score_zone_days([cape_only, cape_only], days=1)[0]["hazards"]["tstorm"]["p_amber"], 0.0)
        rain_only = self._model({}, {12: 5.0})
        self.assertEqual(forecast.score_zone_days([rain_only, rain_only], days=1)[0]["hazards"]["tstorm"]["p_amber"], 0.0)
        # CAPE and rain in the same interpolated hour between steps is not a model step: no hit
        between = self._model({13: 3000.0}, {13: 5.0})
        self.assertEqual(forecast.score_zone_days([between, between], days=1)[0]["hazards"]["tstorm"]["p_amber"], 0.0)
        severe = self._model({9: 3000.0}, {9: 3.0})
        d = forecast.score_zone_days([severe, severe], days=1)[0]["hazards"]["tstorm"]
        self.assertEqual((d["p_red"], d["colour"], d["capped_from"]), (1.0, "yellow", "red"))
        self.assertNotIn("capped_from", forecast.score_zone_days([cape_only, cape_only], days=1)[0]["hazards"]["tstorm"])

    def test_thunder_codes_count_only_observed_thunder(self):
        th = verify.thunder
        line = {r["obs_time"][11:16]: r for r in self.reports["HRYR"]}
        self.assertTrue(th(line["11:30"])["ts"])                          # -TSRA
        tempo = th(line["10:30"])                                         # "... TEMPO TS": a forecast, not seen
        self.assertEqual((tempo["ts"], tempo["cb"]), (False, True))
        self.assertTrue(all(not th(r)["ts"] and th(r)["known"] for r in self.reports["UMKK"]))   # CB, no thunder
        self.assertTrue(any(th(r)["cb"] for r in self.reports["UMKK"]))
        rep = lambda raw, g=None: {"raw": raw, "wspd_kt": 10, "wgst_kt": g}  # noqa: E731
        self.assertTrue(th(rep("METAR XXXX 231200Z 18010KT 9999 VCTS SCT030CB 30/20 Q1010"))["ts"])
        self.assertTrue(th(rep("METAR XXXX 231200Z 18010KT 9999 -RA SCT030 25/20 Q1010 RETSRA"))["ts"])
        self.assertTrue(th(rep("METAR XXXX 231200Z 18010KT 2000 +TSRA SCT030CB 25/20 Q1010"))["strong"])
        self.assertTrue(th(rep("METAR XXXX 231200Z 18010KT 2000 TSRAGR SCT030CB 25/20 Q1010"))["strong"])
        self.assertTrue(th(rep("METAR XXXX 231200Z 18020G40KT 9999 TSRA 25/20 Q1010", 40))["strong"])
        self.assertFalse(th(rep("METAR XXXX 231200Z 18010KT 9999 TSRA 25/20 Q1010"))["strong"])
        self.assertFalse(th(rep("METAR XXXX 231200Z 18010KT 9999 VCSH 25/20 Q1010 RMK OCNL LTG W"))["ts"])
        self.assertFalse(th(rep("METAR KXXX 231200Z AUTO 18010KT 10SM CLR 25/20 A3000 RMK AO2 TSNO"))["known"])

    def test_resolution_on_real_reports_and_missing_is_never_a_no(self):
        st = lambda day: verify.steps_for(day, None)  # noqa: E731
        self.assertEqual(verify.resolve_tstorm("amber", st("2026-11-17"), self.reports["HRYR"])[0], 1)
        self.assertEqual(verify.resolve_tstorm("red", st("2026-11-17"), self.reports["HRYR"])[0], 0)
        self.assertEqual(verify.resolve_tstorm("amber", st("2026-11-23"), self.reports["RKSI"])[0], 1)
        o, seen, _, why = verify.resolve_tstorm("amber", st("2026-11-22"), self.reports["UMKK"])
        self.assertEqual((o, why), (0, None))                            # CB all day, no thunder: a no
        o, seen, _, why = verify.resolve_tstorm("amber", st("2026-11-20"), self.reports["VYMD"])
        self.assertEqual((o, why), (None, "too few reports in the window"))   # no night reports: unresolved
        self.assertEqual(verify.resolve_tstorm("amber", st("2026-11-20"), [])[3], "no reports from the station")
        # The window starts at the forecast's first step: the 11:30 storm is outside a window from 15:00
        late = verify.steps_for("2026-11-17", "2026-11-17T15:00Z")
        self.assertEqual(verify.resolve_tstorm("amber", late, self.reports["HRYR"])[0], 0)

    def _doc(self, cape=1500.0, rain=2.0):
        zones = forecast.load_zones()[:1]
        m = _synthetic_model(hours=72, members=4, cape=cape, rain=rain)
        ok = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 120.0, "station_elevation_m": 127.0,
              "diff_m": -7.0, "ok": True}
        return forecast.build_forecast_doc(zones, {"ncep_gefs025": [m], "ecmwf_ifs025": [m]}, days=3,
                                           generated_at="2026-10-31T18:00:00Z", grids=[ok])

    def test_feed_item_passes_the_linter_with_a_metar_rule_and_no_warning_on_trial(self):
        # rain 2 mm/h all day also reaches nothing else (heavy rain needs 25 mm in 24 h: 48 mm does)
        doc = self._doc(rain=0.9)
        self.assertEqual(doc["zones"][0]["days"][1]["hazards"]["tstorm"]["p_amber"], 0.0)  # under the rain line
        doc = self._doc(rain=1.0)
        fc = feed_v2.build_feed(doc)
        self.assertEqual(fc["dropped"], [])
        regs = registers.ids(ROOT / "doctrine")
        p = fc["features"][1]["properties"]
        self.assertEqual([e for e in contract.check(fc["features"][1], regs) if e[1] == "error"], [])
        self.assertEqual((p["measures"]["driver_hazard"], p["tier"], p["method_version"]),
                         ("tstorm", "routine", "vis-ensemble-1.4"))
        self.assertIn("CAPE >= 1000 J/kg with precipitation >= 1 mm/h", p["summary"])
        self.assertIn("on trial, so this Amber shows as Yellow", p["summary"])
        rule = p["resolution"]["rule"]
        for needle in ("UKBB", "VCTS", "RETS", "TSNO", "missing report is not a no", "75%"):
            self.assertIn(needle, rule)
        self.assertIn("METARs at UKBB report no thunderstorm", p["alternatives"][0]["tell_apart"])
        red = feed_v2._resolution_rule("Kyiv Boryspil", "UKBB", self.HZ["tstorm"], "red", "2026-11-09")
        self.assertIn("+TS", red)
        self.assertEqual(feed_v2._ncf_for_hazard("tstorm"), ["transport_by_air", "transport_by_vessel"])

    def test_verify_resolves_and_scores_thunderstorms(self):
        import gzip
        import tempfile
        doc = self._doc()
        # One forecast for 23 Nov at the Incheon point, issued the day before
        doc["generated_at"] = "2026-11-22T08:25:00Z"
        z = dict(doc["zones"][0], id="13_Korea", icao="RKSI", station="Incheon")
        z["days"] = [dict(z["days"][1], day="2026-11-23", **{"from": "2026-11-23T00:00Z"})]
        doc["zones"] = [z]
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            metar.append(d / "metar", self.reports["RKSI"])
            (d / "fc").mkdir()
            name = "20261122T0000Z.forecast.gen-20261122T082500Z.json.gz"
            (d / "fc" / name).write_bytes(gzip.compress(json.dumps(doc).encode()))
            now = datetime(2026, 11, 25, 12, tzinfo=timezone.utc)
            obs, pairs = verify.resolve(d / "fc", d / "metar", d / "v", now=now)
            self.assertEqual(len(obs), 1)
            self.assertEqual(obs[0]["method"], "vis-verify/2")
            self.assertIn("wind", obs[0]["obs"])                          # one line holds every scored hazard
            self.assertEqual(obs[0]["obs"]["tstorm"]["amber"]["outcome"], 1)
            self.assertEqual(obs[0]["obs"]["tstorm"]["thunder_reports"], 2)
            self.assertEqual(pairs[0]["p"]["tstorm"][:2], [1.0, 0.0])
            self.assertEqual(verify.resolve(d / "fc", d / "metar", d / "v", now=now), ([], []))   # nothing twice
            rows = verify.joined(d / "v")
            ts = {r["level"]: r for r in rows if r["hazard"] == "tstorm"}
            self.assertEqual((ts["amber"]["outcome"], ts["red"]["outcome"]), (1, 0))
            sc = verify.score(rows, now=now)
            cell = next(c for c in sc["scores"] if c["hazard"] == "tstorm" and c["level"] == "amber"
                        and c["lead_days"] == 1)
            self.assertEqual((cell["n"], cell["events"], cell["brier"]), (1, 1, 0.0))
            self.assertIn("TS, VCTS or RETS", cell["criterion"])
            self.assertEqual(sc["method"], "vis-verify/2")
            html = build_site.verification_html(sc)
            self.assertIn("Thunderstorms (trial) (amber)", html)
            self.assertIn("TS, VCTS or RETS reported", html)
            self.assertIn("a missing report is never a no", html)

    def test_trial_measures_rules_against_the_stations(self):
        import tempfile
        tt = self.tstorm_trial
        points = [{"id": "13_Korea", "icao": "RKSI"}, {"id": "20_DRC-HRYR", "icao": "HRYR"}]

        def answer(cape, rain, days=("2026-11-22", "2026-11-23")):
            times = [f"{day}T{h:02d}:00" for day in days for h in range(24)]
            hourly = {"time": times}
            for k in range(1, 4):
                hourly[f"cape_member{k:02d}"] = [cape] * len(times)
                hourly[f"precipitation_member{k:02d}"] = [rain] * len(times)
            return {"hourly": hourly}
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            metar.append(d / "metar", self.reports["RKSI"] + self.reports["HRYR"])
            for model in tt.MODELS:
                (d / f"{model}.json").write_text(json.dumps({
                    "model": model, "fetched_at": "2026-11-24T09:00:00Z", "past_days": 2, "points": [p["id"] for p in points],
                    "answers": [answer(1200.0, 1.5), answer(200.0, 0.0)]}), encoding="utf-8")
            rep = tt.measure(d, d / "metar", points)
            chosen = next(r for r in rep["rules"] if r["chosen"])
            self.assertEqual((chosen["cape_j_kg"], chosen["rain_mm_h"], chosen["steps"]), (1000.0, 1.0, 1))
            self.assertEqual(chosen["point_days"], 4)
            self.assertEqual(chosen["share_amber_or_more"], 0.5)          # Incheon both days, Kigali never
            # Resolved: Incheon 23 Nov (thunder) and 22 Nov (no reports in the fixture: unresolved); Kigali none
            self.assertEqual((chosen["resolved"], chosen["events"], chosen["hits_at_45"]), (1, 1, 1))
            high = next(r for r in rep["rules"] if r["cape_j_kg"] == 1500.0 and r["rain_mm_h"] == 1.0 and r["steps"] == 1)
            self.assertEqual(high["share_amber_or_more"], 0.0)
            self.assertEqual(rep["points"]["13_Korea"]["p_chosen"], [1.0, 1.0])
            # A second fetch of the same days adds nothing: each point-day counts once
            again = tt.measure([d, d], d / "metar", points)
            self.assertEqual(next(r for r in again["rules"] if r["chosen"])["point_days"], 4)
            # Hours Open-Meteo no longer holds come back null: that day is left out, not scored as probability 0
            for f in d.glob("*.json"):
                old = json.loads(f.read_text(encoding="utf-8"))
                for a in old["answers"]:
                    for k, v in a["hourly"].items():
                        if k != "time":
                            a["hourly"][k] = [None] * 24 + v[24:]
                f.write_text(json.dumps(old), encoding="utf-8")
            short = tt.measure(d, d / "metar", points)
            self.assertEqual(short["days"], ["2026-11-23"])
            self.assertEqual(next(r for r in short["rules"] if r["chosen"])["point_days"], 2)
            self.assertEqual(short["points"]["13_Korea"]["p_chosen"], [1.0])
            with self.assertRaises(SystemExit):
                tt.measure(d, d / "no-store", points)                      # no METARs at all is an error, not "unresolved"
            summary = tt.metar_summary(d / "metar", "2026-11-17", "2026-11-23", points)
            st = {r["icao"]: r for r in summary["stations"]}
            self.assertEqual(st["HRYR"]["days_thunder"], ["2026-11-17"])
            self.assertEqual(st["RKSI"]["days_thunder"], ["2026-11-23"])
            self.assertEqual(st["RKSI"]["episodes"][0][2], 30)             # 06:00 to 06:30 UTC

    def test_page_shows_the_hazard_and_its_trial(self):
        self.assertIn('split(" + ")', build_site.VIS_JS)                 # J/kg + mm/h, not "C with"
        self.assertIn("on trial:", build_site.VIS_JS)
        self.assertNotIn("There is no thunderstorm hazard yet", build_site.INDEX_HTML)
        self.assertIn("The thunderstorm trial reads the conditions for storms", build_site.INDEX_HTML)
        files = build_site.build(self._doc())
        self.assertIn("the thunderstorm trial can be checked against METARs", files["index.html"])
        hz = {h["id"]: h for h in json.loads(files["data/forecast.json"])["hazards"]}
        self.assertEqual(hz["tstorm"]["unit"], "J/kg + mm/h")


if __name__ == "__main__":
    unittest.main()
