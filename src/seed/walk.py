# SPDX-License-Identifier: AGPL-3.0-or-later
"""One walk over a field: many photos, each with its time and place, read as one field (元は fieldnotes の walk.py).

The farmer walks each field on the same route and shoots 20-50 photos with the phone's location on. This
module says where each photo was taken, in words Claude and the farmer both read ("NW corner", "middle",
"S edge"):

* relative to the field's parcel (筆ポリゴン, parcel.geojson in the field's folder) when it holds at least
  half of the photo points;
* else relative to the walk's own extent, and then each photo says whether it lies in the parcel or how far
  outside it ("outside the parcel, 35 m S"), so that a corner of the walk is never read as a corner of the
  field (Niihama, 2026-10-29: 2 of 24 photos in the parcel, the reading's "S edge" 30-40 m S of it);
* without GPS, by walk order only ("3 of 42").

Each photo is labelled "3 of 42, 10:21, NW corner, facing W"; the reading uses the same numbers and words.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

PARCEL_FILE = (
    "parcel.geojson"  # the 筆ポリゴン the field lies in (GeoJSON geometry), from the lookup or the import
)
EARTH_M_PER_DEG = 111_320.0
ONE_SPOT_M = 3.0  # photo points closer than this (the phone's GPS error) are one spot
GRID = [
    ["NW corner", "N edge", "NE corner"],
    ["W edge", "middle", "E edge"],
    ["SW corner", "S edge", "SE corner"],
]
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]

Box = tuple[float, float, float, float]  # west, south, east, north (degrees)
Ring = list[list[float]]


def sample(items: list, k: int) -> list:
    """k items spread evenly along the walk (all of them when k covers it)."""
    if k >= len(items):
        return list(items)
    if k <= 0:
        return []
    if k == 1:
        return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (k - 1))] for i in range(k)]


# ---- where a photo was taken ----------------------------------------------


class ParcelUnreadable(ValueError):
    """parcel.geojson is there but not a shape we can read (no coordinates, a point without two numbers, ...)."""


def _point(p) -> list[float]:
    """The first two numbers of a GeoJSON position (lon, lat); a height after them is allowed and dropped."""
    if not isinstance(p, list | tuple) or len(p) < 2 or any(isinstance(v, bool) for v in p[:2]):
        raise ParcelUnreadable("a position needs two numbers")
    try:
        x, y = float(p[0]), float(p[1])
    except (TypeError, ValueError) as e:
        raise ParcelUnreadable("a position needs two numbers") from e
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ParcelUnreadable("a position needs two finite numbers")
    return [x, y]


def _ring(ring) -> Ring:
    if not isinstance(ring, list | tuple):
        raise ParcelUnreadable("a ring is a list of positions")
    return [_point(p) for p in ring]


def _rings(geom: dict) -> list[list[list[float]]]:
    try:
        if geom.get("type") == "Polygon":
            return [_ring(geom["coordinates"][0])]
        if geom.get("type") == "MultiPolygon":
            return [_ring(poly[0]) for poly in geom["coordinates"]]
    except (KeyError, IndexError, TypeError) as e:  # coordinates が無い、空、形が違う
        raise ParcelUnreadable(f"{geom.get('type')} without readable coordinates") from e
    return []


def parcels(field_root: Path) -> list[Ring]:
    """The outer rings of the field's parcel (parcel.geojson: a GeoJSON geometry, or a Feature holding one).

    Each position is cut to its first two numbers (GeoJSON allows a height after them). A Polygon or
    MultiPolygon whose coordinates cannot be read raises ParcelUnreadable (fieldctx says so in one line and goes
    on as if there were no parcel); no file, unreadable JSON or another type of geometry gives [].
    """
    p = Path(field_root) / PARCEL_FILE
    if not p.exists():
        return []
    try:
        geom = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return []
    geom = geom.get("geometry", geom) if isinstance(geom, dict) else {}
    return _rings(geom) if isinstance(geom, dict) else []


def save_parcel(field_root: Path, geometry: dict) -> Path:
    p = Path(field_root) / PARCEL_FILE
    p.write_text(json.dumps(geometry, ensure_ascii=False) + "\n", encoding="utf-8")
    return p


def inside(lon: float, lat: float, ring: list[list[float]]) -> bool:
    hit = False
    for p1, p2 in zip(ring, ring[1:] + ring[:1]):
        (x1, y1), (x2, y2) = p1[:2], p2[:2]  # a height after the two numbers is dropped
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _bounds(points: list[tuple[float, float]]) -> Box:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def frame(points: list[tuple[float, float]], rings: list[Ring]) -> tuple[Box, str, Ring | None] | None:
    """The frame the positions are given in, what it is ("parcel" or "walk": the parcel holding
    at least half the points, else the points' own extent), and the parcel ring the photos are
    measured against (the one holding most of them; None when the farm has no parcel)."""
    if not points:
        return None
    best = max(rings, key=lambda r: sum(inside(x, y, r) for x, y in points), default=None)
    if best and 2 * sum(inside(x, y, best) for x, y in points) >= len(points):
        return _bounds([(p[0], p[1]) for p in best]), "parcel", best
    return _bounds(points), "walk", best


def outside(lon: float, lat: float, ring: list[list[float]]) -> tuple[int, str] | None:
    """How far outside the parcel a point lies, in metres, and which way from it (the direction
    from the nearest point of the parcel's edge); None when the point is inside."""
    if inside(lon, lat, ring):
        return None
    m_lon = EARTH_M_PER_DEG * math.cos(math.radians(lat))
    best = None
    for p1, p2 in zip(ring, ring[1:] + ring[:1]):
        (x1, y1), (x2, y2) = p1[:2], p2[:2]
        ax, ay = (x1 - lon) * m_lon, (y1 - lat) * EARTH_M_PER_DEG  # the segment, in metres from the point
        bx, by = (x2 - lon) * m_lon, (y2 - lat) * EARTH_M_PER_DEG
        dx, dy = bx - ax, by - ay
        t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
        nx, ny = ax + t * dx, ay + t * dy  # nearest point of the segment, relative to the photo
        d = math.hypot(nx, ny)
        if best is None or d < best[0]:
            best = (d, nx, ny)
    d, nx, ny = best
    return max(1, round(d)), facing(math.degrees(math.atan2(-nx, -ny)))  # from the edge towards the photo


def place(lon: float, lat: float, frame: Box) -> str:
    """Which ninth of the frame the point lies in; an axis shorter than a GPS error counts as the middle."""
    w, s, e, n = frame
    m_lon = EARTH_M_PER_DEG * math.cos(math.radians((s + n) / 2))

    def third(v, lo, hi, m_per_deg):
        if (hi - lo) * m_per_deg < ONE_SPOT_M:
            return 1
        f = (v - lo) / (hi - lo)
        return 0 if f < 1 / 3 else 2 if f > 2 / 3 else 1

    return GRID[2 - third(lat, s, n, EARTH_M_PER_DEG)][third(lon, w, e, m_lon)]


def facing(deg: float | None) -> str | None:
    return None if deg is None else COMPASS[round(deg % 360 / 45) % 8]


def labels(found: list[dict], rings: list[Ring]) -> dict[str, str]:
    """File name -> "3 of 42, 10:21, NW corner, facing W", for the photos of one walk.
    found: one dict per photo in walk order: file, time ("10:21:33"), lat, lon, facing (degrees), any may be None."""
    points = [(e["lon"], e["lat"]) for e in found if e.get("lat") is not None]
    fr = frame(points, rings)
    out = {}
    for i, e in enumerate(found, start=1):
        parts = [f"{i} of {len(found)}"]
        if e.get("time"):
            parts.append(e["time"][:5])
        if fr and e.get("lat") is not None:
            parts.append(place(e["lon"], e["lat"], fr[0]))
            if fr[1] == "walk" and fr[2]:  # the walk's words, so say where the parcel is
                off = outside(e["lon"], e["lat"], fr[2])
                parts.append(f"outside the parcel, {off[0]} m {off[1]}" if off else "in the parcel")
        if f := facing(e.get("facing")):
            parts.append(f"facing {f}")
        out[e["file"]] = ", ".join(parts)
    return out


def frame_note(found: list[dict], rings: list[Ring]) -> str:
    """One sentence for the prompt: what the positions are relative to."""
    points = [(e["lon"], e["lat"]) for e in found if e.get("lat") is not None]
    f = frame(points, rings)
    if not f:
        return "The photos carry no location; they are numbered in the order the farmer walked."
    what = (
        "the farm parcel (筆ポリゴン) the photos lie in" if f[1] == "parcel" else "the area the walk covered"
    )
    text = (
        f"The photos are numbered in the order the farmer walked; {len(points)} of {len(found)} carry GPS, "
        f"and their positions (NW corner, middle, S edge ...) are relative to {what}."
    )
    if f[1] == "walk" and f[2]:
        n_in = sum(inside(x, y, f[2]) for x, y in points)
        text += (
            f" They are the walk's corners and edges, not the field's: only {n_in} of {len(points)} lie in "
            "the farm's parcel (筆ポリゴン), and every other photo says how far outside it was taken and "
            "which way. A zone seen only in photos outside the parcel is not on this field: write "
            '"outside the parcel" with the distance in its line (e.g. "outside the parcel, 30-40 m S") '
            "and never a corner or edge of the field."
        )
    return text
