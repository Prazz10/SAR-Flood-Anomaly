"""
Demo-mode AOI generator & cache manager for offline execution.

Creates a 200x200 pixel (30 m spacing, ~6 km x 6 km) Sentinel-1 VH backscatter cube
centered on each preset region, with realistic river channels, floodplains,
seasonal acquisitions (kept vs dropped), and multi-date event imagery.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.config import (
    CACHE_DIR,
    DATA_DIR,
    DEMO_COLS,
    DEMO_ROWS,
    get_region_presets,
)


def _aoi_bounds(center_lon: float, center_lat: float, rows: int, cols: int) -> Tuple[List[float], np.ndarray, np.ndarray]:
    """Build ~30m spacing lat/lon grid around center."""
    dlat = 30.0 / 111320.0
    dlon = 30.0 / (111320.0 * max(0.2, np.cos(np.deg2rad(center_lat))))
    half_h = 0.5 * rows * dlat
    half_w = 0.5 * cols * dlon
    west = center_lon - half_w
    east = center_lon + half_w
    south = center_lat - half_h
    north = center_lat + half_h
    lons = np.linspace(west + 0.5 * dlon, east - 0.5 * dlon, cols)
    # Row 0 = north (top), row -1 = south (bottom) for standard image orientation
    lats = np.linspace(north - 0.5 * dlat, south + 0.5 * dlat, rows)
    return [float(west), float(south), float(east), float(north)], lons, lats


def _build_timeline(start_year: int, end_year: int, seasonal_months: List[int], event_dates: List[str], seed: int) -> List[dict]:
    """Generate realistic 12-day Sentinel-1 repeat-cycle timeline with kept vs dropped flags."""
    rng = np.random.default_rng(seed)
    d = date(start_year, 1, 3) + timedelta(days=int(rng.integers(0, 11)))
    end_d = date(end_year, 12, 28)
    acq = []
    seen = set()

    while d <= end_d:
        ds = d.isoformat()
        seen.add(ds)
        kept = d.month in seasonal_months
        acq.append({
            "date": ds,
            "month": d.month,
            "year": d.year,
            "kept": kept,
            "is_event": ds in event_dates,
            "source": "S1A_IW_GRD_VH",
        })
        # Sentinel-1A/B 6-day or 12-day cadence
        step = 6 if (2017 <= d.year <= 2021 and rng.random() < 0.45) else 12
        d += timedelta(days=step)

    for ev in event_dates:
        if ev not in seen:
            dt = date.fromisoformat(ev)
            acq.append({
                "date": ev,
                "month": dt.month,
                "year": dt.year,
                "kept": dt.month in seasonal_months,
                "is_event": True,
                "source": "S1A_IW_GRD_VH",
            })

    acq.sort(key=lambda x: x["date"])
    return acq


def _region_spatial_fields(region: str, rows: int, cols: int, seed: int) -> dict:
    """Create coherent river, floodplain, and upland terrain masks for a region."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:rows, 0:cols]
    yn = (yy / rows) * 2.0 - 1.0
    xn = (xx / cols) * 2.0 - 1.0

    # Region-specific meandering river & valley axis
    if region == "cordoba":
        river_center = 0.28 * np.sin(2.6 * yn + 0.4) + 0.12 * np.cos(5.0 * yn)
        dist_river = np.abs(xn - river_center)
        tributary = np.abs(yn - (0.35 * xn - 0.15 + 0.14 * np.sin(4.0 * xn)))
        dist = np.minimum(dist_river, tributary * 1.35)
    elif region == "zagora":
        river_center = -0.22 * yn + 0.24 * np.sin(3.1 * xn - 0.5)
        dist_river = np.abs(yn - river_center)
        basin = np.sqrt((xn - 0.1) ** 2 + (yn + 0.05) ** 2) * 0.65
        dist = np.minimum(dist_river, basin)
    elif region == "nsw":
        river_center = 0.30 * np.sin(2.2 * xn) - 0.15 * np.cos(4.4 * xn)
        dist_river = np.abs(yn - river_center)
        creek = np.abs(xn - (0.25 + 0.18 * np.sin(3.5 * yn)))
        dist = np.minimum(dist_river, creek * 1.25)
    else:  # guangxi
        river_center = 0.22 * np.sin(3.4 * xn + 0.7) + 0.08 * yn
        dist_river = np.abs(yn - river_center)
        branch = np.abs(yn + 0.35 - 0.20 * np.cos(3.0 * xn))
        dist = np.minimum(dist_river, branch * 1.3)

    # Smooth spatial noise field (micro-topography)
    topo = (
        0.10 * np.sin(6.0 * xn + rng.uniform(0, 3)) * np.cos(5.0 * yn)
        + 0.06 * np.sin(13.0 * xn - 9.0 * yn)
        + 0.04 * rng.normal(0, 1, size=(rows, cols))
    )
    elev = dist + topo

    permanent_water = dist < 0.055
    flood_prone = (elev < 0.38) & (~permanent_water)
    urban_or_upland = elev >= 0.62

    return {
        "elev": elev,
        "dist": dist,
        "permanent_water": permanent_water,
        "flood_prone": flood_prone,
        "urban_or_upland": urban_or_upland,
    }


def generate_demo_cube(region: str, rows: int = DEMO_ROWS, cols: int = DEMO_COLS) -> Path:
    """
    Generate and save a complete demo SAR cube for `region` into app/cache/<region>/demo_cube.npz.
    """
    presets = get_region_presets()
    if region not in presets:
        raise ValueError(f"Unknown region: {region}")
    cfg = presets[region]
    seed_map = {"cordoba": 101, "zagora": 202, "nsw": 303, "guangxi": 404}
    seed = seed_map.get(region, 999)
    rng = np.random.default_rng(seed)

    center_lon, center_lat = cfg["center"]
    bbox, lons, lats = _aoi_bounds(center_lon, center_lat, rows, cols)

    timeline = _build_timeline(
        cfg["baseline_years"][0],
        cfg["baseline_years"][1],
        cfg["seasonal_months"],
        cfg["event_dates"],
        seed=seed,
    )
    kept_acq = [a for a in timeline if a["kept"]]
    kept_dates = [a["date"] for a in kept_acq]
    T = len(kept_dates)

    fields = _region_spatial_fields(region, rows, cols, seed=seed)
    elev = fields["elev"]
    perm_water = fields["permanent_water"]
    flood_prone = fields["flood_prone"]
    upland = fields["urban_or_upland"]

    # Base seasonal VH backscatter (dB) per pixel
    base_mean = np.where(
        perm_water,
        -24.0,
        np.where(upland, -12.8, -16.4 + 2.2 * np.clip(elev, 0.0, 1.0)),
    )
    # Add fine agricultural / landcover texture
    yy, xx = np.mgrid[0:rows, 0:cols]
    field_texture = 0.7 * np.sin(xx * 0.25) * np.cos(yy * 0.22)
    base_mean = np.where(perm_water, base_mean, base_mean + field_texture)

    base_std = np.where(perm_water, 0.9, np.where(upland, 1.15, 1.35))

    # Build (rows, cols, T) seasonal VH cube
    vh_cube = rng.normal(base_mean[..., None], base_std[..., None], size=(rows, cols, T)).astype(np.float32)

    # Seasonal drift across years + occasional historical floods in flood-prone pixels
    t_indices = np.arange(T)
    seasonal_wave = 0.65 * np.sin(2.0 * np.pi * (t_indices % 10) / 10.0)
    vh_cube += seasonal_wave[None, None, :].astype(np.float32)

    event_date_set = set(cfg["event_dates"])
    hist_non_event_idx = [idx for idx, d in enumerate(kept_dates) if d not in event_date_set]

    # Pick 5 historical flood dates affecting varying fractions of the floodplain
    n_hist_flood_dates = min(6, max(3, len(hist_non_event_idx) // 10))
    hist_flood_dates = rng.choice(hist_non_event_idx, size=n_hist_flood_dates, replace=False)
    for t_idx in hist_flood_dates:
        reach = rng.uniform(0.24, 0.39)
        affected = (elev < reach) & (~perm_water)
        dip = rng.normal(-22.2, 1.25, size=(rows, cols)).astype(np.float32)
        vh_cube[affected, t_idx] = dip[affected]

    # Inject target event scenes for each event_date
    event_dates = list(cfg["event_dates"])
    ref_masks = {}

    for ev_i, ev_date in enumerate(event_dates):
        if ev_date in kept_dates:
            t_idx = kept_dates.index(ev_date)
        else:
            # Should already be in kept_dates, fallback to last
            t_idx = T - 1

        # Evolving flood extent across multi-date events
        if len(event_dates) == 3:
            # Cordoba: onset (0.31), peak (0.38), recession (0.27)
            reach = [0.31, 0.38, 0.27][ev_i]
        elif len(event_dates) == 2:
            # Zagora: peak (0.37), recession (0.26)
            reach = [0.37, 0.26][ev_i]
        else:
            reach = 0.36

        true_flood = (elev < reach) & (~perm_water)
        # Normal non-flooded background on event date + realistic flood dip inside true_flood
        ev_scene = rng.normal(base_mean, base_std).astype(np.float32)
        # Add subtle soil moisture darkening near flood margin
        moist_margin = (elev >= reach) & (elev < reach + 0.08) & (~perm_water)
        ev_scene[moist_margin] -= rng.uniform(0.8, 2.2, size=int(moist_margin.sum())).astype(np.float32)
        ev_scene[true_flood] = rng.normal(-22.6, 1.25, size=int(true_flood.sum())).astype(np.float32)
        vh_cube[:, :, t_idx] = ev_scene

        # Reference mask (for regions with direct CEMS reference; none for Guangxi)
        if cfg["has_direct_reference"]:
            # CEMS at 30m has realistic boundary differences & occasional missed narrow fingers
            cems_mask = (fields["dist"] + 0.55 * (elev - fields["dist"]) < reach * 0.96) & (~perm_water)
            # Small realistic speckle/omission noise along edge
            edge_noise = rng.random((rows, cols)) > 0.05
            ref_masks[ev_date] = (cems_mask & edge_noise).astype(np.uint8)

    # Indirect hydro-meteorological evidence for Guangxi (GPM + ERA5-Land around 1 Oct 2025)
    indirect_evidence = None
    if region == "guangxi":
        ev_days = [date(2025, 9, 15) + timedelta(days=i) for i in range(30)]
        precip_mm = []
        soil_moisture = []
        sm = 0.29
        for dt in ev_days:
            # Typhoon peak Sep 28 - Oct 1, 2025
            delta_days = (dt - date(2025, 10, 1)).days
            if -4 <= delta_days <= 0:
                rain = float(max(0.0, 85.0 * np.exp(-0.35 * (delta_days + 1) ** 2) + rng.normal(0, 6)))
            else:
                rain = float(max(0.0, rng.exponential(3.5)))
            sm = float(np.clip(0.92 * sm + 0.08 * (0.28 + min(0.22, rain / 220.0)), 0.24, 0.49))
            precip_mm.append(round(rain, 2))
            soil_moisture.append(round(sm, 4))
        indirect_evidence = {
            "dates": [d.isoformat() for d in ev_days],
            "gpm_precip_mm_day": precip_mm,
            "era5_soil_moisture_m3_m3": soil_moisture,
            "event_date": "2025-10-01",
            "note": (
                "Demo hydro-meteorological series matching GPM IMERG precipitation & ERA5-Land "
                "root-zone soil moisture signature (indirect evidence only, not a reference mask)."
            ),
        }

    out_dir = CACHE_DIR / region
    out_dir.mkdir(parents=True, exist_ok=True)
    cube_path = out_dir / "demo_cube.npz"

    np.savez_compressed(
        cube_path,
        vh_cube=vh_cube,
        kept_dates=np.array(kept_dates),
        event_dates=np.array(event_dates),
        bbox=np.array(bbox, dtype=np.float64),
        lons=lons,
        lats=lats,
        flood_prone=flood_prone.astype(np.uint8),
        permanent_water=perm_water.astype(np.uint8),
    )

    with open(out_dir / "timeline.json", "w", encoding="utf-8") as f:
        json.dump(timeline, f, indent=2)

    if ref_masks:
        np.savez_compressed(out_dir / "ref_masks.npz", **ref_masks)

    if indirect_evidence is not None:
        with open(out_dir / "indirect_evidence.json", "w", encoding="utf-8") as f:
            json.dump(indirect_evidence, f, indent=2)

    meta = {
        "region": region,
        "mode": "demo",
        "rows": rows,
        "cols": cols,
        "n_kept": T,
        "n_total_acquisitions": len(timeline),
        "n_dropped": len(timeline) - T,
        "bbox": bbox,
        "event_dates": event_dates,
        "has_direct_reference": cfg["has_direct_reference"],
        "real_sample_available": (DATA_DIR / f"{region}_sample_point.npz").exists(),
    }
    with open(out_dir / "meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    return cube_path
