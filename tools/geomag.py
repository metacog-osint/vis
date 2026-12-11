"""Magnetic latitude of a ground point from the International Geomagnetic Reference Field (IGRF-14).

    python tools/geomag.py                 # the table for config/points.json, at today's date
    python tools/geomag.py --write         # also writes config/geomag.json (read by tools/swx.py)

Three numbers per point, all in degrees, north positive:

- `qd`: quasi-dipole latitude (Richmond 1995, J. Geomag. Geoelectr. 47, 191). The field line through the point is
  traced to its apex, the highest point above the ellipsoid, at height hA; the latitude is
  acos(sqrt((Re + h) / (Re + hA))) with Re = 6371.2 km and h the point's own height (0 here), signed by the hemisphere.
  It is the latitude the aurora and the low-latitude ionosphere are ordered by, and the one the space weather rules
  use.
- `dip`: dip latitude, atan(tan(I) / 2) from the field's inclination I at the ground.
- `dipole`: latitude from the centred dipole (the first three coefficients) alone; for comparison only.

The coefficients in config/igrf14.json are the 2025.0 main field and its 2025-2030 secular variation, from the table
NOAA NCEI serves for IAGA (https://www.ngdc.noaa.gov/IAGA/vmod/coeffs/igrf14coeffs.txt). Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COEFFS = ROOT / "config" / "igrf14.json"
OUT = ROOT / "config" / "geomag.json"
RE = 6371.2                       # km, the IGRF reference radius
WGS_A, WGS_B = 6378.137, 6356.7523142
D2R, R2D = math.pi / 180, 180 / math.pi
METHOD = "vis-geomag/1"


def decimal_year(t: datetime) -> float:
    start = datetime(t.year, 1, 1, tzinfo=timezone.utc)
    end = datetime(t.year + 1, 1, 1, tzinfo=timezone.utc)
    return t.year + (t - start).total_seconds() / (end - start).total_seconds()


def load_coeffs(year: float, path: Path = COEFFS):
    """{(n, m): (g, h)} at `year`, moved from the epoch by the secular variation. The model's own span is 5 years."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    dt = year - doc["epoch"]
    if not -1.0 <= dt <= 6.0:
        raise ValueError(f"IGRF-14 coefficients are for {doc['epoch']:.0f} to {doc['epoch'] + 5:.0f}, not {year:.1f}")
    return {(n, m): (g + dt * dg, h + dt * dh) for n, m, g, h, dg, dh in doc["gh"]}, doc


def geocentric(lat: float, h_km: float = 0.0):
    """Geodetic latitude and height -> (r km, colatitude rad, angle between the geodetic and geocentric verticals)."""
    la = math.radians(lat)
    e2 = 1 - (WGS_B / WGS_A) ** 2
    n = WGS_A / math.sqrt(1 - e2 * math.sin(la) ** 2)
    p = (n + h_km) * math.cos(la)
    z = (n * (1 - e2) + h_km) * math.sin(la)
    r = math.hypot(p, z)
    gc = math.atan2(z, p)
    return r, math.pi / 2 - gc, la - gc


def height_km(r: float, theta: float) -> float:
    """Height above the WGS 84 ellipsoid of a point at geocentric radius r and colatitude theta (to about 0.1 km)."""
    gc = math.pi / 2 - theta
    return r - WGS_A * WGS_B / math.hypot(WGS_B * math.cos(gc), WGS_A * math.sin(gc))


def field(gh: dict, r: float, theta: float, phi: float, nmax: int = 13):
    """Geocentric field components (Br outward, Btheta southward, Bphi eastward), nT, from Schmidt semi-normalised
    coefficients. theta is clamped off the poles, where Bphi's 1/sin(theta) has no value."""
    theta = min(max(theta, 1e-6), math.pi - 1e-6)
    ct, st = math.cos(theta), math.sin(theta)
    P = {(0, 0): 1.0}
    dP = {(0, 0): 0.0}
    for n in range(1, nmax + 1):
        for m in range(0, n + 1):
            if n == m:
                k = math.sqrt(1 - 1 / (2 * n)) if n > 1 else 1.0
                P[n, n] = k * st * P[n - 1, n - 1]
                dP[n, n] = k * (st * dP[n - 1, n - 1] + ct * P[n - 1, n - 1])
            else:
                a = (2 * n - 1) / math.sqrt(n * n - m * m)
                b = math.sqrt(((n - 1) ** 2 - m * m) / (n * n - m * m)) if n > 1 else 0.0
                p2, d2 = P.get((n - 2, m), 0.0), dP.get((n - 2, m), 0.0)
                P[n, m] = a * ct * P[n - 1, m] - b * p2
                dP[n, m] = a * (ct * dP[n - 1, m] - st * P[n - 1, m]) - b * d2
    br = bt = bp = 0.0
    for n in range(1, nmax + 1):
        f = (RE / r) ** (n + 2)
        for m in range(0, n + 1):
            g, h = gh.get((n, m), (0.0, 0.0))
            c, s = math.cos(m * phi), math.sin(m * phi)
            br += (n + 1) * f * (g * c + h * s) * P[n, m]
            bt -= f * (g * c + h * s) * dP[n, m]
            bp += f * m * (g * s - h * c) * P[n, m] / st
    return br, bt, bp


def inclination(gh: dict, lat: float, lon: float) -> float:
    """Inclination at the ground, degrees, positive where the field points down (the northern magnetic hemisphere)."""
    r, theta, d = geocentric(lat)
    br, bt, bp = field(gh, r, theta, math.radians(lon))
    north = -bt * math.cos(d) - br * math.sin(d)      # rotate the geocentric components to the geodetic frame
    down = -br * math.cos(d) + bt * math.sin(d)
    return math.atan2(down, math.hypot(north, bp)) * R2D


def apex_height(gh: dict, lat: float, lon: float) -> float:
    """Height above the ellipsoid (km) of the apex of the field line through the ground point: the line is followed
    upward with a midpoint step until its height stops rising."""
    r, theta, _ = geocentric(lat)
    phi = math.radians(lon)
    br, _, _ = field(gh, r, theta, phi)
    sign = 1.0 if br > 0 else -1.0                    # the direction along the line in which r grows
    h_prev = height_km(r, theta)
    for _ in range(200000):
        step = min(max(0.5, 0.01 * (h_prev + 20.0)), 200.0)

        def deriv(rr, tt, pp):
            b_r, b_t, b_p = field(gh, rr, tt, pp)
            b = math.sqrt(b_r * b_r + b_t * b_t + b_p * b_p)
            stt = max(math.sin(tt), 1e-6)
            return sign * b_r / b, sign * b_t / (b * rr), sign * b_p / (b * rr * stt)

        k1 = deriv(r, theta, phi)
        k2 = deriv(r + 0.5 * step * k1[0], theta + 0.5 * step * k1[1], phi + 0.5 * step * k1[2])
        r2, t2, p2 = r + step * k2[0], theta + step * k2[1], phi + step * k2[2]
        h = height_km(r2, t2)
        if h <= h_prev:
            return h_prev
        r, theta, phi, h_prev = r2, t2, p2, h
        if h_prev > 60 * RE:                           # an open line near a pole: no apex within reach
            return h_prev
    return h_prev


def latitudes(gh: dict, lat: float, lon: float) -> dict:
    inc = inclination(gh, lat, lon)
    ha = max(apex_height(gh, lat, lon), 0.0)
    qd = math.acos(math.sqrt(RE / (RE + ha))) * R2D * (1 if inc >= 0 else -1)
    g10, _ = gh[1, 0]
    g11, h11 = gh[1, 1]
    b0 = math.sqrt(g10 * g10 + g11 * g11 + h11 * h11)
    pole_colat = math.acos(-g10 / b0)
    pole_lon = math.atan2(-h11, -g11)
    la, lo = math.radians(lat), math.radians(lon)
    dipole = math.asin(math.sin(la) * math.cos(pole_colat) + math.cos(la) * math.sin(pole_colat) * math.cos(lo - pole_lon))
    return {"qd": round(qd, 1), "dip": round(math.atan(math.tan(math.radians(inc)) / 2) * R2D, 1),
            "dipole": round(dipole * R2D, 1), "inclination": round(inc, 1), "apex_km": round(ha)}


def all_points(points_doc: dict) -> list[dict]:
    """Every forecast point and alternate, then the space-weather-only points (`swx_points`), in file order."""
    out = []
    for z in points_doc.get("zones") or []:
        out.append({"zone": z["id"], "id": z.get("icao") or z["id"], "name": z["station"], "lat": z["lat"], "lon": z["lon"]})
        for a in z.get("alternates") or []:
            out.append({"zone": z["id"], "id": a.get("icao") or a["station"], "name": a["station"], "lat": a["lat"], "lon": a["lon"]})
        for a in z.get("swx_points") or []:
            out.append({"zone": z["id"], "id": a.get("icao") or a["station"], "name": a["station"], "lat": a["lat"],
                        "lon": a["lon"], "swx_only": True})
    return out


def build(points_doc: dict, when: datetime | None = None) -> dict:
    when = when or datetime.now(timezone.utc)
    year = round(decimal_year(when), 2)
    gh, doc = load_coeffs(year)
    pts = {}
    for p in all_points(points_doc):
        pts[p["id"]] = {"zone": p["zone"], "name": p["name"], "lat": p["lat"], "lon": p["lon"],
                        **latitudes(gh, p["lat"], p["lon"])}
    return {"method": METHOD, "model": doc["model"], "model_source": doc["source"], "epoch": year,
            "note": "Degrees, north positive. qd: quasi-dipole latitude (Richmond 1995) at the ground, the latitude "
                    "the space weather rules use. dip: atan(tan(inclination) / 2). dipole: centred-dipole latitude, "
                    "for comparison. apex_km: height of the top of the field line through the point.",
            "points": pts}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--points", default=str(ROOT / "config" / "points.json"))
    ap.add_argument("--write", action="store_true", help="write config/geomag.json")
    a = ap.parse_args(argv)
    doc = build(json.loads(Path(a.points).read_text(encoding="utf-8")))
    for pid, p in doc["points"].items():
        print(f"{pid:6} {p['name'][:28]:28} {p['lat']:8.3f} {p['lon']:9.3f}  qd {p['qd']:6.1f}  dip {p['dip']:6.1f}"
              f"  dipole {p['dipole']:6.1f}  apex {p['apex_km']:7d} km")
    if a.write:
        OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
