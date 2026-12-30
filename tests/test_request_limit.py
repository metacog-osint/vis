"""A used-up GitHub request limit, planted: a build whose stores were not restored leaves the last good history on
main, and restoring many snapshots spends few requests."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "tools"))
import archive_inputs  # noqa: E402
import tic_archive as ta  # noqa: E402

WF = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
REFUSED = "gh: API rate limit exceeded for user ID 1. If you reach out to GitHub Support for help (HTTP 403)"


def refused(args: list[str]) -> str:
    """Every call as GitHub answers it with the limit used up and the reset an hour off."""
    if args[:2] == ["api", "rate_limit"]:
        return "0 4102444800\n4000 4102444800\n"
    raise ta.ArchiveError(f"gh {args[0]} {args[1]} failed: {REFUSED}")


def step(prefix: str) -> str:
    (text,) = [c for c in re.split(r"(?m)^      - ", WF) if c.startswith("name: " + prefix)]
    return re.split(r"(?m)^      #", text)[0]


def script(text: str) -> str:
    """A step's `run: |` block as the shell gets it."""
    return "".join(line[10:] if line.startswith(" " * 10) else line.lstrip(" ")
                   for line in text.split("run: |\n", 1)[1].splitlines(keepends=True))


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "core.autocrlf=false",
                        *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(f"git {args[0]}: {r.stderr[-300:]}")
    return r.stdout


def checkout(td: Path, files: dict[str, str]) -> Path:
    """A clone whose origin's main holds `files`."""
    seed, origin, work = td / "seed", td / "origin.git", td / "work"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    for rel, text in files.items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text(text, encoding="utf-8", newline="\n")
    git(seed, "add", "-A", ".")
    git(seed, "commit", "-q", "-m", "base")
    git(td, "clone", "-q", "--bare", str(seed), str(origin))
    git(td, "clone", "-q", str(origin), str(work))
    return work


def run_step(work: Path, text: str, env: dict[str, str]) -> str:
    """The step's own shell in `work`; python does nothing and sleep does not wait."""
    f = work.parent / "step.sh"
    f.write_text(script(text), encoding="utf-8", newline="\n")
    r = subprocess.run(["bash", "-e", "-c", f'python() {{ :; }}; sleep() {{ :; }}; . "{f.as_posix()}"'], cwd=work,
                       env={**os.environ, **env}, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(r.stdout[-400:] + r.stderr[-400:])
    return r.stdout


class PlantedLimit(unittest.TestCase):
    def test_the_restore_step_fails(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(ta.GhStore, "_run", staticmethod(refused)):
            self.assertEqual(archive_inputs.main(["stores", "--history", td]), 1)
            self.assertEqual(archive_inputs.main(["forecasts", "--dest", str(Path(td) / "f")]), 1)
        self.assertIn("STORES: ${{ steps.stores.outcome }}", step("Commit history/"))

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_main_keeps_its_last_good_history_when_the_stores_were_not_restored(self):
        old = {"history/state.json": "old state\n", "history/log/2026/12/29.jsonl": "1\n",
               "history/verify/pairs.jsonl": "1\n", "history/swx/forecasts.jsonl": "1\n"}
        new = {"history/state.json": "short\n", "history/log/2026/12/29.jsonl": "1\n2\n",
               "history/verify/pairs.jsonl": "1\n2\n", "history/swx/forecasts.jsonl": "1\n2\n"}
        for outcome in ("failure", "success"):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                work = checkout(Path(td), old)
                for rel, text in new.items():
                    (work / rel).write_text(text, encoding="utf-8", newline="\n")
                run_step(work, step("Commit history/"), {"STORES": outcome, "GH_TOKEN": "t"})
                got = {rel: git(Path(td) / "origin.git", "show", f"main:{rel}") for rel in old}
                want = new if outcome == "success" else {**old, "history/swx/forecasts.jsonl": "1\n2\n"}
                self.assertEqual(got, want, outcome)

    def test_restoring_many_snapshots_lists_each_release_once(self):
        names = [f"202612{d:02d}T000000Z-aaaaaaaaaaaa.files.json" for d in range(20, 30)]
        calls = []

        def runner(args):
            calls.append(args[1])
            if args[1] == "graphql":
                return "vis-data-2026-12\n"
            if args[1] == "download":
                name = args[args.index("-p") + 1]
                (Path(args[-1]) / name).write_text(
                    '{"schema": "%s", "stamp": "%s", "files": []}' % (ta.SCHEMA, name[:16]), encoding="utf-8")
                return ""
            return "7\n" if args[1].endswith("/vis-data-2026-12") else "".join(f"9 {n}\n" for n in names)
        with tempfile.TemporaryDirectory() as td:
            archive_inputs.forecasts(Path(td), 14, ta.GhStore("x/y", runner),
                                     datetime(2026, 12, 30, tzinfo=timezone.utc))
        self.assertEqual(calls.count("download"), len(names))
        self.assertEqual(len(calls) - len(names), 3)        # the tag list, the release and its asset list


if __name__ == "__main__":
    unittest.main()
