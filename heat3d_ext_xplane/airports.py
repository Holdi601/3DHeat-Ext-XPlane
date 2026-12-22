"""
The airport a flight starts at, from X-Plane's own airport list on the user's machine
(`<X-Plane>/Resources/default data/earth_aptmeta.dat`: ICAO, region, latitude, longitude, elevation, ...).
Only an airport within `NEAR_M` of the first fix names the flight's map; otherwise the map stays `unknown-map`.
"""

from __future__ import annotations

import math
from pathlib import Path

NEAR_M = 10_000.0


def meta_file(install: Path) -> Path:
    return install / "Resources" / "default data" / "earth_aptmeta.dat"


def load(path: Path) -> list[tuple[str, str, float, float]]:
    out = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for ln in text.splitlines():
        p = ln.split()
        if len(p) < 4:
            continue
        try:
            lat, lon = float(p[2]), float(p[3])
        except ValueError:
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            out.append((p[0], p[1], lat, lon))
    return out


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(h)))


def nearest(airports, lat: float, lon: float, within: float = NEAR_M) -> tuple[str, str, float] | None:
    """(ICAO, region, metres) of the nearest airport within `within`, else None."""
    best = None
    for icao, region, a, o in airports:
        if abs(a - lat) > 0.5:
            continue
        d = distance_m(lat, lon, a, o)
        if d <= within and (best is None or d < best[2]):
            best = (icao, region, d)
    return best
