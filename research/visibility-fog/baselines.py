"""Baselines for Vis's visibility trial (research/visibility-fog.md, "Baselines").

    python research/visibility-fog/baselines.py fetch     # Open-Meteo air-quality API (CAMS) -> cams.json
    python research/visibility-fog/baselines.py score     # -> baselines.json and a table on stdout

Scored on the same point-days as backtest.py (full UTC days, 19 Nov to 5 Dec 2026, points with METARs):
  - current: Vis's lead-1 GEFS visibility probability, averaged over the stored lead-1 forecasts for each point-day;
  - persistence: the point's observed outcome two days earlier (what a lead-1 forecast issued the day before could
    know) and one day earlier (the same-day equivalent);
  - climatology: the point's own event rate on the other days of the sample (leave one day out);
  - CAMS aerosol: a day is flagged when PM2.5 or aerosol optical depth is at or over a threshold on two consecutive
    3-hourly steps, from Open-Meteo's air-quality API (CAMS global). Past days there are CAMS's own short-range
    forecasts stitched together, so this is near lead 0, kinder than lead 1.
Standard library only.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backtest as bt  # noqa: E402

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
PM_LIST = [35.0, 55.0, 75.0, 100.0, 150.0]
AOD_LIST = [0.4, 0.6, 0.8, 1.0]


def fetch():
    keep = {k for k, _ in bt.observed()}
    res = {}
    for p in bt.points():
        if p["key"] not in keep:
            continue
        q = (f"{AQ_URL}?latitude={p['lat']}&longitude={p['lon']}&hourly=pm2_5,aerosol_optical_depth"
             f"&start_date={bt.START}&end_date={bt.END}&timezone=UTC")
        for _ in range(3):
            try:
                with urllib.request.urlopen(q, timeout=60) as f:
                    res[p["key"]] = json.load(f)["hourly"]
                break
            except Exception as e:  # noqa: BLE001
                print(p["key"], "retry", e, file=sys.stderr)
                time.sleep(65)
        time.sleep(1)
    (HERE / "cams.json").write_text(json.dumps(res), encoding="utf-8")
    print(len(res), "points fetched")


def cams_flag(h, day, var, thr):
    idx = {t: i for i, t in enumerate(h["time"])}
    flags = []
    for s in bt.steps(day):
        i = idx.get(s.strftime("%Y-%m-%dT%H:%M"))
        v = h[var][i] if i is not None else None
        if v is None:
            return None
        flags.append(v >= thr)
    return bt.day_event(flags)


def shift(day, n):
    return (date.fromisoformat(day) - timedelta(days=n)).isoformat()


def score():
    obs = bt.observed()
    cams = json.loads((HERE / "cams.json").read_text(encoding="utf-8"))
    keys = sorted(k for k in obs if k[0] in cams)
    cur = {}
    for line in (bt.ROOT / "history/verify/pairs.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        k = (r["zone"], r["day"])
        if r["lead_days"] == 1 and k in obs:
            cur.setdefault(k, []).append(r["p"]["vis"][:2])
    out = {"window": [bt.START, bt.END], "levels": {}}
    for li, lv in enumerate(("amber", "red")):
        ks = [k for k in keys if obs[k][lv] is not None]
        o = {k: obs[k][lv] for k in ks}
        res = {}
        both = [k for k in ks if k in cur]
        res["current_gefs_lead1_same_days"] = bt.brier([(sum(x[li] for x in cur[k]) / len(cur[k]), o[k]) for k in both])
        for n in (2, 1):
            rows = [(float(o[(k[0], shift(k[1], n))]), o[k]) for k in ks if (k[0], shift(k[1], n)) in o]
            res[f"persistence_{n}d"] = bt.brier(rows)
        rows = []
        for k in ks:
            other = [o[j] for j in ks if j[0] == k[0] and j != k]
            if other:
                rows.append((sum(other) / len(other), o[k]))
        res["climatology_leave_one_out"] = bt.brier(rows)
        for var, lst in (("pm2_5", PM_LIST), ("aerosol_optical_depth", AOD_LIST)):
            for thr in lst:
                rows = []
                for k in ks:
                    f = cams_flag(cams[k[0]], k[1], var, thr)
                    if f is not None:
                        rows.append((float(f), o[k]))
                res[f"cams_{var}_ge_{thr}"] = bt.brier(rows)
        # Per point: events, current, persistence, climatology.
        per = {}
        for pk in sorted({k[0] for k in ks}):
            pks = [k for k in ks if k[0] == pk]
            ev = sum(o[k] for k in pks)
            if not ev:
                continue
            per[pk] = {"days": len(pks), "events": ev,
                       "current": bt.brier([(sum(x[li] for x in cur[k]) / len(cur[k]), o[k]) for k in pks if k in cur]),
                       "persistence_2d": bt.brier([(float(o[(pk, shift(k[1], 2))]), o[k]) for k in pks
                                                   if (pk, shift(k[1], 2)) in o])}
        res["per_point_with_events"] = per
        out["levels"][lv] = res
    (HERE / "baselines.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    for lv, res in out["levels"].items():
        print("==", lv)
        for name, b in res.items():
            if name == "per_point_with_events":
                for pk, v in b.items():
                    c, p2 = v["current"], v["persistence_2d"]
                    print(f"   {pk}: {v['events']}/{v['days']}  current mean p vs persistence-2d brier: "
                          f"{c and c['brier']} / {p2 and p2['brier']}")
                continue
            if b:
                print(f" {name}: n {b['n']} ev {b['events']} bss {b['bss']} cal {b['bss_calibrated_in_sample']} "
                      f"pod {b['pod']} far {b['far']}")


if __name__ == "__main__":
    {"fetch": fetch, "score": score}[sys.argv[1] if len(sys.argv) > 1 else "score"]()
