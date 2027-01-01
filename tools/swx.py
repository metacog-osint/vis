"""Space weather outlook by forecast point, for the next three UTC days (method vis-swx/1).

    python tools/swx.py [--in URL-or-file] [--out site/data/swx.json] [--history history/swx] [--now ISO]

Vis reads one file, Noisefloor's published space weather record (contract nf-swx/1), and never the sources behind it.
From NOAA's 3-day forecast in that file and each point's magnetic latitude (config/geomag.json, tools/geomag.py) it
writes, per point and UTC day, the lines its written rules allow (RULES below; doctrine/method.md, "Space weather
outlook"). NOAA's numbers are carried as NOAA's. Vis's own lines carry a probability, its ICD 203 term and a
separate confidence, and are not official forecasts. A rule that does not reach a point is listed as not claimed,
with the reason, and nothing is shown for it.

The forecast check (history/swx): every NOAA issue Vis reads is stored once, and when Noisefloor marks a UTC day
complete, the newest forecast stored before that day began is compared with what was measured.

Standard library only. All times UTC.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "doctrine" / "kit" / "python"))
import astro  # noqa: E402
import fetch  # noqa: E402
from tic_doctrine import likelihood  # noqa: E402

SCHEMA = "vis-swx/1"
METHOD = "vis-swx/1"
CONTRACT = "nf-swx/1"
BASE_URL = "https://noisefloor.theintelligence.company/data/swx/"
POINTS = ROOT / "config" / "points.json"
GEOMAG = ROOT / "config" / "geomag.json"
OUT = ROOT / "site" / "data" / "swx.json"
HISTORY = ROOT / "history" / "swx"

# NOAA issues the 3-Day Forecast at 00:30 and 12:30 UTC. A forecast older than this many hours has missed two
# issues, and Vis then shows no outlook (never a quiet one).
FORECAST_MAX_AGE_H = 26.0
DAYS = 3
STEP_MIN = 10                      # sun sampling step for daylight and darkness shares
DARK_SUN_ALT = -12.0               # the sun's altitude under which Vis counts the sky as dark (its low-light rule)

# NOAA's table of the aurora's average equatorward boundary at local midnight, in corrected magnetic latitude, for
# Kp 0 to 9. NOAA adds that the aurora can be seen with that boundary 4 or 5 degrees poleward of the observer; Vis
# takes the smaller figure. A level reaches a point when the point is at or above the boundary less the margin.
AURORA_BOUNDARY = [66.5, 64.5, 62.4, 60.4, 58.3, 56.3, 54.2, 52.2, 50.1, 48.1]
AURORA_VIEW_MARGIN = 4.0
KP_G = {5: 1, 6: 2, 7: 3, 8: 4, 9: 5}
AURORA_LEVELS = [{"min_lat": round(b - AURORA_VIEW_MARGIN, 1), "boundary": b, "kp": kp, "g": KP_G.get(kp, 0)}
                 for kp, b in enumerate(AURORA_BOUNDARY)]                  # highest latitude first
AURORA_MIN_LAT = AURORA_LEVELS[-1]["min_lat"]                              # 44.1: the Kp 9 boundary less the margin
AURORA_SEEN_MIN_LAT = 40.0         # NOAA's G5 line: the lowest latitude at which aurora "has been seen"
POLAR_MIN_LAT = 64.0               # polar cap absorption: geomagnetic latitudes above this (ITU-R P.531-16, 6.2)
POLAR_SUN_ALT = 10.0               # NOAA's absorption model: day above +10 degrees of sun, night below -10
STORM_HF_G2_LAT = 55.0             # NOAA's G2 line "HF radio propagation can fade at higher latitudes"
STORM_AREA_LAT = {2: 55.0, 3: 50.0}   # NOAA's training tool: "area of impact primarily poleward of" this latitude
SCINT_MAX_LAT = 20.0               # low-latitude scintillation band, each side of the magnetic equator
SCINT_CREST_LAT = 10.0             # from here to SCINT_MAX_LAT: the anomaly crests, centred near 15 degrees
SCINT_LOCAL_HOURS = {"from": 19.0, "peak_from": 21.0, "peak_to": 22.0, "to": 24.5}   # local solar time

G_NAMES = {1: "G1 (minor)", 2: "G2 (moderate)", 3: "G3 (strong)", 4: "G4 (severe)", 5: "G5 (extreme)"}

# Low-latitude scintillation climatology by longitude sector. Each row is the percentage of DMSP evening passes
# (848 km up, 19.6 to 21.7 h local time, 1989 to 2004, every year and every level of solar and geomagnetic activity)
# that met at least one plasma bubble, January to December: passes with bubbles over passes, Tables 3 and 2 of Gentile,
# Burke and Rich (2006), for the 15-degree longitude bins that hold Vis's points. The table's row labels are read as
# each bin's east edge. Longitudes are east-positive, lon_w to lon_e. A longitude outside every sector has no
# climatology here and the line says so.
SCINT_SECTORS = [
    {"id": "venezuela", "name": "Venezuelan sector (75° to 60° W)", "lon_w": -75.0, "lon_e": -60.0,
     "bins": {"75-60W": [34, 25, 21, 3, 0, 0, 1, 2, 11, 24, 33, 35]}},
    {"id": "west-africa", "name": "West African sector (15° W to 15° E)", "lon_w": -15.0, "lon_e": 15.0,
     "bins": {"15W-0": [7, 16, 31, 35, 20, 6, 11, 23, 36, 34, 18, 7],
              "0-15E": [4, 9, 32, 36, 19, 10, 13, 18, 29, 27, 13, 4]}},
    {"id": "east-africa", "name": "East African sector (15° to 42° E)", "lon_w": 15.0, "lon_e": 42.0,
     "bins": {"15-30E": [4, 9, 20, 28, 11, 3, 5, 12, 19, 18, 10, 3],
              "30-45E": [7, 13, 20, 20, 4, 1, 1, 4, 13, 16, 12, 4]}},
    {"id": "red-sea", "name": "Red Sea and Gulf of Aden sector (42° to 60° E)", "lon_w": 42.0, "lon_e": 60.0,
     "bins": {"30-45E": [7, 13, 20, 20, 4, 1, 1, 4, 13, 16, 12, 4],
              "45-60E": [9, 17, 16, 12, 2, 0, 1, 3, 11, 14, 10, 4]}},
    {"id": "southeast-asia", "name": "Southeast Asian sector (90° to 135° E)", "lon_w": 90.0, "lon_e": 135.0,
     "bins": {"90-105E": [2, 8, 16, 12, 5, 1, 2, 6, 13, 12, 2, 1],
              "105-120E": [2, 6, 17, 10, 6, 1, 3, 7, 13, 9, 2, 1],
              "120-135E": [2, 5, 12, 11, 6, 1, 4, 7, 13, 7, 1, 0]}},
]
# Season class of a month, against the sector's own highest month (the two cut-offs are Vis's own).
SCINT_HIGH_SHARE = 2 / 3
SCINT_LOW_SHARE = 1 / 5

# Where each rule comes from. `quote` is the source's own words (US Government text only); `says` is a paraphrase.
# `status` says how the source was read: in full, as an archived copy, or as its abstract only.
READ, ARCHIVED, ABSTRACT = "read 11 Dec 2026", "archived copy, read 11 Dec 2026", "abstract only, read 11 Dec 2026"
NOAA_SCALES = "https://www.spaceweather.gov/noaa-scales-explanation"
DRAP_DOC = "https://www.spaceweather.gov/content/global-d-region-absorption-prediction-documentation"
P531 = "https://www.itu.int/rec/R-REC-P.531/en"
GENTILE = "https://angeo.copernicus.org/articles/24/163/2006/angeo-24-163-2006.pdf"
XIONG = "https://angeo.copernicus.org/articles/28/1647/2010/angeo-28-1647-2010.pdf"
WAYBACK = "https://web.archive.org/web/"


def _src(label, url, status, quote=None, says=None):
    s = {"label": label, "url": url, "status": status}
    if quote:
        s["quote"] = quote
    if says:
        s["says"] = says
    return s


RULES = [
    {"id": "hf-flare", "effect": "HF radio", "name": "Radio blackout in daylight",
     "applies": "Every point, in its daylight hours.",
     "rule": "A solar flare absorbs HF radio only on the sunlit side of the Earth. NOAA gives the chance of at "
             "least one R1 to R2 (M-class) flare in the UTC day; its chance of R3 or stronger (X-class) is a "
             "separate figure, not a share of the first. Flares come at any hour, so Vis takes the chance of at "
             "least one while the sun is up at the point: 1 - (1 - p)^f, with p NOAA's chance and f the share of "
             "the UTC day with the sun above the horizon there. The effect weakens toward sunrise and sunset.",
     "sources": [
         _src("NOAA Space Weather Scales, R1", NOAA_SCALES, READ,
              quote="Weak or minor degradation of HF radio communication on sunlit side"),
         _src("NOAA SWPC, D-Region Absorption Prediction documentation", DRAP_DOC, READ,
              quote="reaching zero at the day/night terminator. The night-side of the Earth is unaffected.",
              says="the highest affected frequency falls off from the point under the sun as the 0.75 power of the "
                   "cosine of the sun's zenith angle"),
         _src("NOAA SWPC forecast verification, M-class flares",
              WAYBACK + "20100329093544/http://www.swpc.noaa.gov/forecast_verification/mFlare.html", ARCHIVED,
              quote="likelihood of an M class x-ray flare occurring within the specified 24-hour day"),
         _src("NOAA SWPC 3-day forecast of 10 May 2024, 00:30 UTC",
              "https://www.ngdc.noaa.gov/stp/space-weather/swpc-products/daily_reports/3day_forecast/2024/05/"
              "202405100030three_day_forecast.txt", READ,
              says="R1 to R2 95% and R3 or stronger 60% for the same day, so the two are not exclusive classes"),
     ],
     "unverified": ["NOAA's current pages do not define the two percentages; the definition rests on the archived "
                    "verification page and on the figures matching NOAA's M-class and X-class chances on the day "
                    "checked.",
                    "Whether NOAA counts a day with only an X-class flare toward R1 to R2.",
                    "That flares come at a steady rate through the day is Vis's assumption."]},
    {"id": "storm", "effect": "HF radio and GPS", "name": "Geomagnetic storm",
     "applies": "Every point at G3 or stronger; from G2 at 55° magnetic latitude and above.",
     "rule": "NOAA's scale names intermittent satellite navigation and HF radio problems from G3, with no latitude "
             "limit, and HF fading at higher latitudes from G2. NOAA's forecaster training material places the main "
             "area of impact poleward of 55° geomagnetic latitude at Kp 6 (G2) and 50° at Kp 7 (G3); at a point "
             "equatorward of that the line is still shown, and says so. Vis shows NOAA's own chance of that level "
             "for the day, unchanged: NOAA's storm classes are exclusive classes of the day's highest level, so the "
             "chance of a level or stronger is the sum of the classes from it upward.",
     "sources": [
         _src("NOAA Space Weather Scales, G3", NOAA_SCALES, READ, quote="HF radio may be intermittent",
              says="with intermittent satellite navigation problems, and no latitude limit"),
         _src("NOAA Space Weather Scales, G2", NOAA_SCALES, READ,
              quote="HF radio propagation can fade at higher latitudes"),
         _src("NOAA National Weather Service, space weather training tool",
              "https://training.weather.gov/nwstc/spacewx/wmo/tool.html", READ,
              quote="Kp>5: Area of impact primarily poleward of 60 degrees Geomagnetic Latitude.",
              says="the same line gives 55 degrees for Kp>6, 50 for Kp>7, 45 for Kp>8 and 40 for Kp>9"),
         _src("NOAA SWPC forecast verification, geomagnetic probabilities",
              WAYBACK + "20090826172037/http://www.swpc.noaa.gov/forecast_verification/magProb.html", ARCHIVED,
              quote="The geomagnetic category assigned to a day is determined by the highest observed k-index"),
         _src("NOAA SWPC geomagnetic forecast of 9 May 2024",
              "https://www.ngdc.noaa.gov/stp/space-weather/swpc-products/daily_reports/geomag_forecast/2024/05/"
              "20240509geomag_forecast.txt", READ,
              says="for 11 May: active 01, minor 15, moderate 30, strong to extreme 55; figures that rise with "
                   "severity and sum past 100 cannot be 'at least' chances, so the classes are exclusive"),
     ],
     "unverified": ["The Kp range behind each of NOAA's four classes is not stated in the product; Vis reads minor "
                    "as G1, moderate as G2, and strong to extreme as G3 to G5, from the G scale.",
                    "Whether the training tool's 'Kp>6' means Kp 6 or above it; Vis reads it as G2, which matches "
                    "the 55° the G scale itself gives at G2."]},
    {"id": "aurora", "effect": "Night light", "name": "Aurora",
     "applies": "Points at 44° magnetic latitude and above, in their dark hours.",
     "rule": "NOAA's table gives the average equatorward boundary of the aurora at local midnight for each Kp, "
             "from 66.5° magnetic latitude at Kp 0 to 48.1° at Kp 9, and says the aurora can be seen with that "
             "boundary 4 or 5 degrees poleward of the observer. Vis takes the lowest Kp whose boundary, less 4°, "
             "reaches the point: aurora in view toward the pole, not overhead. From Kp 5 that is a storm level, and "
             "Vis shows NOAA's chance of it when the point has dark hours that day; below Kp 5 NOAA gives a forecast "
             "Kp and no chance, and so does Vis. NOAA's scale also names latitudes at which aurora has been seen at "
             "each storm level, down to 40° at G5. Those are the furthest sightings, not the usual reach; Vis names "
             "them as that and makes no line from them. Cloud is not counted.",
     "sources": [
         _src("NOAA SWPC, Tips on Viewing the Aurora (table of auroral boundaries against Kp)",
              WAYBACK + "20110101135008/http://www.swpc.noaa.gov/Aurora/index.html", ARCHIVED,
              quote="The average equatorward boundary of the midnight aurora is shown",
              says="magnetic latitude 66.5, 64.5, 62.4, 60.4, 58.3, 56.3, 54.2, 52.2, 50.1 and 48.1 degrees for Kp 0 "
                   "to 9, in corrected magnetic latitude"),
         _src("NOAA SWPC, Tips on Viewing the Aurora (how far away it can be seen)",
              WAYBACK + "20110101135008/http://www.swpc.noaa.gov/Aurora/index.html", ARCHIVED,
              quote="visible even when its boundary is 4 or 5 degrees poleward"),
         _src("NOAA Space Weather Scales, G3", NOAA_SCALES, READ,
              quote="aurora has been seen as low as Illinois and Oregon (typically 50° geomagnetic lat.)",
              says="the same line gives 55° at G2, 45° at G4 and 40° at G5"),
     ],
     "unverified": ["The table's origin, the Handbook of Geophysics and the Space Environment (1985), was not opened.",
                    "The table is in corrected magnetic latitude and Vis's points are in quasi-dipole latitude. The "
                    "two are close at these latitudes; the difference was not measured here."]},
    {"id": "polar", "effect": "HF radio", "name": "Polar absorption",
     "applies": "Points at 64° magnetic latitude and above.",
     "rule": "Solar protons absorb HF radio over the polar caps for a day or more. ITU-R places polar cap "
             "absorption at geomagnetic latitudes above 64°. NOAA's absorption model gives about six times less "
             "absorption in darkness than in daylight for the same proton flux, with daylight counted from 10° of "
             "sun above the horizon and darkness from 10° below. Vis shows NOAA's chance of an S1 or stronger "
             "proton event, unchanged, at points inside that region only, with the share of the UTC day the point "
             "spends in that daylight and in that darkness.",
     "sources": [
         _src("NOAA Space Weather Scales, S1", NOAA_SCALES, READ,
              quote="Minor impacts on HF radio in the polar regions"),
         _src("Recommendation ITU-R P.531-16 (09/2025), section 6.2", P531, READ,
              says="polar cap absorption occurs at geomagnetic latitudes greater than 64 degrees"),
         _src("NOAA SWPC, D-Region Absorption Prediction documentation", DRAP_DOC, READ,
              quote="effective for the solar elevation angle greater than 10o or smaller than -10o",
              says="absorption at 30 MHz is 0.115 times the square root of the proton flux by day and 0.020 times by "
                   "night (at different energy thresholds), so about a sixth by night; the page gives no latitude "
                   "for the edge of the polar cap"),
         _src("NOAA SWPC forecast verification, proton events",
              WAYBACK + "20100527180619/http://www.swpc.noaa.gov/forecast_verification/Proton.html", ARCHIVED,
              quote="proton flux would be above the 10 pfu event threshold on a given day"),
     ],
     "unverified": ["The edge of the polar cap moves toward the equator in storms. NOAA's model sets it by Kp from "
                    "Sauer and Wilkinson (2008), which was not read; Vis uses the one fixed latitude."]},
    {"id": "scint", "effect": "GPS and satellite links", "name": "After-sunset scintillation",
     "applies": "Points within 20° of the magnetic equator, from about 19:00 to 00:30 local solar time.",
     "rule": "Climatology, not a forecast: NOAA's forecast carries no scintillation product. Near the magnetic "
             "equator the ionosphere breaks into irregularities (plasma bubbles) after sunset in a season that "
             "depends on longitude, and GPS and UHF and L-band satellite signals flicker (scintillate) through "
             "them. For the point's longitude sector and the month, Vis gives the share of DMSP satellite evening "
             "passes from 1989 to 2004 that met at least one bubble. It calls the month in season when that share "
             "is at least two thirds of the sector's highest month, out of season at one fifth or less, and between "
             "seasons otherwise; the two cut-offs are Vis's own. The share is an all-years figure counted 848 km "
             "up: it is not a chance for tonight, it under-counts what a receiver on the ground meets, and it rises "
             "and falls with solar activity. Scintillation is strongest under the anomaly crests, about 15° either "
             "side of the magnetic equator; Vis marks points from 10° to 20°. A geomagnetic storm more often "
             "suppresses it in season and can set it off out of season. No probability is given.",
     "sources": [
         _src("Recommendation ITU-R P.531-16 (09/2025), section 5.2.1", P531, READ,
              quote="the other centred within ± 20° of the magnetic equator"),
         _src("Recommendation ITU-R P.531-16 (09/2025), section 5.2.2", P531, READ,
              says="an event starts after local ionospheric sunset and lasts from 30 minutes to hours; activity "
                   "peaks around the vernal equinox and is high at the autumnal equinox"),
         _src("Gentile, Burke and Rich (2006), A global climatology for equatorial plasma bubbles in the topside "
              "ionosphere, Annales Geophysicae 24, 163-172", GENTILE, READ,
              says="Tables 2 and 3 give passes and passes with bubbles by month and 15-degree longitude bin; the "
                   "rate rises from near zero at about 19.3 h local time to its highest near 21.0 h; not every "
                   "bubble reaches 848 km, least of all at solar minimum"),
         _src("Xiong and others (2010), Annales Geophysicae 28, 1647-1658", XIONG, READ,
              says="a fast rise after 19:00 local time, a peak at about 21:00 to 22:00 and an end near 00:30; the "
                   "worldwide rate grows with the solar flux index, about 12 to 14% of passes at 110 to 120 against "
                   "30% at 200"),
         _src("Aarons (1982), Global morphology of ionospheric scintillations, Proceedings of the IEEE 70",
              "https://doi.org/10.1109/PROC.1982.12314", ABSTRACT,
              says="the strongest scintillation of the 1979 to 1981 solar maximum was near the anomaly peaks, about "
                   "15 degrees either side of the magnetic equator"),
         _src("Tsunoda (1985), Journal of Geophysical Research 90", "https://doi.org/10.1029/JA090iA01p00447", ABSTRACT,
              says="the season at a longitude follows from when the sunset line runs along the magnetic field"),
     ],
     "unverified": ["The climatology table's row labels are read as each 15-degree bin's east edge; if they are bin "
                    "centres every sector shifts by 7.5° of longitude.",
                    "No published table of scintillation at L-band on the ground, by sector and month and at "
                    "today's solar flux, was found; the satellite count is the nearest citable figure."]},
]


def utc(text: str | None) -> datetime | None:
    if not text or not isinstance(text, str):
        return None
    try:
        t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def iso(t: datetime | None) -> str | None:
    return t.strftime("%Y-%m-%dT%H:%MZ") if t else None


def read_json(src: str, opener=None):
    """A URL through Vis's fetch helper (one retry, short waits), or a local file."""
    if src.startswith(("http://", "https://")):
        return fetch.get_json(src, timeout=30, tries=2, wait_s=5, opener=opener)
    return json.loads(Path(src).read_text(encoding="utf-8"))


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _pct(v):
    """NOAA's percentage (0 to 100) as a probability, or None."""
    n = _num(v)
    return None if n is None or not 0 <= n <= 100 else n / 100.0


# ---------------------------------------------------------------------------------------------------------------
# Reading nf-swx/1

def source_state(cur: dict | None, now: datetime) -> dict:
    """What of Noisefloor's file can be used now. `now_ok`: the current readings (generated within valid_for_s and
    NOAA read at that build). `forecast_ok`: NOAA's 3-day forecast, judged by its own issue time."""
    out = {"contract": None, "generated": None, "forecast_issued": None, "now_ok": False, "forecast_ok": False,
           "why": []}
    if not isinstance(cur, dict) or cur.get("contract") != CONTRACT:
        out["why"].append("Noisefloor's space weather file could not be read or is not contract nf-swx/1")
        return out
    out["contract"] = CONTRACT
    gen = utc(cur.get("generated"))
    out["generated"] = iso(gen)
    noaa = next((s for s in cur.get("sources") or [] if isinstance(s, dict) and s.get("id") == "noaa-swpc"), None)
    noaa_stale = bool(noaa and noaa.get("stale"))
    valid_s = _num(cur.get("valid_for_s")) or 10800
    if gen is None:
        out["why"].append("the file carries no build time")
    elif (now - gen).total_seconds() > valid_s:
        out["why"].append(f"the file was built {round((now - gen).total_seconds() / 3600, 1)} hours ago, past its "
                          f"{round(valid_s / 3600)}-hour limit, so there is no current reading")
    elif noaa_stale:
        out["why"].append("NOAA could not be read at Noisefloor's last build, so there is no current reading")
    else:
        out["now_ok"] = True
    g = (cur.get("scales") or {}).get("G") or {}
    issued = utc(g.get("forecast_issued")) or utc((cur.get("indices") or {}).get("kp_forecast_issued"))
    out["forecast_issued"] = iso(issued)
    if issued is None:
        out["why"].append("the file carries no NOAA forecast issue time")
    elif (now - issued).total_seconds() > FORECAST_MAX_AGE_H * 3600:
        out["why"].append(f"NOAA's forecast in the file was issued {round((now - issued).total_seconds() / 3600)} "
                          "hours ago; two newer issues are missing, so no outlook is shown")
    else:
        out["forecast_ok"] = True
    return out


def noaa_days(cur: dict, now: datetime) -> list[dict]:
    """NOAA's forecast per UTC day, today onward, at most DAYS rows: the G, R and S rows of the same day joined, with
    the day's 3-hour Kp windows. Missing keys stay None."""
    sc = cur.get("scales") or {}
    rows: dict[str, dict] = {}

    def row(day):
        return rows.setdefault(day, {"day": day, "g_max": None, "kp_max": None, "kp": [], "p_active": None,
                                     "p_minor": None, "p_moderate": None, "p_strong_extreme": None,
                                     "p_r1_r2": None, "p_r3_plus": None, "p_s1_plus": None})
    for f in (sc.get("G") or {}).get("forecast") or []:
        if isinstance(f, dict) and isinstance(f.get("day"), str):
            r = row(f["day"])
            r["g_max"], r["kp_max"] = _num(f.get("max")), _num(f.get("kp_max"))
            for k in ("p_active", "p_minor", "p_moderate", "p_strong_extreme"):
                r[k] = _num(f.get(k))
    for f in (sc.get("R") or {}).get("forecast") or []:
        if isinstance(f, dict) and isinstance(f.get("day"), str):
            r = row(f["day"])
            r["p_r1_r2"], r["p_r3_plus"] = _num(f.get("p_r1_r2")), _num(f.get("p_r3_plus"))
    for f in (sc.get("S") or {}).get("forecast") or []:
        if isinstance(f, dict) and isinstance(f.get("day"), str):
            row(f["day"])["p_s1_plus"] = _num(f.get("p_s1_plus"))
    for w in (cur.get("indices") or {}).get("kp_forecast") or []:
        t = utc(w.get("start")) if isinstance(w, dict) else None
        if t and _num(w.get("kp")) is not None:
            day = t.strftime("%Y-%m-%d")
            if day in rows:
                rows[day]["kp"].append({"start": iso(t), "kp": w["kp"]})
    today = now.strftime("%Y-%m-%d")
    out = [rows[d] for d in sorted(rows) if d >= today][:DAYS]
    for r in out:
        r["kp"].sort(key=lambda w: w["start"])
    return out


def p_g_at_least(day: dict, level: int) -> float | None:
    """NOAA's chance that the day's highest geomagnetic level is G<level> or stronger, from its four activity
    classes read as exclusive classes of the day's highest level. Level 3 is NOAA's own "Strong-Extreme" figure,
    which is also the most NOAA says about G4 and G5."""
    parts = {1: ("p_minor", "p_moderate", "p_strong_extreme"), 2: ("p_moderate", "p_strong_extreme"),
             3: ("p_strong_extreme",), 4: ("p_strong_extreme",), 5: ("p_strong_extreme",)}[level]
    vals = [_pct(day.get(k)) for k in parts]
    if any(v is None for v in vals):
        return None
    return min(1.0, sum(vals))


# ---------------------------------------------------------------------------------------------------------------
# Sun at the point

def _samples(day: str):
    t0 = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    n = 24 * 60 // STEP_MIN
    return [t0 + timedelta(minutes=STEP_MIN * i) for i in range(n)]


def sun_shares(lat: float, lon: float, day: str) -> dict:
    """For one UTC day at a point: the share of the day with the sun up, the sunlit spans, and the dark minutes
    (sun under DARK_SUN_ALT) in each 3-hour window."""
    ts = _samples(day)
    alts = [astro.sun_alt(t, lat, lon) for t in ts]
    up = [a > 0 for a in alts]
    spans, start = [], None
    for i, u in enumerate(up + [False]):
        if u and start is None:
            start = i
        elif not u and start is not None:
            end = ts[i] if i < len(ts) else ts[0] + timedelta(days=1)
            spans.append({"from": iso(ts[start]), "to": iso(end)})
            start = None
    per_w = len(ts) // 8
    dark = [sum(STEP_MIN for a in alts[w * per_w:(w + 1) * per_w] if a < DARK_SUN_ALT) for w in range(8)]
    return {"sunlit_share": round(sum(up) / len(up), 3), "sunlit": spans, "dark_min_by_window": dark,
            "dark_min": sum(dark),
            "day10_share": round(sum(a > POLAR_SUN_ALT for a in alts) / len(alts), 3),
            "night10_share": round(sum(a < -POLAR_SUN_ALT for a in alts) / len(alts), 3)}


def p_in_share(p_day: float, share: float) -> float:
    """The chance of at least one event in a share of the day, for events that come at a steady rate: if the chance
    of at least one in the whole day is p, the chance of at least one in the share f is 1 - (1 - p)^f."""
    p_day = min(max(p_day, 0.0), 1.0)
    share = min(max(share, 0.0), 1.0)
    return 1.0 - (1.0 - p_day) ** share


# ---------------------------------------------------------------------------------------------------------------
# Lines

def _term(p: float) -> str:
    return likelihood.term_for(min(max(p, 0.0), 1.0))["id"]


def band(qd: float) -> str:
    a = abs(qd)
    if a >= AURORA_LEVELS[0]["min_lat"]:        # the aurora is in view here even at Kp 0, by NOAA's table
        return "auroral"
    if a >= AURORA_SEEN_MIN_LAT:
        return "middle"
    if a > SCINT_MAX_LAT:
        return "low"
    return "crest" if a >= SCINT_CREST_LAT else "equatorial"


BAND_NAMES = {"auroral": "auroral zone", "middle": "middle latitudes", "low": "low latitudes",
              "crest": "low latitudes, under a crest of the equatorial anomaly",
              "equatorial": "near the magnetic equator"}


def aurora_level(qd: float) -> dict | None:
    return next((lv for lv in AURORA_LEVELS if abs(qd) >= lv["min_lat"]), None)


def scint_sector(lon: float) -> dict | None:
    for s in SCINT_SECTORS:
        w, e = s["lon_w"], s["lon_e"]
        if (w <= lon < e) if w < e else (lon >= w or lon < e):
            return s
    return None


def scint_rates(sector: dict) -> list[tuple[int, int]]:
    """The sector's lowest and highest bin for each month, January first."""
    rows = list(sector["bins"].values())
    return [(min(r[m] for r in rows), max(r[m] for r in rows)) for m in range(12)]


def scint_season(lon: float, month: int) -> dict:
    """The month's season class in the point's sector, with the climatology rate behind it. The class compares the
    month's highest bin with the sector's highest month."""
    s = scint_sector(lon)
    if s is None:
        return {"sector": None, "sector_name": None, "season": None, "rate_lo": None, "rate_hi": None,
                "sector_max": None}
    rates = scint_rates(s)
    top = max(hi for _, hi in rates)
    lo, hi = rates[month - 1]
    cls = "high" if hi >= SCINT_HIGH_SHARE * top else "low" if hi <= SCINT_LOW_SHARE * top else "between"
    return {"sector": s["id"], "sector_name": s["name"], "season": cls, "rate_lo": lo, "rate_hi": hi,
            "sector_max": top}


def hf_flare_line(day: dict, sun: dict) -> dict:
    p12, p3 = _pct(day.get("p_r1_r2")), _pct(day.get("p_r3_plus"))
    line = {"rule": "hf-flare", "p": None, "term": None, "noaa": None, "sunlit_share": sun["sunlit_share"],
            "sunlit": sun["sunlit"]}
    if p12 is None:
        line["state"] = "no-forecast"
        return line
    line["noaa"] = {"p_r1_r2": day["p_r1_r2"], "p_r3_plus": day.get("p_r3_plus")}
    if sun["sunlit_share"] <= 0:
        line["state"] = "no-daylight"
        return line
    p = p_in_share(p12, sun["sunlit_share"])
    line.update(state="ok", p=round(p, 3), term=_term(p), p_kind="vis")
    if p3 is not None:
        line["p_r3_plus"] = round(p_in_share(p3, sun["sunlit_share"]), 3)
    return line


def storm_line(day: dict, qd: float) -> dict:
    level = 2 if abs(qd) >= STORM_HF_G2_LAT else 3
    line = {"rule": "storm", "level": level, "p": None, "term": None,
            "area_lat": STORM_AREA_LAT[level], "in_area": abs(qd) >= STORM_AREA_LAT[level],
            "noaa": {"g_max": day.get("g_max"), "kp_max": day.get("kp_max")}}
    p = p_g_at_least(day, level)
    if p is None:
        line["state"] = "no-probability"
        return line
    line.update(state="ok", p=round(p, 3), term=_term(p), p_kind="noaa")
    return line


def aurora_line(day: dict, qd: float, sun: dict) -> dict | None:
    lv = aurora_level(qd)
    if lv is None:
        return None
    line = {"rule": "aurora", "needs_kp": lv["kp"], "needs_g": lv["g"], "p": None, "term": None,
            "dark_min": sun["dark_min"], "noaa": {"g_max": day.get("g_max"), "kp_max": day.get("kp_max")}}
    if sun["dark_min"] <= 0:
        line["state"] = "no-dark"
        return line
    # NOAA's forecast Kp in the windows that are dark at the point
    # by each window's own hour: today's list starts at the first window that has not ended.
    wins = [(w, sun["dark_min_by_window"][utc(w["start"]).hour // 3]) for w in day.get("kp") or []]
    dark_w = [w for w, m in wins if m >= 60]
    if dark_w:
        line["dark_windows"] = len(dark_w)
        line["windows_at_level"] = sum(1 for w in dark_w if w["kp"] >= lv["kp"] - 0.34)
        line["kp_max_dark"] = max(w["kp"] for w in dark_w)
    if lv["g"] >= 1:
        p = p_g_at_least(day, lv["g"])
        if p is None:
            line["state"] = "no-probability"
            return line
        if lv["g"] >= 4:
            # NOAA gives one figure for G3 to G5: it is a ceiling for G4 and G5, and carries a term only when the
            # ceiling itself is under 5% ("almost no chance" then holds for anything under it).
            line.update(state="ceiling", p=round(p, 3), p_kind="ceiling", term=_term(p) if p < 0.05 else None)
        else:
            line.update(state="ok", p=round(p, 3), term=_term(p), p_kind="noaa")
        return line
    line["state"] = "kp-only"           # below G1 NOAA gives a forecast Kp and no probability
    return line


def polar_line(day: dict, sun: dict) -> dict:
    p = _pct(day.get("p_s1_plus"))
    line = {"rule": "polar", "p": None, "term": None, "noaa": {"p_s1_plus": day.get("p_s1_plus")},
            "day_share": sun["day10_share"], "night_share": sun["night10_share"]}
    if p is None:
        line["state"] = "no-forecast"
        return line
    line.update(state="ok", p=round(p, 3), term=_term(p), p_kind="noaa")
    return line


def scint_line(lat: float, lon: float, qd: float, day: str) -> dict:
    d = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    noon = d + timedelta(hours=12 - lon / 15.0)                 # local solar noon of that date
    window = {k: iso(noon + timedelta(hours=h - 12.0)) for k, h in SCINT_LOCAL_HOURS.items()}
    return {"rule": "scint", "state": "climatology", "p": None, "term": None, **scint_season(lon, d.month),
            "crest": abs(qd) >= SCINT_CREST_LAT, "window": window}


def not_claimed(qd: float) -> list[dict]:
    a, out = abs(qd), []
    if a < AURORA_MIN_LAT:
        why = (f"By NOAA's table the aurora's average boundary at Kp 9 is at {AURORA_BOUNDARY[-1]}° magnetic "
               f"latitude, in view from about {AURORA_MIN_LAT:.0f}°; this point is at {a:.0f}°. ")
        why += ("NOAA's scale records aurora seen as low as 40° in the strongest storms (G5): the furthest sightings, "
                "not the usual reach." if a >= AURORA_SEEN_MIN_LAT else
                "NOAA's scale records no sighting below 40°, even in the strongest storms.")
        out.append({"rule": "aurora", "why": why})
    if a < POLAR_MIN_LAT:
        out.append({"rule": "polar", "why": f"Polar cap absorption belongs to geomagnetic latitudes above "
                                            f"{POLAR_MIN_LAT:.0f}°; this point is at {a:.0f}°."})
    if a > SCINT_MAX_LAT:
        out.append({"rule": "scint", "why": f"After-sunset scintillation belongs to the band within about 20° of "
                                            f"the magnetic equator; this point is at {a:.0f}°."})
    return out


def point_rows(points_doc: dict, geomag_doc: dict) -> list[dict]:
    """Forecast points in page order (reference, alternates, then space-weather-only points), with magnetic latitude."""
    gm = geomag_doc.get("points") or {}
    rows = []
    for z in points_doc.get("zones") or []:
        members = [(z, "reference")] + [(a, "alternate") for a in z.get("alternates") or []] \
            + [(a, "edge") for a in z.get("swx_points") or []]
        for p, role in members:
            g = gm.get(p.get("icao"))
            if not g:
                continue
            rows.append({"id": p["icao"], "zone_id": z["id"], "zone": z["name"], "station": p["station"],
                         "icao": p["icao"], "role": role, "lat": p["lat"], "lon": p["lon"], "tz": p.get("tz"),
                         "note": p.get("role") if role == "edge" else None,
                         "qd": g["qd"], "band": band(g["qd"])})
    return rows


def build_point(row: dict, days: list[dict]) -> dict:
    qd = row["qd"]
    out = {**row, "band_name": BAND_NAMES[row["band"]], "days": [], "not_claimed": not_claimed(qd)}
    for day in days:
        sun = sun_shares(row["lat"], row["lon"], day["day"])
        lines = [hf_flare_line(day, sun), storm_line(day, qd)]
        a = aurora_line(day, qd, sun)
        if a:
            lines.append(a)
        if abs(qd) >= POLAR_MIN_LAT:
            lines.append(polar_line(day, sun))
        if abs(qd) <= SCINT_MAX_LAT:
            lines.append(scint_line(row["lat"], row["lon"], qd, day["day"]))
        out["days"].append({"day": day["day"], "lines": lines})
    return out


def now_block(cur: dict) -> dict:
    """NOAA's current levels and Noisefloor's effect lines, quoted as published."""
    sc = cur.get("scales") or {}
    eff = cur.get("effects") or {}
    out = {"scales": {k: {"now": (sc.get(k) or {}).get("now"), "text": (sc.get(k) or {}).get("text")} for k in "GRS"},
           "noaa_updated": sc.get("noaa_updated"),
           "effects": None if eff.get("stale") else {k: (eff.get(k) or {}).get("text") for k in ("gnss", "hf", "satcom")
                                                      if (eff.get(k) or {}).get("text")}}
    f = (cur.get("indices") or {}).get("f107") or {}
    if _num(f.get("sfu")) is not None:
        out["f107"] = {"sfu": f["sfu"], "time": f.get("time")}
    s4 = (cur.get("scintillation") or {}).get("s4_nowcast") or {}
    if s4.get("sectors") and not s4.get("stale"):
        out["s4_nowcast"] = {"label": s4.get("label"), "credit": s4.get("credit"), "valid": s4.get("valid"),
                             "sectors": [{k: s.get(k) for k in ("sector", "lat", "lon", "max_s4")} for s in s4["sectors"]
                                         if isinstance(s, dict)]}
    return out


def credits(cur: dict | None) -> list[dict]:
    out = []
    for s in (cur or {}).get("sources") or []:
        if isinstance(s, dict) and s.get("id"):
            out.append({k: s.get(k) for k in ("id", "publisher", "licence", "credit", "url")})
    return out


def build(cur: dict | None, points_doc: dict, geomag_doc: dict, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    st = source_state(cur, now)
    doc = {"schema": SCHEMA, "method": METHOD, "generated_at": iso(now),
           "source": {"program": "Noisefloor", "url": BASE_URL + "current.json", **st},
           "geomag": {k: geomag_doc.get(k) for k in ("method", "model", "epoch")},
           "rules": RULES, "noaa": {"days": [], "now": None}, "points": [], "credits": credits(cur)}
    if st["now_ok"]:
        doc["noaa"]["now"] = now_block(cur)
    days = noaa_days(cur, now) if st["forecast_ok"] else []
    doc["noaa"]["days"] = days
    doc["noaa"]["probabilities"] = bool(days) and all(d.get("p_strong_extreme") is not None for d in days)
    rows = point_rows(points_doc, geomag_doc)
    doc["points"] = [build_point(r, days) for r in rows]
    return doc


# ---------------------------------------------------------------------------------------------------------------
# Forecast check (history/swx): store each NOAA issue once, compare with the measured day when it is complete

FORECASTS = "forecasts.jsonl"
CHECKS = "checks.jsonl"


def _lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    out = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.strip():
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
    return out


def _append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def forecast_record(doc: dict) -> dict | None:
    """One stored line per NOAA issue: NOAA's day rows and, per point and day, the probability of each line that has
    one. None when the outlook holds no forecast."""
    if not doc["noaa"]["days"]:
        return None
    pts = {}
    for p in doc["points"]:
        pts[p["id"]] = [{ln["rule"]: ln["p"] for ln in d["lines"] if ln.get("p") is not None and ln.get("p_kind") in ("vis", "noaa")}
                        for d in p["days"]]
    return {"schema": "vis-swx-forecast/1", "method": doc["method"], "issued": doc["source"]["forecast_issued"],
            "read_at": doc["generated_at"],
            "days": [{k: v for k, v in d.items() if k != "kp"} | {"kp": [w["kp"] for w in d["kp"]]} for d in doc["noaa"]["days"]],
            "points": pts}


def store_forecast(doc: dict, history: Path) -> bool:
    rec = forecast_record(doc)
    if rec is None:
        return False
    have = _lines(history / FORECASTS)
    if have and have[-1].get("issued") == rec["issued"] and have[-1].get("days") == rec["days"]:
        return False
    _append(history / FORECASTS, rec)
    return True


def forecast_for(day: str, forecasts: list[dict]) -> tuple[dict, int] | None:
    """The newest stored forecast read before `day` (UTC) began that covers it, and the index of its row for the day."""
    start = datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
    best = None
    for rec in forecasts:
        read = utc(rec.get("read_at"))
        idx = next((i for i, d in enumerate(rec.get("days") or []) if d.get("day") == day), None)
        if read is None or idx is None or read >= start:
            continue
        if best is None or read > utc(best[0]["read_at"]):
            best = (rec, idx)
    return best


def check_day(day_doc: dict, rec: dict, idx: int, rows: list[dict]) -> dict:
    """Compare one stored forecast row with Noisefloor's completed day record."""
    f = rec["days"][idx]
    day = day_doc["day"]
    flares = [x for x in day_doc.get("flares_m_plus") or [] if isinstance(x, dict) and utc(x.get("time"))]
    obs = {"kp_max": day_doc.get("kp_max"), "g_max": day_doc.get("g_max"), "r_max": day_doc.get("r_max"),
           "s_max": day_doc.get("s_max"), "flare_max": (day_doc.get("flare_max") or {}).get("class"),
           "flares_m_plus": len(flares)}
    noaa = []

    def add(name, p, happened):
        if p is not None and happened is not None:
            noaa.append({"line": name, "p": round(p, 3), "outcome": int(bool(happened))})
    r, s, g = _num(obs["r_max"]), _num(obs["s_max"]), _num(obs["g_max"])
    # NOAA's R1 to R2 chance is the chance of an M-class flare that day, and is not exclusive of R3 or stronger: on a
    # day that reached R3 it counts only if the day's flare list holds an M-class flare, and is left out if the list
    # is missing.
    m_flare = any(str(x.get("class", ""))[:1] == "M" for x in flares)
    listed = isinstance(day_doc.get("flares_m_plus"), list)
    r12 = None if r is None else (r >= 1) if r <= 2 else (m_flare if listed else None)
    add("r1_r2", _pct(f.get("p_r1_r2")), r12)
    add("r3_plus", _pct(f.get("p_r3_plus")), None if r is None else r >= 3)
    add("s1_plus", _pct(f.get("p_s1_plus")), None if s is None else s >= 1)
    for lvl in (1, 2, 3):
        add(f"g{lvl}_plus", p_g_at_least(f, lvl), None if g is None else g >= lvl)
    kp_err = None
    if _num(f.get("kp_max")) is not None and _num(obs["kp_max"]) is not None:
        kp_err = round(obs["kp_max"] - f["kp_max"], 2)
    # Vis's own daylight line: did an R1 or R2 flare peak while the sun was up at the point?
    vis = []
    by_id = {r_["id"]: r_ for r_ in rows}
    for pid, days in (rec.get("points") or {}).items():
        row = by_id.get(pid)
        if row is None or idx >= len(days) or days[idx].get("hf-flare") is None or r is None:
            continue
        lit = any(x.get("class", "")[:1] == "M" and astro.sun_alt(utc(x["time"]), row["lat"], row["lon"]) > 0 for x in flares)
        vis.append({"point": pid, "p": days[idx]["hf-flare"], "outcome": int(lit)})
    return {"schema": "vis-swx-check/1", "day": day, "issued": rec.get("issued"), "read_at": rec.get("read_at"),
            "lead_h": round((datetime.fromisoformat(day).replace(tzinfo=timezone.utc) - utc(rec["read_at"])).total_seconds() / 3600, 1),
            "forecast": {k: f.get(k) for k in ("kp_max", "g_max", "p_r1_r2", "p_r3_plus", "p_s1_plus", "p_active",
                                               "p_minor", "p_moderate", "p_strong_extreme")},
            "observed": obs, "kp_max_error": kp_err, "noaa": noaa, "hf_flare": vis}


def resolve(history: Path, rows: list[dict], read_day, now: datetime) -> int:
    """Append a check line for every past UTC day that has a stored forecast, no check yet and a completed day
    record at Noisefloor. `read_day(day)` returns the day record or None."""
    forecasts = _lines(history / FORECASTS)
    done = {c.get("day") for c in _lines(history / CHECKS)}
    today = now.strftime("%Y-%m-%d")
    days = sorted({d.get("day") for rec in forecasts for d in rec.get("days") or [] if d.get("day")})
    n = 0
    for day in days:
        if day >= today or day in done:
            continue
        pick = forecast_for(day, forecasts)
        if pick is None:
            continue
        try:
            dd = read_day(day)
        except Exception:                       # a day file that cannot be read is tried again next build
            dd = None
        if not isinstance(dd, dict) or dd.get("day") != day or dd.get("complete") is not True:
            continue
        _append(history / CHECKS, check_day(dd, pick[0], pick[1], rows))
        n += 1
    return n


MIN_N = 30      # days before a score is shown as more than a count


def check_summary(history: Path) -> dict:
    """What the page shows: the newest check, and running counts and Brier scores per line."""
    checks = _lines(history / CHECKS)
    out = {"n_days": len(checks), "min_n": MIN_N, "since": checks[0]["day"] if checks else None, "last": None,
           "noaa": [], "hf_flare": None, "kp_max_mae": None}
    if not checks:
        return out
    out["last"] = {k: checks[-1].get(k) for k in ("day", "issued", "read_at", "lead_h", "forecast", "observed",
                                                   "kp_max_error", "noaa")}
    by: dict[str, list] = {}
    for c in checks:
        for x in c.get("noaa") or []:
            by.setdefault(x["line"], []).append((x["p"], x["outcome"]))
    for name, pairs in by.items():
        out["noaa"].append({"line": name, "n": len(pairs), "events": sum(o for _, o in pairs),
                            "mean_p": round(sum(p for p, _ in pairs) / len(pairs), 3),
                            "brier": round(sum((p - o) ** 2 for p, o in pairs) / len(pairs), 4)})
    hf = [(x["p"], x["outcome"]) for c in checks for x in c.get("hf_flare") or []]
    if hf:
        out["hf_flare"] = {"n": len(hf), "events": sum(o for _, o in hf), "mean_p": round(sum(p for p, _ in hf) / len(hf), 3),
                           "brier": round(sum((p - o) ** 2 for p, o in hf) / len(hf), 4)}
    errs = [abs(c["kp_max_error"]) for c in checks if _num(c.get("kp_max_error")) is not None]
    if errs:
        out["kp_max_mae"] = round(sum(errs) / len(errs), 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--in", dest="inp", default=BASE_URL + "current.json", help="nf-swx/1 current.json: a URL or a file")
    ap.add_argument("--days-base", default=None, help="where days/<day>.json is read from (default: beside --in)")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--history", default=str(HISTORY))
    ap.add_argument("--now", default=None, help="UTC time to build for (tests)")
    ap.add_argument("--no-history", action="store_true", help="write the outlook only")
    a = ap.parse_args(argv)
    now = utc(a.now) or datetime.now(timezone.utc)
    try:
        cur = read_json(a.inp)
    except Exception as e:                      # the page then says the file could not be read
        print(f"swx: could not read {a.inp}: {type(e).__name__}")
        cur = None
    points_doc = json.loads(POINTS.read_text(encoding="utf-8"))
    geomag_doc = json.loads(GEOMAG.read_text(encoding="utf-8"))
    doc = build(cur, points_doc, geomag_doc, now)
    history = Path(a.history)
    if not a.no_history:
        base = a.days_base or a.inp.rsplit("/", 1)[0] + "/"
        stored = store_forecast(doc, history)
        n = resolve(history, point_rows(points_doc, geomag_doc), lambda d: read_json(f"{base}days/{d}.json"), now)
        print(f"swx: forecast {'stored' if stored else 'already stored or absent'}; {n} day(s) checked")
    doc["check"] = check_summary(history)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    st = doc["source"]
    print(f"swx: wrote {out} ({len(doc['points'])} points, {len(doc['noaa']['days'])} forecast days; "
          f"forecast {'ok' if st['forecast_ok'] else 'not usable'}, current readings {'ok' if st['now_ok'] else 'not usable'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
