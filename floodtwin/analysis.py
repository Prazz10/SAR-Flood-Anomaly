"""Build the complete digital-twin payload for one area of interest."""

from __future__ import annotations

import base64
import hashlib
import json
import time

import numpy as np

from . import history, terrain, tiles

ZOOM = 13          # ~19 m cells at the equator, ~14 m at 45°; source DEM is ~30 m
PAD_FRACTION = 0.25  # hydrology is computed on a larger window to avoid edge effects


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def analyse_area(lon: float, lat: float, size_km: float = 8.0, stream_km2: float = 1.0) -> dict:
    size_km = float(min(max(size_km, 2.0), 16.0))
    key = hashlib.sha1(f"{lon:.4f},{lat:.4f},{size_km:.1f},{stream_km2:.2f},v4".encode()).hexdigest()[:16]
    cache = tiles.CACHE_DIR / "aoi" / f"{key}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    t0 = time.time()
    view = tiles.Grid.around(lon, lat, size_km, ZOOM)
    pad = int(view.width * PAD_FRACTION)
    big = tiles.Grid(view.z, view.x0 - pad, view.y0 - pad, view.width + 2 * pad, view.height + 2 * pad)

    dem = tiles.elevation(big)
    occ = tiles.water_occurrence(big)
    cell_m = big.meters_per_pixel
    hydro = terrain.analyse(dem, permanent_water=occ >= 75, stream_area_km2=stream_km2, cell_m=cell_m)

    crop = (slice(pad, pad + view.height), slice(pad, pad + view.width))
    dem_v, occ_v, hand_v = dem[crop], occ[crop], hydro.hand[crop]
    acc_v, drain_v = hydro.accumulation[crop], hydro.drainage[crop]
    fac_v, pond_v = hydro.reach_factor[crop], hydro.pond[crop]
    # main-river rise at which each cell starts to flood
    known = (hand_v < terrain.UNKNOWN_HAND) & (fac_v > 0)
    stage_v = np.where(known, hand_v / np.maximum(fac_v, 1e-3), terrain.UNKNOWN_HAND)
    stage_v[stage_v > 600] = terrain.UNKNOWN_HAND

    calibration = history.calibrate_stage(stage_v, occ_v, main_river=fac_v >= 0.999)

    # main river: permanent water nearest the centre (big rivers enter from outside the window, so
    # in-window accumulation under-ranks them); otherwise the largest-accumulation stream cell
    perm = occ_v >= 75
    if perm.sum() >= 20:
        rr, cc = np.nonzero(perm)
        k = int(np.argmin((rr - view.height / 2) ** 2 + (cc - view.width / 2) ** 2))
        r, c = rr[k], cc[k]
    else:
        r, c = np.unravel_index(int(np.argmax(np.where(drain_v, acc_v, 0))), acc_v.shape)
    river_lon, river_lat = view.cell_lonlat(int(r), int(c))
    discharge = history.discharge_record(river_lon, river_lat)
    rating = history.link_stage_to_discharge(calibration, discharge)

    elev_min = float(np.floor(dem_v.min()))
    hand_cm = np.where(stage_v >= terrain.UNKNOWN_HAND, 65535,
                       np.clip(np.rint(stage_v * 100), 0, 65534)).astype("<u2")
    pond_cm = np.clip(np.rint(pond_v * 100), 0, 65535).astype("<u2")
    fac_u8 = np.clip(np.rint(fac_v * 255), 0, 255).astype(np.uint8)
    elev_dm = np.clip(np.rint((dem_v - elev_min) * 10), 0, 65535).astype("<u2")

    result = {
        "id": key,
        "center": [lon, lat],
        "size_km": size_km,
        "grid": {"width": view.width, "height": view.height, "cell_m": round(view.meters_per_pixel, 2),
                 "corners": view.corners(), "zoom": ZOOM},
        "layers": {
            "flood_stage_cm_u16": _b64(hand_cm),
            "reach_factor_u8": _b64(fac_u8),
            "pond_cm_u16": _b64(pond_cm),
            "elev_dm_u16": _b64(elev_dm),
            "elev_min_m": elev_min,
            "occurrence_u8": _b64(occ_v.astype(np.uint8)),
            "drainage_u8": _b64(drain_v.astype(np.uint8)),
        },
        "stats": {
            "elevation_range_m": [round(float(dem_v.min()), 1), round(float(dem_v.max()), 1)],
            "ever_wet_pct": round(float((occ_v > 0).mean() * 100), 2),
            "permanent_water_pct": round(float((occ_v >= 75).mean() * 100), 2),
            "stream_threshold_km2": stream_km2,
        },
        "river": {"lon": river_lon, "lat": river_lat, "upstream_km2_in_window": round(float(acc_v[r, c]) * cell_m ** 2 / 1e6, 1)},
        "calibration": calibration,
        "discharge": discharge,
        "rating": rating,
        "elapsed_s": round(time.time() - t0, 1),
    }
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(result), encoding="utf-8")
    return result
