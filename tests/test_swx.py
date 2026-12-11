"""Space weather outlook (tools/swx.py) and magnetic latitude (tools/geomag.py). Offline: the fixture is Noisefloor's
published nf-swx/1 file of 11 Dec 2026 02:03 UTC and its day record for 10 Dec."""
from __future__ import annotations

import copy
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import geomag  # noqa: E402
import swx  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "swx"
NOW = datetime(2026, 12, 11, 3, 30, tzinfo=timezone.utc)
POINTS = json.loads((ROOT / "config" / "points.json").read_text(encoding="utf-8"))
GEOMAG = json.loads((ROOT / "config" / "geomag.json").read_text(encoding="utf-8"))


def current(probabilities=False):
    cur = json.loads((FIX / "current.json").read_text(encoding="utf-8"))
    if probabilities:
        for row, vals in zip(cur["scales"]["G"]["forecast"], ((15, 1, 1, 1), (15, 1, 1, 1), (35, 20, 5, 1))):
            row.update(dict(zip(("p_active", "p_minor", "p_moderate", "p_strong_extreme"), vals)))
    return cur


def point(doc, pid):
    return next(p for p in doc["points"] if p["id"] == pid)


def line(p, rule, day=0):
    return next((ln for ln in p["days"][day]["lines"] if ln["rule"] == rule), None)


class MagneticLatitude(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gh, cls.doc = geomag.load_coeffs(2026.9)

    def test_the_coefficient_table_is_complete(self):
        self.assertEqual(len(self.doc["gh"]), 104)                     # n = 1..13, m = 0..n
        self.assertEqual(self.doc["gh"][0][:3], [1, 0, -29350.0])      # IGRF-14 g(1,0) at 2025.0

    def test_field_strength_and_declination_at_a_known_place(self):
        import math
        r, theta, _ = geomag.geocentric(40.0)                          # Boulder, Colorado
        br, bt, bp = geomag.field(self.gh, r, theta, math.radians(-105.3))
        self.assertAlmostEqual(math.sqrt(br * br + bt * bt + bp * bp), 51100, delta=600)
        self.assertAlmostEqual(math.degrees(math.atan2(bp, -bt)), 7.7, delta=1.0)

    def test_latitudes_at_known_stations(self):
        # Auroral-zone observatories are near 65 to 67 degrees; Jicamarca sits on the magnetic equator.
        self.assertAlmostEqual(geomag.latitudes(self.gh, 69.66, 18.94)["qd"], 67.0, delta=1.0)      # Tromso
        self.assertAlmostEqual(geomag.latitudes(self.gh, 67.84, 20.41)["qd"], 65.0, delta=1.0)      # Kiruna
        self.assertLess(abs(geomag.latitudes(self.gh, -11.95, -76.87)["qd"]), 2.0)                  # Jicamarca
        self.assertAlmostEqual(geomag.latitudes(self.gh, 46.88, -96.79)["dipole"], 55.1, delta=0.4)  # Fargo

    def test_the_magnetic_equator_is_not_the_dipole_equator_in_west_africa(self):
        niamey = geomag.latitudes(self.gh, 13.482, 2.184)
        self.assertLess(abs(niamey["qd"]), 4.0)
        self.assertGreater(niamey["dipole"], 12.0)

    def test_the_stored_table_covers_every_point_and_matches_the_model(self):
        ids = [p["id"] for p in geomag.all_points(POINTS)]
        self.assertEqual(sorted(ids), sorted(GEOMAG["points"]))
        gh, _ = geomag.load_coeffs(GEOMAG["epoch"])
        for pid in ("UKBB", "ENKR", "HAAB", "SVMI"):
            p = GEOMAG["points"][pid]
            self.assertAlmostEqual(geomag.latitudes(gh, p["lat"], p["lon"])["qd"], p["qd"], delta=0.11)

    def test_a_year_outside_the_model_is_refused(self):
        with self.assertRaises(ValueError):
            geomag.load_coeffs(2034.0)


class SourceState(unittest.TestCase):
    def test_a_fresh_file_gives_readings_and_forecast(self):
        st = swx.source_state(current(), NOW)
        self.assertTrue(st["now_ok"] and st["forecast_ok"])
        self.assertEqual(st["why"], [])

    def test_a_file_past_its_limit_has_no_current_reading_but_keeps_noaas_forecast(self):
        st = swx.source_state(current(), datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc))
        self.assertFalse(st["now_ok"])
        self.assertTrue(st["forecast_ok"])
        self.assertIn("no current reading", " ".join(st["why"]))

    def test_a_forecast_two_issues_old_is_not_used(self):
        st = swx.source_state(current(), datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc))
        self.assertFalse(st["forecast_ok"])
        doc = swx.build(current(), POINTS, GEOMAG, datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(doc["noaa"]["days"], [])
        self.assertTrue(all(p["days"] == [] for p in doc["points"]))
        self.assertIsNone(doc["noaa"]["now"])

    def test_a_stale_noaa_source_has_no_current_reading(self):
        cur = current()
        next(s for s in cur["sources"] if s["id"] == "noaa-swpc")["stale"] = True
        self.assertFalse(swx.source_state(cur, NOW)["now_ok"])

    def test_another_contract_or_no_file_is_refused(self):
        for cur in (None, {}, {"contract": "nf-swx/2"}):
            st = swx.source_state(cur, NOW)
            self.assertFalse(st["now_ok"] or st["forecast_ok"])
            self.assertTrue(st["why"])
        doc = swx.build(None, POINTS, GEOMAG, NOW)
        self.assertEqual((doc["schema"], doc["noaa"]["days"]), ("vis-swx/1", []))

    def test_days_already_past_are_dropped(self):
        days = swx.noaa_days(current(), datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc))
        self.assertEqual([d["day"] for d in days], ["2026-12-12", "2026-12-13"])
        self.assertEqual(len(days[0]["kp"]), 8)


class Rules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = swx.build(current(), POINTS, GEOMAG, NOW)
        cls.docp = swx.build(current(probabilities=True), POINTS, GEOMAG, NOW)

    def test_every_point_has_three_days_and_a_daylight_flare_line(self):
        self.assertEqual(len(self.doc["points"]), len(GEOMAG["points"]))
        for p in self.doc["points"]:
            self.assertEqual([d["day"] for d in p["days"]], ["2026-12-11", "2026-12-12", "2026-12-13"])
            for d in p["days"]:
                ln = next(x for x in d["lines"] if x["rule"] == "hf-flare")
                if ln["state"] == "ok":
                    self.assertGreater(ln["p"], 0.0)
                    self.assertLessEqual(ln["p"], 0.15)                # never above NOAA's whole-day chance
                    self.assertEqual(ln["noaa"]["p_r1_r2"], 15)

    def test_the_share_rule(self):
        self.assertAlmostEqual(swx.p_in_share(0.15, 1.0), 0.15)
        self.assertAlmostEqual(swx.p_in_share(0.15, 0.0), 0.0)
        self.assertAlmostEqual(swx.p_in_share(0.15, 0.5), 1 - 0.85 ** 0.5)
        self.assertAlmostEqual(swx.p_in_share(1.0, 0.5), 1.0)
        self.assertLess(swx.p_in_share(0.5, 0.3), swx.p_in_share(0.5, 0.6))

    def test_no_daylight_line_in_the_polar_night(self):
        ln = line(point(self.doc, "ENKR"), "hf-flare")                 # Kirkenes, 69.7 N, in December
        self.assertEqual((ln["state"], ln["p"]), ("no-daylight", None))

    def test_a_tropical_point_is_sunlit_about_half_the_day(self):
        ln = line(point(self.doc, "HAAB"), "hf-flare")
        self.assertAlmostEqual(ln["sunlit_share"], 0.48, delta=0.03)
        self.assertEqual(ln["term"], "very_unlikely")

    def test_each_rule_reaches_only_its_latitudes(self):
        for p in self.docp["points"]:
            a = abs(p["qd"])
            rules = {ln["rule"] for ln in p["days"][0]["lines"]}
            unclaimed = {n["rule"] for n in p["not_claimed"]}
            self.assertEqual("aurora" in rules, a >= 40, p["id"])
            self.assertEqual("polar" in rules, a >= 60, p["id"])
            self.assertEqual("scint" in rules, a <= 20, p["id"])
            self.assertFalse(rules & unclaimed, p["id"])
            self.assertEqual(rules | unclaimed, {"hf-flare", "storm", "aurora", "polar", "scint"}, p["id"])
            for n in p["not_claimed"]:
                self.assertTrue(n["why"])

    def test_without_noaas_storm_chances_the_storm_lines_give_no_probability(self):
        for p in self.doc["points"]:
            ln = line(p, "storm")
            self.assertEqual((ln["state"], ln["p"], ln["term"]), ("no-probability", None, None))
        self.assertFalse(self.doc["noaa"]["probabilities"])

    def test_storm_line_is_noaas_own_figure(self):
        self.assertTrue(self.docp["noaa"]["probabilities"])
        kyiv = line(point(self.docp, "UKBB"), "storm", day=2)
        self.assertEqual((kyiv["level"], kyiv["p"], kyiv["p_kind"]), (3, 0.01, "noaa"))
        edge = line(point(self.docp, "ENKR"), "storm", day=2)          # 55 degrees and above: from G2
        self.assertEqual((edge["level"], edge["p"]), (2, 0.06))

    def test_aurora_level_follows_noaas_scale_latitudes(self):
        need = {pid: line(point(self.docp, pid), "aurora")["needs_g"] for pid in ("UMKK", "EYVI", "UKBB", "UKOO")}
        self.assertEqual(need, {"UMKK": 3, "EYVI": 3, "UKBB": 4, "UKOO": 5})
        g3 = line(point(self.docp, "UMKK"), "aurora", day=2)
        self.assertEqual((g3["state"], g3["p"], g3["term"]), ("ok", 0.01, "almost_no_chance"))
        g4 = line(point(self.docp, "UKBB"), "aurora", day=2)           # NOAA gives one figure for G3 to G5
        self.assertEqual((g4["state"], g4["p_kind"]), ("ceiling", "ceiling"))

    def test_a_ceiling_above_five_percent_carries_no_term(self):
        cur = current(probabilities=True)
        cur["scales"]["G"]["forecast"][0]["p_strong_extreme"] = 40
        doc = swx.build(cur, POINTS, GEOMAG, NOW)
        ln = line(point(doc, "UKBB"), "aurora")
        self.assertEqual((ln["state"], ln["p"], ln["term"]), ("ceiling", 0.4, None))

    def test_the_auroral_point_gets_a_kp_reading_and_no_probability(self):
        ln = line(point(self.docp, "ENKR"), "aurora")
        self.assertEqual((ln["state"], ln["p"]), ("kp-only", None))
        self.assertGreaterEqual(ln["dark_windows"], 5)
        polar = line(point(self.docp, "ENKR"), "polar")
        self.assertEqual((polar["p"], polar["term"], polar["p_kind"]), (0.01, "almost_no_chance", "noaa"))

    def test_scintillation_is_climatology_with_a_window_and_no_probability(self):
        ven = line(point(self.doc, "SVMI"), "scint")
        self.assertEqual((ven["state"], ven["p"], ven["sector"], ven["season"], ven["crest"]),
                         ("climatology", None, "america", "high", True))
        add = line(point(self.doc, "HAAB"), "scint")
        self.assertEqual((add["sector"], add["crest"]), ("africa", False))
        self.assertLess(add["window"]["from"], add["window"]["to"])
        self.assertEqual(swx.scint_sector(170.0)["id"], "pacific")
        self.assertEqual(swx.scint_sector(-150.0)["id"], "pacific")

    def test_every_probability_carries_its_icd_203_term(self):
        from tic_doctrine import likelihood
        for p in self.docp["points"]:
            for d in p["days"]:
                for ln in d["lines"]:
                    if ln.get("p") is not None and ln.get("term"):
                        self.assertEqual(ln["term"], likelihood.term_for(ln["p"])["id"])

    def test_the_document_is_strict_json_and_names_its_rules(self):
        text = json.dumps(self.docp, allow_nan=False)
        self.assertEqual({r["id"] for r in json.loads(text)["rules"]}, {"hf-flare", "storm", "aurora", "polar", "scint"})
        for r in self.docp["rules"]:
            self.assertTrue(r["sources"], r["id"])                      # no rule without a written source
            for s in r["sources"]:
                self.assertTrue(s["url"].startswith("https://") and s["label"], r["id"])


class ForecastCheck(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.hist = Path(self._td.name) / "swx"
        self.rows = swx.point_rows(POINTS, GEOMAG)

    def tearDown(self):
        self._td.cleanup()

    def forecast_for_the_10th(self):
        """The fixture's forecast as if read on 9 Dec for 10 to 12 Dec."""
        cur = copy.deepcopy(current(probabilities=True))
        cur = json.loads(re.sub(r"2026-12-(\d\d)", lambda m: f"2026-12-{int(m.group(1)) - 1:02d}", json.dumps(cur)))
        cur["generated"] = "2026-12-09T20:03:00Z"
        cur["scales"]["G"]["forecast_issued"] = "2026-12-09T12:30:00Z"
        return swx.build(cur, POINTS, GEOMAG, datetime(2026, 12, 9, 20, 30, tzinfo=timezone.utc))

    def day_record(self, complete=True, flares=()):
        d = json.loads((FIX / "days" / "2026-12-10.json").read_text(encoding="utf-8"))
        d["complete"] = complete
        d["flares_m_plus"] = list(flares)
        if flares:
            d["r_max"] = 1
        return d

    def test_an_issue_is_stored_once(self):
        doc = self.forecast_for_the_10th()
        self.assertEqual([d["day"] for d in doc["noaa"]["days"]], ["2026-12-10", "2026-12-11", "2026-12-12"])
        self.assertTrue(swx.store_forecast(doc, self.hist))
        self.assertFalse(swx.store_forecast(doc, self.hist))
        recs = swx._lines(self.hist / swx.FORECASTS)
        self.assertEqual(len(recs), 1)
        self.assertEqual(len(recs[0]["days"][0]["kp"]), 8)
        self.assertIn("hf-flare", recs[0]["points"]["UKBB"][0])

    def test_no_forecast_is_not_stored(self):
        self.assertFalse(swx.store_forecast(swx.build(None, POINTS, GEOMAG, NOW), self.hist))
        self.assertFalse((self.hist / swx.FORECASTS).exists())

    def test_a_day_is_checked_once_it_is_complete(self):
        swx.store_forecast(self.forecast_for_the_10th(), self.hist)
        self.assertEqual(swx.resolve(self.hist, self.rows, lambda d: self.day_record(complete=False), NOW), 0)
        self.assertEqual(swx.resolve(self.hist, self.rows, lambda d: self.day_record(), NOW), 1)
        self.assertEqual(swx.resolve(self.hist, self.rows, lambda d: self.day_record(), NOW), 0)     # once only
        c = swx._lines(self.hist / swx.CHECKS)[0]
        self.assertEqual((c["day"], c["observed"]["kp_max"], c["forecast"]["kp_max"]), ("2026-12-10", 2.33, 1.67))
        self.assertEqual(c["kp_max_error"], 0.66)
        self.assertEqual({x["line"]: x["outcome"] for x in c["noaa"]},
                         {"r1_r2": 0, "r3_plus": 0, "s1_plus": 0, "g1_plus": 0, "g2_plus": 0, "g3_plus": 0})
        self.assertTrue(all(x["outcome"] == 0 for x in c["hf_flare"]))
        s = swx.check_summary(self.hist)
        self.assertEqual((s["n_days"], s["last"]["day"]), (1, "2026-12-10"))

    def test_today_and_a_forecast_read_after_the_day_began_are_not_checked(self):
        doc = swx.build(current(), POINTS, GEOMAG, NOW)                 # read on the 11th, for the 11th onward
        swx.store_forecast(doc, self.hist)
        later = datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)
        rec = dict(self.day_record(), day="2026-12-11")
        self.assertEqual(swx.resolve(self.hist, self.rows, lambda d: rec, later), 0)

    def test_a_flare_counts_only_where_the_sun_was_up(self):
        swx.store_forecast(self.forecast_for_the_10th(), self.hist)
        flare = [{"class": "M2.1", "time": "2026-12-10T06:00:00Z"}]     # daylight in East Africa, night in Venezuela
        swx.resolve(self.hist, self.rows, lambda d: self.day_record(flares=flare), NOW)
        c = swx._lines(self.hist / swx.CHECKS)[0]
        out = {x["point"]: x["outcome"] for x in c["hf_flare"]}
        self.assertEqual((out["HAAB"], out["SVMI"]), (1, 0))
        self.assertEqual(next(x for x in c["noaa"] if x["line"] == "r1_r2")["outcome"], 1)

    def test_an_unreadable_day_file_is_tried_again(self):
        swx.store_forecast(self.forecast_for_the_10th(), self.hist)

        def boom(day):
            raise OSError("no network")
        self.assertEqual(swx.resolve(self.hist, self.rows, boom, NOW), 0)
        self.assertEqual(swx.resolve(self.hist, self.rows, lambda d: self.day_record(), NOW), 1)


class CommandLine(unittest.TestCase):
    def test_main_writes_the_outlook_and_the_record(self):
        with tempfile.TemporaryDirectory() as td:
            out, hist = Path(td) / "swx.json", Path(td) / "hist"
            code = swx.main(["--in", str(FIX / "current.json"), "--out", str(out), "--history", str(hist),
                             "--now", "2026-12-11T03:30:00Z"])
            self.assertEqual(code, 0)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual((doc["schema"], len(doc["noaa"]["days"]), doc["check"]["n_days"]), ("vis-swx/1", 3, 0))
            self.assertTrue((hist / swx.FORECASTS).is_file())

    def test_main_writes_a_no_outlook_file_when_the_source_is_missing(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "swx.json"
            code = swx.main(["--in", str(Path(td) / "missing.json"), "--out", str(out), "--no-history"])
            self.assertEqual(code, 0)
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertFalse(doc["source"]["forecast_ok"])
            self.assertTrue(doc["source"]["why"])


class Wiring(unittest.TestCase):
    def test_the_build_step_cannot_stop_the_deploy_and_its_record_is_committed(self):
        wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        step = next(s for s in wf.split("\n      - ") if s.startswith("name: Space weather outlook"))
        self.assertIn("continue-on-error: true", step)
        self.assertRegex(step, r"timeout-minutes: [1-3]\b")
        self.assertIn("python tools/swx.py", step)
        self.assertLess(wf.index("name: Feed and site"), wf.index("name: Space weather outlook"))
        self.assertLess(wf.index("name: Space weather outlook"), wf.index("name: Deploy site/ to Cloudflare Pages"))
        commit = wf[wf.index("name: Commit history/"):]
        self.assertIn("if [ -d history/swx ]; then git add history/swx; fi", commit)

    def test_both_workflows_run_these_tests(self):
        for name in ("build.yml", "tests.yml"):
            self.assertIn("python tests/test_swx.py", (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))

    def test_the_page_has_the_section_and_its_files(self):
        import build_site
        self.assertIn('id="sec-space" data-tab-label="Space weather"', build_site.INDEX_HTML)
        self.assertIn('<script type="module" src="swx.js"></script>', build_site.INDEX_HTML)
        for rel in ("swx.js", "swx.css"):
            self.assertTrue((ROOT / "site" / rel).is_file(), rel)
        js = (ROOT / "site" / "swx.js").read_text(encoding="utf-8")
        for rule in ("hf-flare", "storm", "aurora", "polar"):
            self.assertIn(rule, js)

    def test_space_weather_only_points_get_no_weather_forecast_row(self):
        import forecast
        rows = forecast.expand_points(forecast.load_zones())
        self.assertNotIn("ENKR", [r.get("icao") for r in rows])
        self.assertTrue(all("swx_points" not in r for r in rows))


if __name__ == "__main__":
    unittest.main()
