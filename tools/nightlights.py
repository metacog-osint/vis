"""Night lights near each point, read from Blackout's published record (BO-WP-5, BO-IND-15).

Blackout reads NASA's Black Marble night radiance over 23 watched cities and publishes, per city, the newest clear
night, its median over the 14 nights before it, the change, and a state. Vis does not read Black Marble itself:
for each point it takes the nearest of those cities within MAX_KM and shows that city's values in the point's
pop-up, attributed to Blackout. A point with no city near it gets `null`, which the pop-up says plainly.

    night_lights(points, snapshot)  ->  {point id: {...} or None}
    fetch_snapshot()                ->  Blackout's data/snapshot.json (the nightlights block is what is used)

Standard library only. A failed fetch is context lost, never a stopped build (tools/locations.py catches it).
"""
from __future__ import annotations

import math

import fetch

SNAPSHOT_URL = "https://blackout.theintelligence.company/data/snapshot.json"
PAGE = "https://blackout.theintelligence.company/"
MAX_KM = 60
SOURCE = {"id": "blackout-night-lights", "name": "Blackout night lights (NASA Black Marble VJ146A2, NOAA-20 VIIRS)",
          "url": PAGE, "licence": "NASA Earth science data: no restrictions on use; near-real-time data are provided "
          "as is and NASA advises against tactical or local-scale use",
          "attribution": "Night lights: Blackout, from NASA Black Marble (VJ146A2 and its near-real-time version, "
          "NASA LANCE)"}
STATES = {
    "darker": "much darker than its recent nights (Blackout's rule: 40% or more below the median)",
    "normal": "within its usual range",
    "too_dark": "too dim to compare (the baseline is under 1 nW/cm2/sr)",
    "stale": "no clear night in the last 3 days, so no comparison",
    "no_baseline": "too few clear nights yet to set a baseline",
}


def km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def fetch_snapshot(opener=None):
    return fetch.get_json(SNAPSHOT_URL, timeout=90, tries=2, wait_s=10, opener=opener)


def city_view(city, dist_km, read_at):
    a = city.get("assessment") or {}
    last = a.get("latest") or {}
    return {
        "city": city.get("name"), "city_id": city.get("id"), "distance_km": round(dist_km),
        "state": a.get("state"), "state_text": STATES.get(a.get("state")),
        "night": last.get("date"), "radiance": last.get("mean"), "clear_fraction": last.get("clear"),
        "baseline_median": a.get("baseline_median"), "baseline_nights": a.get("baseline_nights"),
        "change": a.get("change"), "age_days": a.get("age_days"), "newest_night_read": a.get("newest_night"),
        "product": "near real time" if last.get("product") == "VJ146A2_NRT" else ("standard" if last.get("product") else None),
        "unit": "nW/cm2/sr", "read_at": read_at, "page": PAGE,
    }


def night_lights(points, snapshot):
    """Nearest watched city within MAX_KM for each point, or None. A snapshot without the block gives all None."""
    nl = (snapshot or {}).get("nightlights") or {}
    cities = [c for c in nl.get("cities") or [] if c.get("lat") is not None and c.get("lon") is not None]
    out = {}
    for p in points:
        best = min(((km(p["lat"], p["lon"], c["lat"], c["lon"]), c) for c in cities), key=lambda t: t[0], default=None)
        out[p["id"]] = city_view(best[1], best[0], nl.get("read_at")) if best and best[0] <= MAX_KM else None
    return out
