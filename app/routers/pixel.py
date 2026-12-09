"""Pixel Inspector API route — exact Eq. 2-9 breakdown via features.py and tcev.py."""

import json
from datetime import datetime, timezone
from typing import Optional

import numpy as np
from fastapi import APIRouter, HTTPException, Query

from app.config import CACHE_DIR, DATA_DIR, FEATURE_SPECS, TCEV_SLOPE_EPS, get_region_presets
from app.services.orchestrator import get_active_cube_path
from features import empirical_cdf_sorted, gumbel_transform, pixel_features
from tcev import event_anomaly_score, fit_tcev

router = APIRouter(prefix="/api", tags=["pixel"])


@router.get("/pixel/{region}")
def inspect_pixel(
    region: str,
    lat: Optional[float] = Query(default=None),
    lon: Optional[float] = Query(default=None),
    date: Optional[str] = Query(default=None),
    sample: Optional[str] = Query(default=None, description="Set 'real_center' to inspect real S1 npz sample"),
):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    reg_dir = CACHE_DIR / region
    cube_path = get_active_cube_path(region)

    if sample == "real_center":
        npz_path = DATA_DIR / f"{region}_sample_point.npz"
        if not npz_path.exists():
            raise HTTPException(status_code=404, detail=f"No real Sentinel-1 sample file for '{region}'")
        d = np.load(npz_path)
        times = d["times"]
        vh_series = d["vh_db"].astype(np.float64)
        dates = [datetime.fromtimestamp(int(t) / 1000.0, timezone.utc).strftime("%Y-%m-%d") for t in times]
        p_lon = float(d["lon"])
        p_lat = float(d["lat"])
        ev_date = date if (date in dates) else dates[-1]
        ev_idx = dates.index(ev_date)
        source_label = f"Real Sentinel-1 GRD center pixel ({npz_path.name})"
        row = col = None
        p_flood = None
        tfam_val = None
        classifier_used = None
    else:
        if cube_path is None:
            raise HTTPException(
                status_code=404,
                detail=f"Region '{region}' not yet ingested. Run ingestion in Event Setup first.",
            )
        cube = np.load(cube_path)
        vh_cube = cube["vh_cube"]
        kept_dates = [str(x) for x in cube["kept_dates"]]
        event_dates = [str(x) for x in cube["event_dates"]]
        lons = cube["lons"]
        lats = cube["lats"]

        if lat is None or lon is None:
            row = vh_cube.shape[0] // 2
            col = vh_cube.shape[1] // 2
        else:
            row = int(np.argmin(np.abs(lats - lat)))
            col = int(np.argmin(np.abs(lons - lon)))

        p_lat = float(lats[row])
        p_lon = float(lons[col])
        dates = kept_dates
        vh_series = vh_cube[row, col, :].astype(np.float64)
        ev_date = date if (date in dates) else (event_dates[0] if event_dates[0] in dates else dates[-1])
        ev_idx = dates.index(ev_date)
        source_label = f"AOI grid pixel (row={row}, col={col})"

        # Check cached prob/tfam/classifier
        p_flood = None
        tfam_val = None
        classifier_used = None
        prob_path = reg_dir / "prob_grid.npy"
        if prob_path.exists():
            p_flood = float(np.load(prob_path)[row, col])
        tfam_path = reg_dir / f"tfam_{ev_date}.npy"
        if tfam_path.exists():
            tfam_val = float(np.load(tfam_path)[row, col])
        ext_meta = reg_dir / "extent_meta.json"
        if ext_meta.exists():
            with open(ext_meta, "r", encoding="utf-8") as f:
                classifier_used = json.load(f).get("classifier_used")

    # Filter finite observations while preserving date order
    finite_mask = np.isfinite(vh_series)
    valid_vh = vh_series[finite_mask]
    valid_dates = [d for d, ok in zip(dates, finite_mask) if ok]
    if len(valid_vh) < 10:
        raise HTTPException(status_code=422, detail="Pixel has fewer than 10 valid seasonal observations.")

    # Call features.py directly (no duplicate math)
    descriptors, fit = pixel_features(valid_vh)
    sigma_prime = -valid_vh
    x_sorted, F_emp = empirical_cdf_sorted(sigma_prime)
    y_gumbel = gumbel_transform(F_emp)

    # Call tcev.py directly
    tcev_params = fit_tcev(x_sorted, F_emp, fit)
    bound_hit = bool((tcev_params.a1 <= TCEV_SLOPE_EPS + 1e-6) or (tcev_params.a2 <= TCEV_SLOPE_EPS + 1e-6))

    ev_vh = float(vh_series[ev_idx]) if np.isfinite(vh_series[ev_idx]) else float(valid_vh[-1])
    ev_sigma_prime = -ev_vh
    ev_tcev_cdf = event_anomaly_score(tcev_params, ev_vh)

    # Smooth TCEV curve across sorted range for plotting
    x_curve = np.linspace(float(x_sorted.min()) - 0.5, max(float(x_sorted.max()), ev_sigma_prime) + 0.5, 140)
    f_curve = np.clip(tcev_params.cdf(x_curve), 0.0, 1.0)

    # Fitted two-segment lines
    bp = fit.breakpoint_idx
    seg1_x = [float(fit.x[0]), float(fit.x[bp])]
    seg1_y = [float(fit.slope1 * fit.x[0] + fit.intercept1), float(fit.slope1 * fit.x[bp] + fit.intercept1)]
    seg2_x = [float(fit.x[bp]), float(fit.x[-1])]
    seg2_y = [float(fit.slope2 * fit.x[bp] + fit.intercept2), float(fit.slope2 * fit.x[-1] + fit.intercept2)]

    features_table = []
    for spec in FEATURE_SPECS:
        val = float(descriptors[spec["index"]])
        features_table.append({
            **spec,
            "value": None if np.isnan(val) else round(val, 5),
        })

    return {
        "region": region,
        "source": source_label,
        "row": row,
        "col": col,
        "lat": round(p_lat, 6),
        "lon": round(p_lon, 6),
        "event_date": ev_date,
        "event_vh_db": round(ev_vh, 4),
        "event_sigma_prime": round(ev_sigma_prime, 4),
        "event_tcev_cdf": round(ev_tcev_cdf, 5),
        "p_flood": None if p_flood is None else round(p_flood, 5),
        "tfam": None if tfam_val is None else round(tfam_val, 5),
        "classifier_used": classifier_used,
        "series": {
            "dates": valid_dates,
            "vh_db": [round(float(v), 4) for v in valid_vh],
            "sigma_prime": [round(float(v), 4) for v in sigma_prime],
        },
        "cdf": {
            "x_sorted": [round(float(v), 4) for v in x_sorted],
            "f_empirical": [round(float(v), 5) for v in F_emp],
            "y_gumbel": [round(float(v), 5) for v in y_gumbel],
        },
        "piecewise_fit": {
            "breakpoint_idx": int(bp),
            "breakpoint_x": round(float(fit.x[bp]), 4),
            "breakpoint_y": round(float(fit.y[bp]), 4),
            "slope1": round(float(fit.slope1), 5),
            "intercept1": round(float(fit.intercept1), 5),
            "slope2": round(float(fit.slope2), 5),
            "intercept2": round(float(fit.intercept2), 5),
            "sse": round(float(fit.sse), 5),
            "seg1_x": [round(v, 4) for v in seg1_x],
            "seg1_y": [round(v, 5) for v in seg1_y],
            "seg2_x": [round(v, 4) for v in seg2_x],
            "seg2_y": [round(v, 5) for v in seg2_y],
        },
        "tcev": {
            "a1": round(float(tcev_params.a1), 5),
            "b1": round(float(tcev_params.b1), 5),
            "a2": round(float(tcev_params.a2), 5),
            "b2": round(float(tcev_params.b2), 5),
            "bound_hit": bound_hit,
            "curve_x": [round(float(v), 4) for v in x_curve],
            "curve_cdf": [round(float(v), 5) for v in f_curve],
        },
        "features": features_table,
    }
