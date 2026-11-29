"""Write paths that keep data: every row handed to a store is written or the failure is loud.

Covers the METAR store (tools/metar.py append and main), the verification stores (tools/verify.py resolve:
observed.jsonl and pairs.jsonl), the SQLite history cache (tools/history.py load_metars), the release cache download
(tools/release_cache.py get) and the location file (tools/locations.py main). Offline: every network call is replaced
by a stand-in, and every file is written in a temporary folder."""
from __future__ import annotations

import contextlib
import gzip
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
sys.path.insert(0, str(ROOT / "tests"))
import forecast  # noqa: E402
import history  # noqa: E402
import locations  # noqa: E402
import metar  # noqa: E402
import release_cache  # noqa: E402
import verify  # noqa: E402
from test_vis import _awc_metar, _synthetic_model  # noqa: E402


def rep(icao, t, raw=None, **kw):
    """A stored METAR row as metar.norm writes it."""
    r = {"icao": icao, "obs_time": t, "type": "METAR", "temp_c": 10, "dewp_c": 5, "wdir": 250, "wspd_kt": 8,
         "wgst_kt": None, "visib": "6+", "altim_hpa": 1015, "wx": None,
         "clouds": [{"cover": "BKN", "base_ft": 2500}], "flt_cat": "MVFR",
         "raw": raw if raw is not None else f"METAR {icao} {t[8:10]}{t[11:13]}{t[14:16]}Z 25008KT 9999 BKN025 10/05 Q1015"}
    r.update(kw)
    return r


def store_rows(base):
    """Every line in a METAR store, in file order."""
    rows = []
    for p in sorted(Path(base).glob("*/*/*.jsonl")):
        rows += metar.load_day(p)
    return rows


class MetarStoreTests(unittest.TestCase):
    def test_a_batch_across_utc_days_is_stored_whole_in_the_right_day_files(self):
        batch = [rep("AAAA", f"2026-11-{d:02d}T{h:02d}:00:00Z") for d in (20, 21, 22) for h in (0, 12, 23)]
        batch += [rep("BBBB", "2026-11-21T23:59:59Z"), rep("BBBB", "2026-11-22T00:00:00Z")]
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(metar.append(d, batch), len(batch))
            self.assertEqual(len(store_rows(d)), len(batch))
            for day in ("2026-11-20", "2026-11-21", "2026-11-22"):
                for r in metar.load_day(metar.day_path(d, day + "T")):
                    self.assertEqual(r["obs_time"][:10], day)        # each report in its own UTC day's file
            got = {metar.key(r) for r in store_rows(d)}
            self.assertEqual(got, {metar.key(r) for r in batch})

    def test_every_kept_field_survives_the_round_trip_and_nothing_else_is_written(self):
        r = rep("AAAA", "2026-11-20T06:00:00Z", extra="not a stored field")
        with tempfile.TemporaryDirectory() as d:
            metar.append(d, [r])
            (back,) = store_rows(d)
        self.assertEqual(list(back), list(metar.KEEP))
        for k in metar.KEEP:
            self.assertEqual(back[k], r[k], k)

    def test_duplicates_collapse_but_a_correction_at_the_same_time_is_kept(self):
        t = "2026-11-20T06:00:00Z"
        orig, corr = rep("AAAA", t), rep("AAAA", t, raw="METAR COR AAAA 200600Z 25009KT 9999 BKN025 10/05 Q1015")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(metar.append(d, [orig, orig, corr, corr]), 2)
            self.assertEqual(metar.append(d, [orig, corr]), 0)
            self.assertEqual(len(store_rows(d)), 2)
            # the newest report for the station is the correction, the later line in the file
            got = metar.newest(d, ["AAAA"], datetime(2026, 11, 20, 7, tzinfo=timezone.utc))
            self.assertEqual(got["AAAA"]["raw"], corr["raw"])

    def test_a_later_append_leaves_every_earlier_byte_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            metar.append(d, [rep("AAAA", "2026-11-20T00:00:00Z"), rep("BBBB", "2026-11-20T00:00:00Z")])
            path = metar.day_path(d, "2026-11-20T")
            before = path.read_bytes()
            # an earlier report arriving late still goes after the stored lines, never between them
            metar.append(d, [rep("AAAA", "2026-11-19T23:00:00Z"), rep("AAAA", "2026-11-20T00:30:00Z"),
                             rep("AAAA", "2026-11-20T00:00:00Z")])
            after = path.read_bytes()
            self.assertTrue(after.startswith(before))
            self.assertEqual(after.count(b"\n"), 3)
            self.assertTrue(after.endswith(b"\n"))

    def test_a_damaged_line_stops_the_append_loudly_and_the_file_is_left_alone(self):
        with tempfile.TemporaryDirectory() as d:
            metar.append(d, [rep("AAAA", "2026-11-20T00:00:00Z")])
            path = metar.day_path(d, "2026-11-20T")
            with path.open("ab") as f:
                f.write(b'{"icao":"AAAA","obs_time":"2026-11-20T00:3')   # a write cut short
            damaged = path.read_bytes()
            with self.assertRaises(json.JSONDecodeError):
                metar.append(d, [rep("AAAA", "2026-11-20T01:00:00Z")])
            self.assertEqual(path.read_bytes(), damaged)

    def test_normalised_reports_store_and_load_back_unchanged(self):
        t = datetime(2026, 11, 20, 6, 20, tzinfo=timezone.utc)
        recs = [metar.norm(_awc_metar("AAAA", t)), metar.norm(_awc_metar("AAAA", t, wdir="VRB", wgst=None))]
        self.assertTrue(all(recs))
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(metar.append(d, recs), 1)    # the same time and raw text: one report
            (back,) = store_rows(d)
        self.assertEqual(back, {k: recs[0][k] for k in metar.KEEP})

    def test_main_counts_every_station_and_one_failure_never_stops_the_rest(self):
        t = datetime(2026, 11, 20, 6, 0, tzinfo=timezone.utc)
        replies = {"AAAA": [_awc_metar("AAAA", t), _awc_metar("AAAA", t.replace(hour=7)), {"icaoId": "AAAA"}],
                   "BBBB": []}

        def fake_fetch(icao, hours, **kw):
            if icao == "CCCC":
                raise urllib.error.URLError("down")
            return replies[icao]

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(metar, "stations", return_value=["AAAA", "BBBB", "CCCC"]), \
                mock.patch.object(metar, "fetch", side_effect=fake_fetch):
            for added in (2, 0):    # a second run with the same replies stores nothing new
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(metar.main(["--dir", d]), 0)
                self.assertIn(f"2 reports read, {added} new stored", out.getvalue())
                self.assertIn("no reports: BBBB", out.getvalue())
                self.assertIn("failed: CCCC (URLError)", out.getvalue())
            self.assertEqual(len(store_rows(d)), 2)
            self.assertEqual({r["icao"] for r in store_rows(d)}, {"AAAA"})


class VerifyStoreTests(unittest.TestCase):
    """verify.resolve writes one pairs line per forecast file, point and ended day, and one observation line per
    point, day and window start; nothing already stored is rewritten."""
    NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)

    @staticmethod
    def write_forecast(folder, generated_at):
        zones = forecast.expand_points(forecast.load_zones())[:2]
        m = _synthetic_model(hours=72, members=4, gust=30.0)
        doc = forecast.build_forecast_doc(zones, {"ncep_gefs025": [m, m], "ecmwf_ifs025": [m, m]}, days=2,
                                          generated_at=generated_at)
        g = generated_at.replace("-", "").replace(":", "")
        name = f"20261031T1800Z.forecast.gen-{g}.json.gz"
        (Path(folder) / name).write_bytes(gzip.compress(json.dumps(doc).encode()))
        return doc

    def test_pairs_and_observations_are_one_line_each_and_a_rerun_adds_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            fdir, obs, vdir = Path(d) / "fc", Path(d) / "metar", Path(d) / "verify"
            fdir.mkdir()
            d1 = self.write_forecast(fdir, "2026-11-01T00:00:00Z")
            d2 = self.write_forecast(fdir, "2026-11-01T12:00:00Z")
            icao = d1["zones"][0]["icao"]
            metar.append(obs, [rep(icao, f"2026-11-01T{h:02d}:00:00Z") for h in range(0, 24, 3)])
            new_obs, new_pairs = verify.resolve(fdir, obs, vdir, now=self.NOW)
            expected_pairs = sum(len(z["days"]) for doc in (d1, d2) for z in doc["zones"])
            self.assertEqual(expected_pairs, 8)
            self.assertEqual(len(new_pairs), expected_pairs)
            # two windows on the first day (from 00Z and from 12Z) and one on the second, for each of two points
            self.assertEqual(len(new_obs), 6)
            self.assertEqual(len(verify.load_jsonl(vdir / "pairs.jsonl")), expected_pairs)
            self.assertEqual(len(verify.load_jsonl(vdir / "observed.jsonl")), 6)
            keys = {(r["forecast"], r["zone"], r["day"]) for r in verify.load_jsonl(vdir / "pairs.jsonl")}
            self.assertEqual(len(keys), expected_pairs)
            # every pairs line finds its observation line
            okeys = {(r["zone"], r["day"], r["start"]) for r in verify.load_jsonl(vdir / "observed.jsonl")}
            for r in verify.load_jsonl(vdir / "pairs.jsonl"):
                self.assertIn((r["zone"], r["day"], r["start"]), okeys)
            before = {p.name: p.read_bytes() for p in vdir.iterdir()}
            self.assertEqual(verify.resolve(fdir, obs, vdir, now=self.NOW), ([], []))
            self.assertEqual({p.name: p.read_bytes() for p in vdir.iterdir()}, before)
            # a forecast file seen for the first time later adds only its own lines, after the stored ones
            self.write_forecast(fdir, "2026-11-01T18:00:00Z")
            new_obs, new_pairs = verify.resolve(fdir, obs, vdir, now=self.NOW)
            self.assertEqual((len(new_obs), len(new_pairs)), (2, 4))
            for p in vdir.iterdir():
                self.assertTrue(p.read_bytes().startswith(before[p.name]))
            # the joined rows: two levels for every hazard of every pairs line, none lost in the join
            pairs = verify.load_jsonl(vdir / "pairs.jsonl")
            self.assertEqual(len(pairs), 12)
            self.assertEqual(len(verify.joined(vdir)), 2 * sum(len(r["p"]) for r in pairs))
            self.assertTrue(all(r["p"] for r in pairs))

    def test_a_day_not_yet_ended_is_left_for_a_later_run(self):
        with tempfile.TemporaryDirectory() as d:
            fdir = Path(d) / "fc"
            fdir.mkdir()
            self.write_forecast(fdir, "2026-11-01T00:00:00Z")
            # 2 Nov ends at 3 Nov 00Z; with the grace hours it is not resolved at 3 Nov 03Z
            _, pairs = verify.resolve(fdir, Path(d) / "metar", Path(d) / "v",
                                      now=datetime(2026, 11, 3, 3, tzinfo=timezone.utc))
            self.assertEqual({p["day"] for p in pairs}, {"2026-11-01"})

    def test_a_damaged_store_line_stops_resolve_and_neither_store_changes(self):
        with tempfile.TemporaryDirectory() as d:
            fdir, vdir = Path(d) / "fc", Path(d) / "verify"
            fdir.mkdir()
            vdir.mkdir()
            self.write_forecast(fdir, "2026-11-01T00:00:00Z")
            (vdir / "observed.jsonl").write_text("", encoding="utf-8")
            (vdir / "pairs.jsonl").write_text('{"forecast":"x","zone":"z","day":"2026-11-0\n', encoding="utf-8")
            before = {p.name: p.read_bytes() for p in vdir.iterdir()}
            with self.assertRaises(json.JSONDecodeError):
                verify.resolve(fdir, Path(d) / "metar", vdir, now=self.NOW)
            self.assertEqual({p.name: p.read_bytes() for p in vdir.iterdir()}, before)


class HistoryCacheTests(unittest.TestCase):
    def test_every_stored_report_becomes_one_row(self):
        rows = [rep("AAAA", f"2026-11-20T{h:02d}:00:00Z") for h in range(24)]
        rows += [rep("AAAA", "2026-11-20T05:00:00Z", raw="METAR COR AAAA 200500Z 25009KT 9999 10/05 Q1015"),
                 rep("BBBB", "2026-11-21T00:00:00Z", raw=None, wdir="VRB", clouds=None),
                 rep("BBBB", "2026-11-21T00:30:00Z", visib=10)]
        rows[-2]["raw"] = None
        con = None
        with tempfile.TemporaryDirectory() as d:
            try:
                self.assertEqual(metar.append(d, rows), len(rows))
                con = history.connect(Path(d) / "h.sqlite")
                self.assertEqual(history.load_metars(con, d), len(rows))
                self.assertEqual(history.load_metars(con, d), 0)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM metar").fetchone()[0], len(rows))
                self.assertEqual(con.execute("SELECT COUNT(DISTINCT icao) FROM metar").fetchone()[0], 2)
                self.assertEqual(con.execute("SELECT wind_dir FROM metar WHERE icao='BBBB' AND raw=''").fetchone(),
                                 ("VRB",))
            finally:
                if con is not None:
                    con.close()


class _Body:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


class ReleaseCacheWriteTests(unittest.TestCase):
    DOC = {"schema": "vis-climate/1", "updated_at": "2026-11-26T14:10:00Z", "points": {"p1": {}, "p2": {}}}

    def opener(self, body, size):
        rel = {"assets": [{"name": "climate.json", "size": size, "browser_download_url": "https://example.test/c"}]}

        def op(req, opener=None, timeout=60):
            return _Body(json.dumps(rel).encode() if "releases/tags" in req.full_url else body)
        return op

    def run_get(self, out, body, size):
        err = io.StringIO()
        with mock.patch.object(release_cache, "_open", self.opener(body, size)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = release_cache.main(["get", "--tag", "vis-climate", "--asset", "climate.json", "--out", str(out)])
        return code, err.getvalue()

    def test_a_whole_download_is_written_with_every_point(self):
        body = json.dumps(self.DOC).encode()
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "sub" / "climate.json"
            self.assertEqual(self.run_get(out, body, len(body))[0], 0)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), self.DOC)
            self.assertFalse(Path(str(out) + ".tmp").exists())

    def test_a_cut_short_or_broken_download_exits_1_and_writes_nothing(self):
        body = json.dumps(self.DOC).encode()
        for bad, size in ((body[:-5], len(body)), (b"{not json", 9), (json.dumps([1, 2]).encode(), 6)):
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "climate.json"
                code, err = self.run_get(out, bad, size)
                self.assertEqual(code, 1, bad)
                self.assertIn("::error::", err)
                self.assertFalse(out.exists())


class LocationFileWriteTests(unittest.TestCase):
    def test_a_failure_while_writing_leaves_the_previous_file_whole(self):
        with tempfile.TemporaryDirectory() as d:
            fc = Path(d) / "forecast.json"
            fc.write_text(json.dumps({"zones": [], "generated_at": "2026-11-20T00:00:00Z"}), encoding="utf-8")
            out = Path(d) / "locations.json"
            out.write_text('{"points": ["the last good file"]}', encoding="utf-8")
            before = out.read_bytes()
            half_good = {"schema": "vis-locations/1", "points": [{"id": "p1"}] * 50, "z": object()}
            with mock.patch.object(locations, "build", return_value=half_good), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(TypeError):
                    locations.main(["--forecast", str(fc), "--climate", str(Path(d) / "none.json"),
                                    "--out", str(out)])
            self.assertEqual(out.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
