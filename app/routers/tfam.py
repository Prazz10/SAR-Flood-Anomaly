"""TFAM Viewer API route — continuous anomaly & raw SAR VH overlays per acquisition date."""

import json
from typing import Optional
import numpy as np
from fastapi import APIRouter, HTTPException, Query

from app.config import CACHE_DIR, get_region_presets
from app.services.orchestrator import get_active_cube_path
from app.services.pipeline_runner import evaluate_tcev_grid
from app.services.raster_viz import (
    leaflet_bounds,
    render_sar_vh_png,
    render_tfam_png,
    save_geotiff,
)
from tfam import build_tfam

router = APIRouter(prefix="/api", tags=["tfam"])


@router.get("/tfam/{region}")
def get_tfam(region: str, date: Optional[str] = Query(default=None)):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    reg_dir = CACHE_DIR / region
    cube_path = get_active_cube_path(region)
    if cube_path is None or not (reg_dir / "tcev_params.npy").exists() or not (reg_dir / "mask_grid.npy").exists():
        raise HTTPException(status_code=404, detail=f"TFAM not ready for '{region}'. Run ingestion first.")

    cube = np.load(cube_path)
    kept_dates = [str(d) for d in cube["kept_dates"]]
    event_dates = [str(d) for d in cube["event_dates"]]
    bbox = [float(v) for v in cube["bbox"]]
    bounds = leaflet_bounds(bbox)

    target_date = date if (date and date in kept_dates) else (event_dates[0] if event_dates[0] in kept_dates else kept_dates[-1])

    tfam_png = reg_dir / f"tfam_{target_date}.png"
    tfam_npy = reg_dir / f"tfam_{target_date}.npy"
    vh_png = reg_dir / f"vh_{target_date}.png"

    t_idx = kept_dates.index(target_date)
    vh_slice = cube["vh_cube"][:, :, t_idx].astype(np.float64)

    if not vh_png.exists():
        _, vh_stats = render_sar_vh_png(vh_slice, vh_png)
    else:
        valid_vh = vh_slice[np.isfinite(vh_slice)]
        vh_stats = {
            "vmin": -26.0, "vmax": -8.0,
            "min": round(float(np.min(valid_vh)), 2) if valid_vh.size else None,
            "max": round(float(np.max(valid_vh)), 2) if valid_vh.size else None,
            "mean": round(float(np.mean(valid_vh)), 2) if valid_vh.size else None,
        }

    if not tfam_npy.exists() or not tfam_png.exists():
        tcev_params_3d = np.load(reg_dir / "tcev_params.npy")
        mask_grid = np.load(reg_dir / "mask_grid.npy")
        raw_anom = evaluate_tcev_grid(tcev_params_3d, vh_slice)
        tfam_grid = build_tfam(raw_anom, mask_grid)
        np.save(tfam_npy, tfam_grid)
        _, tfam_stats = render_tfam_png(tfam_grid, tfam_png, mask_grid=mask_grid)
        save_geotiff(tfam_grid, reg_dir / f"tfam_{target_date}.tif", bbox)
    else:
        tfam_grid = np.load(tfam_npy)
        nonzero = tfam_grid[tfam_grid > 0]
        tfam_stats = {
            "min": round(float(np.min(tfam_grid)), 4),
            "max": round(float(np.max(tfam_grid)), 4),
            "mean_all": round(float(np.mean(tfam_grid)), 4),
            "mean_masked": round(float(np.mean(nonzero)) if nonzero.size else 0.0, 4),
            "masked_pixels": int(nonzero.size),
        }

    ext_meta = {}
    if (reg_dir / "extent_meta.json").exists():
        with open(reg_dir / "extent_meta.json", "r", encoding="utf-8") as f:
            ext_meta = json.load(f)

    ref_outline_path = reg_dir / f"ref_outline_{target_date}.png"
    meta_path = reg_dir / "meta.json"
    bound_hit_count = 0
    if meta_path.exists():
        with open(meta_path, "r", encoding="utf-8") as f:
            bound_hit_count = json.load(f).get("bound_hit_count", 0)

    return {
        "region": region,
        "date": target_date,
        "is_event_date": target_date in event_dates,
        "event_dates": event_dates,
        "available_dates": kept_dates,
        "bounds": bounds,
        "tfam_url": f"/cache/{region}/tfam_{target_date}.png",
        "vh_url": f"/cache/{region}/vh_{target_date}.png",
        "mask_url": f"/cache/{region}/mask.png",
        "bound_hit_url": f"/cache/{region}/bound_hit.png",
        "ref_outline_url": f"/cache/{region}/ref_outline_{target_date}.png" if ref_outline_path.exists() else None,
        "value_stats": tfam_stats,
        "vh_stats": vh_stats,
        "bound_hit_count": bound_hit_count,
        "classifier_used": ext_meta.get("classifier_used", "fallback"),
    }
