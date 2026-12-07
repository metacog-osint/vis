#!/usr/bin/env python3
"""Inputs a build reads back from the private archive (metacog-osint/tic-archive) instead of the public repo.

    python tools/archive_inputs.py stores --history history
    python tools/archive_inputs.py forecasts --dest DIR [--days 14]

`stores` restores the METAR store (history/metar) and the verification stores (history/verify) from the newest
snapshot of the archive's `vis-history` lane, which every build writes (build.yml, "Private archive"). The copies on
main stopped growing when the public tree was capped to what the page reads, except history/verify, which every
build still commits to main (other programs read pairs.jsonl and observed.jsonl there). Both stores are append-only,
so every file the checkout holds must be in the snapshot and start with the checkout's bytes. If one is missing or
shorter, the snapshot is older than the checkout or damaged: nothing is copied and the command fails, so the build
never scores from, or archives, a store that has lost lines. The one exception: a history/verify file on main may run
ahead of the snapshot (a build committed it but its archive upload failed); main's copy is then kept.

`forecasts` restores every build's forecast and location files from the archive's `vis-data` lane for snapshots made
in the last N days (default 14): `tools/verify.py resolve` needs a forecast only until its last day has ended (7 days
ahead plus 30 hours), and resolving a forecast twice adds nothing. The names and bytes are those `tools/archive.py
prepare` wrote, which are the names of the assets the monthly `vis-data-YYYY-MM` releases held until the cap.

Logs of this public repo are public: this prints counts and bytes only, never file contents or paths.
Credentials: as tools/tic_archive.py (GH_TOKEN is secrets.TIC_ARCHIVE_TOKEN in Actions). Exits non-zero on failure.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tic_archive as ta  # noqa: E402

PROGRAM = "vis"
STORES = ("metar", "verify")
MAIN_KEEPS = ("verify",)   # committed to main by every build too, so main's copy may be ahead of the snapshot


WORKERS = 8  # parallel snapshot downloads in `forecasts`


def log(msg: str) -> None:
    print(f"archive-inputs: {msg}", flush=True)


def _files(root: Path) -> dict[str, Path]:
    return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()} if root.is_dir() else {}


def _ahead(mine: Path, snap: Path) -> bool:
    """mine continues snap and is longer (line ends aside)."""
    a, b = mine.read_bytes().replace(b"\r\n", b"\n"), snap.read_bytes().replace(b"\r\n", b"\n")
    return len(a) > len(b) and a.startswith(b)


def check_stores(restored: Path, checkout: Path) -> list[str]:
    """Problems that make the restored stores unusable: a checkout file missing from them, or not a prefix."""
    bad = []
    for sub in STORES:
        have = _files(restored / sub)
        for rel, p in sorted(_files(checkout / sub).items()):
            q = have.get(rel)
            if q is None:
                bad.append(f"{sub}: a file on main is not in the snapshot")
                continue
            # Line ends aside: a Windows checkout may hold CRLF copies of the LF files the build writes.
            old, new = p.read_bytes().replace(b"\r\n", b"\n"), q.read_bytes().replace(b"\r\n", b"\n")
            if not new.startswith(old):
                if sub in MAIN_KEEPS and old.startswith(new):
                    continue                    # main ahead of the snapshot: main's copy is kept
                bad.append(f"{sub}: a file in the snapshot does not continue the copy on main "
                           f"({len(new)} bytes against {len(old)})")
    return bad


def stores(history: Path, store=None) -> dict[str, int]:
    """Copy history/metar and history/verify from the newest history snapshot over the checkout's copies."""
    arch = ta.Archive(store or ta.GhStore(), PROGRAM, "history")
    history = Path(history)
    with tempfile.TemporaryDirectory(prefix="vis-stores-") as td:
        got = Path(td)
        doc = arch.restore(got)
        missing = [s for s in STORES if not (got / s).is_dir()]
        if missing:
            raise ta.ArchiveError(f"snapshot {doc['stamp']} holds no {' or '.join(missing)} store")
        bad = check_stores(got, history)
        if bad:
            raise ta.ArchiveError(f"snapshot {doc['stamp']} is not usable: " + "; ".join(bad))
        counts = {}
        for sub in STORES:
            src = _files(got / sub)
            for rel, p in src.items():
                out = history / sub / rel
                if sub in MAIN_KEEPS and out.is_file() and _ahead(out, p):
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, out)
            counts[sub] = len(src)
    log(f"restored stores from snapshot {doc['stamp']}: " + ", ".join(f"{k} {v} files" for k, v in counts.items()))
    return counts


def forecasts(dest: Path, days: float = 14, store=None, now: datetime | None = None) -> int:
    """Restore every vis-data snapshot from the last `days` days into dest. Returns the number of files there."""
    store = store or ta.GhStore()
    arch = ta.Archive(store, PROGRAM, "data")
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).strftime("%Y%m%dT%H%M%SZ")
    names = sorted(n for tag in store.tags(arch.prefix) for n in store.assets(tag)
                   if n.endswith(".files.json") and n[:16] >= since)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    # One snapshot at a time took about 9 s each (41 snapshots, 6.5 min, 7 Dec 2026), so they run side by side.
    # Each snapshot writes its own file names, and the first error is raised once all have finished.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for fut in [pool.submit(arch.restore, dest, n) for n in names]:
            fut.result()
    total = sum(1 for p in dest.iterdir() if p.is_file())
    log(f"restored {len(names)} data snapshots since {since}: {total} files")
    return total


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stores")
    s.add_argument("--history", default="history")
    f = sub.add_parser("forecasts")
    f.add_argument("--dest", required=True)
    f.add_argument("--days", type=float, default=14)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "stores":
            stores(Path(a.history))
        else:
            forecasts(Path(a.dest), a.days)
    except ta.ArchiveError as e:
        print(f"::error::{e}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
