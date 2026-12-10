"""Verification inputs from the private archive (tools/archive_inputs.py): the METAR and verification stores come
from the newest history snapshot only when it continues every file the checkout holds, the forecasts come from the
data lane's recent snapshots, and verification scores the same from the archive's forecasts as from the public
release's copies of the same files.

Offline: every archive call goes to a local DirStore, and any subprocess call during one fails the test."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import archive_inputs as ai  # noqa: E402
import metar  # noqa: E402
import tic_archive as ta  # noqa: E402
import verify  # noqa: E402
from test_archive_lanes import (BUILD_0, BUILD_1, METAR_DAYS, STEPS, VERIFY_STEP, arg, expand, new_tree,  # noqa: E402
                                pack, script_calls, tree, write_forecast, zones3)

INPUTS_STEP = "Verification inputs from the private archive (stores and forecasts)"
NOW = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)   # after the synthetic forecasts' days have ended


def no_subprocess(*a, **k):
    raise AssertionError("an archive command tried to run a subprocess (gh): nothing may leave the test")


def put(store: Path, lane: str, src: Path, stamp: str) -> None:
    with mock.patch.object(ta, "utc_stamp", lambda now=None: stamp), mock.patch.object(subprocess, "run", no_subprocess):
        ta.Archive(ta.DirStore(store), "vis", lane).put([str(src)])


def write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))


class TestStores(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vis-inputs-"))
        self.store = self.tmp / "store"
        # The archive's newest history snapshot: main's lines and later ones, plus a day main never had.
        snap = self.tmp / "snap"
        write(snap / "metar/2026/11/01.jsonl", "a\nb\nc\n")
        write(snap / "metar/2026/11/02.jsonl", "d\n")
        write(snap / "verify/pairs.jsonl", "p1\np2\n")
        write(snap / "verify/observed.jsonl", "o1\n")
        write(snap / "state.json", "{}")
        put(self.store, "history", snap, "20261102T080000Z")
        # The checkout: main's capped copies.
        self.hist = self.tmp / "history"
        write(self.hist / "metar/2026/11/01.jsonl", "a\nb\n")
        write(self.hist / "verify/pairs.jsonl", "p1\n")
        write(self.hist / "verify/observed.jsonl", "o1\n")
        write(self.hist / "log/2026/11/01.jsonl", "kit\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_stores(self):
        with mock.patch.object(subprocess, "run", no_subprocess):
            return ai.stores(self.hist, ta.DirStore(self.store))

    def test_newer_snapshot_replaces_the_stores(self):
        self.assertEqual(self.run_stores(), {"metar": 2, "verify": 2})
        self.assertEqual((self.hist / "metar/2026/11/01.jsonl").read_text(encoding="utf-8"), "a\nb\nc\n")
        self.assertEqual((self.hist / "metar/2026/11/02.jsonl").read_text(encoding="utf-8"), "d\n")
        self.assertEqual((self.hist / "verify/pairs.jsonl").read_text(encoding="utf-8"), "p1\np2\n")
        # Only the two stores: the kit's log and state on main are left as they are.
        self.assertEqual((self.hist / "log/2026/11/01.jsonl").read_text(encoding="utf-8"), "kit\n")
        self.assertFalse((self.hist / "state.json").exists())

    def test_crlf_checkout_still_matches(self):
        (self.hist / "verify/pairs.jsonl").write_bytes(b"p1\r\n")
        self.assertEqual(self.run_stores(), {"metar": 2, "verify": 2})

    def assert_refused(self):
        before = tree(self.hist)
        with self.assertRaises(ta.ArchiveError):
            self.run_stores()
        self.assertEqual(tree(self.hist), before)      # nothing copied

    def test_snapshot_missing_a_file_on_main_is_refused(self):
        write(self.hist / "metar/2026/10/31.jsonl", "z\n")
        self.assert_refused()

    def test_snapshot_that_lost_lines_is_refused(self):
        write(self.hist / "metar/2026/11/01.jsonl", "a\nb\nc\nd\n")
        self.assert_refused()

    def test_verify_on_main_ahead_of_the_snapshot_is_kept(self):
        """A build committed history/verify to main but its archive upload failed: main's longer copy stays."""
        write(self.hist / "verify/pairs.jsonl", "p1\np2\np3\n")
        self.assertEqual(self.run_stores(), {"metar": 2, "verify": 2})
        self.assertEqual((self.hist / "verify/pairs.jsonl").read_text(encoding="utf-8"), "p1\np2\np3\n")
        self.assertEqual((self.hist / "metar/2026/11/02.jsonl").read_text(encoding="utf-8"), "d\n")

    def test_verify_on_main_that_differs_is_refused(self):
        write(self.hist / "verify/pairs.jsonl", "pX\n")
        self.assert_refused()

    def test_snapshot_that_changed_a_line_is_refused(self):
        write(self.hist / "metar/2026/11/01.jsonl", "a\nX\n")
        self.assert_refused()

    def test_snapshot_in_parts_is_joined(self):
        """A snapshot made by `stage` holds each verification store in parts; restoring joins them."""
        snap = self.tmp / "snap2"
        write(snap / "metar/2026/11/01.jsonl", "a\nb\nc\n")
        write(snap / "metar/2026/11/02.jsonl", "d\n")
        write(snap / "verify/pairs.jsonl", "p1\np2\np3\n")
        write(snap / "verify/observed.jsonl", "o1\no2\n")
        staged = self.tmp / "staged"
        self.assertEqual(ai.stage(snap, staged, n=2), 3)          # pairs in 2 parts, observed in 1
        self.assertEqual((staged / "verify/pairs.jsonl.parts/00001.jsonl").read_text(encoding="utf-8"), "p3\n")
        put(self.store, "history", staged, "20261102T200000Z")
        self.assertEqual(self.run_stores(), {"metar": 2, "verify": 2})
        self.assertEqual((self.hist / "verify/pairs.jsonl").read_text(encoding="utf-8"), "p1\np2\np3\n")
        self.assertEqual((self.hist / "verify/observed.jsonl").read_text(encoding="utf-8"), "o1\no2\n")
        self.assertFalse((self.hist / "verify/pairs.jsonl.parts").exists())

    def test_snapshot_in_parts_that_lost_lines_is_refused(self):
        snap = self.tmp / "snap2"
        write(snap / "metar/2026/11/01.jsonl", "a\nb\n")
        write(snap / "verify/pairs.jsonl", "p1\n")
        write(snap / "verify/observed.jsonl", "o1\n")
        write(self.hist / "verify/pairs.jsonl", "p1\np2\nextra-on-main-but-not-a-prefix\n")
        write(self.hist / "verify/observed.jsonl", "oX\n")
        ai.stage(snap, self.tmp / "staged", n=1)
        put(self.store, "history", self.tmp / "staged", "20261102T200000Z")
        self.assert_refused()

    def test_no_snapshot_is_refused(self):
        shutil.rmtree(self.store)
        self.store.mkdir()
        self.assert_refused()


class TestStage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vis-stage-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parts_join_to_the_store_byte_for_byte(self):
        for data in (b"", b"a\n", b"a\nb\nc", b"a\r\nb\r\n", b"\n\n\n", b"x\n" * 2500):
            for n in (1, 2, 1000):
                pieces = ai.split_lines(data, n)
                self.assertEqual(b"".join(pieces), data)
                self.assertTrue(all(len(p.splitlines()) <= n for p in pieces))

    def test_only_the_last_part_changes_as_the_store_grows(self):
        h = self.tmp / "history"
        write(h / "verify/pairs.jsonl", "".join(f"p{i}\n" for i in range(2500)))
        write(h / "metar/2026/11/01.jsonl", "a\n")
        ai.stage(h, self.tmp / "s1")
        with (h / "verify/pairs.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
            fh.write("p2500\n")
        ai.stage(h, self.tmp / "s2")
        one, two = tree(self.tmp / "s1"), tree(self.tmp / "s2")
        self.assertEqual(sorted(k for k in one if k.startswith("verify/")),
                         ["verify/pairs.jsonl.parts/00000.jsonl", "verify/pairs.jsonl.parts/00001.jsonl",
                          "verify/pairs.jsonl.parts/00002.jsonl"])
        self.assertEqual({k for k in one if one[k] != two.get(k)}, {"verify/pairs.jsonl.parts/00002.jsonl"})
        self.assertEqual(one["metar/2026/11/01.jsonl"], two["metar/2026/11/01.jsonl"])
        self.assertEqual((h / "verify/pairs.jsonl").read_text(encoding="utf-8").count("\n"), 2501)  # source untouched

    def test_staging_into_an_existing_folder_is_refused(self):
        h = self.tmp / "history"
        write(h / "verify/pairs.jsonl", "p1\n")
        (self.tmp / "s").mkdir()
        with self.assertRaises(ta.ArchiveError):
            ai.stage(h, self.tmp / "s")

    def test_join_refuses_a_gap_or_a_store_both_whole_and_in_parts(self):
        v = self.tmp / "verify"
        write(v / "pairs.jsonl.parts/00000.jsonl", "p1\n")
        write(v / "pairs.jsonl.parts/00002.jsonl", "p3\n")
        with self.assertRaises(ta.ArchiveError):
            ai.join_stores(v)
        shutil.rmtree(v)
        write(v / "pairs.jsonl.parts/00000.jsonl", "p1\n")
        write(v / "pairs.jsonl", "p1\n")
        with self.assertRaises(ta.ArchiveError):
            ai.join_stores(v)

    def test_command_line(self):
        h = self.tmp / "history"
        write(h / "verify/observed.jsonl", "o1\n")
        self.assertEqual(ai.main(["stage", "--history", str(h), "--dest", str(self.tmp / "s")]), 0)
        self.assertEqual(ai.main(["stage", "--history", str(h), "--dest", str(self.tmp / "s")]), 1)


class TestForecastsAndScores(unittest.TestCase):
    """Two builds' forecasts in the data lane, a day apart; the window keeps only the recent one. Verification from
    the archive's files scores exactly as from the release's copies of the same files."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="vis-inputs-fc-"))
        cls.store = cls.tmp / "store"
        cls.release = cls.tmp / "release"     # what vis-data-YYYY-MM held: the same packed files
        cls.release.mkdir()
        cls.builds = []
        for i, (built, stamp) in enumerate(((BUILD_0, "20261030T203000Z"), (BUILD_1, "20261031T183000Z"))):
            run = cls.tmp / f"run{i}"
            new_tree(run)
            write_forecast(run, built, gust=50.0 + 20 * i)
            packed = pack(run, cls.tmp / f"runner{i}")
            put(cls.store, "data", packed, stamp)
            cls.builds.append(tree(packed))
            for p in packed.iterdir():
                shutil.copyfile(p, cls.release / p.name)
        cls.metar = cls.tmp / "metar"
        reports = []
        for day in METAR_DAYS:
            for h in range(24):
                t = datetime.fromisoformat(f"{day}T{h:02d}:00:00+00:00")
                for z in zones3():
                    reports.append(metar.norm({
                        "icaoId": z["icao"], "obsTime": int(t.timestamp()), "metarType": "METAR", "temp": 15,
                        "dewp": 5, "wdir": 270, "wspd": 8 + h % 7, "wgst": 30 if h % 6 == 0 else None,
                        "visib": "6+", "altim": 1013,
                        "rawOb": f"METAR {z['icao']} {t:%d%H}00Z 27008KT 9999 BKN008 15/05 Q1013"}))
        assert metar.append(cls.metar, reports) == len(reports)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def restore(self, days: float, now: datetime) -> Path:
        dest = Path(tempfile.mkdtemp(dir=self.tmp))
        with mock.patch.object(subprocess, "run", no_subprocess):
            ai.forecasts(dest, days, ta.DirStore(self.store), now=now)
        return dest

    def test_window_keeps_recent_snapshots_only(self):
        now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(tree(self.restore(1, now)), self.builds[1])   # BUILD_1's files only
        self.assertTrue(self.builds[1] and not set(self.builds[0]) & set(self.builds[1]))
        self.assertEqual(tree(self.restore(14, now)), tree(self.release))

    def score(self, forecasts: Path) -> tuple[int, dict]:
        vdir = Path(tempfile.mkdtemp(dir=self.tmp))
        _, pairs = verify.resolve(str(forecasts), str(self.metar), str(vdir), now=NOW)
        doc = verify.score(verify.joined(str(vdir)), now=NOW)
        return len(pairs), doc

    def test_scores_match_the_release_copies(self):
        n_arch, doc_arch = self.score(self.restore(14, NOW))
        n_rel, doc_rel = self.score(self.release)
        self.assertGreater(n_arch, 0)
        self.assertGreater(doc_arch["forecasts_counted"], 0)
        self.assertEqual(n_arch, n_rel)
        self.assertEqual(json.dumps(doc_arch, sort_keys=True), json.dumps(doc_rel, sort_keys=True))


class TestWorkflow(unittest.TestCase):
    def test_inputs_step_feeds_the_verification_step(self):
        text = STEPS[INPUTS_STEP]
        self.assertIn("id: stores", text)
        self.assertIn("continue-on-error: true", text)          # never blocks the deploy
        self.assertIn("GH_TOKEN: ${{ secrets.TIC_ARCHIVE_TOKEN }}", text)
        self.assertIn('[ -z "$GH_TOKEN" ]', text)
        (st,) = script_calls(text, "archive_inputs.py", "stores")
        self.assertEqual(arg(st, "--history"), ["history"])
        (fc,) = script_calls(text, "archive_inputs.py", "forecasts")
        (res,) = script_calls(STEPS[VERIFY_STEP], "verify.py", "resolve")
        self.assertEqual(arg(fc, "--dest"), arg(res, "--forecasts"))
        self.assertIn("if: steps.stores.outcome == 'success'", STEPS[VERIFY_STEP])
        names = list(STEPS)
        self.assertEqual(names.index(INPUTS_STEP) + 1, names.index(VERIFY_STEP))
        # The stores are no longer taken from main.
        self.assertNotIn("git checkout", STEPS[VERIFY_STEP])

    def test_days_window_covers_a_forecasts_last_day(self):
        # A forecast is needed until its last day (7 ahead) has ended plus the grace hours.
        (fc,) = script_calls(STEPS[INPUTS_STEP], "archive_inputs.py", "forecasts")
        self.assertGreaterEqual(float(arg(fc, "--days")[0]), 8 + verify.GRACE_H / 24)

    def test_both_workflows_run_these_tests(self):
        self.assertIn("python tests/test_archive_inputs.py", STEPS["Tests"])
        tests_wf = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("python tests/test_archive_inputs.py", tests_wf)


if __name__ == "__main__":
    unittest.main()
