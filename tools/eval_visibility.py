"""The evaluation page for the low-visibility forecast (visibility at or below 1,000 m), from the public stores.

    python tools/eval_visibility.py            # recompute the figures, print the table, and stop if they differ
    python tools/eval_visibility.py --write    # also write results.json and site/visibility-evaluation.html

The page covers a fixed sample: the first PAIRS lines of history/verify/pairs.jsonl and the first OBSERVED lines of
history/verify/observed.jsonl. Both stores are append-only, so those lines stay the same and the page's figures can be
rebuilt at any later date. results.json keeps the SHA-256 of the lines read. Every figure on the page, in the tables
and in the sentences, comes from results.json. Standard library only."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_site  # noqa: E402
import verify  # noqa: E402

PAIRS, OBSERVED = 36828, 6045
HAZARD, LEVEL, LIMIT_M = "vis", "red", 1000
WARN = 0.45     # the chance at which Vis's colour rule makes the red threshold Red (tools/forecast.py)
RESULTS = ROOT / "research" / "visibility-evaluation" / "results.json"
PAGE = ROOT / "site" / "visibility-evaluation.html"
URL = "https://vis.theintelligence.company/visibility-evaluation"
REPO = "https://github.com/metacog-osint/vis"


def first_lines(path: Path, n: int) -> tuple[list[dict], str]:
    lines = path.read_text(encoding="utf-8").splitlines()[:n]
    if len(lines) < n:
        raise SystemExit(f"{path} holds {len(lines)} lines and the evaluation reads {n}")
    return [json.loads(x) for x in lines], hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def tally(rows: list[dict]) -> dict:
    return {"forecasts": len(rows), "station_days": len({(r["zone"], r["day"]) for r in rows})}


def band_intervals(rows: list[dict]) -> dict:
    """For each band, the 95% interval of the observed frequency when whole UTC days are redrawn with replacement."""
    days: dict[str, dict] = {}
    for r in rows:
        band = next(t for lo, hi, t in verify.BINS if lo <= r["p"] < hi)
        c = days.setdefault(r["day"], {}).setdefault(band, [0, 0])
        c[0] += 1
        c[1] += r["outcome"]
    packed = [days[d] for d in sorted(days)]
    rng = random.Random(verify.INTERVAL_SEED)
    got: dict[str, list] = {}
    for _ in range(verify.INTERVAL_DRAWS):
        tot: dict[str, list] = {}
        for cells in rng.choices(packed, k=len(packed)):
            for band, (n, e) in cells.items():
                t = tot.setdefault(band, [0, 0])
                t[0] += n
                t[1] += e
        for band, (n, e) in tot.items():
            got.setdefault(band, []).append(e / n)
    out = {}
    for band, vals in got.items():
        vals.sort()
        out[band] = [round(vals[int(0.025 * len(vals))], 3), round(vals[min(len(vals) - 1, int(0.975 * len(vals)))], 3)]
    return out


def compute(verify_dir: Path = ROOT / "history" / "verify") -> dict:
    pairs, h_pairs = first_lines(verify_dir / "pairs.jsonl", PAIRS)
    observed, h_obs = first_lines(verify_dir / "observed.jsonl", OBSERVED)
    stored = [r for r in verify.join_rows(observed, pairs, {HAZARD}) if r["level"] == LEVEL]
    use = verify.one_per_run(stored)
    ok = [r for r in use if r["outcome"] in (0, 1) and isinstance(r["p"], (int, float))]
    events = [r for r in ok if r["outcome"]]
    warned = [r for r in ok if r["p"] >= WARN]
    cell = verify._cell(ok)
    iv = band_intervals(ok)
    for b in cell["reliability"]:
        b["observed_interval"] = iv[b["band"]]
    stations, rest = [], []
    for z in sorted({r["zone"] for r in ok}):
        mine = [r for r in ok if r["zone"] == z]
        ev, wa = [r for r in mine if r["outcome"]], [r for r in mine if r["p"] >= WARN]
        if not ev and not wa:
            rest += mine
            continue
        stations.append({"station": build_site.station_name(z), **tally(mine),
                         "forecasts_stored": sum(1 for r in use if r["zone"] == z),
                         "mean_p": round(sum(r["p"] for r in mine) / len(mine), 3),
                         "observed": round(len(ev) / len(mine), 3), "events": len(ev),
                         "event_station_days": tally(ev)["station_days"], "warnings": len(wa),
                         "warning_station_days": tally(wa)["station_days"], "hits": sum(r["outcome"] for r in wa)})
    stations.sort(key=lambda s: (-s["events"], s["station"]))
    days = sorted({r["day"] for r in ok})
    return {
        "schema": "vis-evaluation/1", "hazard": HAZARD, "level": LEVEL, "threshold_m": LIMIT_M, "warning_at": WARN,
        "first_day": days[0], "last_day": days[-1], "days": len(days),
        "source": {"pairs_lines": PAIRS, "pairs_sha256": h_pairs, "observed_lines": OBSERVED, "observed_sha256": h_obs},
        "points": len({r["zone"] for r in use}), "stations": len({r["zone"] for r in ok}),
        "stored": len(stored), "one_per_run": len(use), "resolved": tally(ok), "events": tally(events),
        "warnings": tally(warned), "hits": tally([r for r in warned if r["outcome"]]),
        "false_alarms": tally([r for r in warned if not r["outcome"]]),
        "misses": tally([r for r in events if r["p"] < WARN]),
        "misses_under_5_percent": tally([r for r in events if r["p"] < 0.05]),
        "by_rule": [rule_split("inside the UTC day", [r for r in ok if not r["carry"]]),
                    rule_split("may finish at 00 UTC", [r for r in ok if r["carry"]])],
        "score": cell, "by_station": stations,
        "other_stations": {"stations": len({r["zone"] for r in rest}), **tally(rest),
                           "highest_p": max((r["p"] for r in rest), default=None)},
    }


def rule_split(name: str, rows: list[dict]) -> dict:
    """The forecasts scored under one version of the two-step rule (it changed on 9 December 2026)."""
    warned = [r for r in rows if r["p"] >= WARN]
    return {"rule": name, **tally(rows), "events": sum(r["outcome"] for r in rows),
            "skill": round(verify._skills(rows)[1], 3), "warnings": len(warned), "hits": sum(r["outcome"] for r in warned)}


def pc(v: float) -> str:
    return f"{v * 100:.1f}%"


def result_rows(res: dict) -> list[list[str]]:
    out = []
    for b, (lo, hi, _) in ((b, next(x for x in verify.BINS if x[2] == b["band"])) for b in res["score"]["reliability"]):
        rng = f"{lo * 100:.0f} to {min(hi, 1) * 100:.0f}%"
        out.append([b["band"], rng, pc(b["mean_p"]), pc(b["observed"]),
                    f'{pc(b["observed_interval"][0])} to {pc(b["observed_interval"][1])}',
                    f'{b["n"]:,}', f'{b["events"]:,}', f'{b["stations"]:,}', f'{b["station_days"]:,}'])
    return out


RESULT_HEAD = ["Likelihood band", "Chance given", "Average chance", "Observed", "95% interval", "Forecasts", "Events",
               "Stations", "Station-days"]
STATION_HEAD = ["Station", "Forecasts", "Station-days", "Average chance", "Observed", "Event station-days",
                "Forecasts of 45% or more", "Of those, hits"]


def station_rows(res: dict) -> list[list[str]]:
    return [[s["station"], f'{s["forecasts"]:,}', str(s["station_days"]), pc(s["mean_p"]), pc(s["observed"]),
             str(s["event_station_days"]), f'{s["warnings"]:,}', f'{s["hits"]:,}'] for s in res["by_station"]]


def table(head: list[str], rows: list[list[str]], label: str) -> str:
    return (f'<div class="table-wrap" tabindex="0" role="region" aria-label="{escape(label)}, scrolls sideways">'
            f'<table class="skill"><caption>{escape(label)}</caption><thead><tr>'
            + "".join(f'<th scope="col">{escape(h)}</th>' for h in head) + "</tr></thead><tbody>"
            + "".join(f'<tr><th scope="row">{escape(r[0])}</th>' + "".join(f"<td>{escape(c)}</td>" for c in r[1:]) + "</tr>"
                      for r in rows) + "</tbody></table></div>")


def commit(sha: str, text: str) -> str:
    return f'<a href="{REPO}/commit/{sha}" rel="noopener">{text}</a>'


def page(res: dict) -> str:
    s, day, sgn, rng = res["score"], build_site._day, build_site._sgn, build_site._range
    band = {b["band"]: b for b in s["reliability"]}
    vl, ac = band["Very likely"], band["Almost certain"]
    by = {x["station"]: x for x in res["by_station"]}
    never = [x for x in res["by_station"] if x["events"] and not x["warnings"]]
    iv, w = s["interval"], s["without_top_station"]
    old, new = res["by_rule"]
    span = f'{day(res["first_day"])} to {day(res["last_day"])}'
    title = "Evaluation of the low-visibility forecast"
    desc = (f"When Vis gave an 80 to 95% chance of visibility at or below 1,000 m, it followed {vl['observed']:.0%} of the time. "
            "This page gives the counts, the misses and what changed.")
    chart = build_site.reliability_svg({"hazard": HAZARD, "level": LEVEL, "reliability": s["reliability"],
                                        "without_top_station": w})
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title} · Vis</title>
  <meta name="description" content="{escape(desc)}">
  <link rel="canonical" href="{URL}">
  <meta property="og:type" content="article">
  <meta property="og:site_name" content="The Intelligence Company">
  <meta property="og:title" content="{title}">
  <meta property="og:description" content="{escape(desc)}">
  <meta property="og:url" content="{URL}">
  <meta property="og:image" content="https://vis.theintelligence.company/og-card.png?v=9c8552d2fc">
  <meta name="twitter:card" content="summary_large_image">
  <link rel="stylesheet" href="tic-nav.css">
  <link rel="stylesheet" href="style.css">
  <link rel="stylesheet" href="eval.css">
</head>
<body>
  <!-- Written by tools/eval_visibility.py from research/visibility-evaluation/results.json. Edit that script. -->
  <a class="skip" href="#main">Skip to content</a>
  <main id="main" class="wrap eval">
    <p class="eval-back"><a href="./">Vis: weather and moonlight forecasts</a></p>
    <h1>{title}</h1>
    <p class="eval-lede">Vis’s forecast of visibility at or below 1,000 m is not reliable yet. When it gave a chance of 80 to 95%,
      low visibility followed {pc(vl["observed"])} of the time. That figure rests on {vl["n"]} forecasts, which cover {vl["stations"]} stations and
      {vl["station_days"]} station-days. The sample runs from {span}.</p>

    <h2>Question</h2>
    <p>When Vis gives a chance that visibility at an airfield will be 1,000 m or less at two consecutive 3-hourly steps, how
      often does that happen?</p>

    <h2>Rule</h2>
    <p>Each of the 31 members of NOAA’s Global Ensemble Forecast System (GEFS) gives a visibility every 3 hours. A member
      counts when its visibility is at or below 1,000 m on two consecutive steps in a UTC day. Since 9 December 2026 the
      second step may be 00 UTC on the next day. The chance is the share of members that count. Vis’s colour rule turns Red when the chance of this threshold reaches 45%.</p>

    <h2>Data</h2>
    <p>Vis stored {res["stored"]:,} forecasts for {res["points"]} points, from zero to six days ahead. The members come through
      <a href="https://open-meteo.com/" rel="noopener">Open-Meteo</a> (CC BY 4.0). This page uses the latest forecast from each model run,
      which leaves {res["one_per_run"]:,}. The airfields’ own reports (METARs, from NOAA’s Aviation Weather Center) could settle
      {res["resolved"]["forecasts"]:,} of them at {res["stations"]} stations. Those forecasts cover {res["resolved"]["station_days"]} station-days, and
      {res["events"]["station_days"]} of those station-days had low visibility.</p>

    <h2>Definitions</h2>
    <dl class="eval-defs">
      <dt>Event</dt><dd>The station reported visibility at or below 1,000 m at two consecutive 3-hourly steps. Each step takes the
        nearest report within 60 minutes.</dd>
      <dt>Hit</dt><dd>Vis gave a chance of 45% or more, and the event followed.</dd>
      <dt>False alarm</dt><dd>Vis gave a chance of 45% or more, and the event did not follow.</dd>
      <dt>Miss</dt><dd>The event followed a chance below 45%.</dd>
      <dt>Station-day</dt><dd>One station on one UTC day. Several forecasts for it usually share one outcome, so this count shows
        better than the number of forecasts how much evidence there is. A forecast made during the day covers only the hours
        left, so its outcome can differ.</dd>
    </dl>

    <h2>Results</h2>
    {table(RESULT_HEAD, result_rows(res), "Forecast chance against what the stations reported")}
    <p>The 95% interval comes from {verify.INTERVAL_DRAWS:,} redraws of whole UTC days with replacement.</p>
    <figure class="eval-fig">{chart}
      <figcaption>Each dot is one likelihood band. The dashed line is where the forecast chance and the observed frequency
        match. The hollow diamonds leave out {escape(build_site.station_name(w["station_left_out"]))}, which had {w["its_events"]} of the {s["events"]} events.</figcaption></figure>
    <ul>
      <li>Vis gave a chance of 45% or more in {res["warnings"]["forecasts"]} forecasts. {res["hits"]["forecasts"]} were hits and {res["false_alarms"]["forecasts"]} were false alarms.</li>
      <li>An event followed {res["events"]["forecasts"]} forecasts. In {res["misses"]["forecasts"]} of them the chance was below 45%, which makes them misses. In
        {res["misses_under_5_percent"]["forecasts"]} of those, on {res["misses_under_5_percent"]["station_days"]} station-days, the chance was below 5%.</li>
      <li>The Brier skill score is {sgn(s["brier_skill_vs_sample_climatology"])}, where 0 matches a forecast that always gives the average rate
        ({pc(s["base_rate"])}). Its 95% interval runs from {rng(iv["skill_vs_sample_climatology"])}. The sample therefore cannot settle whether the
        forecast as a whole is worse than the average rate.</li>
      <li>Against each station’s own average rate the score is {sgn(s["brier_skill_vs_station_base_rates"])}, with an interval from
        {rng(iv["skill_vs_station_base_rates"])}. This reference is harder, because its rates come from the same sample. The
        forecast did worse than it across the whole interval.</li>
      <li>The band from 95 to 100% did better. Low visibility followed {pc(ac["observed"])} of the time, in {ac["n"]} forecasts at
        {ac["stations"]} stations on {ac["station_days"]} station-days.</li>
    </ul>

    <h3>Calibration by station</h3>
    {table(STATION_HEAD, station_rows(res), "Stations that had an event or a forecast of 45% or more")}
    <p>The other {res["other_stations"]["stations"]} stations had no event and no forecast of 45% or more, in {res["other_stations"]["forecasts"]:,} forecasts.</p>

    <h2>What failed</h2>
    <ul>
      <li><b>High chances were far too high.</b> At Vilnius, {by["Vilnius"]["hits"]} of the {by["Vilnius"]["warnings"]} forecasts of 45% or more were followed by low
        visibility. At Kaliningrad, {by["Kaliningrad Khrabrovo"]["hits"]} of {by["Kaliningrad Khrabrovo"]["warnings"]} were.</li>
      <li><b>Some places were never forecast.</b> {build_site._and([x["station"] for x in never])} had an event on
        {sum(x["event_station_days"] for x in never)} station-days, and Vis never gave them a chance of 45% or more.</li>
      <li><b>The causes are not proven.</b> A possible cause of the misses is the model’s visibility. GEFS works at about 25 km and
        carries no smoke, dust or pollution there, so valley fog and winter smog can be absent from it. The false alarms at
        Vilnius and Kaliningrad are not explained. The <a href="{REPO}/blob/main/research/visibility-fog.md" rel="noopener">fog and haze study</a>
        gives these causes as explanations to test.</li>
    </ul>

    <h2>What changed</h2>
    <ul>
      <li><b>A limit on the colour.</b> Since 6 December 2026 Vis shows visibility at most Yellow, whatever chance the model
        gives ({commit("0331341", "commit 0331341")}). The chances are still stored and scored, and this page scores them without the limit.</li>
      <li><b>A fog rule was tested and rejected.</b> It used dew point and wind from two models. With a dew-point gap of at most
        1 °C and wind of at most 3 m/s, 54 of the 58 station-days it flagged did not have visibility of 3,000 m or less.
        At 1,000 m it was wrong on 57 of 58 ({commit("6cd6fd7", "commit 6cd6fd7")}).</li>
      <li><b>A haze term was tested and rejected.</b> It used model values of fine-particle pollution. For visibility of 3,000 m or less, its best setting
        raised skill from −0.12 to +0.12 over 19 stations. Without Srinagar and Islamabad it did not improve, at −0.26 before and after.
        At 1,000 m no setting helped. The pollution values were close to the time of the event, which is an easier test than a real
        forecast ({commit("43196e9", "commit 43196e9")}).</li>
    </ul>

    <h2>Limits</h2>
    <ul>
      <li>The sample is {res["days"]} days of one season, with {res["events"]["station_days"]} event station-days at {s["points_with_events"]} stations.</li>
      <li>Spells of fog last several days. The intervals redraw days one at a time, so the true intervals are probably wider.</li>
      <li>The rule changed during the sample. Before 9 December a member’s two steps had to fall inside one UTC day. Skill was {sgn(old["skill"])} under
        that rule ({old["forecasts"]:,} forecasts, with {old["hits"]} hits in {old["warnings"]} of 45% or more) and {sgn(new["skill"])} under the present one ({new["forecasts"]:,} forecasts, with
        {new["hits"]} hits in {new["warnings"]}). The weather also differed, so this does not show that the change made the forecast better.</li>
      <li>Mandalay reports for part of the day only. A quiet day there cannot be settled and a foggy day can, so all {by["Mandalay"]["forecasts"]} of its
        settled forecasts are events, out of {by["Mandalay"]["forecasts_stored"]} stored.</li>
      <li>{res["points"] - res["stations"]} of the {res["points"]} points have no usable reports, so nothing is known about the forecast there.</li>
    </ul>

    <h2>Order of rule and result</h2>
    <p>The 1,000 m limit is in the repository’s {commit("7c597e2", "first commit")}, dated 4 November 2026. The <a href="{REPO}/blob/main/doctrine/method.md" rel="noopener">method</a>
      dates the two-step rule to 16 November. Both dates come before the first scored forecast, on 19 November. The scoring rule reached GitHub
      with the {commit("4a5a9b8", "first five days of scores")} on 24 November, so it was not published before those results. The limit at Yellow
      followed the scores to 5 December. The {commit("69676c4", "change of 9 December")} let a member’s two steps cross 00 UTC, in the
      forecast and in the scoring, and it also came after results were known. The definitions of hit, false alarm and miss were written for this page, after the results were known.</p>

    <h2>Reproduce the tables</h2>
    <p>Run <code>python tools/eval_visibility.py</code> in the <a href="{REPO}" rel="noopener">repository</a>. It needs Python and no other package. It reads the
      first {PAIRS:,} lines of <a href="{REPO}/blob/main/history/verify/pairs.jsonl" rel="noopener">pairs.jsonl</a> and the first {OBSERVED:,} lines of
      <a href="{REPO}/blob/main/history/verify/observed.jsonl" rel="noopener">observed.jsonl</a>, prints both tables and compares them with
      <a href="{REPO}/blob/main/research/visibility-evaluation/results.json" rel="noopener">results.json</a>. The scores for every hazard, updated with
      each build, are in <a href="./#skill">Measured skill</a>.</p>
    <p class="eval-note">These are forecasts with indicative thresholds. They are not official and not for flight planning.</p>
  </main>
  <script src="tic-nav.js" data-current="vis" defer data-health="on"></script>
  <script type="module" src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon='{{"token": "b57ed2949a6842e5a45837b0b6f8aef2", "spa": false}}'></script>
</body>
</html>
"""


def dump(res: dict) -> str:
    return json.dumps(res, ensure_ascii=False, indent=1) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="write results.json and the page")
    a = ap.parse_args(argv)
    res = compute()
    for head, rows in ((RESULT_HEAD, result_rows(res)), (STATION_HEAD, station_rows(res))):
        widths = [max(len(r[i]) for r in [head] + rows) for i in range(len(head))]
        for r in [head] + rows:
            print("  ".join(c.ljust(n) for c, n in zip(r, widths)).rstrip())
        print()
    if a.write:
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        RESULTS.write_text(dump(res), encoding="utf-8", newline="\n")
        PAGE.write_text(page(res), encoding="utf-8", newline="\n")
        print(f"wrote {RESULTS.relative_to(ROOT)} and {PAGE.relative_to(ROOT)}")
        return 0
    same = RESULTS.exists() and json.loads(RESULTS.read_text(encoding="utf-8")) == res
    print("These figures match results.json." if same else "These figures DIFFER from results.json.")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
