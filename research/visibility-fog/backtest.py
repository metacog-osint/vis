"""Backtest a fog rule for Vis's visibility hazard (research/visibility-fog.md).

    python research/visibility-fog/backtest.py fetch     # Open-Meteo Previous Runs API -> model.json (one call a point)
    python research/visibility-fog/backtest.py score     # -> results.json and a table on stdout

The rule: a 3-hourly step (00, 03, ... 21 UTC) is fog-prone when the 2 m dew-point depression is at most D (C) and the
10 m wind at most W (m/s), optionally only at night (local solar time 18:00-09:00). A day is an event when two
consecutive steps are fog-prone, the same persistence rule Vis uses for its other hazards and for its METAR scoring.

Two tests, both scored against Vis's own observed store (history/verify/observed.jsonl, visibility below 3 km
"amber" and below 1 km "red" on two consecutive steps, full UTC days only):
  - model: GFS and ECMWF IFS deterministic forecasts at a lead of one day (Open-Meteo Previous Runs API, the
    `_previous_day1` series). The ensemble API keeps only 3-4 past days, so ensemble members cannot be backtested
    over 19 Nov to 5 Dec; the two deterministic models stand in. p is the share of the two models that flag the day.
  - perfect-prog: the same rule on the METARs' own temperature, dew point and wind, an upper bound on what any
    model could get from this rule.
Both sit beside the current field: Vis's own lead-1 GEFS visibility probabilities (history/verify/pairs.jsonl).
Standard library only.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
MODELS = ["gfs_seamless", "ecmwf_ifs025"]
VARS = ["temperature_2m_previous_day1", "dew_point_2m_previous_day1", "wind_speed_10m_previous_day1"]
START, END = "2026-11-19", "2026-12-05"
D_LIST = [0.5, 1.0, 1.5, 2.0, 3.0]
W_LIST = [2.0, 3.0, 4.0, 6.0]
KT_MS = 0.514444


def points():
    zones = json.loads((ROOT / "config/points.json").read_text(encoding="utf-8"))["zones"]
    out = []
    for z in zones:
        out.append({"key": z["id"], "icao": z["icao"], "lat": z["lat"], "lon": z["lon"]})
        for a in z.get("alternates", []):
            out.append({"key": f"{z['id']}-{a['icao']}", "icao": a["icao"], "lat": a["lat"], "lon": a["lon"]})
    return out


def observed():
    """{(key, day): {"amber": 0/1, "red": 0/1 or None}} for full-day windows."""
    obs = {}
    for line in (ROOT / "history/verify/observed.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        if not (START <= r["day"] <= END) or r["start"] != r["day"] + "T00:00Z":
            continue
        v = r["obs"]["vis"]
        if v["amber"]["outcome"] is None:
            continue
        obs[(r["zone"], r["day"])] = {"amber": v["amber"]["outcome"], "red": v["red"]["outcome"], "icao": r["icao"]}
    return obs


def fetch():
    keep = {k for k, _ in observed()}
    res = {}
    for p in points():
        if p["key"] not in keep:
            continue
        q = (f"{URL}?latitude={p['lat']}&longitude={p['lon']}&hourly={','.join(VARS)}&models={','.join(MODELS)}"
             f"&start_date={START}&end_date={END}&timezone=UTC&wind_speed_unit=ms")
        for attempt in range(3):
            try:
                with urllib.request.urlopen(q, timeout=60) as f:
                    res[p["key"]] = json.load(f)["hourly"]
                break
            except Exception as e:  # noqa: BLE001
                print(p["key"], "retry", e, file=sys.stderr)
                time.sleep(65)
        time.sleep(1)
    (HERE / "model.json").write_text(json.dumps(res), encoding="utf-8")
    print(len(res), "points fetched")


def steps(day):
    d0 = datetime.fromisoformat(day + "T00:00").replace(tzinfo=timezone.utc)
    return [d0 + timedelta(hours=h) for h in range(0, 24, 3)]


def night(t, lon):
    h = (t.hour + lon / 15.0) % 24
    return h >= 18 or h < 9


def day_event(flags):
    run = 0
    for f in flags:
        run = run + 1 if f else 0
        if run >= 2:
            return True
    return False


def model_flags(h, model, day, lon, D, W, need_night):
    times = h["time"]
    idx = {t: i for i, t in enumerate(times)}
    out = []
    for s in steps(day):
        i = idx.get(s.strftime("%Y-%m-%dT%H:%M"))
        t = h[f"temperature_2m_previous_day1_{model}"][i] if i is not None else None
        td = h[f"dew_point_2m_previous_day1_{model}"][i] if i is not None else None
        w = h[f"wind_speed_10m_previous_day1_{model}"][i] if i is not None else None
        if None in (t, td, w):
            return None
        out.append(t - td <= D and w <= W and (not need_night or night(s, lon)))
    return day_event(out)


TD_RE = re.compile(r" (M?\d{2})/(M?\d{2}) ")


def metar_index():
    """{icao: [(time, T, Td, wind m/s)]} from history/metar."""
    idx = {}
    for f in sorted((ROOT / "history/metar").rglob("*.jsonl")):
        for line in f.open(encoding="utf-8"):
            r = json.loads(line)
            m = TD_RE.search(" " + (r.get("raw") or "") + " ")
            if not m or r.get("wspd_kt") is None:
                continue
            c = lambda s: -int(s[1:]) if s.startswith("M") else int(s)  # noqa: E731
            t = datetime.fromisoformat(r["obs_time"].replace("Z", "+00:00"))
            idx.setdefault(r["icao"], []).append((t, c(m.group(1)), c(m.group(2)), r["wspd_kt"] * KT_MS))
    return idx


def metar_flags(reps, day, lon, D, W, need_night):
    out = []
    for s in steps(day):
        best = min(reps, key=lambda r: abs((r[0] - s).total_seconds()), default=None)
        if best is None or abs((best[0] - s).total_seconds()) > 5400:
            out.append(False)
            continue
        out.append(best[1] - best[2] <= D and best[3] <= W and (not need_night or night(s, lon)))
    return day_event(out)


def brier(rows):
    """rows: [(p, o)] -> dict with Brier score, skill against the sample base rate, and contingency counts at p>=0.5."""
    n = len(rows)
    if not n:
        return None
    base = sum(o for _, o in rows) / n
    bs = sum((p - o) ** 2 for p, o in rows) / n
    bref = base * (1 - base)
    hits = sum(1 for p, o in rows if p >= 0.5 and o)
    fa = sum(1 for p, o in rows if p >= 0.5 and not o)
    miss = sum(1 for p, o in rows if p < 0.5 and o)
    # In-sample calibration: each distinct p replaced by the event rate among rows with that p. Its skill is the
    # forecast's resolution over the uncertainty, an upper bound on what recalibrating it could reach on this sample.
    grp = {}
    for p, o in rows:
        grp.setdefault(round(p, 1), []).append(o)
    bcal = sum(len(v) * (sum(v) / len(v)) * (1 - sum(v) / len(v)) for v in grp.values()) / n
    return {"n": n, "events": sum(o for _, o in rows), "base_rate": round(base, 4), "brier": round(bs, 4),
            "bss_calibrated_in_sample": round(1 - bcal / bref, 3) if bref else None,
            "bss": round(1 - bs / bref, 3) if bref else None, "hits": hits, "false_alarms": fa, "misses": miss,
            "pod": round(hits / (hits + miss), 3) if hits + miss else None,
            "far": round(fa / (hits + fa), 3) if hits + fa else None}


def score():
    obs = observed()
    model = json.loads((HERE / "model.json").read_text(encoding="utf-8"))
    pts = {p["key"]: p for p in points()}
    mets = metar_index()
    # Current field: Vis's own lead-1 GEFS visibility probabilities, every stored lead-1 forecast for the point-day.
    cur = {"amber": [], "red": []}
    for line in (ROOT / "history/verify/pairs.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        k = (r["zone"], r["day"])
        if r["lead_days"] != 1 or k not in obs or k[0] not in model:
            continue
        pa, pr = r["p"]["vis"][0], r["p"]["vis"][1]
        cur["amber"].append((pa, obs[k]["amber"]))
        if obs[k]["red"] is not None:
            cur["red"].append((pr, obs[k]["red"]))
    out = {"window": [START, END], "current_gefs_visibility_lead1": {lv: brier(v) for lv, v in cur.items()},
           "rule": []}
    keys = [k for k in obs if k[0] in model]
    for need_night in (False, True):
        for D in D_LIST:
            for W in W_LIST:
                row = {"dpd_max_c": D, "wind_max_ms": W, "night_only": need_night}
                for lv in ("amber", "red"):
                    both, gfs, ec, pp = [], [], [], []
                    for k in keys:
                        o = obs[k][lv]
                        if o is None:
                            continue
                        p = pts[k[0]]
                        fg = model_flags(model[k[0]], "gfs_seamless", k[1], p["lon"], D, W, need_night)
                        fe = model_flags(model[k[0]], "ecmwf_ifs025", k[1], p["lon"], D, W, need_night)
                        if fg is None or fe is None:
                            continue
                        gfs.append((float(fg), o))
                        ec.append((float(fe), o))
                        both.append(((fg + fe) / 2.0, o))
                        if obs[k]["icao"] in mets:
                            pp.append((float(metar_flags(mets[obs[k]["icao"]], k[1], p["lon"], D, W, need_night)), o))
                    row[lv] = {"two_models": brier(both), "gfs": brier(gfs), "ecmwf": brier(ec),
                               "perfect_prog_metar": brier(pp)}
                out["rule"].append(row)
    (HERE / "results.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    c = out["current_gefs_visibility_lead1"]
    print("current GEFS visibility, lead 1:", {lv: (v["n"], v["events"], v["bss"]) for lv, v in c.items()})
    print("calibrated in sample, current:", {lv: v["bss_calibrated_in_sample"] for lv, v in c.items()})
    print("night D W | amber: 2mod cal | gfs cal | ec cal | pprog cal | red: 2mod cal | pprog cal")
    for r in out["rule"]:
        a, rd = r["amber"], r["red"]
        g = lambda x: x["bss_calibrated_in_sample"]  # noqa: E731
        print(f"{int(r['night_only'])} {r['dpd_max_c']:.1f} {r['wind_max_ms']:.0f} | {g(a['two_models'])} | "
              f"{g(a['gfs'])} | {g(a['ecmwf'])} | {g(a['perfect_prog_metar'])} | {g(rd['two_models'])} | "
              f"{g(rd['perfect_prog_metar'])}")
    print("night D W | amber: 2mod bss pod far | gfs bss | ecmwf bss | pprog bss pod far | red: 2mod bss | pprog bss")
    for r in out["rule"]:
        a, rd = r["amber"], r["red"]
        print(f"{int(r['night_only'])} {r['dpd_max_c']:.1f} {r['wind_max_ms']:.0f} | "
              f"{a['two_models']['bss']} {a['two_models']['pod']} {a['two_models']['far']} | {a['gfs']['bss']} | "
              f"{a['ecmwf']['bss']} | {a['perfect_prog_metar']['bss']} {a['perfect_prog_metar']['pod']} "
              f"{a['perfect_prog_metar']['far']} | {rd['two_models']['bss']} | {rd['perfect_prog_metar']['bss']}")


if __name__ == "__main__":
    {"fetch": fetch, "score": score}[sys.argv[1] if len(sys.argv) > 1 else "score"]()
