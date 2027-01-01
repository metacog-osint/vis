"""How often stations reached candidate test levels for wind, heat and cold, from the raw reports in history/metar.

    python research/test-thresholds/levels.py

Each station-day from 19 Nov to 6 Dec 2026 is resolved by the scoring rule (tools/verify.py resolve_level: two
consecutive 3-hourly steps, a run may finish on the next day's 00 UTC step). The wind is read from the raw text. The
public raw reports stop at 7 Dec 2026, so the last day is 6 Dec. forecast.TESTS holds the most severe level of each
hazard here that at least three stations reached.
"""
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import forecast  # noqa: E402
import metar  # noqa: E402
import verify  # noqa: E402

FIRST, DAYS = datetime(2026, 11, 19), 18
CANDIDATES = {"wind": (30, 35, 40, 45, 50), "heat": (30, 32, 34, 35, 36, 38), "cold": (2, 0, -2, -5, -8)}


def main():
    points = forecast.expand_points(forecast.load_zones())
    events = {(h, t): Counter() for h, levels in CANDIDATES.items() for t in levels}
    for k in range(DAYS):
        day = (FIRST + timedelta(days=k)).strftime("%Y-%m-%d")
        around = [(FIRST + timedelta(days=k + j)).strftime("%Y-%m-%d") for j in (-1, 0, 1)]
        reports = metar.load_range(str(ROOT / "history" / "metar"), around)
        for z in points:
            for (h, t), seen in events.items():
                outcome = verify.resolve_level(verify.SCORED_DEFS[h], t, verify.steps_for(day, None),
                                               reports.get(z["icao"], []), verify.carried_steps(day, 1))[0]
                seen[z["icao"]] += outcome == 1
    for (h, t), seen in events.items():
        reached = [(i, n) for i, n in seen.most_common() if n]
        print(f"{h:5} {t:>3} {verify.UNITS[h]:5} {sum(seen.values()):4} station-days at {len(reached):2} stations  "
              + ", ".join(f"{i} {n}" for i, n in reached[:5]))


if __name__ == "__main__":
    main()
