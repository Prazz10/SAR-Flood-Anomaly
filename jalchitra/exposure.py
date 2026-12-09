"""
Who and what is exposed: people, critical facilities and roads.

* People — Meta / CIESIN High Resolution Settlement Layer (HRSL, ~30 m, public COGs on AWS), summed onto
  the Jalchitra grid. Read with HTTP range requests, so only the area's pixels are downloaded.
* Facilities & roads — OpenStreetMap via Overpass: hospitals/clinics, schools/universities, fire stations,
  police, shelters, power substations, water works, and the road network.
"""

from __future__ import annotations

import json
import math

import numpy as np

from . import tiles

HRSL_VRT = "/vsicurl/https://dataforgood-fb-data.s3.amazonaws.com/hrsl-cogs/hrsl_general/hrsl_general-latest.vrt"

FACILITY_TAGS = {
    "hospital": ("amenity", ["hospital", "clinic", "doctors"]),
    "school": ("amenity", ["school", "kindergarten", "college", "university"]),
    "emergency": ("amenity", ["fire_station", "police"]),
    "shelter": ("amenity", ["shelter", "community_centre", "townhall"]),
    "power": ("power", ["substation", "plant"]),
    "water": ("man_made", ["water_works", "wastewater_plant", "pumping_station"]),
}
ROAD_CLASSES = "motorway|trunk|primary|secondary|tertiary|unclassified|residential|motorway_link|trunk_link|primary_link|secondary_link"


def population(grid: tiles.Grid) -> np.ndarray | None:
    """People per grid cell (float32), or None if the layer can't be read."""
    try:
        import rasterio
        from rasterio.windows import from_bounds
    except ImportError:
        return None
    corners = grid.corners()
    west, east = corners[0][0], corners[1][0]
    north, south = corners[0][1], corners[2][1]
    try:
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_MAX_RETRY="3"):
            with rasterio.open(HRSL_VRT) as ds:
                win = from_bounds(west, south, east, north, ds.transform)
                a = ds.read(1, window=win, boundless=True, fill_value=0).astype(np.float64)
                tr = ds.window_transform(win)
    except Exception as e:
        print(f"[exposure] population unavailable: {e}")
        return None
    a = np.nan_to_num(a, nan=0.0)
    a[a < 0] = 0
    rows, cols = np.nonzero(a > 0)
    out = np.zeros((grid.height, grid.width), dtype=np.float64)
    if len(rows) == 0:
        return out.astype(np.float32)
    lon = tr.c + (cols + 0.5) * tr.a
    lat = tr.f + (rows + 0.5) * tr.e
    n = tiles.TILE * 2 ** grid.z
    gx = (lon + 180.0) / 360.0 * n - grid.x0
    lat_r = np.radians(np.clip(lat, -85.0511, 85.0511))
    gy = (1.0 - np.arcsinh(np.tan(lat_r)) / math.pi) / 2.0 * n - grid.y0
    r, c = gy.astype(int), gx.astype(int)
    ok = (r >= 0) & (r < grid.height) & (c >= 0) & (c < grid.width)
    np.add.at(out, (r[ok], c[ok]), a[rows[ok], cols[ok]])
    return out.astype(np.float32)


def overpass_query(west: float, south: float, east: float, north: float) -> str:
    bbox = f"{south:.5f},{west:.5f},{north:.5f},{east:.5f}"
    parts = []
    # sorted: a stable query string means a stable cache key (set order varies between runs)
    for key, values in sorted({(k, tuple(v)) for k, v in FACILITY_TAGS.values()}):
        rx = "|".join(values)
        parts.append(f'nwr["{key}"~"^({rx})$"]({bbox});')
    parts.append(f'way["highway"~"^({ROAD_CLASSES})$"]({bbox});')
    return f"[out:json][timeout:120];({''.join(parts)});out tags center geom;"


def parse_overpass(raw: dict) -> dict:
    facilities, roads = [], []
    for el in raw.get("elements", []):
        tags = el.get("tags", {})
        if "highway" in tags and el["type"] == "way" and el.get("geometry"):
            roads.append({"id": el["id"], "class": tags["highway"], "name": tags.get("name"),
                          "coords": [[round(p["lon"], 6), round(p["lat"], 6)] for p in el["geometry"]]})
            continue
        kind = next((k for k, (key, vals) in FACILITY_TAGS.items() if tags.get(key) in vals), None)
        if not kind:
            continue
        if el["type"] == "node":
            lon, lat = el["lon"], el["lat"]
        elif "center" in el:
            lon, lat = el["center"]["lon"], el["center"]["lat"]
        else:
            continue
        facilities.append({"id": f"{el['type'][0]}{el['id']}", "kind": kind,
                           "type": next(tags.get(k) for k, _ in [FACILITY_TAGS[kind]]),
                           "name": tags.get("name") or tags.get("name:en"), "lon": lon, "lat": lat})
    return {"facilities": facilities, "roads": roads}


if __name__ == "__main__":
    print(json.dumps(overpass_query(-75.92, 8.72, -75.84, 8.79))[:400])
