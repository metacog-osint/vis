"""Forecast verification (plan step W3): resolve each archived Vis forecast against the station's METARs, then score.

    python tools/verify.py resolve --forecasts DIR [--metar history/metar] [--dir history/verify]
    python tools/verify.py score [--dir history/verify] [--out out/verification.json]

Input forecasts are the per-build `*.forecast.gen-*.json.gz` files: in the public `vis-data-YYYY-MM` releases from
19 Nov 2026 (nothing earlier was stored) until the public tree was capped in December 2026, and in the private
archive's data lane from 27 Nov 2026 (`tools/archive_inputs.py forecasts`). Observations come from `tools/metar.py`'s
append-only store, which the build restores from the private archive (`tools/archive_inputs.py stores`).

What METARs can resolve, and how (method `vis-verify/2`; `vis-verify/1` before thunderstorms):
- wind (gusts), vis (visibility), heat and cold (2 m temperature). Each of the model's 3-hourly steps (00, 03 ... 21
  UTC) inside the forecast's window for that UTC day takes the station report nearest the step, within 60 minutes;
  wind uses the larger of the mean wind and the gust, read from the raw text (metar.wind). The hazard is observed when the same test the forecast used
  (`forecast.hit`) holds on `min_steps` consecutive steps, as in the forecast.
- Runs across 00 UTC: a forecast file that says `carry_across_00z` (builds from 9 Dec 2026) counted a run of steps
  for the day its first step falls in, finishing on the next day's first step or steps (21Z with 00Z). Its days are
  resolved the same way, with those next-day steps read too, and their lines carry `"carry": true`. Older files are
  resolved as they were scored, inside the UTC day, so each forecast meets the observation its own rule defines.
- tstorm (the thunderstorm trial, from vis-verify/2): observed (amber) when any report timed from the window's first
  3-hourly step to the end of the UTC day carries a thunderstorm: TS in present weather, alone or with precipitation
  and with any intensity (TS, -TSRA, +TSRA, TSGR ...), VCTS (in the vicinity), or RETS as recent weather. CB cloud and
  lightning remarks alone do not count, nor do TEMPO or BECMG trend groups, and a report whose remarks say TSNO
  (thunderstorm sensor off) counts as missing. The red level is a strong thunderstorm: a heavy one (+TS...), hail with
  thunder (TS with GR), or a thunderstorm report with a gust of 65 km/h or more (the wind hazard's amber line). A yes
  needs only one such report; "not observed" needs the coverage below, with no further condition. The hazard needs
  one step, so a run across 00 UTC changes nothing for it.
- ceiling (the "Low ceiling" trial, from 27 Nov 2026): the report's lowest BKN, OVC or VV base, from the raw text
  before any TEMPO, BECMG, NOSIG or RMK group, in metres above the aerodrome. FEW or SCT only, CAVOK, NSC, SKC, CLR and
  NCD mean no ceiling (stored as gefs.NO_CEILING_M); CAVOK and NSC only say nothing below 1,500 m, so ceiling
  thresholds stay under that. A ceiling layer whose height is `///`, or a report with no cloud group, is unresolved,
  never "no ceiling".
- The ceiling trial is scored only from forecasts that read it from RH at the lowest model levels (the forecast file's
  `ceiling.method` is `rh-lowest-levels`, stored on each pair as `ceiling_method`). Ceiling pairs from earlier builds,
  which read the GEFS cloud-ceiling field, stay in the store and are set aside from the scores, with their count.
- An event is "not observed" only when at least 75% of the steps have a report and no hit sits next to a missing step.
  Otherwise the forecast is stored as unresolved, with the reason, and counted; a missing report is never filled.
- Test thresholds (forecast.TESTS, from 1 Jan 2027): a lower level for wind, heat and cold, resolved by the same rule as
  the hazard and scored apart from it (`tests` in the scores), because no station had reached the hazard's own levels.
  They set no colour and are not in the feed.
- Not resolvable from METARs and counted as such: heavy rain and heavy snow (24 h totals, which most of these stations
  do not report), low cloud cover (a model cloud fraction, not a ceiling) and icing (needs a precipitation rate).

Stores (append-only, written after the day ends plus 6 hours; a stored line is never rewritten):
`history/verify/observed.jsonl` holds what the station showed, once per point, UTC day and window start, for every
scored hazard (also those a forecast file built before the hazard existed does not list);
`history/verify/pairs.jsonl` holds each forecast's probabilities for that point and day. Scores use one forecast per model run (the latest build of it), so repeat builds of the same
run are not counted twice. Standard library only.
"""
import argparse
import gzip
import json
import random
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import forecast  # noqa: E402
import metar  # noqa: E402

METHOD = "vis-verify/2"
SCORED = ("wind", "vis", "heat", "cold", "ceiling", "tstorm")
SCORED_DEFS = {h["id"]: h for h in forecast.HAZARDS if h["id"] in SCORED}
TEST_LEVELS = {t["hazard"]: t["level"] for t in forecast.TESTS}
# The ceiling method the scores count; ceiling pairs from builds without it are set aside (see the docstring).
CEILING_METHOD = "rh-lowest-levels"
NOT_RESOLVABLE = {
    "rain": "24-hour rainfall: most of these stations report no precipitation amount in METARs",
    "snow": "24-hour snowfall: METARs carry no snowfall amount",
    "lowcloud": "model low-cloud fraction has no direct METAR equivalent (METARs give layer amount and base)",
    "icing": "needs a precipitation rate, which METARs do not give",
}
STEP_H = forecast.NATIVE_STEP_HOURS
NEAR_MIN = 60
MIN_COVERAGE = 0.75
GRACE_H = 6
# Readable when a cell has at least this many forecasts and this many observed events (stated on the page).
READ_MIN_N = 100
READ_MIN_EVENTS = 10
READ_MIN_POINTS = 3  # points with at least one observed event, so one station cannot decide a row
# The interval on a readable row's skill: whole UTC days are drawn with replacement, every forecast of a drawn day
# together, because the forecasts of one day at one station (and at its neighbours) stand or fall together. Days are
# drawn one at a time, so a spell of similar days still makes the interval look narrower than it should be.
INTERVAL_DRAWS = 1000
INTERVAL_LEVEL = 0.95
INTERVAL_SEED = 20261230   # fixed, so the same stores always give the same interval
# Reliability bins: the ICD 203 likelihood bands Vis's terms use.
BINS = [(0.0, 0.05, "Almost no chance"), (0.05, 0.20, "Very unlikely"), (0.20, 0.45, "Unlikely"),
        (0.45, 0.55, "Roughly even chance"), (0.55, 0.80, "Likely"), (0.80, 0.95, "Very likely"),
        (0.95, 1.0001, "Almost certain")]
NAME_RE = re.compile(r"^(\d{8}T\d{4}Z)\.forecast\.gen-(\d{8}T\d{6}Z)\.json\.gz$")
SM_M = 1609.344
UNITS = {"wind": "km/h", "vis": "m", "heat": "C", "cold": "C", "ceiling": "m", "tstorm": None}
# Thunderstorm codes (vis-verify/2). Present weather: optional intensity or VC, then TS with any precipitation types.
TS_WX = re.compile(r"^(?:[+-]|VC)?TS(?:RA|SN|GR|GS|PL|UP|DZ)*$")
TS_RE = re.compile(r"^RETS(?:RA|SN|GR|GS|PL|UP|DZ)*$")   # recent weather: a thunderstorm in the last hour
TS_STRONG_GUST_KMH = 65.0
TS_CRITERION = {
    "amber": "a thunderstorm reported (TS, VCTS or RETS)",
    "red": "a strong thunderstorm reported (+TS, hail with thunder, or a gust >= 65 km/h with it)",
}
FT_M = 0.3048
NO_CEILING_M = 20000.0   # the same "none" value as tools/gefs.py
CLOUD_RE = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(?:CB|TCU|///)?$")
NO_CLOUD = {"CAVOK", "NSC", "SKC", "CLR", "NCD"}


def _t(iso):
    iso = iso.rstrip("Z")
    fmt = "%Y-%m-%dT%H:%M:%S" if iso.count(":") == 2 else "%Y-%m-%dT%H:%M"
    return datetime.strptime(iso, fmt).replace(tzinfo=timezone.utc)


def visib_m(rep):
    """Visibility in metres from AWC's statute-mile field ('6+', '1 1/2', '0.25'); CAVOK counts as 10 km."""
    raw = rep.get("raw") or ""
    if " CAVOK" in raw:
        return 10000.0
    # The metric group in the report itself, when there is one: AWC's mile figure is rounded (3000 m reads 1.86 SM).
    body = re.split(r" (?:TEMPO|BECMG|NOSIG|RMK)\b", raw)[0]
    mm = re.search(r" (\d{4})(?:NDV)? ", body + " ")
    if mm:
        v = float(mm.group(1))
        return 10000.0 if v == 9999 else v
    v = rep.get("visib")
    if isinstance(v, (int, float)):
        return float(v) * SM_M
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip().rstrip("+").replace("M", "").replace("P", "")
    try:
        total = 0.0
        for part in s.split():
            if "/" in part:
                a, b = part.split("/")
                total += float(a) / float(b)
            else:
                total += float(part)
        return total * SM_M
    except (ValueError, ZeroDivisionError):
        return None


def ceiling_m(rep):
    """Ceiling above the aerodrome in metres from the raw METAR; NO_CEILING_M for none, None when unresolved."""
    raw = rep.get("raw") or ""
    body = re.split(r" (?:TEMPO|BECMG|NOSIG|RMK)\b", raw)[0].split()
    layers = [CLOUD_RE.match(t) for t in body]
    layers = [(m.group(1), m.group(2)) for m in layers if m]
    cig = [(a, h) for a, h in layers if a in ("BKN", "OVC", "VV")]
    if any(h == "///" for _, h in cig):
        return None
    if cig:
        return round(min(int(h) for _, h in cig) * 100 * FT_M, 1)
    if layers or NO_CLOUD.intersection(body):
        return NO_CEILING_M
    return None


def thunder(rep):
    """What one report says about thunder: {"known", "ts", "strong", "cb"}.

    Only the report's body counts: the text before RMK and before any trend group (TEMPO, BECMG, NOSIG, PROBnn, FM),
    after the station and time groups. known is False when the remarks say TSNO (the station's thunderstorm sensor is
    off). cb (cumulonimbus cloud, or CB or lightning in the remarks) is kept for the record, never scored."""
    raw = rep.get("raw") or ""
    rmk = raw.split(" RMK ", 1)[1] if " RMK " in raw else ""
    body = re.split(r" (?:RMK|TEMPO|BECMG|NOSIG|PROB\d\d|FM\d{6}|INTER)\b", raw)[0].split()
    k = next((i for i, t in enumerate(body) if re.match(r"^\d{6}Z$", t)), 1)
    wx = body[k + 1:]
    ts_tokens = [t for t in wx if TS_WX.match(t) or TS_RE.match(t)]
    w = metar.wind(rep)
    gust = [x for x in (w["kt"], w["gust"]) if x is not None]
    strong = bool(ts_tokens) and (any(t.startswith("+") for t in ts_tokens)
                                  or any("GR" in t for t in ts_tokens if not t.startswith("RE"))
                                  or (bool(gust) and max(gust) * 1.852 >= TS_STRONG_GUST_KMH))
    cb = bool(re.search(r"\d{3}CB\b", " ".join(wx))) or bool(re.search(r"\bCB\b|LTG", rmk))
    return {"known": "TSNO" not in rmk.split(), "ts": bool(ts_tokens), "strong": strong, "cb": cb}


def resolve_tstorm(level, steps, reports):
    """(outcome 1/0/None, steps seen, reports with thunder, why) for the thunderstorm hazard: any report in the window
    with a thunderstorm (the strong kind for red) is a yes; "not observed" needs a report within NEAR_MIN of at least
    MIN_COVERAGE of the steps. A missing report is never a no."""
    if not steps:
        return None, 0, 0, "window shorter than the persistence rule"
    if not reports:
        return None, 0, 0, "no reports from the station"
    w0, w1 = steps[0], _t(steps[0].strftime("%Y-%m-%d") + "T00:00") + timedelta(days=1)
    inside = []
    for r in reports:
        th = thunder(r)
        if th["known"]:
            inside.append((_t(r["obs_time"]), th))
    hits = [x for t, x in inside if w0 <= t < w1 and (x["strong"] if level == "red" else x["ts"])]
    seen = sum(1 for s in steps if any(abs((t - s).total_seconds()) <= NEAR_MIN * 60 for t, _ in inside))
    if hits:
        return 1, seen, len(hits), None
    if seen < MIN_COVERAGE * len(steps):
        return None, seen, 0, "too few reports in the window"
    return 0, seen, 0, None


def value(hazard, rep):
    if hazard == "ceiling":
        return ceiling_m(rep)
    if hazard == "wind":
        got = metar.wind(rep)
        w = [x for x in (got["kt"], got["gust"]) if x is not None]
        return max(w) * 1.852 if w else None
    if hazard == "vis":
        return visib_m(rep)
    t = rep.get("temp_c")
    return float(t) if isinstance(t, (int, float)) else None


def steps_for(day, start_iso):
    d0 = _t(day + "T00:00")
    start = _t(start_iso) if start_iso else d0
    return [d0 + timedelta(hours=h) for h in range(0, 24, STEP_H) if d0 + timedelta(hours=h) >= start]


def carried_steps(day, n):
    """The first `n` model steps of the next UTC day: the steps that can finish a run begun on `day`."""
    d1 = _t(day + "T00:00") + timedelta(days=1)
    return [d1 + timedelta(hours=k * STEP_H) for k in range(max(0, n))]


def nearest(reports, at, hazard):
    best, gap = None, None
    for r in reports:
        if value(hazard, r) is None:
            continue
        g = abs((_t(r["obs_time"]) - at).total_seconds())
        if g <= NEAR_MIN * 60 and (gap is None or g < gap):
            best, gap = r, g
    return best


def resolve_level(hz, threshold, steps, reports, carried=()):
    """(outcome 1/0/None, steps seen, extreme value, why). `carried` are the steps just after the window that can
    finish a run begun inside it (carried_steps), never start one; steps seen and the extreme are the window's own."""
    own = len(steps)
    vals = []
    for s in list(steps) + list(carried):
        r = nearest(reports, s, hz["id"])
        vals.append(value(hz["id"], r) if r else None)
    seen = [v for v in vals[:own] if v is not None]
    ext = None
    if seen:
        ext = round(min(seen) if hz["dir"] == "below" else max(seen), 1)
    flags = [None if v is None else bool(forecast.hit(v, threshold, hz["dir"])) for v in vals]
    run = best = 0
    for i, f in enumerate(flags):
        run = run + 1 if f and (run or i < own) else 0
        best = max(best, run)
    need = hz.get("min_steps", 1)
    if best >= need:
        return 1, len(seen), ext, None
    if own == 0 or len(flags) < need:
        return None, len(seen), ext, "window shorter than the persistence rule"
    if not reports:
        return None, 0, None, "no reports from the station"
    if len(seen) < MIN_COVERAGE * own:
        return None, len(seen), ext, "too few reports in the window"
    for i, f in enumerate(flags):
        if f and ((i > 0 and flags[i - 1] is None) or (i + 1 < len(flags) and flags[i + 1] is None)):
            return None, len(seen), ext, "a hit sits next to a missing report"
    return 0, len(seen), ext, None


def load_jsonl(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _append(path, rows):
    if rows:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n")


def observe(hazards, zone, day, steps, obs_base, carry=False, tests=None):
    """One observation line for a point, UTC day, window start and run rule (shared by every forecast with that
    window and rule). With `carry`, a run begun in the window may finish on the next day's first steps. `tests` gives
    the test level of each hazard that has one (default: forecast.TESTS)."""
    d0 = _t(day + "T00:00")
    reps = metar.load_range(obs_base, [(d0 + timedelta(days=k)).strftime("%Y-%m-%d") for k in (-1, 0, 1)])
    reports = reps.get(zone.get("icao"), [])
    obs = {}
    for hid in SCORED:
        hz = hazards.get(hid)
        if not hz:
            continue
        obs[hid] = {}
        if hid == "tstorm":
            seen = n = 0
            for lvl in ("amber", "red"):
                o, seen, k, why = resolve_tstorm(lvl, steps, reports)
                obs[hid][lvl] = {"outcome": o, "threshold": None, "criterion": TS_CRITERION[lvl], "why": why}
                n = k if lvl == "amber" else n
            obs[hid]["steps_seen"], obs[hid]["extreme"], obs[hid]["thunder_reports"] = seen, None, n
            continue
        seen = ext = None
        for lvl in ("amber", "red"):
            more = carried_steps(day, hz.get("min_steps", 1) - 1) if carry else ()
            o, seen, ext, why = resolve_level(hz, hz[lvl], steps, reports, more)
            obs[hid][lvl] = {"outcome": o, "threshold": hz[lvl], "why": why}
        obs[hid]["steps_seen"], obs[hid]["extreme"] = seen, ext
    row = {"method": METHOD, "zone": zone["id"], "icao": zone.get("icao"), "day": day,
           "start": steps[0].strftime("%Y-%m-%dT%H:%MZ") if steps else None, "steps": len(steps),
           "reports": len(reports), "obs": obs, "tests": {}}
    for hid, level in (TEST_LEVELS if tests is None else tests).items():
        hz = hazards[hid]
        more = carried_steps(day, hz.get("min_steps", 1) - 1) if carry else ()
        o, _, _, why = resolve_level(hz, level, steps, reports, more)
        row["tests"][hid] = {"outcome": o, "threshold": level, "why": why}
    if carry:
        row["carry"] = True
    return row


def _key(r):
    """What joins a forecast line to its observation line: point, UTC day, window start and run rule."""
    return (r["zone"], r["day"], r["start"], bool(r.get("carry")))


def resolve(forecast_dir, obs_base, verify_dir, now=None):
    """Append observations (observed.jsonl) and forecast probabilities (pairs.jsonl) for days that have ended.

    observed.jsonl: one line per point, UTC day, window start and run rule (`carry`). pairs.jsonl: one line per
    forecast, point and day, holding the amber and red probabilities of the scored hazards and the window start and
    run rule that join it to its observation. Lines already stored are never rewritten; each run adds only what is
    new.
    """
    now = now or datetime.now(timezone.utc)
    vdir = Path(verify_dir)
    have_obs = {_key(r) for r in load_jsonl(vdir / "observed.jsonl")}
    have_pair = {(r["forecast"], r["zone"], r["day"]) for r in load_jsonl(vdir / "pairs.jsonl")}
    new_obs, new_pairs = [], []
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for f in sorted(Path(forecast_dir).glob("*.forecast.gen-*.json.gz")):
        name = f.name
        m = NAME_RE.match(name)
        doc = json.loads(gzip.decompress(f.read_bytes()).decode("utf-8"))
        # The observation line is shared by every forecast with that point, day and window start, and is written
        # once, from the first file that reaches it. A file built before a scored hazard existed does not list it,
        # so the hazard's definition comes from forecast.HAZARDS; a hazard the file does list keeps the file's own.
        hazards = {**SCORED_DEFS, **{h["id"]: h for h in doc.get("hazards", [])}}
        tests = {**TEST_LEVELS, **{t["hazard"]: t["level"] for t in doc.get("tests") or []}}
        gen = doc["generated_at"]
        ceiling_method = (doc.get("ceiling") or {}).get("method")
        carry = bool(doc.get("carry_across_00z"))   # the run rule this file was scored by
        for z in doc.get("zones", []):
            for d in z.get("days", []):
                day = d["day"]
                if (name, z["id"], day) in have_pair or now < _t(day + "T00:00") + timedelta(hours=24 + GRACE_H):
                    continue
                steps = steps_for(day, d.get("from"))
                start = steps[0].strftime("%Y-%m-%dT%H:%MZ") if steps else None
                if (z["id"], day, start, carry) not in have_obs:
                    row = observe(hazards, z, day, steps, obs_base, carry, tests)
                    row["resolved_at"] = stamp
                    new_obs.append(row)
                    have_obs.add((z["id"], day, start, carry))
                p = {}
                for hid in SCORED:
                    fc = (d.get("hazards") or {}).get(hid)
                    if fc:
                        p[hid] = [fc.get("p_amber"), fc.get("p_red"), fc.get("members")]
                # [probability, members, level] at the test thresholds; a file built before them has none.
                t = {hid: [v.get("p"), v.get("members"), tests[hid]] for hid, v in (d.get("tests") or {}).items()}
                new_pairs.append({"forecast": name, "run": m.group(1) if m else None, "generated_at": gen,
                                  "zone": z["id"], "day": day, "start": start,
                                  "lead_days": (_t(day + "T00:00").date() - _t(gen).date()).days, "p": p,
                                  "ceiling_method": ceiling_method, **({"carry": True} if carry else {}),
                                  **({"t": t} if t else {})})
                have_pair.add((name, z["id"], day))
    _append(vdir / "observed.jsonl", new_obs)
    _append(vdir / "pairs.jsonl", new_pairs)
    return new_obs, new_pairs


def joined(verify_dir):
    """Rows of (forecast, point, day, hazard, level, p, outcome) built from the two stores."""
    vdir = Path(verify_dir)
    return join_rows(load_jsonl(vdir / "observed.jsonl"), load_jsonl(vdir / "pairs.jsonl"))


def join_rows(observed, pairs, hazards=None):
    """`joined` for lines already read, for every hazard or only the ones named."""
    obs = {_key(r): r for r in observed}
    rows = []
    for pr in pairs:
        o = obs.get(_key(pr))
        for hid, vals in pr["p"].items():
            if hazards and hid not in hazards:
                continue
            for lvl, p in (("amber", vals[0]), ("red", vals[1])):
                ob = ((o or {}).get("obs") or {}).get(hid, {}).get(lvl) or {}
                rows.append({"forecast": pr["forecast"], "run": pr.get("run"), "generated_at": pr["generated_at"],
                             "zone": pr["zone"], "day": pr["day"], "lead_days": pr["lead_days"], "hazard": hid,
                             "level": lvl, "p": p, "outcome": ob.get("outcome") if o else None,
                             "why": ob.get("why") if o else "no observation line",
                             "threshold": ob.get("threshold"), "criterion": ob.get("criterion"),
                             "unit": UNITS.get(hid),
                             "ceiling_method": pr.get("ceiling_method"), "carry": bool(pr.get("carry"))})
    return rows


def join_tests(observed, pairs):
    """Rows like join_rows' for the test thresholds, level "test". A forecast made for another level than the one the
    observation used is left unresolved."""
    obs = {_key(r): r for r in observed if r.get("tests")}
    rows = []
    for pr in pairs:
        for hid, (p, _, level) in (pr.get("t") or {}).items():
            ob = ((obs.get(_key(pr)) or {}).get("tests") or {}).get(hid) or {}
            same = ob.get("threshold") == level
            rows.append({"forecast": pr["forecast"], "run": pr.get("run"), "generated_at": pr["generated_at"],
                         "zone": pr["zone"], "day": pr["day"], "lead_days": pr["lead_days"], "hazard": hid, "level": "test",
                         "p": p, "outcome": ob.get("outcome") if same else None,
                         "why": ob.get("why") if same else "observed at another test level" if ob else "no observation line",
                         "threshold": level, "unit": UNITS.get(hid)})
    return rows


def _bands(rows):
    """Reliability in the ICD 203 bands, with the stations and station-days each band's forecasts come from."""
    rel = []
    for lo, hi, term in BINS:
        b = [r for r in rows if lo <= r["p"] < hi]
        if b:
            rel.append({"band": term, "n": len(b), "mean_p": round(sum(r["p"] for r in b) / len(b), 3),
                        "observed": round(sum(r["outcome"] for r in b) / len(b), 3),
                        "events": sum(r["outcome"] for r in b), "stations": len({r["zone"] for r in b}),
                        "station_days": _station_days(b)})
    return rel


def _station_days(rows):
    return len({(r["zone"], r["day"]) for r in rows})


def _skills(rows):
    """(Brier score, skill against the pooled observed frequency, skill against each station's own).

    The station rates come from the sample being scored, so the second is a hard reference: it can only be matched by
    knowing which stations see the event."""
    n = len(rows)
    if not n:
        return None, None, None
    brier = sum((r["p"] - r["outcome"]) ** 2 for r in rows) / n
    base = sum(r["outcome"] for r in rows) / n
    clim = base * (1 - base)
    zn, ze = {}, {}
    for r in rows:
        zn[r["zone"]] = zn.get(r["zone"], 0) + 1
        ze[r["zone"]] = ze.get(r["zone"], 0) + r["outcome"]
    zclim = sum(ze[z] * (1 - ze[z] / zn[z]) for z in zn) / n
    return brier, (1 - brier / clim) if clim else None, (1 - brier / zclim) if zclim else None


def skill_interval(rows, draws=INTERVAL_DRAWS, seed=INTERVAL_SEED):
    """The 95% interval of both skills when whole UTC days are resampled with replacement. None under two days."""
    zones = sorted({r["zone"] for r in rows})
    col = {z: i for i, z in enumerate(zones)}
    days = {}
    for r in rows:
        d = days.setdefault(r["day"], [0.0, {}])
        d[0] += (r["p"] - r["outcome"]) ** 2
        c = d[1].setdefault(col[r["zone"]], [0, 0])
        c[0] += 1
        c[1] += r["outcome"]
    if len(days) < 2:
        return None
    packed = [(se, [(z, n, e) for z, (n, e) in cells.items()]) for _, (se, cells) in sorted(days.items())]
    rng = random.Random(seed)
    pooled, own = [], []
    for _ in range(draws):
        zn, ze, se = [0] * len(zones), [0] * len(zones), 0.0
        for err, cells in rng.choices(packed, k=len(packed)):
            se += err
            for z, n, e in cells:
                zn[z] += n
                ze[z] += e
        n, ev = sum(zn), sum(ze)
        clim = ev * (1 - ev / n)
        zclim = sum(e * (1 - e / k) for k, e in zip(zn, ze) if k)
        if clim > 0:
            pooled.append(1 - se / clim)
        if zclim > 0:
            own.append(1 - se / zclim)

    def ends(vals):
        if len(vals) < draws / 2:      # most draws held no event, so the ends would say nothing
            return None
        vals.sort()
        tail = (1 - INTERVAL_LEVEL) / 2
        return [round(vals[int(tail * len(vals))], 3), round(vals[min(len(vals) - 1, int((1 - tail) * len(vals)))], 3)]
    return {"level": INTERVAL_LEVEL, "method": "whole UTC days resampled with replacement", "days": len(packed),
            "draws": draws, "skill_vs_sample_climatology": ends(pooled), "skill_vs_station_base_rates": ends(own)}


def without_top_station(rows):
    """The same scores without the station that holds the most observed events, so a reader can see how far one station
    decides the row. None when no event was observed."""
    ev = {}
    for r in rows:
        ev[r["zone"]] = ev.get(r["zone"], 0) + r["outcome"]
    if not any(ev.values()):
        return None
    top = max(sorted(ev), key=lambda z: ev[z])
    rest = [r for r in rows if r["zone"] != top]
    _, bss, bss_z = _skills(rest)
    return {"station_left_out": top, "its_events": ev[top], "n": len(rest), "events": sum(ev.values()) - ev[top],
            "station_days": _station_days(rest),
            "brier_skill_vs_sample_climatology": None if bss is None else round(bss, 3),
            "brier_skill_vs_station_base_rates": None if bss_z is None else round(bss_z, 3),
            "reliability": _bands(rest)}


def _cell(rows):
    n = len(rows)
    ev = sum(r["outcome"] for r in rows)
    brier, bss, bss_z = _skills(rows)
    base = ev / n if n else None
    pts_ev = len({r["zone"] for r in rows if r["outcome"]})
    readable = n >= READ_MIN_N and ev >= READ_MIN_EVENTS and pts_ev >= READ_MIN_POINTS
    out = {"n": n, "events": ev, "points": len({r["zone"] for r in rows}),
           "points_with_events": pts_ev, "station_days": _station_days(rows),
           "station_days_with_events": _station_days([r for r in rows if r["outcome"]]),
           "brier": None if brier is None else round(brier, 4),
           "base_rate": None if base is None else round(base, 4),
           "brier_skill_vs_sample_climatology": None if bss is None else round(bss, 3),
           "brier_skill_vs_station_base_rates": None if bss_z is None else round(bss_z, 3),
           "readable": readable,
           "note": None if readable else (f"too few to read (needs {READ_MIN_N} forecasts and {READ_MIN_EVENTS} "
                                          f"observed events at {READ_MIN_POINTS} or more points; has {n}, {ev} "
                                          f"and {pts_ev})"),
           "reliability": _bands(rows)}
    if readable:
        out["interval"] = skill_interval(rows)
        out["without_top_station"] = without_top_station(rows)
    return out


def one_per_run(rows):
    """The latest build's row for each model run, point, day, hazard and level."""
    latest = {}
    for r in rows:
        k = (r.get("run") or r["forecast"], r["zone"], r["day"], r["hazard"], r["level"])
        if k not in latest or r["generated_at"] > latest[k]["generated_at"]:
            latest[k] = r
    return list(latest.values())


def _resolved(rows):
    return [r for r in rows if r["outcome"] in (0, 1) and isinstance(r.get("p"), (int, float))]


def _score_cells(rows, hid, lvl):
    """The cells of one hazard and level: every lead day together, then each lead day."""
    sub = [r for r in rows if r["hazard"] == hid and r["level"] == lvl]
    if not sub:
        return [{"hazard": hid, "level": lvl, "lead_days": "all", **_cell([])}]
    # Thunderstorms resolve on what the report says, not on a measured value: the criterion names it.
    crit = {"criterion": sub[0]["criterion"]} if sub[0].get("criterion") else {}
    head = {"threshold": sub[0].get("threshold"), "unit": sub[0].get("unit"), **crit}
    return [{"hazard": hid, "level": lvl, "lead_days": "all", **head, **_cell(sub)}] + [
        {"hazard": hid, "level": lvl, "lead_days": lead, **head, **_cell([r for r in sub if r["lead_days"] == lead])}
        for lead in sorted({r["lead_days"] for r in sub})]


def score_tests(rows):
    """The test thresholds' cells, apart from the hazards' scores and counts. A level no forecast has been resolved
    for keeps its threshold, so the page can name it."""
    ok = _resolved(one_per_run(rows))
    return [{"threshold": t["level"], "unit": t["unit"], **c} for t in forecast.TESTS
            for c in _score_cells(ok, t["hazard"], "test")]


def score(rows, now=None, tests=()):
    """`tests` are join_tests' rows; they are scored under their own key and change no other figure."""
    now = now or datetime.now(timezone.utc)
    use = one_per_run(rows)
    old_ceiling = [r for r in use if r["hazard"] == "ceiling" and r.get("ceiling_method") != CEILING_METHOD]
    use = [r for r in use if not (r["hazard"] == "ceiling" and r.get("ceiling_method") != CEILING_METHOD)]
    ok = _resolved(use)
    unresolved = {}
    for r in use:
        if r["outcome"] not in (0, 1):
            k = (r["hazard"], r.get("why") or "unresolved")
            unresolved[k] = unresolved.get(k, 0) + 1
    cells = [c for hid in SCORED for lvl in ("amber", "red") for c in _score_cells(ok, hid, lvl)]
    days = sorted({r["day"] for r in use})
    return {
        "program": "vis", "method": METHOD, "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "first_day": days[0] if days else None, "last_day": days[-1] if days else None,
        "forecasts_counted": len(use), "resolved": len(ok), "unresolved": len(use) - len(ok),
        "unresolved_by_reason": [{"hazard": h, "why": w, "n": n} for (h, w), n in sorted(unresolved.items())],
        "set_aside": [{"hazard": "ceiling", "n": len({(r.get("run") or r["forecast"], r["zone"], r["day"])
                                                  for r in old_ceiling}),
                       "why": "built from the GEFS cloud-ceiling field, before the trial read RH at the lowest "
                              "model levels"}] if old_ceiling else [],
        "rules": {
            "one_forecast_per_model_run": True,
            "readable_when": (f"at least {READ_MIN_N} forecasts and {READ_MIN_EVENTS} observed events, at "
                              f"{READ_MIN_POINTS} or more points"),
            "steps": f"{STEP_H}-hourly model steps, nearest report within {NEAR_MIN} min",
            "station_day": "one station on one UTC day; its forecasts from several runs count once",
            "interval": (f"{INTERVAL_LEVEL:.0%}, from {INTERVAL_DRAWS:,} draws of whole UTC days with replacement; "
                         "runs of similar days make the true interval wider"),
            "without_top_station": "the same scores without the station that holds the most observed events",
            "not_observed_needs": f"{int(MIN_COVERAGE * 100)}% of steps with a report",
            "thresholds": "indicative (JP 3-59 gives no numeric limits); not for flight planning",
            "thunderstorms": ("observed when any report from the window's first 3-hourly step to the end of the UTC "
                              "day has TS in present weather (TS, -TSRA, +TSRA, TSGR ...), VCTS or RETS; CB cloud, "
                              "lightning remarks and TEMPO or BECMG groups do not count; red needs +TS, hail with "
                              "thunder or a gust >= 65 km/h with it; a missing report is never a no"),
        },
        "observations": "METARs from the NOAA Aviation Weather Center (aviationweather.gov), US public domain",
        "scores": cells,
        "tests": score_tests(tests),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve")
    r.add_argument("--forecasts", required=True)
    r.add_argument("--metar", default=str(ROOT / "history" / "metar"))
    r.add_argument("--dir", default=str(ROOT / "history" / "verify"))
    s = sub.add_parser("score")
    s.add_argument("--dir", default=str(ROOT / "history" / "verify"))
    s.add_argument("--out", default=str(ROOT / "out" / "verification.json"))
    a = ap.parse_args(argv)
    if a.cmd == "resolve":
        obs, pairs = resolve(a.forecasts, a.metar, a.dir)
        print(f"verify: {len(obs)} new observation lines, {len(pairs)} new forecast lines")
    else:
        observed, pairs = (load_jsonl(Path(a.dir) / f) for f in ("observed.jsonl", "pairs.jsonl"))
        doc = score(join_rows(observed, pairs), tests=join_tests(observed, pairs))
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"verify: scored {doc['resolved']} of {doc['forecasts_counted']} forecasts ({doc['first_day']} "
              f"to {doc['last_day']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
