"""Build the complete digital-twin payload for one area of interest."""

from __future__ import annotations

import base64
import io
import hashlib
import json
import time

import numpy as np
from scipy import ndimage

from . import exposure, history, terrain, tiles

ZOOM = 13          # ~19 m cells at the equator, ~14 m at 45°; source DEM is ~30 m
PAD_FRACTION = 0.25
DEFAULT_DEM = "glo30"   # Copernicus GLO-30; falls back to AWS Terrarium tiles
RUNOFF_COEFFICIENT = 0.5  # share of storm rain that runs off into hollows (mixed urban/rural)  # hydrology is computed on a larger window to avoid edge effects


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def analyse_area(lon: float, lat: float, size_km: float = 8.0, stream_km2: float = 1.0, dem_source: str = DEFAULT_DEM) -> dict:
    size_km = float(min(max(size_km, 2.0), 16.0))
    key = hashlib.sha1(f"{lon:.4f},{lat:.4f},{size_km:.1f},{stream_km2:.2f},{dem_source},v9".encode()).hexdigest()[:16]
    cache = tiles.CACHE_DIR / "aoi" / f"{key}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))

    t0 = time.time()
    history.reset_failures()
    view = tiles.Grid.around(lon, lat, size_km, ZOOM)
    pad = int(view.width * PAD_FRACTION)
    big = tiles.Grid(view.z, view.x0 - pad, view.y0 - pad, view.width + 2 * pad, view.height + 2 * pad)

    dem, dem_used = None, "terrarium"
    if dem_source == "glo30":
        dem = tiles.elevation_glo30(big)
        if dem is not None:
            dem = np.where(np.isnan(dem), tiles.elevation(big), dem).astype(np.float64) if np.isnan(dem).any() else dem.astype(np.float64)
            dem_used = "glo30"
    if dem is None:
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

    # rain ponding: each hollow (filled depression) not on a stream fills from its own catchment
    labels, n_basins = ndimage.label(pond_v > 0.02, structure=np.ones((3, 3)))
    if n_basins:
        on_stream = np.unique(labels[drain_v & (labels > 0)])
        labels[np.isin(labels, on_stream)] = 0
        keep = np.unique(labels[labels > 0])
        remap = np.zeros(n_basins + 1, dtype=np.int32)
        remap[keep] = np.arange(1, len(keep) + 1, dtype=np.int32)
        labels = remap[labels]
        upstream = ndimage.maximum(acc_v, labels, index=np.arange(1, len(keep) + 1)) if len(keep) else []
    else:
        upstream = []
    rainfall = history.rainfall_record(lon, lat)
    people = exposure.population(view)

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

    rivers, river_idx = _other_rivers(hydro, occ, view, pad, crop, stage_v, occ_v, acc_v, (int(r), int(c)), discharge)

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
            "river_u8": _b64(river_idx.astype(np.uint8)),
            "basin_i32": _b64(labels.astype("<i4")),
            "people_dp_u16": _b64(np.clip(np.rint(people * 10), 0, 65535).astype("<u2")) if people is not None else None,
            "basin_upstream_cells": [int(u) for u in np.asarray(upstream)],
        },
        "stats": {
            "elevation_range_m": [round(float(dem_v.min()), 1), round(float(dem_v.max()), 1)],
            "ever_wet_pct": round(float((occ_v > 0).mean() * 100), 2),
            "permanent_water_pct": round(float((occ_v >= 75).mean() * 100), 2),
            "people_total": None if people is None else int(round(float(people.sum()))),
            "stream_threshold_km2": stream_km2,
        },
        "river": {"lon": river_lon, "lat": river_lat, "upstream_km2_in_window": round(float(acc_v[r, c]) * cell_m ** 2 / 1e6, 1)},
        "calibration": calibration,
        "discharge": discharge,
        "rating": rating,
        "rivers": rivers,
        "rainfall": rainfall,
        "runoff_coefficient": RUNOFF_COEFFICIENT,
        "dem_source": dem_used,
        "elapsed_s": round(time.time() - t0, 1),
    }
    # A record missing only because a free API was rate-limited or offline must not be cached for
    # good: the next visit retries. (Terrain, water and population tiles stay cached on disk.)
    result["incomplete"] = history.failure_count() > 0
    if not result["incomplete"]:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(result), encoding="utf-8")
    return result


# ---------------------------------------------------------------- per-river levels
MAX_EXTRA_RIVERS = 4
# Leopold & Maddock (1953) hydraulic geometry: depth ∝ Q^0.4. For the same return period, a river rises
# (ΔQ_river / ΔQ_main)^0.4 as much as the main (calibrated) river, ΔQ = flow above normal.
HYDRAULIC_DEPTH_EXP = 0.4
MIN_RIVER_CELLS = 40


def _same_river(a: dict, b: dict) -> bool:
    """GloFAS cells are 0.05°, so a wide river spans several: same station or 10-year flow within 30 %."""
    if abs(a["station"]["lat"] - b["station"]["lat"]) < 1e-3 and abs(a["station"]["lon"] - b["station"]["lon"]) < 1e-3:
        return True
    qa, qb = a["return_levels"]["10"], b["return_levels"]["10"]
    return abs(qa - qb) <= 0.3 * max(qa, qb)


def _other_rivers(hydro, occ, view, pad, crop, stage_v, occ_v, acc_v, main_rc, main_discharge):
    """
    Give every other major river in the window its own flow record, return periods and calibrated level.
    Major rivers = connected stream cells that feel the full rise (permanent water / large catchments),
    labelled on the padded window so a river leaving the view keeps one identity.
    Returns (river list, per-cell index into [main, *rivers]).
    """
    major = hydro.drainage & (hydro.reach_factor >= 0.999)
    labels, n = ndimage.label(major, structure=np.ones((3, 3)))
    lab_v = labels[crop]
    main_label = int(lab_v[main_rc]) if lab_v[main_rc] else 0
    sizes = ndimage.sum(np.ones_like(lab_v), lab_v, index=np.arange(1, n + 1)) if n else []
    cands = [(int(sz), k + 1) for k, sz in enumerate(sizes) if sz >= MIN_RIVER_CELLS and k + 1 != main_label]
    cands.sort(reverse=True)
    rivers, keep_labels = [], {}
    for _, lab in cands[:MAX_EXTRA_RIVERS]:  # each candidate costs one 40-year record request
        if len(rivers) >= MAX_EXTRA_RIVERS:
            break
        cells = np.argwhere(lab_v == lab)
        rr, cc = cells[np.argmax(acc_v[lab_v == lab])]
        lon, lat = view.cell_lonlat(int(rr), int(cc))
        rec = history.discharge_record(lon, lat)
        if rec is None or any(_same_river(rec, o) for o in [main_discharge] + [x["discharge"] for x in rivers] if o):
            continue  # the same river seen in a neighbouring GloFAS cell: it follows that river's level
        keep_labels[lab] = len(rivers) + 1
        rivers.append({"label": lab, "lon": lon, "lat": lat, "discharge": rec})
    full_lab = np.zeros_like(labels)
    for lab, idx in keep_labels.items():
        full_lab[labels == lab] = idx
    river_idx = terrain.assign_rivers(hydro.order, hydro.receiver, full_lab)[crop]
    out = []
    for k, rv in enumerate(rivers, start=1):
        d = rv["discharge"]
        out.append({"lon": rv["lon"], "lat": rv["lat"], "station": d["station"], "q_normal": d["q_normal"],
                    "gumbel": d["gumbel"], "return_levels": d["return_levels"], "cells": int((river_idx == k).sum()),
                    "depth_exponent": HYDRAULIC_DEPTH_EXP})
    return out, river_idx


# ---------------------------------------------------------------- export
WEB_MERCATOR_HALF = 20037508.342789244


def load_area(area_id: str) -> dict | None:
    path = tiles.CACHE_DIR / "aoi" / f"{area_id}.json"
    if not area_id.isalnum() or not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def export_flood(area: dict, depth_cm: np.ndarray, fmt: str, meta: dict) -> tuple[bytes, str, str]:
    """Write the scenario's depth grid as GeoTIFF (EPSG:3857, metres) or GeoJSON depth-class polygons (EPSG:4326)."""
    import rasterio
    from rasterio.features import shapes
    from rasterio.transform import from_origin
    from rasterio.warp import transform_geom

    g = area["grid"]
    res = 2 * WEB_MERCATOR_HALF / (tiles.TILE * 2 ** g["zoom"])
    tl = tiles.lonlat_to_global_px(*g["corners"][0], g["zoom"])
    transform = from_origin(-WEB_MERCATOR_HALF + round(tl[0]) * res, WEB_MERCATOR_HALF - round(tl[1]) * res, res, res)
    depth = depth_cm.reshape(g["height"], g["width"]).astype(np.float32) / 100.0
    stem = f"jalchitra_{area['id']}_river{meta.get('stage_m', 0):.2f}m_rain{meta.get('rain_mm', 0):.0f}mm"
    tags = {k: str(v) for k, v in meta.items()}
    if fmt == "geotiff":
        buf = io.BytesIO()
        with rasterio.MemoryFile() as mem:
            with mem.open(driver="GTiff", height=depth.shape[0], width=depth.shape[1], count=1, dtype="float32",
                          crs="EPSG:3857", transform=transform, nodata=0.0, compress="deflate") as ds:
                ds.write(depth, 1)
                ds.update_tags(**tags, units="metres of water", source="Jalchitra")
            buf.write(mem.read())
        return buf.getvalue(), "image/tiff", stem + ".tif"
    classes = np.digitize(depth, [0.005, 0.5, 1.5, 3.0]).astype(np.uint8)  # 0 dry, 1 <0.5 m, 2 0.5–1.5, 3 1.5–3, 4 >3
    labels = {1: "0–0.5 m", 2: "0.5–1.5 m", 3: "1.5–3 m", 4: "over 3 m"}
    feats = []
    for geom, val in shapes(classes, mask=classes > 0, transform=transform):
        feats.append({"type": "Feature", "properties": {"depth_class": labels[int(val)]},
                      "geometry": transform_geom("EPSG:3857", "EPSG:4326", geom, precision=6)})
    fc = {"type": "FeatureCollection", "properties": meta, "features": feats}
    return json.dumps(fc).encode(), "application/geo+json", stem + ".geojson"
