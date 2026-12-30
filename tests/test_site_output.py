"""The files the site serves, built the way build.yml builds them, checked as a reader would load them.

A forecast for every point in config/points.json (synthetic ensemble members, with gaps in some hours as
Open-Meteo sends them), the location detail (network replaced by a stand-in) and a verification file go through
tools/build_site.py's command line into a temporary folder. The tests then check every data file parses as strict
JSON (no NaN or Infinity, which browsers refuse), that no point is lost between the forecast and the feed, that
values are in range and times parse, that every file the page links to exists, and that the kit's linter passes the
feed. Offline."""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
sys.path.insert(0, str(ROOT / "tests"))
import build_site  # noqa: E402
import eval_visibility  # noqa: E402
import feed_v2  # noqa: E402
import forecast  # noqa: E402
import locations  # noqa: E402
import verify  # noqa: E402
from test_vis import _fake_open_meteo_and_awc, _synthetic_model  # noqa: E402

GENERATED = "2026-11-01T00:00:00Z"
DAYS = 3
COLOURS = ("green", "yellow", "amber", "red")
# Written into site/data by build steps after tools/build_site.py (tools/wxmap.py, tools/swx.py); the page hides the
# map's layers, or says there is no space weather outlook, while the file is missing.
WRITTEN_LATER = {"data/wxmap.json", "data/swx.json"}


def strict_json(text):
    def refuse(name):
        raise ValueError(f"{name} is not JSON")
    return json.loads(text, parse_constant=refuse)


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def model_for(i):
    """Point 0 has sustained strong gusts (Amber), point 1 severe gusts (Red), the rest quiet weather; every third
    point has a member with missing hours, as Open-Meteo sends null for hours a member lacks."""
    gust = 75.0 if i == 0 else 110.0 if i == 1 else 25.0
    m = _synthetic_model(hours=24 * DAYS, members=4, gust=gust, cloud=30.0)
    if i % 3 == 2:
        h = m["hourly"]
        for k in ("wind_gusts_10m_member02", "visibility_member03"):
            h[k] = [None if t % 5 == 0 else v for t, v in enumerate(h[k])]
    return m


def build_everything(folder):
    points = forecast.expand_points(forecast.load_zones())
    by_model = {mid: [model_for(i) for i in range(len(points))] for mid, _ in forecast.MODELS}
    doc = forecast.build_forecast_doc(points, by_model, days=DAYS, generated_at=GENERATED)
    out, site, metar_dir = folder / "out", folder / "site", folder / "metar"
    out.mkdir()
    (out / "forecast.json").write_text(json.dumps(doc), encoding="utf-8")
    loc = locations.build(doc, None, now=datetime(2026, 11, 22, 4, 30, tzinfo=timezone.utc),
                          opener=_fake_open_meteo_and_awc, wait=lambda s: None, metar_dir=str(metar_dir))
    (out / "locations.json").write_text(json.dumps(loc), encoding="utf-8")
    (out / "verification.json").write_text(json.dumps(verify.score([])), encoding="utf-8")
    with contextlib.redirect_stdout(io.StringIO()):
        code = build_site.main(["--in", str(out / "forecast.json"), "--out", str(site),
                                "--verification", str(out / "verification.json"),
                                "--locations", str(out / "locations.json")])
    return points, doc, site, code


class BuiltSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.dir = Path(cls._td.name)
        cls.points, cls.doc, cls.site, cls.code = build_everything(cls.dir)
        cls.feed = strict_json((cls.site / "data" / "feed.geojson").read_text(encoding="utf-8"))
        cls.served = strict_json((cls.site / "data" / "forecast.json").read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def test_build_exits_0_and_writes_the_expected_files(self):
        self.assertEqual(self.code, 0)
        for rel in ("index.html", "404.html", "style.css", "vis.js", "_headers", "data/forecast.json",
                    "data/feed.geojson", "data/locations.json", "data/verification.json"):
            p = self.site / rel
            self.assertTrue(p.is_file() and p.stat().st_size > 0, rel)

    def test_every_data_file_is_strict_json(self):
        files = sorted((self.site / "data").rglob("*.json")) + [self.site / "data" / "feed.geojson"]
        self.assertGreater(len(files), len(self.points))
        for p in files:
            text = p.read_text(encoding="utf-8")
            with self.subTest(p.name):
                strict_json(text)
                self.assertNotRegex(text, r"\b(NaN|-?Infinity)\b")

    def test_the_served_forecast_is_the_forecast_built(self):
        self.assertEqual(self.served, json.loads(json.dumps(self.doc)))
        self.assertEqual([z["id"] for z in self.served["zones"]], [p["id"] for p in self.points])

    def test_every_point_has_every_day_and_values_in_range(self):
        day0 = datetime(2026, 11, 1).date()
        for z in self.served["zones"]:
            with self.subTest(z["id"]):
                self.assertEqual([d["day"] for d in z["days"]],
                                 [(day0 + timedelta(days=k)).isoformat() for k in range(DAYS)])
                self.assertTrue(-90 <= z["lat"] <= 90 and -180 <= z["lon"] <= 180)
                for d in z["days"]:
                    self.assertIn(d["colour"], COLOURS)
                    self.assertTrue(d["hazards"])
                    worst = max((v["colour"] for v in d["hazards"].values()), key=COLOURS.index)
                    self.assertEqual(d["colour"], worst)
                    for hid, v in d["hazards"].items():
                        self.assertTrue(0.0 <= v["p_red"] <= v["p_amber"] <= 1.0, (hid, v))
                        self.assertGreater(v["members"], 0)
                        self.assertIn(v["colour"], COLOURS)
        by_id = {z["id"]: z for z in self.served["zones"]}
        self.assertEqual(by_id[self.points[0]["id"]]["days"][0]["colour"], "amber")
        self.assertEqual(by_id[self.points[1]["id"]]["days"][0]["colour"], "red")

    def test_the_feed_has_one_item_per_point_and_none_dropped(self):
        f = self.feed
        self.assertEqual(f["type"], "FeatureCollection")
        self.assertEqual(f["dropped"], [])
        self.assertEqual(len(f["features"]), len(self.points) + 1)    # the summary and one per point
        ids = [x["properties"]["id"] for x in f["features"]]
        self.assertEqual(len(ids), len(set(ids)))
        subjects = {x["properties"]["subject_id"] for x in f["features"]}
        for p in self.points:
            self.assertIn(f"vis:zone:{p['id']}", subjects)

    def test_feed_items_carry_positions_probabilities_and_times_that_parse(self):
        pos = {f"vis:zone:{p['id']}": [p["lon"], p["lat"]] for p in self.points}
        parse_time(self.feed["generated_at"])
        for x in self.feed["features"]:
            p = x["properties"]
            with self.subTest(p["id"]):
                self.assertEqual(x["type"], "Feature")
                if p["subject_id"] in pos:
                    self.assertEqual(x["geometry"]["type"], "Point")
                    lon, lat = x["geometry"]["coordinates"][:2]
                    self.assertTrue(-180 <= lon <= 180 and -90 <= lat <= 90)
                    self.assertAlmostEqual(lon, pos[p["subject_id"]][0], places=2)
                    self.assertAlmostEqual(lat, pos[p["subject_id"]][1], places=2)
                    self.assertTrue(0.0 <= p["probability"] <= 1.0)
                for k in ("event_start", "event_end", "valid_until", "data_as_of", "published_at"):
                    if p.get(k) is not None:
                        parse_time(p[k])
                if p.get("event_end") is not None:
                    self.assertLessEqual(parse_time(p["event_start"]), parse_time(p["event_end"]))

    def test_location_index_and_detail_files_match_the_points(self):
        idx = strict_json((self.site / "data" / "locations.json").read_text(encoding="utf-8"))
        self.assertEqual([r["id"] for r in idx["points"]], [p["id"] for p in self.points])
        for r in idx["points"]:
            detail = strict_json((self.site / r["detail"]).read_text(encoding="utf-8"))
            self.assertEqual((detail["id"], detail["schema"]), (r["id"], "vis-location/1"))

    def test_every_local_file_the_pages_link_to_exists(self):
        refs = re.compile(r'(?:href|src)="([^"#:]+)"')
        for page in ("index.html", "404.html"):
            html = (self.site / page).read_text(encoding="utf-8")
            for ref in refs.findall(html):
                rel = ref.lstrip("/")
                if rel in WRITTEN_LATER:
                    continue
                if rel == "" or rel.endswith("/"):
                    rel += "index.html"
                with self.subTest(page=page, ref=ref):
                    self.assertTrue((self.site / rel).is_file() or (ROOT / "site" / rel).is_file(), ref)
        imports = re.compile(r'^import .* from "(\./[^"]+)"', re.M)
        for js in sorted((ROOT / "site").glob("*.js")):
            for ref in imports.findall(js.read_text(encoding="utf-8")):
                self.assertTrue((js.parent / ref).resolve().is_file(), f"{js.name}: {ref}")

    def test_kit_linter_passes_the_built_feed(self):
        # As in build.yml: the kit's history step fills last_change (required at contract revision 2.2) before the
        # lint, here into a copy of the feed with an empty history/ of its own.
        tic = str(ROOT / "doctrine" / "kit" / "tic.py")
        feed = self.dir / "feed-filled.geojson"
        feed.write_bytes((self.site / "data" / "feed.geojson").read_bytes())
        h = subprocess.run([sys.executable, tic, "history", str(feed), "--dir", str(self.dir / "history"),
                            "--fill-last-change"], cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(h.returncode, 0, h.stdout[-2000:] + h.stderr[-2000:])
        r = subprocess.run([sys.executable, tic, "lint", str(feed)], cwd=ROOT, capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr[-2000:])

    def test_the_subscribable_feeds_are_valid_listed_and_linked(self):
        from tic_doctrine import feeds
        out = self.site / "feeds"
        self.assertEqual(feeds.check_dir(out), [])
        index = strict_json((out / "index.json").read_text(encoding="utf-8"))
        paths = {f["path"] for f in index["feeds"]}
        for p in ("feeds/feed.xml", "feeds/feed.json", "feeds/warnings.xml", "feeds/warnings.json"):
            self.assertIn(p, paths)
        for z in self.served["zones"]:     # a file for every point, written even when it has no item this run
            self.assertIn(f"feeds/zone/{feeds.slug(z['id'])}.xml", paths)
            self.assertIn(f"feeds/zone/{feeds.slug(z['id'])}.json", paths)
        n = {f["path"]: f["entries"] for f in index["feeds"]}
        items = self.feed["features"]
        self.assertEqual(n["feeds/feed.xml"], min(len(items), feeds.LIMIT))
        warned = [f for f in items if f["properties"].get("tier") == "warning"]
        self.assertEqual(n["feeds/warnings.xml"], min(len(warned), feeds.LIMIT))
        page = (self.site / "index.html").read_text(encoding="utf-8")
        for href in ("feeds/feed.xml", "feeds/feed.json", "feeds/warnings.xml", "feeds/index.json"):
            self.assertIn(f'href="{href}"', page)
        self.assertIn('type="application/atom+xml" title="Vis: new items and level changes"', page)


class MissingModelDataTests(unittest.TestCase):
    """A point for which no model sends any value (every member null). Its days must not read green (they take the
    colour "none", drawn grey), and feed_v2.build_feed must list the point in `dropped` rather than leave it out
    unseen."""

    def build(self):
        points = forecast.expand_points(forecast.load_zones())[:2]
        good = _synthetic_model(hours=24 * DAYS)
        empty = _synthetic_model(hours=24 * DAYS)
        for k in empty["hourly"]:
            if k != "time":
                empty["hourly"][k] = [None] * (24 * DAYS)
        by_model = {mid: [good, empty] for mid, _ in forecast.MODELS}
        return points, forecast.build_forecast_doc(points, by_model, days=DAYS, generated_at=GENERATED)

    def test_a_point_without_data_is_not_shown_green(self):
        _, doc = self.build()
        self.assertEqual(doc["zones"][1]["days"][0]["models_present"], 0)
        self.assertNotEqual(doc["zones"][1]["days"][0]["colour"], "green")

    def test_a_point_without_data_is_listed_in_the_feed_or_its_dropped_list(self):
        points, doc = self.build()
        fc = feed_v2.build_feed(doc)
        self.assertEqual(len(fc["features"]) - 1 + len(fc["dropped"]), len(points))
        self.assertTrue(any(d["id"].endswith(f":zone:{points[1]['id']}") for d in fc["dropped"]), fc["dropped"])


class EvaluationPageTests(unittest.TestCase):
    """site/visibility-evaluation.html shows what tools/eval_visibility.py computes from the public stores."""

    @classmethod
    def setUpClass(cls):
        cls.saved = json.loads(eval_visibility.RESULTS.read_text(encoding="utf-8"))
        cls.html = eval_visibility.PAGE.read_text(encoding="utf-8")

    def test_the_command_still_gives_the_saved_figures(self):
        # Fails if a stored line changes or a change to the scoring code moves a published figure.
        self.assertEqual(eval_visibility.compute(), self.saved)

    def test_the_page_is_the_saved_figures(self):
        self.assertEqual(eval_visibility.page(self.saved), self.html)
        for row in eval_visibility.result_rows(self.saved) + eval_visibility.station_rows(self.saved):
            for value in row:
                self.assertIn(f">{value}<", self.html)

    def test_the_counts_add_up(self):
        r = self.saved
        n = lambda k: r[k]["forecasts"]  # noqa: E731
        self.assertEqual(n("hits") + n("false_alarms"), n("warnings"))
        self.assertEqual(n("hits") + n("misses"), n("events"))
        self.assertEqual(sum(b["n"] for b in r["score"]["reliability"]), n("resolved"))
        self.assertEqual(sum(b["events"] for b in r["score"]["reliability"]), n("events"))
        self.assertEqual(sum(s["forecasts"] for s in r["by_station"]) + r["other_stations"]["forecasts"], n("resolved"))
        self.assertEqual(sum(s["events"] for s in r["by_station"]), n("events"))
        self.assertEqual(sum(s["hits"] for s in r["by_station"]), n("hits"))
        self.assertEqual(sum(s["forecasts"] for s in r["by_rule"]), n("resolved"))
        self.assertEqual(sum(s["hits"] for s in r["by_rule"]), n("hits"))

    def test_the_page_meets_the_sites_rules_and_is_linked(self):
        self.assertNotIn("style=", self.html)                     # the CSP allows no inline style or script
        self.assertNotRegex(self.html, r"<script(?![^>]*\bsrc=)")
        for ref in re.findall(r'(?:href|src)="([^"#:]+)"', self.html):
            if ref != "./" and not ref.startswith("./#"):
                self.assertTrue((ROOT / "site" / ref).exists(), ref)
        self.assertIn(eval_visibility.URL + "</loc>", (ROOT / "site" / "sitemap.xml").read_text(encoding="utf-8"))
        self.assertIn(eval_visibility.URL, (ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn('href="visibility-evaluation.html"', (ROOT / "tools" / "build_site.py").read_text(encoding="utf-8"))


class PageFaultTests(unittest.TestCase):
    """Faults a reader could see on the page: small text, a blank tail on a phone, HTML codes shown as text."""

    def sheets(self):
        return {"style.css": build_site.STYLE_CSS,
                **{n: (ROOT / "site" / n).read_text(encoding="utf-8") for n in ("swx.css", "locdetail.css", "eval.css")}}

    def test_no_rule_sets_text_under_12_px(self):
        for name, css in self.sheets().items():
            sizes = re.findall(r"font(?:-size)?:\s*(?:\d+ )?([\d.]+)(px|rem|em)", css)
            self.assertTrue(sizes, name)
            for n, unit in sizes:
                px = float(n) * (1 if unit == "px" else 16)
                self.assertGreaterEqual(px, 12, f"{name}: {n}{unit}")

    def test_the_table_box_contains_its_screen_reader_text(self):
        # .sr is absolute, so without a positioned box it stretched the phone page about 4,700 px past the footer.
        rule = re.search(r"\n\.table-wrap \{(.*?)\}", build_site.STYLE_CSS, re.S).group(1)
        self.assertIn("position: relative", rule)

    def test_space_weather_credits_are_not_escaped_twice(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        js = (ROOT / "site" / "swx.js").read_text(encoding="utf-8")
        esc = re.search(r"^(?:const|function) esc\b.*$", js, re.M).group(0)
        lines = re.search(r"^  const cr = .*\n  \$\(\"swx-credit\"\)\.textContent = .*$", js, re.M).group(0)
        code = (esc + "\nconst box = {}; const $ = () => box;\nconst doc = {credits: [{credit: 'the \"Gannon Storm\" list'}]};\n"
                + lines + "\nconsole.log(box.textContent);")
        r = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('the "Gannon Storm" list', r.stdout)
        self.assertNotIn("&quot;", r.stdout)

    def test_the_card_says_what_is_stored_and_until_when(self):
        html = build_site.verification_html({"rules": {}, "scores": [{
            "hazard": "wind", "level": "amber", "lead_days": "all", "threshold": 65.0, "unit": "km/h", "n": 1, "events": 0}]})
        self.assertNotIn("every observation", html)
        self.assertIn("stop at 7 December 2026", html)
        days = sorted(p.relative_to(ROOT / "history" / "metar").as_posix()
                      for p in (ROOT / "history" / "metar").rglob("*.jsonl"))
        if days:      # the build restores later days beside the public ones, so only the public tree is compared
            self.assertIn("2026/12/07.jsonl", days)

    def test_the_readme_links_the_live_site_and_the_scores(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("Planned at", text)
        self.assertIn("https://vis.theintelligence.company/#skill", text)


class KeptScoresTests(unittest.TestCase):
    """A build that cannot score publishes the last scores again, so a deploy never removes the file."""

    def test_reads_the_published_scores_and_says_they_are_older(self):
        with tempfile.TemporaryDirectory() as d:
            live = Path(d) / "verification.json"
            live.write_text(json.dumps({"generated_at": "2026-12-10T20:00:00Z", "scores": [
                {"hazard": "wind", "level": "amber", "lead_days": "all", "n": 1, "events": 0}]}), encoding="utf-8")
            doc = build_site.last_published(live.as_uri(), tries=1)
        self.assertTrue(doc["carried_over"])
        self.assertIn("published at 2026-12-10 20:00 UTC", build_site.verification_html(doc))

    def test_nothing_is_kept_from_a_missing_or_broken_file(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            page = Path(d) / "404.html"
            page.write_text("<!doctype html>", encoding="utf-8")
            self.assertIsNone(build_site.last_published(page.as_uri(), tries=1))
            self.assertIsNone(build_site.last_published((Path(d) / "none.json").as_uri(), tries=1))


if __name__ == "__main__":
    unittest.main()
