"""
Thin wrapper around gee_pipeline.py for GEE status check and real-mode ingestion.

Degrades gracefully to Demo Mode when Earth Engine is not authenticated.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Optional

import numpy as np

from app.config import CACHE_DIR, PIXEL_SPACING_M, get_region_presets
from gee_pipeline import (
    get_collection_metadata,
    get_sentinel1_seasonal_collection,
    initialize_earth_engine,
)


def check_gee_authenticated(project_id: str = "sar-flood-anomaly-mapping") -> dict:
    """Non-blocking check whether GEE credentials exist and initialize cleanly."""
    try:
        import ee
        ee.Initialize(project=project_id)
        return {"gee_ok": True, "project_id": project_id, "message": "Earth Engine initialized"}
    except Exception as exc:
        return {"gee_ok": False, "project_id": project_id, "message": str(exc)}


def ingest_real_gee_region(
    region: str,
    override_cfg: Optional[dict] = None,
    project_id: str = "sar-flood-anomaly-mapping",
    log_cb: Optional[Callable[[str], None]] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Path:
    """
    Ingest real Sentinel-1 GRD stack via gee_pipeline.get_sentinel1_seasonal_collection():
      - Same-date scenes mosaicked
      - Clipped to study area AOI (small sub-AOI around center so getRegion/sampleRectangle fits memory)
      - Resampled to 30 m bilinear
    """
    import ee

    presets = get_region_presets()
    cfg = {**presets[region], **(override_cfg or {})}

    if log_cb:
        log_cb(f"[GEE] Initializing Earth Engine project '{project_id}'...")
    initialize_earth_engine(project_id)

    if progress_cb:
        progress_cb(0.10, "Querying COPERNICUS/S1_GRD")

    # Use a ~6 km x 6 km AOI around region center for interactive 30m cube extraction
    center_lon, center_lat = cfg["center"]
    dlat = 0.027
    dlon = 0.027 / max(0.2, np.cos(np.deg2rad(center_lat)))
    aoi_bbox = [center_lon - dlon, center_lat - dlat, center_lon + dlon, center_lat + dlat]
    sub_cfg = {**cfg, "bbox": aoi_bbox}

    collection, geom = get_sentinel1_seasonal_collection(sub_cfg)
    meta = get_collection_metadata(collection)
    if log_cb:
        log_cb(
            f"[GEE] Found {meta['total_scenes']} seasonal S1 scenes across "
            f"{meta['unique_acquisition_dates_count']} unique dates."
        )

    if meta["total_scenes"] == 0:
        raise RuntimeError(f"No Sentinel-1 scenes found for {region} with config {sub_cfg}")

    if progress_cb:
        progress_cb(0.30, "Mosaicking same-date scenes & resampling 30 m bilinear")

    # Add date string property and mosaic same-date scenes, clip, resample('bilinear')
    def _tag_date(img):
        return img.set("acq_date", img.date().format("YYYY-MM-dd"))

    tagged = collection.map(_tag_date)
    unique_dates = sorted(tagged.aggregate_array("acq_date").distinct().getInfo())

    # Reproject/resample each same-date mosaic to 30m bilinear over AOI
    proj = ee.Projection("EPSG:4326").atScale(PIXEL_SPACING_M)
    cube_slices = []
    lons = None
    lats = None

    for idx, d_str in enumerate(unique_dates):
        day_col = tagged.filter(ee.Filter.eq("acq_date", d_str))
        mosaic = day_col.mosaic().clip(geom).resample("bilinear").reproject(crs=proj)
        rect = mosaic.sampleRectangle(region=geom, defaultValue=-9999.0).getInfo()
        arr = np.array(rect["properties"]["VH"], dtype=np.float32)
        arr = np.where(arr <= -9000.0, np.nan, arr)
        cube_slices.append(arr)

        if lons is None:
            rows, cols = arr.shape
            lons = np.linspace(aoi_bbox[0], aoi_bbox[2], cols)
            lats = np.linspace(aoi_bbox[3], aoi_bbox[1], rows)

        if progress_cb:
            progress_cb(0.30 + 0.60 * ((idx + 1) / len(unique_dates)), f"Fetched {d_str} ({idx + 1}/{len(unique_dates)})")

    vh_cube = np.stack(cube_slices, axis=-1)
    out_dir = CACHE_DIR / region
    out_dir.mkdir(parents=True, exist_ok=True)
    cube_path = out_dir / "real_cube.npz"

    np.savez_compressed(
        cube_path,
        vh_cube=vh_cube,
        kept_dates=np.array(unique_dates),
        event_dates=np.array(cfg["event_dates"]),
        bbox=np.array(aoi_bbox, dtype=np.float64),
        lons=lons,
        lats=lats,
    )

    timeline = [
        {"date": d, "month": int(d[5:7]), "year": int(d[:4]), "kept": True, "is_event": d in cfg["event_dates"], "source": "GEE_S1_GRD_VH"}
        for d in unique_dates
    ]
    with open(out_dir / "timeline.json", "w", encoding="utf-8") as f:
        json.dump(timeline, f, indent=2)

    with open(out_dir / "meta.json", "w", encoding="utf-8") as f:
        json.dump({
            "region": region,
            "mode": "real",
            "rows": int(vh_cube.shape[0]),
            "cols": int(vh_cube.shape[1]),
            "n_kept": len(unique_dates),
            "bbox": aoi_bbox,
            "event_dates": cfg["event_dates"],
            "has_direct_reference": cfg["has_direct_reference"],
        }, f, indent=2)

    if log_cb:
        log_cb(f"[GEE] Saved real Sentinel-1 cube {vh_cube.shape} to {cube_path}")
    return cube_path
