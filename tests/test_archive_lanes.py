"""Private archive lanes: every file a run of build.yml makes outside the tracked code (out/, archive/, history/,
site/) lands in the private archive (tools/tic_archive.py, metacog-osint/tic-archive) and restores byte for byte. A
file that a later run removes or replaces stays restorable from the snapshot that held it.

The test makes a real offline run in a temporary folder: a history/ left by an earlier offline run (see
fixture_history), a forecast built from synthetic ensemble members and written as tools/forecast.py writes it, the
verification score, the location detail (network replaced by a stand-in), the site build and the kit's history
log, each as build.yml gives it. It then runs the private archive step's
own commands, read from build.yml, against a local DirStore. Nothing reaches GitHub: GhStore is replaced by the
DirStore, and any subprocess call during an archive command fails the test.

The repository's committed history/ is never read: the build rewrites it on every run, so a damaged line there, or a
later cap on what the public tree keeps, must not fail these tests (the workflow treats both as warnings that never
block the deploy). The fixture is written by the program's own code (tools/metar.py, tools/verify.py and the kit's
history command), so it keeps their current formats.

out/climate.json is not a file the build makes: build.yml downloads it from release vis-climate, where climate.yml
keeps a dated copy of every upload. The offline run has none. climate.yml puts the release's climate.json in the
private archive's climate lane; its step is checked below."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
sys.path.insert(0, str(ROOT / "tests"))
import archive  # noqa: E402
import archive_inputs  # noqa: E402
import forecast  # noqa: E402
import locations  # noqa: E402
import metar  # noqa: E402
import tic_archive as ta  # noqa: E402
from test_vis import _fake_open_meteo_and_awc, _synthetic_model  # noqa: E402

WF_PATH = ROOT / ".github" / "workflows" / "build.yml"
WF = WF_PATH.read_text(encoding="utf-8")
TESTS_WF = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
PROGRAM = "vis"
PRIVATE_STEP = "Private archive (history, forecasts and site, to tic-archive)"
VERIFY_STEP = "Verification (METARs, resolve, score)"
RUN_OUTPUTS = ("out", "history", "site")   # what a run writes beside the tracked code
RUN_INPUTS = ("tools", "doctrine", "config")          # tracked code the offline run is given
FIRST, SECOND = "20261127T080000Z", "20261127T200000Z"
BUILD_0 = "2026-10-30T20:25:00Z"   # the earlier run that leaves the fixture history (a UTC day before BUILD_1)
BUILD_1, BUILD_2 = "2026-10-31T18:00:00Z", "2026-10-31T20:25:00Z"
METAR_DAYS = ("2026-11-01", "2026-11-02")   # days the synthetic forecasts cover, so verify.py resolve scores them
# history/ after the offline run: the earlier run's log day, closed (gzipped) by this run, and this run's open day
# (the earlier run forecast lower gusts, so this run logs changes).
HISTORY_FILES = {"state.json", "log/2026/10/30.jsonl.gz", "log/2026/10/31.jsonl", "metar/2026/11/01.jsonl",
                 "metar/2026/11/02.jsonl", "verify/pairs.jsonl", "verify/observed.jsonl"}


def steps() -> dict[str, str]:
    """The build job's steps by name (unnamed `uses:` steps by their action)."""
    job = WF.split("\n  build:\n", 1)[1]
    out = {}
    for chunk in re.split(r"(?m)^      - ", job.split("\n    steps:\n", 1)[1])[1:]:
        m = re.match(r"name: (.+)|uses: (\S+)", chunk)
        out[(m.group(1) or m.group(2)).strip()] = chunk
    return out


STEPS = steps()


def step(prefix: str) -> str:
    (name,) = [n for n in STEPS if n.startswith(prefix)]
    return STEPS[name]


def flat(text: str) -> str:
    return text.replace("\\\n", " ")


def script_calls(text: str, script: str, cmd: str) -> list[list[str]]:
    """Every `python tools/<script> <cmd> ...` in a step, as argv after the script name (up to && || ; | > or a
    line end)."""
    calls = []
    for m in re.finditer(r"python tools/" + re.escape(script) + r" (" + cmd + r")\b(.*?)(?=&&|\|\||[;|>\n]|$)",
                         flat(text)):
        calls.append([m.group(1), *shlex.split(m.group(2))])
    return calls


def arg(argv: list[str], flag: str) -> list[str]:
    return [argv[i + 1] for i, t in enumerate(argv) if t == flag]


def put_calls() -> list[list[str]]:
    return script_calls(STEPS[PRIVATE_STEP], "tic_archive.py", "put")


def tree(root: Path) -> dict[str, str]:
    """{posix path relative to root: sha256} for every file."""
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


def expand(argv: list[str], runner_temp: Path, root: Path) -> list[str]:
    """$RUNNER_TEMP and the step's $extra, as the shell would give them in that run."""
    out = []
    for t in argv:
        if t == "$extra":
            if (root / "out" / "locations.json").exists():
                out += ["--extra", "out/locations.json"]
            continue
        out.append(t.replace("$RUNNER_TEMP", str(runner_temp)))
    return out


def in_dir(cwd: Path, fn, *a):
    old = os.getcwd()
    os.chdir(cwd)
    try:
        return fn(*a)
    finally:
        os.chdir(old)


def run_archive(argv: list[str], cwd: Path, store: Path, stamp: str = FIRST) -> int:
    """One tic_archive.py command as the workflow gives it, in cwd, against a DirStore at store."""
    def no_subprocess(*a, **k):
        raise AssertionError("an archive command tried to run a subprocess (gh): nothing may leave the test")

    env = {k: v for k, v in os.environ.items() if k != "GH_TOKEN"}
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(ta, "GhStore", lambda *a, **k: ta.DirStore(store)), \
            mock.patch.object(ta, "utc_stamp", lambda now=None: stamp), \
            mock.patch.object(subprocess, "run", no_subprocess):
        return in_dir(cwd, ta.main, argv)


def pack(root: Path, runner_temp: Path) -> Path:
    """The private archive step's tools/archive.py call: this build's files, gzipped, in $RUNNER_TEMP/vis-data."""
    (prep,) = script_calls(STEPS[PRIVATE_STEP], "archive.py", "prepare")
    in_dir(root, archive.main, expand(prep, runner_temp, root))
    return runner_temp / "vis-data"


def stage_history(root: Path, runner_temp: Path) -> Path:
    """The private archive step's tools/archive_inputs.py call: history/ with the verification stores in parts."""
    (st,) = script_calls(STEPS[PRIVATE_STEP], "archive_inputs.py", "stage")
    assert in_dir(root, archive_inputs.main, expand(st, runner_temp, root)) == 0
    return runner_temp / "vis-history"


def private_step(root: Path, store: Path, stamp: str, runner_temp: Path) -> dict[str, int]:
    """The private archive step's commands in order: history/ is staged with tools/archive_inputs.py and the data
    lane packed with tools/archive.py first."""
    stage_history(root, runner_temp)
    pack(root, runner_temp)
    return {arg(c, "--lane")[0]: run_archive(expand(c, runner_temp, root), root, store, stamp) for c in put_calls()}


def zones3() -> list[dict]:
    return forecast.expand_points(forecast.load_zones())[:3]


def write_forecast(root: Path, generated_at: str, gust: float = 70.0, run_time: str = "2026-10-31T12:00Z",
                   available_at: str = "2026-10-31T17:40Z") -> None:
    """out/forecast.json for three points from synthetic members, written the way tools/forecast.py writes it."""
    zones = zones3()
    hot = _synthetic_model(hours=72, members=4, gust=gust, cloud=85.0)
    quiet = _synthetic_model(hours=72, members=4, gust=25.0, cloud=20.0)
    by_model = {"ncep_gefs025": [hot, quiet, quiet], "ecmwf_ifs025": [hot, quiet, quiet]}
    runs = {m: {"id": m, "run_time": run_time, "available_at": available_at, "age_hours": 6.0,
                "state": "used"} for m in by_model}
    ok = {"cell": "land", "lat": 50.25, "lon": 31.0, "cell_elevation_m": 120.0, "station_elevation_m": 127.0,
          "diff_m": -7.0, "ok": True}
    doc = forecast.build_forecast_doc(zones, by_model, days=3, generated_at=generated_at, runs=runs,
                                      grids=[ok, ok, ok])
    (root / "out").mkdir(exist_ok=True)
    with open(root / "out" / "forecast.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)


def run_tool(root: Path, argv: list[str]) -> None:
    r = subprocess.run([sys.executable, *argv], cwd=root, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[:2])} failed: {r.stderr[-600:]}")


def kit_history(root: Path) -> None:
    """The History step's kit call, as build.yml gives it (the run's time is the feed's generated_at)."""
    (kit,) = re.findall(r"python (doctrine/kit/tic\.py history [^|;\n]*)", flat(step("History")))
    run_tool(root, shlex.split(kit))


def build_run(root: Path, generated_at: str) -> None:
    """The build steps that write files, in build.yml's order, offline."""
    write_forecast(root, generated_at)
    run_tool(root, ["tools/verify.py", "score"])
    with mock.patch("urllib.request.urlopen", _fake_open_meteo_and_awc):
        assert locations.main(["--forecast", str(root / "out/forecast.json"), "--climate",
                               str(root / "out/climate.json"), "--out", str(root / "out/locations.json"),
                               "--metar", str(root / "history/metar")]) in (0, None)
    run_tool(root, ["tools/build_site.py"])
    kit_history(root)


def new_tree(root: Path) -> None:
    """A run's starting folder: the tracked code it is given and the tracked site files, no history/."""
    for d in RUN_INPUTS:
        shutil.copytree(ROOT / d, root / d, ignore=shutil.ignore_patterns("__pycache__"))
    # The tracked site files only: site/data/ is what the build writes (git-ignored).
    shutil.copytree(ROOT / "site", root / "site", ignore=lambda d, names: ["data"] if Path(d) == ROOT / "site"
                    else [n for n in names if n == "__pycache__"])


def fixture_history(dest: Path) -> None:
    """history/ as an earlier offline run (BUILD_0, a UTC day before BUILD_1) leaves it, never the repository's own:
    METARs for the forecast days stored by tools/metar.py, that run's forecast resolved by the Verification step's
    `verify.py resolve` command from the files the private archive step packs (which the next build's
    tools/archive_inputs.py restores from the data lane), and the kit's history log and state."""
    with tempfile.TemporaryDirectory(prefix="vis-earlier-") as td:
        prev, runner = Path(td) / "run", Path(td) / "runner"
        new_tree(prev)
        reports = []
        for day in METAR_DAYS:
            for h in range(24):
                t = datetime.fromisoformat(f"{day}T{h:02d}:00:00+00:00")
                for z in zones3():
                    reports.append(metar.norm({
                        "icaoId": z["icao"], "obsTime": int(t.timestamp()), "metarType": "METAR", "temp": 15,
                        "dewp": 5, "wdir": 270, "wspd": 8 + h % 5, "wgst": None, "visib": "6+", "altim": 1013,
                        "rawOb": f"METAR {z['icao']} {t:%d%H}00Z 27008KT 9999 FEW030 15/05 Q1013"}))
        assert metar.append(prev / "history" / "metar", reports) == len(reports)
        write_forecast(prev, BUILD_0, gust=50.0, run_time="2026-10-30T12:00Z", available_at="2026-10-30T17:40Z")
        packed = pack(prev, runner)
        (res,) = script_calls(STEPS[VERIFY_STEP], "verify.py", "resolve")
        res = expand(res, runner, prev)
        (forecasts,) = arg(res, "--forecasts")
        shutil.copytree(packed, forecasts)      # tools/archive_inputs.py restores the data lane's files here
        run_tool(prev, ["tools/verify.py", *res])
        run_tool(prev, ["tools/build_site.py"])
        kit_history(prev)
        shutil.copytree(prev / "history", dest)


class RunTree:
    """A real offline run, made once, on a fixture history."""
    tmp: Path | None = None

    @classmethod
    def make(cls) -> Path:
        if cls.tmp is not None:
            return cls.tmp
        tmp = Path(tempfile.mkdtemp(prefix="vis-lanes-"))
        new_tree(tmp)
        fixture_history(tmp / "history")
        build_run(tmp, BUILD_1)
        cls.tmp = tmp
        return tmp


def tearDownModule():
    if RunTree.tmp is not None:
        shutil.rmtree(RunTree.tmp, ignore_errors=True)


class TestWorkflowLanes(unittest.TestCase):
    def test_lanes_are_history_data_site(self):
        lanes = {arg(c, "--lane")[0]: c for c in put_calls()}
        self.assertEqual(set(lanes), {"history", "data", "site"})
        self.assertEqual(len(put_calls()), 3)
        for c in lanes.values():
            self.assertEqual(arg(c, "--program"), [PROGRAM])
            # Copies of public files, whole: no filter, no redaction, so they match the public copy by hash.
            self.assertFalse([t for t in c if t.startswith(("--redact", "--include", "--exclude"))], c)
        self.assertEqual(arg(lanes["history"], "--src"), ["$RUNNER_TEMP/vis-history"])
        (st,) = script_calls(STEPS[PRIVATE_STEP], "archive_inputs.py", "stage")
        self.assertEqual(st, ["stage", "--history", "history", "--dest", "$RUNNER_TEMP/vis-history"])
        self.assertEqual(arg(lanes["data"], "--src"), ["$RUNNER_TEMP/vis-data"])
        self.assertEqual(arg(lanes["site"], "--src"), ["site"])

    def test_step_is_last_and_loud_on_failure(self):
        names = list(STEPS)
        self.assertEqual(names[-1], PRIVATE_STEP)
        self.assertGreater(names.index(PRIVATE_STEP), names.index("Deploy site/ to Cloudflare Pages"))
        self.assertGreater(names.index(PRIVATE_STEP), names.index("Commit history/"))
        text = STEPS[PRIVATE_STEP]
        self.assertIn("if: ${{ !cancelled() }}", text)
        self.assertIn("GH_TOKEN: ${{ secrets.TIC_ARCHIVE_TOKEN }}", text)
        self.assertNotIn("github.token", text)
        self.assertNotIn("|| true", text)
        self.assertNotIn("continue-on-error", text)
        self.assertIn('[ -z "$GH_TOKEN" ]', text)
        self.assertEqual(text.count("exit 1"), 2)            # token missing; any lane failed
        self.assertEqual(text.count("|| failed=1"), 3)       # each lane tried even if another failed

    def test_each_lane_only_after_the_step_that_writes_it(self):
        text = STEPS[PRIVATE_STEP]
        self.assertIn("FORECAST: ${{ steps.forecast.outcome }}", text)
        self.assertIn("HISTORY: ${{ steps.history.outcome }}", text)
        self.assertIn("STORES: ${{ steps.stores.outcome }}", text)
        self.assertIn("id: stores", STEPS["Verification inputs from the private archive (stores and forecasts)"])
        self.assertIn("DEPLOYED: ${{ steps.deploy.outputs.deployed }}", text)
        self.assertIn("id: forecast", step("Forecast"))
        self.assertIn("id: history", step("History"))
        self.assertIn("id: deploy", STEPS["Deploy site/ to Cloudflare Pages"])
        f = flat(text)
        self.assertRegex(f, r'if \[ "\$HISTORY" = "success" \] && \[ "\$STORES" = "success" \]; then\s+'
                            r'python tools/archive_inputs\.py stage --history history --dest "\$RUNNER_TEMP/vis-history"'
                            r'\s+&& python tools/tic_archive\.py put --program vis --lane history ')
        # Stores that were not restored (main's older copies) never become the newest snapshot, and turn the run red.
        self.assertRegex(f, r'elif \[ "\$STORES" != "success" \]; then\s+echo "::error::[^"]*"\s+failed=1')
        self.assertRegex(f, r'if \[ "\$FORECAST" = "success" \] && \[ -f out/forecast\.json \]; then\s+extra=.*\s+'
                            r'python tools/archive\.py prepare .*&& python tools/tic_archive\.py put '
                            r'--program vis --lane data ')
        self.assertRegex(f, r'if \[ "\$DEPLOYED" = "true" \]; then\s+python tools/tic_archive\.py put '
                            r'--program vis --lane site ')

    def test_site_lane_needs_a_real_deploy(self):
        # The deploy step ends "success" when it skips the deploy for want of Cloudflare secrets, so the site lane
        # reads an output that only a wrangler deploy that succeeded writes.
        dep = STEPS["Deploy site/ to Cloudflare Pages"]
        self.assertEqual(dep.count("deployed=true"), 1)
        self.assertRegex(flat(dep), r'npx --yes wrangler@\S+ pages deploy site [^\n]*; then\s+'
                                    r'echo "deployed=true" >> "\$GITHUB_OUTPUT"[^\n]*\s+exit 0')
        skip = dep.split("skipping deploy", 1)
        self.assertEqual(len(skip), 2)
        self.assertNotIn("deployed=true", skip[0])
        self.assertTrue(skip[1].lstrip().startswith('"; exit 0'), skip[1][:40])

    def test_forecasts_go_to_the_data_lane_only(self):
        # The cap: no build uploads to a public release any more; the forecasts go to the private data lane, packed
        # by tools/archive.py under the names the vis-data-YYYY-MM releases used.
        self.assertNotIn("gh release upload", WF)
        self.assertNotIn("gh release create", WF)
        (priv,) = script_calls(STEPS[PRIVATE_STEP], "archive.py", "prepare")
        self.assertEqual(priv, ["prepare", "out/forecast.json", "$RUNNER_TEMP/vis-data", "$extra"])
        self.assertIn('extra=""; [ -f out/locations.json ] && extra="--extra out/locations.json"', STEPS[PRIVATE_STEP])

    def test_the_folders_the_lanes_read_are_the_ones_the_workflow_writes(self):
        self.assertIn("git add history/log history/state.json history/verify\n", STEPS["Commit history/"])
        self.assertIn("pages deploy site --project-name vis", flat(STEPS["Deploy site/ to Cloudflare Pages"]))
        self.assertIn("--dir history --ended site/data/ended.geojson", flat(step("History")))

    def test_both_workflows_run_these_tests(self):
        self.assertIn("python tests/test_archive_lanes.py", STEPS["Tests"])
        self.assertIn("python tests/test_archive_lanes.py", TESTS_WF)


class TestClimateLane(unittest.TestCase):
    STEP = "Private archive (climate cache, to tic-archive)"

    def setUp(self):
        wf = (ROOT / ".github" / "workflows" / "climate.yml").read_text(encoding="utf-8")
        chunks = re.split(r"(?m)^      - ", wf.split("\n    steps:\n", 1)[1])[1:]
        self.names = [m.group(1) if (m := re.match(r"name: (.+)", c)) else c.splitlines()[0] for c in chunks]
        self.text = chunks[-1]

    def test_step_follows_the_upload_and_is_loud(self):
        self.assertEqual(self.names[-2:], ["Upload the cache", self.STEP])
        text = self.text
        self.assertIn("if: ${{ !cancelled() }}", text)
        self.assertIn("GH_TOKEN: ${{ secrets.TIC_ARCHIVE_TOKEN }}", text)
        self.assertIn("set -euo pipefail", text)
        self.assertIn('[ -z "$GH_TOKEN" ]', text)
        self.assertNotIn("|| true", text)
        self.assertNotIn("continue-on-error", text)
        # The repository's own token reads the release; the archive token is not given to that call.
        self.assertIn('GH_TOKEN="$REPO_TOKEN" gh release download vis-climate --pattern climate.json '
                      '--dir "$RUNNER_TEMP/vis-climate"', text)

    def test_release_bytes_restore_by_sha256(self):
        (put,) = script_calls(self.text, "tic_archive.py", "put")
        self.assertEqual(put, ["put", "--program", PROGRAM, "--lane", "climate", "--src", "$RUNNER_TEMP/vis-climate"])
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            src, store = td / "vis-climate", td / "store"
            src.mkdir()
            argv = expand(put, td, td)
            snaps = {}
            for stamp, body in ((FIRST, b'{"points":{"a":1}}'), (SECOND, b'{"points":{"a":1,"b":2}}')):
                (src / "climate.json").write_bytes(body)
                self.assertEqual(run_archive(argv, td, store, stamp), 0)
                (index,) = store.glob(f"*/{stamp}-*.files.json")
                snaps[index.name] = hashlib.sha256(body).hexdigest()
            for i, (name, sha) in enumerate(snaps.items()):   # the replaced copy stays restorable
                dest = td / f"back-{i}"
                self.assertEqual(run_archive(["restore", "--program", PROGRAM, "--lane", "climate", "--dest",
                                              str(dest), "--snapshot", name], td, store), 0)
                self.assertEqual(tree(dest), {"climate.json": sha})


class TestEveryRunFileIsArchived(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_root = RunTree.make()
        cls.work = Path(tempfile.mkdtemp(prefix="vis-store-"))
        cls.store = cls.work / "store"
        cls.before = {top: tree(cls.run_root / top) for top in RUN_OUTPUTS}
        cls.results = private_step(cls.run_root, cls.store, FIRST, cls.work / "runner-1")
        cls.packed = tree(cls.work / "runner-1" / "vis-data")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def restore(self, lane: str, dest: Path, snapshot: str | None = None) -> dict[str, str]:
        cmd = ["restore", "--program", PROGRAM, "--lane", lane, "--dest", str(dest)]
        if snapshot:
            cmd += ["--snapshot", snapshot]
        self.assertEqual(run_archive(cmd, self.run_root, self.store), 0, lane)
        if lane == "history":
            # The snapshot holds the verification stores in parts; tools/archive_inputs.py stores joins them.
            self.assertTrue((dest / "verify/pairs.jsonl.parts/00000.jsonl").is_file())
            self.assertFalse((dest / "verify/pairs.jsonl").exists())
            self.assertEqual(archive_inputs.join_stores(dest / "verify"), 2)
        return tree(dest)

    def snapshot_names(self, stamp: str) -> dict[str, str]:
        out = {}
        for tag in self.store.iterdir():
            for p in tag.iterdir():
                if p.name.startswith(stamp) and p.name.endswith(".files.json"):
                    out[tag.name[len(PROGRAM) + 1:].rsplit("-", 2)[0]] = p.name
        return out

    def test_the_offline_run_writes_only_the_known_folders(self):
        self.assertEqual({p.name for p in self.run_root.iterdir()}, set(RUN_INPUTS) | set(RUN_OUTPUTS))
        self.assertEqual(set(self.before["out"]), {"forecast.json", "locations.json", "verification.json"})
        self.assertTrue(self.before["history"] and self.before["site"])

    def test_every_put_succeeded(self):
        self.assertEqual(self.results, {"history": 0, "data": 0, "site": 0})
        self.assertEqual(set(self.snapshot_names(FIRST)), {"history", "data", "site"})

    def test_history_and_site_restore_byte_for_byte(self):
        snaps = self.snapshot_names(FIRST)
        with tempfile.TemporaryDirectory() as td:
            for lane in ("history", "site"):
                got = self.restore(lane, Path(td) / lane, snaps[lane])
                self.assertEqual(got, self.before[lane], lane)
        for p in ("data/feed.geojson", "data/ended.geojson", "data/forecast.json", "data/locations.json",
                  "data/verification.json", "index.html", "vis.js"):
            self.assertIn(p, self.before["site"])
        # Every kind of file history/ holds: the kit's state and log (a closed day and an open one), the METAR store
        # and both verification stores.
        self.assertEqual(set(self.before["history"]), HISTORY_FILES)

    def test_history_is_the_fixture_not_the_repositorys(self):
        # Only what the earlier offline run wrote: its forecast's days, its METARs, its log day.
        h = self.run_root / "history"
        for p in ("verify/pairs.jsonl", "verify/observed.jsonl"):
            rows = metar.load_day(h / p)
            self.assertTrue(rows, p)
            self.assertTrue(all(r["day"] in METAR_DAYS + ("2026-11-03",) for r in rows), p)
        pairs = metar.load_day(h / "verify/pairs.jsonl")
        self.assertTrue(all(r["generated_at"].startswith("2026-10-30T") for r in pairs))
        self.assertEqual({r["obs_time"][:10] for d in METAR_DAYS
                          for r in metar.load_day(metar.day_path(h / "metar", d))}, set(METAR_DAYS))
        with gzip.open(h / "log/2026/10/30.jsonl.gz", "rt", encoding="utf-8") as fh:
            self.assertTrue(all(json.loads(s)["at"].startswith("2026-10-30") for s in fh if s.strip()))

    def test_data_lane_holds_the_packed_files_exactly(self):
        with tempfile.TemporaryDirectory() as td:
            got = self.restore("data", Path(td), self.snapshot_names(FIRST)["data"])
        # Same names and bytes as tools/archive.py packed them (the names the vis-data-YYYY-MM releases used).
        self.assertEqual(got, self.packed)
        names = sorted(got)
        self.assertEqual([n.split(".")[1] for n in names], ["forecast", "locations"])
        self.assertTrue(all(n.startswith("20261031T1200Z.") and ".gen-20261031T180000Z." in n for n in names))

    def test_every_out_file_is_in_a_lane(self):
        snaps = self.snapshot_names(FIRST)
        out = self.run_root / "out"
        with tempfile.TemporaryDirectory() as td:
            self.restore("data", Path(td) / "data", snaps["data"])
            self.restore("site", Path(td) / "site", snaps["site"])
            for kind in ("forecast", "locations"):
                (gz,) = (Path(td) / "data").glob(f"*.{kind}.gen-*.json.gz")
                self.assertEqual(gzip.decompress(gz.read_bytes()), (out / f"{kind}.json").read_bytes(), kind)
            # The score the page shows: the site build writes the same document under data/.
            self.assertEqual(json.loads((Path(td) / "site/data/verification.json").read_text(encoding="utf-8")),
                             json.loads((out / "verification.json").read_text(encoding="utf-8")))

    def test_removed_or_replaced_files_stay_restorable(self):
        # The next run, in a copy of the first: a closed log day no longer in the public tree (a cap), a new build
        # and a new deploy.
        root = self.work / "next-run"
        shutil.copytree(self.run_root, root)
        log_day = sorted(p for p in self.before["history"] if p.startswith("log/"))[0]
        (root / "history" / log_day).unlink()
        write_forecast(root, BUILD_2, gust=90.0)
        run_tool(root, ["tools/build_site.py"])
        self.assertNotEqual(tree(root / "site")["data/feed.geojson"], self.before["site"]["data/feed.geojson"])
        self.assertEqual(private_step(root, self.store, SECOND, self.work / "runner-2"),
                         {"history": 0, "data": 0, "site": 0})
        first, second = self.snapshot_names(FIRST), self.snapshot_names(SECOND)
        self.assertEqual(set(second), {"history", "data", "site"})
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            now_h = self.restore("history", td / "now-h")
            then_h = self.restore("history", td / "then-h", first["history"])
            now_s = self.restore("site", td / "now-s")
            then_s = self.restore("site", td / "then-s", first["site"])
            now_d = self.restore("data", td / "now-d")
            then_d = self.restore("data", td / "then-d", first["data"])
        self.assertNotIn(log_day, now_h)
        self.assertEqual(then_h, self.before["history"])               # the dropped day among them
        self.assertEqual(then_s, self.before["site"])
        self.assertEqual(now_s, tree(root / "site"))
        self.assertNotEqual(now_s["data/feed.geojson"], then_s["data/feed.geojson"])
        self.assertEqual(then_d, self.packed)                          # the first build's files, unchanged
        self.assertEqual(len(now_d), 2)
        self.assertTrue(all(".gen-20261031T202500Z." in n for n in now_d))


if __name__ == "__main__":
    unittest.main()
