"""
Evaluation service wrapping metrics.py and tfam.py (Section 3.4 of Ta et al., 2026).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Optional

import numpy as np
from sklearn.metrics import precision_recall_curve, roc_curve

from app.config import CACHE_DIR, PAPER_BALLPARK, SWEEP_MAX, SWEEP_MIN, SWEEP_STEP, get_region_presets
from metrics import (
    best_f1_result,
    bfem_at_threshold,
    continuous_scores,
    sweep_thresholds,
)
from tfam import binary_flood_map


def evaluate_region_date(region: str, event_date: str, threshold: Optional[float] = None) -> dict:
    """
    Evaluate TFAM on `region` and `event_date` against reference mask (or return
    Guangxi indirect GPM/ERA5-Land evidence when has_direct_reference is False).
    """
    presets = get_region_presets()
    cfg = presets[region]
    reg_dir = CACHE_DIR / region

    if not cfg["has_direct_reference"]:
        ind_path = reg_dir / "indirect_evidence.json"
        indirect = None
        if ind_path.exists():
            with open(ind_path, "r", encoding="utf-8") as f:
                indirect = json.load(f)
        return {
            "region": region,
            "event_date": event_date,
            "has_direct_reference": False,
            "notice": "Not validated against a reference mask. Guangxi uses indirect GPM precipitation & ERA5-Land soil moisture evidence only.",
            "indirect_evidence": indirect,
            "paper_ballpark": PAPER_BALLPARK,
        }

    tfam_path = reg_dir / f"tfam_{event_date}.npy"
    ref_path = reg_dir / "ref_masks.npz"
    if not tfam_path.exists():
        raise FileNotFoundError(f"TFAM for {region} on {event_date} not yet computed.")
    if not ref_path.exists():
        raise FileNotFoundError(f"Reference masks for {region} not found.")

    tfam = np.load(tfam_path)
    refs = np.load(ref_path)
    if event_date not in refs:
        raise FileNotFoundError(f"No reference mask for {region} on {event_date}.")
    ref = refs[event_date].astype(np.uint8)

    # Full validation boundary: every pixel included, zeros outside TabPFN mask kept as 0
    tfam_flat = np.nan_to_num(tfam.ravel(), nan=0.0)
    ref_flat = ref.ravel()

    cont = continuous_scores(tfam_flat, ref_flat)
    sweep = sweep_thresholds(tfam_flat, ref_flat, t_min=SWEEP_MIN, t_max=SWEEP_MAX, t_step=SWEEP_STEP)
    best = best_f1_result(sweep)

    active_t = float(threshold) if threshold is not None else float(best.threshold)
    at_t = bfem_at_threshold(tfam_flat, ref_flat, active_t)

    # Downsample ROC and PR curves to <= 200 points for crisp, fast Plotly rendering
    fpr, tpr, _ = roc_curve(ref_flat, tfam_flat)
    prec, rec, _ = precision_recall_curve(ref_flat, tfam_flat)

    def _downsample(arr_x, arr_y, n_pts: int = 160):
        if len(arr_x) <= n_pts:
            return [round(float(v), 5) for v in arr_x], [round(float(v), 5) for v in arr_y]
        idx = np.linspace(0, len(arr_x) - 1, n_pts, dtype=int)
        return [round(float(arr_x[i]), 5) for i in idx], [round(float(arr_y[i]), 5) for i in idx]

    roc_fpr, roc_tpr = _downsample(fpr, tpr)
    pr_rec, pr_prec = _downsample(rec, prec)

    ext_meta_path = reg_dir / "extent_meta.json"
    classifier_used = "fallback"
    if ext_meta_path.exists():
        with open(ext_meta_path, "r", encoding="utf-8") as f:
            classifier_used = json.load(f).get("classifier_used", "fallback")

    return {
        "region": region,
        "event_date": event_date,
        "has_direct_reference": True,
        "reference_source": cfg["reference_source"],
        "reference_not_independent": cfg.get("reference_not_independent", False),
        "reference_note": cfg.get("reference_note", ""),
        "classifier_used": classifier_used,
        "validation_pixels": int(ref_flat.size),
        "evaluation_protocol": (
            "Full validation boundary at 30 m spacing: pixels outside the TabPFN mask retain TFAM = 0, "
            "so omission errors outside the mask count as false negatives."
        ),
        "continuous": cont,
        "roc_curve": {"fpr": roc_fpr, "tpr": roc_tpr},
        "pr_curve": {"recall": pr_rec, "precision": pr_prec},
        "sweep": [
            {
                "t": round(r.threshold, 2),
                "precision": round(r.precision, 4),
                "recall": round(r.recall, 4),
                "f1": round(r.f1, 4),
                "iou": round(r.iou, 4),
                "kappa": round(r.kappa, 4),
            }
            for r in sweep
        ],
        "best_f1": {
            "threshold": round(best.threshold, 2),
            "precision": round(best.precision, 4),
            "recall": round(best.recall, 4),
            "f1": round(best.f1, 4),
            "iou": round(best.iou, 4),
            "kappa": round(best.kappa, 4),
            "tp": best.tp, "fp": best.fp, "fn": best.fn, "tn": best.tn,
        },
        "at_threshold": {
            "threshold": round(at_t.threshold, 2),
            "precision": round(at_t.precision, 4),
            "recall": round(at_t.recall, 4),
            "f1": round(at_t.f1, 4),
            "iou": round(at_t.iou, 4),
            "kappa": round(at_t.kappa, 4),
            "tp": at_t.tp, "fp": at_t.fp, "fn": at_t.fn, "tn": at_t.tn,
        },
        "paper_ballpark": PAPER_BALLPARK,
    }


def render_bfem_preview_png(region: str, event_date: str, threshold: float) -> Path:
    """Render BFEM (Eq. 14 via tfam.binary_flood_map) for a live threshold."""
    from app.services.raster_viz import render_binary_mask_png

    reg_dir = CACHE_DIR / region
    tfam = np.load(reg_dir / f"tfam_{event_date}.npy")
    bfem = binary_flood_map(tfam, threshold)
    out_path = reg_dir / f"bfem_{event_date}_{threshold:.2f}.png"
    render_binary_mask_png(bfem, out_path)
    return out_path
