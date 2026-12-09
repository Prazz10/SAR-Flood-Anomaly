"""
End-to-end orchestrator service for a region:
  ingest -> chunked batch TCEV & C1-C9 -> Guangxi 83-pt context -> TabPFN/fallback extent -> TFAM maps & PNG/GeoTIFF cache.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Dict, Optional

import numpy as np

from app.config import CACHE_DIR, DATA_DIR, DEMO_COLS, DEMO_ROWS, FEATURE_SPECS, get_region_presets
from app.services.classifier_svc import (
    build_guangxi_context_set,
    load_shared_context,
    run_flood_extent_classification,
    save_shared_context,
)
from app.services.demo_data import generate_demo_cube
from app.services.gee_ingest import ingest_real_gee_region
from app.services.pipeline_runner import evaluate_tcev_grid, run_chunked_pixel_pipeline
from app.services.raster_viz import (
    leaflet_bounds,
    render_binary_mask_png,
    render_bound_hit_png,
    render_feature_png,
    render_outline_png,
    render_probability_png,
    render_sar_vh_png,
    render_tfam_png,
    save_geotiff,
)
from features import pixel_features
from tfam import build_tfam


def get_active_cube_path(region: str) -> Optional[Path]:
    reg_dir = CACHE_DIR / region
    real_p = reg_dir / "real_cube.npz"
    demo_p = reg_dir / "demo_cube.npz"
    if real_p.exists():
        return real_p
    if demo_p.exists():
        return demo_p
    return None


def ensure_guangxi_context(log_cb: Optional[Callable[[str], None]] = None) -> dict:
    """
    Ensure the canonical 83-sample Guangxi context set (44 flood, 39 non-flood)
    is cached and available for any region.
    """
    ctx = load_shared_context()
    if ctx is not None:
        return ctx

    if log_cb:
        log_cb("Building shared 83-point Guangxi TabPFN context set (44 flood / 39 non-flood)...")

    gx_dir = CACHE_DIR / "guangxi"
    gx_cube_path = gx_dir / "demo_cube.npz"
    if not gx_cube_path.exists():
        gx_cube_path = generate_demo_cube("guangxi")

    cube = np.load(gx_cube_path)
    vh_cube = cube["vh_cube"]
    flood_prone = cube["flood_prone"].astype(bool)
    lons = cube["lons"]
    lats = cube["lats"]

    # If full descriptors already exist for Guangxi, sample directly; otherwise compute just 83 pixels
    desc_path = gx_dir / "descriptors.npy"
    if desc_path.exists():
        desc_3d = np.load(desc_path)
        ctx = build_guangxi_context_set(desc_3d, flood_prone, lons, lats)
    else:
        rng = np.random.default_rng(20251001)
        flood_rc = np.argwhere(flood_prone)
        nonflood_rc = np.argwhere(~flood_prone)
        f_idx = rng.choice(len(flood_rc), size=44, replace=False)
        nf_idx = rng.choice(len(nonflood_rc), size=39, replace=False)

        pts = []
        feats = []
        y_vals = []
        for r, c in flood_rc[f_idx]:
            d, _ = pixel_features(vh_cube[r, c].astype(np.float64))
            pts.append({"row": int(r), "col": int(c), "lon": float(lons[c]), "lat": float(lats[r]), "raw_label": 2, "label": 1})
            feats.append(d)
            y_vals.append(1)
        for r, c in nonflood_rc[nf_idx]:
            d, _ = pixel_features(vh_cube[r, c].astype(np.float64))
            pts.append({"row": int(r), "col": int(c), "lon": float(lons[c]), "lat": float(lats[r]), "raw_label": 1, "label": 0})
            feats.append(d)
            y_vals.append(0)

        ctx = {
            "X_context": np.asarray(feats, dtype=np.float64),
            "y_context": np.asarray(y_vals, dtype=np.int64),
            "points": pts,
            "n_total": len(y_vals),
            "n_flood": 44,
            "n_nonflood": 39,
        }

    save_shared_context(ctx)
    return ctx


def run_region_pipeline(
    log_cb: Callable[[str], None],
    progress_cb: Callable[[float, str], None],
    region: str,
    mode: str = "demo",
    override_cfg: Optional[dict] = None,
) -> dict:
    """
    Full regional job:
      1. Ingest cube (Demo AOI or real GEE)
      2. Chunked batch C1-C9 + TCEV fitting
      3. Render C1-C9 & bound-hit overlays
      4. Run TabPFN / fallback flood extent mask
      5. Compute & render TFAM + SAR VH dB overlays for every event date
    """
    t_start = time.time()
    presets = get_region_presets()
    if region not in presets:
        raise ValueError(f"Unknown region '{region}'")

    reg_dir = CACHE_DIR / region
    reg_dir.mkdir(parents=True, exist_ok=True)

    # Step 1: Ingest
    progress_cb(0.05, f"Ingesting {region} ({mode} mode)")
    if mode == "real":
        cube_path = ingest_real_gee_region(region, override_cfg=override_cfg, log_cb=log_cb, progress_cb=progress_cb)
    else:
        log_cb(f"Generating/loading {DEMO_ROWS}x{DEMO_COLS} Demo AOI for '{region}' (offline mode)...")
        cube_path = generate_demo_cube(region)
        # Remove stale real_cube if user explicitly switched back to demo
        real_p = reg_dir / "real_cube.npz"
        if real_p.exists():
            real_p.unlink()
        log_cb(f"Demo AOI ready: {cube_path.name}")

    cube = np.load(cube_path)
    vh_cube = cube["vh_cube"]  # (H, W, T)
    kept_dates = [str(d) for d in cube["kept_dates"]]
    event_dates = [str(d) for d in cube["event_dates"]]
    bbox = [float(v) for v in cube["bbox"]]
    rows, cols, T = vh_cube.shape
    n_pixels = rows * cols

    log_cb(f"Cube shape: {rows}x{cols} ({n_pixels} px) x {T} seasonal acquisitions")

    # Step 2: Chunked Batch C1-C9 + TCEV
    def _tcev_prog(frac: float, stage: str):
        progress_cb(0.10 + 0.55 * frac, stage)

    histories_2d = vh_cube.reshape(n_pixels, T).astype(np.float64)
    batch_res = run_chunked_pixel_pipeline(
        histories_2d,
        chunk_size=600,
        log_cb=log_cb,
        progress_cb=_tcev_prog,
    )

    descriptors_3d = batch_res["descriptors"].reshape(rows, cols, 9)
    tcev_params_3d = batch_res["tcev_params"].reshape(rows, cols, 4)
    bound_hit_2d = batch_res["bound_hit"].reshape(rows, cols)
    fit_failed_2d = batch_res["fit_failed"].reshape(rows, cols)

    np.save(reg_dir / "descriptors.npy", descriptors_3d)
    np.save(reg_dir / "tcev_params.npy", tcev_params_3d)
    np.save(reg_dir / "bound_hit.npy", bound_hit_2d)
    np.save(reg_dir / "fit_failed.npy", fit_failed_2d)
    with open(reg_dir / "chunk_failures.json", "w", encoding="utf-8") as f:
        json.dump(batch_res["chunk_failures"], f, indent=2)

    render_bound_hit_png(bound_hit_2d, fit_failed_2d, reg_dir / "bound_hit.png")

    # Step 3: Render C1-C9 feature maps
    progress_cb(0.68, "Rendering C1-C9 feature overlays")
    feature_stats = {}
    for spec in FEATURE_SPECS:
        fid = spec["id"]
        idx = spec["index"]
        _, st = render_feature_png(descriptors_3d[..., idx], reg_dir / f"feature_{fid}.png")
        feature_stats[fid] = st
    with open(reg_dir / "feature_stats.json", "w", encoding="utf-8") as f:
        json.dump(feature_stats, f, indent=2)

    # Step 4: TabPFN / fallback flood extent classification
    progress_cb(0.74, "Running TabPFN/fallback flood extent classification")
    ctx = ensure_guangxi_context(log_cb=log_cb)
    # If this IS Guangxi in demo mode, rebuild shared context from its fresh descriptors
    if region == "guangxi" and "flood_prone" in cube:
        ctx = build_guangxi_context_set(descriptors_3d, cube["flood_prone"].astype(bool), cube["lons"], cube["lats"])
        save_shared_context(ctx)

    def _clf_prog(frac: float, stage: str):
        progress_cb(0.74 + 0.12 * frac, stage)

    ext_res = run_flood_extent_classification(
        descriptors_3d,
        ctx,
        log_cb=log_cb,
        progress_cb=_clf_prog,
    )
    prob_grid = ext_res["prob_grid"]
    mask_grid = ext_res["mask_grid"]
    classifier_used = ext_res["classifier_used"]

    np.save(reg_dir / "prob_grid.npy", prob_grid)
    np.save(reg_dir / "mask_grid.npy", mask_grid)
    render_probability_png(prob_grid, reg_dir / "prob.png")
    render_binary_mask_png(mask_grid, reg_dir / "mask.png")
    save_geotiff(prob_grid, reg_dir / "prob.tif", bbox)
    save_geotiff(mask_grid.astype(np.float32), reg_dir / "mask.tif", bbox)

    extent_meta = {
        "region": region,
        "classifier_used": classifier_used,
        "flood_pixel_count": ext_res["flood_pixel_count"],
        "total_pixels": ext_res["total_pixels"],
        "context_samples": ctx["n_total"],
        "context_flood": ctx["n_flood"],
        "context_nonflood": ctx["n_nonflood"],
        "threshold": 0.5,
    }
    with open(reg_dir / "extent_meta.json", "w", encoding="utf-8") as f:
        json.dump(extent_meta, f, indent=2)

    # Step 5: Compute TFAM & SAR VH overlays for all event dates (plus baseline preview)
    progress_cb(0.88, "Computing TFAM anomaly maps and SAR VH overlays")
    ref_path = reg_dir / "ref_masks.npz"
    ref_npz = np.load(ref_path) if ref_path.exists() else None

    tfam_stats_by_date = {}
    dates_to_render = list(dict.fromkeys(event_dates + ([kept_dates[0]] if kept_dates else [])))

    for d_str in dates_to_render:
        if d_str not in kept_dates:
            continue
        t_idx = kept_dates.index(d_str)
        vh_slice = vh_cube[:, :, t_idx].astype(np.float64)

        # Save raw SAR VH dB PNG (so user can inspect raw radar backscatter clearly!)
        _, vh_stats = render_sar_vh_png(vh_slice, reg_dir / f"vh_{d_str}.png")

        # Eq. 9 + Eq. 14 TFAM inside TabPFN mask, 0 outside
        raw_anom = evaluate_tcev_grid(tcev_params_3d, vh_slice)
        tfam_grid = build_tfam(raw_anom, mask_grid)

        np.save(reg_dir / f"tfam_{d_str}.npy", tfam_grid)
        _, tf_stats = render_tfam_png(tfam_grid, reg_dir / f"tfam_{d_str}.png", mask_grid=mask_grid)
        save_geotiff(tfam_grid, reg_dir / f"tfam_{d_str}.tif", bbox)

        if ref_npz is not None and d_str in ref_npz:
            render_outline_png(ref_npz[d_str], reg_dir / f"ref_outline_{d_str}.png")

        tfam_stats_by_date[d_str] = {"tfam": tf_stats, "vh_db": vh_stats}

    with open(reg_dir / "tfam_stats.json", "w", encoding="utf-8") as f:
        json.dump(tfam_stats_by_date, f, indent=2)

    # Update meta.json
    meta_path = reg_dir / "meta.json"
    meta = {}
    if meta_path.exists():
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    meta.update({
        "mode": mode,
        "rows": rows,
        "cols": cols,
        "bbox": bbox,
        "leaflet_bounds": leaflet_bounds(bbox),
        "classifier_used": classifier_used,
        "bound_hit_count": batch_res["total_bound_hit"],
        "fit_failed_count": batch_res["total_failed"],
        "tcev_elapsed_s": round(batch_res["elapsed_s"], 2),
        "total_elapsed_s": round(time.time() - t_start, 2),
        "ready": True,
    })
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    log_cb(f"Region '{region}' pipeline complete in {meta['total_elapsed_s']}s.")
    return meta


def run_extent_only_job(log_cb: Callable[[str], None], progress_cb: Callable[[float, str], None], region: str) -> dict:
    """Re-run TabPFN/fallback flood extent classification on cached C1-C9 descriptors."""
    reg_dir = CACHE_DIR / region
    desc_path = reg_dir / "descriptors.npy"
    cube_path = get_active_cube_path(region)
    if not desc_path.exists() or cube_path is None:
        raise FileNotFoundError(f"Region '{region}' has not been ingested yet.")

    descriptors_3d = np.load(desc_path)
    cube = np.load(cube_path)
    bbox = [float(v) for v in cube["bbox"]]
    kept_dates = [str(d) for d in cube["kept_dates"]]
    event_dates = [str(d) for d in cube["event_dates"]]

    ctx = ensure_guangxi_context(log_cb=log_cb)
    ext_res = run_flood_extent_classification(descriptors_3d, ctx, log_cb=log_cb, progress_cb=progress_cb)
    prob_grid = ext_res["prob_grid"]
    mask_grid = ext_res["mask_grid"]

    np.save(reg_dir / "prob_grid.npy", prob_grid)
    np.save(reg_dir / "mask_grid.npy", mask_grid)
    render_probability_png(prob_grid, reg_dir / "prob.png")
    render_binary_mask_png(mask_grid, reg_dir / "mask.png")
    save_geotiff(prob_grid, reg_dir / "prob.tif", bbox)
    save_geotiff(mask_grid.astype(np.float32), reg_dir / "mask.tif", bbox)

    extent_meta = {
        "region": region,
        "classifier_used": ext_res["classifier_used"],
        "flood_pixel_count": ext_res["flood_pixel_count"],
        "total_pixels": ext_res["total_pixels"],
        "context_samples": ctx["n_total"],
        "context_flood": ctx["n_flood"],
        "context_nonflood": ctx["n_nonflood"],
        "threshold": 0.5,
    }
    with open(reg_dir / "extent_meta.json", "w", encoding="utf-8") as f:
        json.dump(extent_meta, f, indent=2)

    # Refresh TFAM maps using updated mask
    tcev_params_3d = np.load(reg_dir / "tcev_params.npy")
    vh_cube = cube["vh_cube"]
    for d_str in event_dates:
        if d_str in kept_dates:
            t_idx = kept_dates.index(d_str)
            raw_anom = evaluate_tcev_grid(tcev_params_3d, vh_cube[:, :, t_idx].astype(np.float64))
            tfam_grid = build_tfam(raw_anom, mask_grid)
            np.save(reg_dir / f"tfam_{d_str}.npy", tfam_grid)
            render_tfam_png(tfam_grid, reg_dir / f"tfam_{d_str}.png", mask_grid=mask_grid)
            save_geotiff(tfam_grid, reg_dir / f"tfam_{d_str}.tif", bbox)

    return extent_meta
