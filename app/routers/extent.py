"""Feature Lab (C1-C9 + bound-hit map) and Flood Extent (TabPFN/fallback) routes."""

import json
import numpy as np
from fastapi import APIRouter, HTTPException

from app.config import CACHE_DIR, FEATURE_SPECS, get_region_presets
from app.jobs import job_manager
from app.services.classifier_svc import load_shared_context
from app.services.orchestrator import get_active_cube_path, run_extent_only_job
from app.services.raster_viz import leaflet_bounds

router = APIRouter(prefix="/api", tags=["features-extent"])


@router.get("/feature/{region}/{feature_id}")
def get_feature_layer(region: str, feature_id: str):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    reg_dir = CACHE_DIR / region
    cube_path = get_active_cube_path(region)
    if cube_path is None or not (reg_dir / "descriptors.npy").exists():
        raise HTTPException(status_code=404, detail=f"Features not computed for '{region}'. Run ingestion first.")

    cube = np.load(cube_path)
    bbox = [float(v) for v in cube["bbox"]]
    bounds = leaflet_bounds(bbox)

    if feature_id == "bound_hit":
        bh = np.load(reg_dir / "bound_hit.npy")
        ff = np.load(reg_dir / "fit_failed.npy")
        return {
            "region": region,
            "feature_id": "bound_hit",
            "name": "TCEV Optimizer Bound-Hit & Failed-Fit Map",
            "equation": "Sec. 3.2 / Sec. 5",
            "reconstructed": False,
            "description": "Amber = optimizer hit lower slope bound (alpha <= 1e-3); Red = fit failed.",
            "overlay_url": f"/cache/{region}/bound_hit.png",
            "bounds": bounds,
            "bound_hit_count": int(bh.sum()),
            "fit_failed_count": int(ff.sum()),
            "total_pixels": int(bh.size),
            "histogram": None,
            "stats": {
                "bound_hit_pct": round(100.0 * float(bh.mean()), 2),
                "fit_failed_pct": round(100.0 * float(ff.mean()), 2),
            },
        }

    spec_map = {s["id"]: s for s in FEATURE_SPECS}
    if feature_id not in spec_map:
        raise HTTPException(status_code=400, detail=f"feature_id must be c1..c9 or bound_hit")
    spec = spec_map[feature_id]

    desc_3d = np.load(reg_dir / "descriptors.npy")
    vals = desc_3d[..., spec["index"]]
    valid = vals[np.isfinite(vals)]

    # Robust clipped histogram (1st..99th pct) for clean chart
    if valid.size > 0:
        lo, hi = np.percentile(valid, [1, 99])
        clipped = valid[(valid >= lo) & (valid <= hi)]
        counts, edges = np.histogram(clipped if clipped.size else valid, bins=36)
        hist = {
            "counts": [int(c) for c in counts],
            "edges": [round(float(e), 4) for e in edges],
            "centers": [round(float(0.5 * (edges[i] + edges[i + 1])), 4) for i in range(len(counts))],
        }
    else:
        hist = {"counts": [], "edges": [], "centers": []}

    stats_path = reg_dir / "feature_stats.json"
    stats = {}
    if stats_path.exists():
        with open(stats_path, "r", encoding="utf-8") as f:
            stats = json.load(f).get(feature_id, {})

    return {
        "region": region,
        "feature_id": feature_id,
        **spec,
        "overlay_url": f"/cache/{region}/feature_{feature_id}.png",
        "bounds": bounds,
        "stats": stats,
        "histogram": hist,
        "all_features": FEATURE_SPECS,
    }


@router.post("/extent/{region}")
def rerun_extent(region: str):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")
    job_id = job_manager.submit("extent", region, run_extent_only_job, region=region)
    return {"job_id": job_id, "region": region}


@router.get("/extent/{region}")
def get_extent(region: str):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    reg_dir = CACHE_DIR / region
    meta_path = reg_dir / "extent_meta.json"
    cube_path = get_active_cube_path(region)
    if not meta_path.exists() or cube_path is None:
        raise HTTPException(status_code=404, detail=f"Flood extent not yet computed for '{region}'.")

    with open(meta_path, "r", encoding="utf-8") as f:
        ext_meta = json.load(f)

    cube = np.load(cube_path)
    bbox = [float(v) for v in cube["bbox"]]
    ctx = load_shared_context()

    return {
        **ext_meta,
        "bounds": leaflet_bounds(bbox),
        "prob_url": f"/cache/{region}/prob.png",
        "mask_url": f"/cache/{region}/mask.png",
        "context_origin": "Guangxi Planet 3 m (1 Oct 2025) — applied zero-shot to all regions",
        "context_points_on_map": (ctx["points"] if (ctx and region == "guangxi") else []),
        "context_points_all": (ctx["points"] if ctx else []),
    }
