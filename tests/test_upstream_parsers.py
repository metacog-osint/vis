"""Parsers of upstream replies given empty, partial or malformed input: each either skips what it cannot read and
keeps the rest, or fails loudly, and none turns bad input into wrong values.

Covers SPC hail CSV and HMS smoke KML (tools/wxobs.py), AWC METAR and TAF records and replies (tools/metar.py),
the JSON helper (tools/fetch.py), WMTS and WMS capabilities times (tools/wxmap.py), METAR visibility and ceiling
(tools/verify.py) and the location detail's blocks (tools/locations.py). Offline."""
from __future__ import annotations

import json
import sys
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
import fetch  # noqa: E402
import forecast  # noqa: E402
import locations  # noqa: E402
import metar  # noqa: E402
import verify  # noqa: E402
import wxmap  # noqa: E402
import wxobs  # noqa: E402

HAIL_HEAD = "Time,Size,Location,County,State,Lat,Lon,Comments\n"
DAY = datetime(2026, 5, 20, 12, tzinfo=timezone.utc)
KML_NS = 'xmlns="http://www.opengis.net/kml/2.2"'
NOW = datetime(2026, 11, 22, 4, 30, tzinfo=timezone.utc)


def quiet(*_):
    pass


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


def ring(coords):
    return (f"<Placemark><Polygon><outerBoundaryIs><LinearRing><coordinates>{coords}</coordinates>"
            "</LinearRing></outerBoundaryIs></Polygon></Placemark>")


class HailTests(unittest.TestCase):
    def test_empty_and_header_only_files_give_no_reports(self):
        self.assertEqual(wxobs.parse_hail("", DAY), [])
        self.assertEqual(wxobs.parse_hail(HAIL_HEAD, DAY), [])

    def test_bad_rows_are_skipped_and_good_rows_kept(self):
        text = (HAIL_HEAD.replace("\n", "\r\n")
                + "945,100,Austin,Travis,TX,30.1,-97.2,x\r\n"       # a three-digit time: 09:45 next morning
                + "2400,100,A,B,TX,30,-97,x\r\n"                    # no such time
                + "1300,,A,B,TX,30,-97,x\r\n"                       # no size
                + "1300,100,A,B,TX,,-97,x\r\n"                      # no latitude
                + "1300,100\r\n"                                    # cut short
                + "1159,175,,,TX,30,-97,x\r\n")                     # no place name: the state alone
        rows = wxobs.parse_hail(text, DAY)
        self.assertEqual([(r["time"], r["in"], r["place"]) for r in rows],
                         [("2026-05-21T09:45:00Z", 1.0, "Austin, TX"), ("2026-05-21T11:59:00Z", 1.75, "TX")])

    def test_an_empty_reply_is_a_read_with_no_reports_and_failures_are_not_ok(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        doc = wxobs.hail(now, get=lambda url: b"", log=quiet)
        self.assertEqual((doc["ok"], doc["reports"]), (True, []))

        def down(url):
            raise OSError("unreachable")
        doc = wxobs.hail(now, get=down, log=quiet)
        self.assertEqual((doc["ok"], doc["reports"]), (False, []))
        json.dumps(doc, allow_nan=False)


class SmokeTests(unittest.TestCase):
    def kml(self, body):
        return f'<?xml version="1.0"?><kml {KML_NS}><Document>{body}</Document></kml>'.encode()

    def test_a_file_with_no_folders_gives_no_polygons(self):
        self.assertEqual(wxobs.parse_smoke(self.kml("")), [])

    def test_bad_coordinates_are_skipped_and_short_rings_dropped(self):
        body = ("<Folder><name>Smoke (Medium)</name>" + ring("-100,40,0 -101,41,0")
                + ring("-100,40,0 bad,41,0 -101,41 -99,41,0 x -100,40,0") + "</Folder>"
                + "<Folder><name>Unlabelled</name>" + ring("-1,1,0 -2,2,0 -3,1,0 -1,1,0") + "</Folder>")
        self.assertEqual(wxobs.parse_smoke(self.kml(body)),
                         [{"density": "Medium", "ring": [[-100.0, 40.0], [-101.0, 41.0], [-99.0, 41.0], [-100.0, 40.0]]}])

    def test_malformed_xml_raises_and_the_layer_reads_unavailable_after_three_days(self):
        with self.assertRaises(Exception):
            wxobs.parse_smoke(b"<kml><Document>")
        asked = []

        def html(url):
            asked.append(url)
            return b"<html>not found</html"
        doc = wxobs.smoke(datetime(2026, 11, 22, tzinfo=timezone.utc), get=html, log=quiet)
        self.assertEqual((doc["ok"], doc["polygons"], len(asked)), (False, [], 3))
        self.assertNotIn("date", doc)


class MetarRecordTests(unittest.TestCase):
    def test_records_without_a_station_or_a_numeric_time_are_refused(self):
        for rec in ({}, {"icaoId": "XXXX"}, {"obsTime": 1763600000},
                    {"icaoId": "XXXX", "obsTime": "2026-11-20T06:00:00Z"}, {"icaoId": "", "obsTime": 1763600000}):
            self.assertIsNone(metar.norm(rec), rec)

    def test_odd_fields_become_none_not_wrong_values(self):
        r = metar.norm({"icaoId": "XXXX", "obsTime": 1763600000, "wdir": {"x": 1}, "wspd": True, "wgst": "12",
                        "altim": "1015", "dewp": None, "wxString": "", "fltCat": "",
                        "clouds": ["BKN020", None, {"cover": "OVC", "base": "x"}]})
        self.assertEqual(r["obs_time"], "2025-11-20T00:53:20Z")
        for k in ("wdir", "wspd_kt", "wgst_kt", "altim_hpa", "dewp_c", "wx", "flt_cat"):
            self.assertIsNone(r[k], k)
        self.assertEqual(r["clouds"], [{"cover": "OVC", "base_ft": None}])
        self.assertEqual(metar.norm({"icaoId": "XXXX", "obsTime": 1763600000, "wdir": "VRB"})["wdir"], "VRB")

    def test_tafs_without_text_or_an_end_time_are_refused(self):
        for rec in ("x", None, {}, {"icaoId": "XXXX", "rawTAF": "TAF XXXX", "issueTime": "bad", "validTimeTo": 1},
                    {"icaoId": "XXXX", "issueTime": 1763700000, "validTimeTo": 1763800000}):
            self.assertIsNone(metar.norm_taf(rec), rec)
        t = metar.norm_taf({"icaoId": "XXXX", "rawTAF": "TAF XXXX", "issueTime": "2026-11-21T23:00:00.000Z",
                            "validTimeFrom": 1763700000, "validTimeTo": "2026-11-23T06:00:00+00:00"})
        self.assertEqual((t["issued"], t["valid_to"]), ("2026-11-21T23:00:00Z", "2026-11-23T06:00:00Z"))

    def test_an_empty_reply_is_no_reports_and_a_non_json_reply_fails_after_three_tries(self):
        self.assertEqual(metar.fetch("XXXX", 10, opener=lambda r, timeout=0: _Resp(b"  \n"), wait=quiet), [])
        tries = []

        def busy(req, timeout=0):
            tries.append(req.full_url)
            return _Resp(b"<html>busy</html>")
        with self.assertRaises(json.JSONDecodeError):
            metar.fetch("XXXX", 10, opener=busy, wait=quiet)
        self.assertEqual(len(tries), 3)

    def test_a_taf_reply_that_is_not_a_list_gives_no_tafs(self):
        op = lambda req, timeout=0: _Resp(json.dumps({"error": "bad ids"}).encode())   # noqa: E731
        self.assertEqual(metar.fetch_tafs(["XXXX"], NOW, opener=op, wait=quiet), {})
        self.assertEqual(metar.fetch_tafs([], NOW, opener=op, wait=quiet), {})


class FetchHelperTests(unittest.TestCase):
    def test_an_empty_body_is_none_only_when_allowed(self):
        empty = lambda req, timeout=0: _Resp(b"")   # noqa: E731
        self.assertIsNone(fetch.get_json("https://example.test/x", opener=empty, wait=quiet, empty_ok=True))
        with self.assertRaises(json.JSONDecodeError):
            fetch.get_json("https://example.test/x", opener=empty, wait=quiet)

    def test_refusals_and_network_failures_end_in_an_exception(self):
        tries = []

        def refused(req, timeout=0):
            tries.append(1)
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        with self.assertRaises(fetch.Refused):
            fetch.get_json("https://example.test/x", opener=refused, wait=quiet)
        self.assertEqual(len(tries), 3)

        def gone(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 500, "Server Error", {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            fetch.get_json("https://example.test/x", opener=gone, wait=quiet)

        def drop(req, timeout=0):
            raise ConnectionResetError("reset")
        with self.assertRaises(ConnectionError):
            fetch.get_json("https://example.test/x", opener=drop, wait=quiet)


class CapabilitiesTimeTests(unittest.TestCase):
    def test_odd_durations_and_times_read_as_none(self):
        for v in ("", None, "PT", "10 minutes"):
            self.assertIsNone(wxmap.duration_s(v), v)
        self.assertEqual(wxmap.duration_s("P1DT2H30M"), 95400)
        self.assertIsNone(wxmap.parse_time("garbage"))
        self.assertEqual(wxmap.parse_time("2026-11-22T10:00:00+02:00"), datetime(2026, 11, 22, 8, tzinfo=timezone.utc))
        self.assertEqual(wxmap.parse_time("2026-11-22T10:00:00"), datetime(2026, 11, 22, 10, tzinfo=timezone.utc))

    def test_time_lists_skip_what_they_cannot_read(self):
        self.assertEqual(wxmap.time_range([]), (None, None, None))
        self.assertEqual(wxmap.time_range(["", "garbage", "a/b/c"]), (None, None, None))
        first, latest, step = wxmap.time_range(["2026-11-22T00:00Z, ,bad,2026-11-22T00:10Z"])
        self.assertEqual((first.minute, latest.minute, step), (0, 10, 600))

    def test_empty_capabilities_list_no_layers(self):
        self.assertEqual(wxmap.gibs_layers(b'<Capabilities xmlns="http://www.opengis.net/wmts/1.0"/>'), {})
        self.assertEqual(wxmap.wms_layers(b'<WMS_Capabilities xmlns="http://www.opengis.net/wms"/>'), {})
        got = wxmap.wms_layers(
            b'<WMS_Capabilities xmlns="http://www.opengis.net/wms"><Capability>'
            b'<Layer><Name>a</Name><Dimension name="time" default="2026-11-22T00:00:00Z">bad</Dimension></Layer>'
            b'<Layer><Title>a group with no name</Title></Layer></Capability></WMS_Capabilities>')
        self.assertEqual(list(got), ["mtg_fd:a"])
        self.assertEqual(got["mtg_fd:a"]["latest"], datetime(2026, 11, 22, tzinfo=timezone.utc))


class MetarValueTests(unittest.TestCase):
    def test_missing_or_slashed_groups_are_unresolved(self):
        for raw in (None, "", "METAR XXXX 200230Z /////KT //// // ////// ///// Q////"):
            rep = {"raw": raw, "visib": None}
            self.assertIsNone(verify.visib_m(rep), raw)
            self.assertIsNone(verify.ceiling_m(rep), raw)
        self.assertIsNone(verify.ceiling_m({"raw": "METAR XXXX 200230Z 00000KT 9999 BKN/// 10/05 Q1015"}))
        for v in ("1/0", "abc", ""):
            self.assertIsNone(verify.visib_m({"raw": "", "visib": v}), v)
        self.assertIsNone(verify.value("wind", {"wspd_kt": None, "wgst_kt": "12"}))
        self.assertIsNone(verify.value("heat", {"temp_c": "M05"}))


class LocationBlockTests(unittest.TestCase):
    def test_no_answer_gives_empty_aligned_blocks(self):
        h, d = locations.hourly_block(None), locations.daily_block(None, None)
        self.assertEqual(set(h), {"time", *locations.HOURLY})
        self.assertTrue(all(v == [] for v in h.values()))
        self.assertTrue(all(v == [] for v in d.values()))

    def test_a_missing_variable_fills_with_none_to_the_length_of_time(self):
        t0 = int(datetime(2024, 2, 28, tzinfo=timezone.utc).timestamp())
        om = {"utc_offset_seconds": 0, "hourly": {"time": [t0 + 3600 * i for i in range(5)], "temperature_2m": [1.04] * 5},
              "daily": {"time": [t0 + 86400 * i for i in range(3)], "temperature_2m_max": [3.0, 4.0, 5.0]}}
        h, d = locations.hourly_block(om), locations.daily_block(om, None)
        self.assertEqual(h["temperature_2m"], [1.0] * 5)
        for k in locations.HOURLY:
            self.assertEqual(len(h[k]), 5, k)
        self.assertEqual(d["date"], ["2024-02-28", "2024-02-29", "2024-03-01"])   # a leap day has its own row
        for k in d:
            self.assertEqual(len(d[k]), 3, k)

    def test_every_point_is_written_with_its_errors_when_every_source_fails(self):
        zones = forecast.expand_points(forecast.load_zones())[:4]

        def down(req, timeout=0):
            raise urllib.error.URLError("unreachable")
        doc = locations.build({"zones": zones, "generated_at": None}, None, now=NOW, opener=down, wait=quiet,
                              metar_dir=str(ROOT / "tests" / "no-such-store"))
        self.assertEqual([p["id"] for p in doc["points"]], [z["id"] for z in zones])
        for p in doc["points"]:
            self.assertTrue(any(e.startswith("forecast:") for e in p["errors"]))
            self.assertTrue(any(e.startswith("taf:") for e in p["errors"]))
            self.assertIsNone(p["now"]["metar"])
            self.assertEqual(p["hourly"]["time"], [])
        json.dumps(doc, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
