"""Night lights from Blackout's snapshot (tools/nightlights.py): nearest city within range, else None."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import nightlights  # noqa: E402

SNAP = {"nightlights": {"read_at": "2026-12-21T21:51:04Z", "cities": [
    {"id": "odesa", "name": "Odesa", "lat": 46.482, "lon": 30.723, "assessment": {
        "state": "normal", "change": -0.085, "baseline_median": 8.032, "baseline_nights": 6, "age_days": 3,
        "newest_night": "2026-12-18",
        "latest": {"date": "2026-12-18", "mean": 7.347, "clear": 0.975, "product": "VJ146A2_NRT"}}},
    {"id": "kyiv", "name": "Kyiv", "lat": 50.45, "lon": 30.523, "assessment": {"state": "no_baseline"}}]}}


class NightLights(unittest.TestCase):
    def test_nearest_city_in_range(self):
        r = nightlights.night_lights([{"id": "UKOO", "lat": 46.427, "lon": 30.676}], SNAP)["UKOO"]
        self.assertEqual((r["city"], r["state"], r["night"], r["product"]), ("Odesa", "normal", "2026-12-18", "near real time"))
        self.assertLess(r["distance_km"], 10)
        self.assertEqual(r["change"], -0.085)

    def test_none_when_no_city_near_or_no_block(self):
        far = [{"id": "x", "lat": 54.89, "lon": 20.59}]
        self.assertIsNone(nightlights.night_lights(far, SNAP)["x"])
        self.assertIsNone(nightlights.night_lights(far, {})["x"])
        self.assertIsNone(nightlights.night_lights(far, None)["x"])

    def test_sparse_assessment_does_not_raise(self):
        r = nightlights.night_lights([{"id": "k", "lat": 50.4, "lon": 30.5}], SNAP)["k"]
        self.assertEqual(r["state"], "no_baseline")
        self.assertIsNone(r["night"])


if __name__ == "__main__":
    unittest.main()
