"""A CAMS "haze" term for Vis's visibility probability, scored leave-one-day-out (research/visibility-fog.md, "Haze term").

    python research/visibility-fog/haze.py fetch     # Open-Meteo air-quality API (CAMS global) -> cams_haze.json
    python research/visibility-fog/haze.py score     # -> haze.json and a table on stdout

Scored on full UTC days from START to END at points with METARs, against Vis's own observed store (visibility below
3 km "amber" and below 1 km "red" on two consecutive 3-hourly steps):
  - current: Vis's lead-1 GEFS visibility probability, averaged over the stored lead-1 forecasts for each point-day;
  - haze: a point-day is flagged when CAMS PM2.5 is at or over a threshold on two consecutive 3-hourly steps. A flagged
    day's probability is raised to the event rate on flagged point-days of the other days (leave one day out, so the
    scored day never calibrates itself); an unflagged day keeps the current probability;
  - haze only: flagged days get that rate, unflagged days the event rate on unflagged point-days of the other days.
Each set is calibrated on its own points: "all points", and "without Srinagar and Islamabad" (VISR, OPIS), whose winter
haze dominates the pooled numbers.
CAMS past days on Open-Meteo are CAMS's own short-range forecasts stitched together (near lead 0, kinder than the lead 1
the current field uses). `fetch` also checks whether the API serves a lead-1 series (`pm2_5_previous_day1`) and records
how many values came back.
Standard library only.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import backtest as bt  # noqa: E402

AQ_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
START, END = "2026-11-19", "2026-12-20"
PM_LIST = [55.0, 75.0, 100.0, 150.0]
EXCLUDE = {"VISR", "OPIS"}


def observed():
    bt.START, bt.END = START, END
    return bt.observed()


def fetch():
    keep = {k for k, _ in observed()}
    res, lead1 = {}, {}
    for p in bt.points():
        if p["key"] not in keep:
            continue
        q = (f"{AQ_URL}?latitude={p['lat']}&longitude={p['lon']}&hourly=pm2_5,pm2_5_previous_day1"
             f"&start_date={START}&end_date={END}&timezone=UTC")
        for _ in range(3):
            try:
                with urllib.request.urlopen(q, timeout=60) as f:
                    h = json.load(f)["hourly"]
                res[p["key"]] = {"time": h["time"], "pm2_5": h["pm2_5"]}
                lead1[p["key"]] = sum(v is not None for v in h.get("pm2_5_previous_day1", []))
                break
            except Exception as e:  # noqa: BLE001
                print(p["key"], "retry", e, file=sys.stderr)
                time.sleep(65)
        time.sleep(1)
    out = {"window": [START, END], "lead1_values_served": lead1, "points": res}
    (HERE / "cams_haze.json").write_text(json.dumps(out), encoding="utf-8")
    print(len(res), "points fetched; lead-1 values served:", sum(lead1.values()))


def flag(h, idx, day, thr):
    flags = []
    for s in bt.steps(day):
        i = idx.get(s.strftime("%Y-%m-%dT%H:%M"))
        v = h["pm2_5"][i] if i is not None else None
        if v is None:
            return None
        flags.append(v >= thr)
    return bt.day_event(flags)


def rate(rows):
    return sum(rows) / len(rows) if rows else None


def score():
    obs = observed()
    cams = json.loads((HERE / "cams_haze.json").read_text(encoding="utf-8"))
    pts = cams["points"]
    idx = {k: {t: i for i, t in enumerate(h["time"])} for k, h in pts.items()}
    cur = {}
    for line in (bt.ROOT / "history/verify/pairs.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        k = (r["zone"], r["day"])
        if r["lead_days"] == 1 and k in obs:
            cur.setdefault(k, []).append(r["p"]["vis"][:2])
    out = {"window": [START, END], "lead1_values_served": sum(cams["lead1_values_served"].values()), "levels": {}}
    for li, lv in enumerate(("amber", "red")):
        res = {}
        for setname, keep in (("all", lambda k: True), ("without_VISR_OPIS", lambda k: obs[k]["icao"] not in EXCLUDE)):
            ks = sorted(k for k in obs if k[0] in pts and k in cur and obs[k][lv] is not None and keep(k))
            o = {k: obs[k][lv] for k in ks}
            c = {k: sum(x[li] for x in cur[k]) / len(cur[k]) for k in ks}
            sres = {"points": len({k[0] for k in ks}), "days": len({k[1] for k in ks}),
                    "current": bt.brier([(c[k], o[k]) for k in ks])}
            for thr in PM_LIST:
                f = {k: flag(pts[k[0]], idx[k[0]], k[1], thr) for k in ks}
                kk = [k for k in ks if f[k] is not None]
                haze, only = [], []
                for k in kk:
                    others = [j for j in kk if j[1] != k[1]]
                    rf = rate([o[j] for j in others if f[j]])
                    ru = rate([o[j] for j in others if not f[j]])
                    if f[k]:
                        haze.append((max(c[k], rf) if rf is not None else c[k], o[k]))
                        only.append((rf if rf is not None else c[k], o[k]))
                    else:
                        haze.append((c[k], o[k]))
                        only.append((ru if ru is not None else c[k], o[k]))
                flagged = [o[k] for k in kk if f[k]]
                sres[f"pm25_ge_{thr:g}"] = {
                    "flagged": len(flagged), "flagged_events": sum(flagged),
                    "current_same_days": bt.brier([(c[k], o[k]) for k in kk]),
                    "haze_over_current_lodo": bt.brier(haze), "haze_only_lodo": bt.brier(only)}
            res[setname] = sres
        out["levels"][lv] = res
    (HERE / "haze.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    print("lead-1 CAMS values served:", out["lead1_values_served"])
    for lv, res in out["levels"].items():
        for setname, s in res.items():
            cb = s["current"]
            print(f"== {lv} / {setname}: {s['points']} points, {s['days']} days, n {cb['n']} events {cb['events']}, "
                  f"current bss {cb['bss']}")
            for name, v in s.items():
                if not name.startswith("pm25"):
                    continue
                h, oo = v["haze_over_current_lodo"], v["haze_only_lodo"]
                print(f"   {name}: flagged {v['flagged']} ({v['flagged_events']} events)  "
                      f"haze+current bss {h['bss']} h/fa/m {h['hits']}/{h['false_alarms']}/{h['misses']}  "
                      f"haze-only bss {oo['bss']} h/fa/m {oo['hits']}/{oo['false_alarms']}/{oo['misses']}")


if __name__ == "__main__":
    {"fetch": fetch, "score": score}[sys.argv[1] if len(sys.argv) > 1 else "score"]()
