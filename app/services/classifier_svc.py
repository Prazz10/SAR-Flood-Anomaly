"""
TabPFN / fallback flood extent classifier service wrapping classify.py.

Implements Section 3.3 of Ta et al. (2026):
- Uses 83 labeled context samples (44 flood, 39 non-flood) from Guangxi
- 9 features (C1-C9) in, P(y=1 | X) out (Eq. 8)
- Fixed threshold 0.5 for maximum historical flood-extent mask
- Same context set applied across all regions without refitting
- Always exposes classifier_used: "tabpfn" | "fallback"
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Dict, Optional

import numpy as np

from app.config import (
    CACHE_DIR,
    CONTEXT_FLOOD_SAMPLES,
    CONTEXT_NONFLOOD_SAMPLES,
    CONTEXT_TOTAL_SAMPLES,
    TABPFN_N_ESTIMATORS,
    TABPFN_RANDOM_STATE,
    TABPFN_THRESHOLD,
)
from classify import FloodClassifier, recode_labels


def check_tabpfn_available() -> dict:
    """Quick non-destructive check of whether TabPFN weights are reachable/cached."""
    try:
        clf = FloodClassifier(
            n_estimators=TABPFN_N_ESTIMATORS,
            random_state=TABPFN_RANDOM_STATE,
            device="cpu",
            use_fallback_if_unlicensed=True,
        )
        # Try fitting tiny synthetic array to verify weight access
        X_tiny = np.zeros((4, 9), dtype=np.float64)
        X_tiny[2:, 0] = 1.0
        y_tiny = np.array([0, 0, 1, 1], dtype=np.int64)
        clf.fit_context(X_tiny, y_tiny)
        return {
            "tabpfn_ok": not clf._is_fallback,
            "classifier_in_use": "fallback" if clf._is_fallback else "tabpfn",
        }
    except Exception:
        return {"tabpfn_ok": False, "classifier_in_use": "fallback"}


def build_guangxi_context_set(guangxi_descriptors_3d: np.ndarray, guangxi_flood_prone_2d: np.ndarray, lons: np.ndarray, lats: np.ndarray) -> dict:
    """
    Extract the canonical 83-point context set (44 flood, 39 non-flood) from the Guangxi
    reference AOI using the paper's raw label convention (1 = non-flood, 2 = flood)
    and recode_labels() from classify.py.
    """
    rng = np.random.default_rng(20251001)
    rows, cols = guangxi_flood_prone_2d.shape
    valid_mask = ~np.any(np.isnan(guangxi_descriptors_3d), axis=2)

    flood_rc = np.argwhere(guangxi_flood_prone_2d & valid_mask)
    nonflood_rc = np.argwhere((~guangxi_flood_prone_2d) & valid_mask)

    f_idx = rng.choice(len(flood_rc), size=min(CONTEXT_FLOOD_SAMPLES, len(flood_rc)), replace=False)
    nf_idx = rng.choice(len(nonflood_rc), size=min(CONTEXT_NONFLOOD_SAMPLES, len(nonflood_rc)), replace=False)

    pts = []
    feats = []
    raw_labels = []

    for r, c in flood_rc[f_idx]:
        pts.append({"row": int(r), "col": int(c), "lon": float(lons[c]), "lat": float(lats[r]), "raw_label": 2, "label": 1})
        feats.append(guangxi_descriptors_3d[r, c])
        raw_labels.append(2)

    for r, c in nonflood_rc[nf_idx]:
        pts.append({"row": int(r), "col": int(c), "lon": float(lons[c]), "lat": float(lats[r]), "raw_label": 1, "label": 0})
        feats.append(guangxi_descriptors_3d[r, c])
        raw_labels.append(1)

    X_ctx = np.asarray(feats, dtype=np.float64)
    y_ctx = recode_labels(np.asarray(raw_labels, dtype=np.int64))

    return {
        "X_context": X_ctx,
        "y_context": y_ctx,
        "points": pts,
        "n_total": int(len(y_ctx)),
        "n_flood": int((y_ctx == 1).sum()),
        "n_nonflood": int((y_ctx == 0).sum()),
    }


def save_shared_context(ctx: dict) -> Path:
    ctx_dir = CACHE_DIR / "shared"
    ctx_dir.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(ctx_dir / "guangxi_context_83.npz", X_context=ctx["X_context"], y_context=ctx["y_context"])
    with open(ctx_dir / "guangxi_context_points.json", "w", encoding="utf-8") as f:
        json.dump(ctx["points"], f, indent=2)
    return ctx_dir / "guangxi_context_83.npz"


def load_shared_context() -> Optional[dict]:
    npz_path = CACHE_DIR / "shared" / "guangxi_context_83.npz"
    pts_path = CACHE_DIR / "shared" / "guangxi_context_points.json"
    if not npz_path.exists() or not pts_path.exists():
        return None
    d = np.load(npz_path)
    with open(pts_path, "r", encoding="utf-8") as f:
        pts = json.load(f)
    y_ctx = d["y_context"]
    return {
        "X_context": d["X_context"],
        "y_context": y_ctx,
        "points": pts,
        "n_total": int(len(y_ctx)),
        "n_flood": int((y_ctx == 1).sum()),
        "n_nonflood": int((y_ctx == 0).sum()),
    }


def run_flood_extent_classification(
    descriptors_3d: np.ndarray,
    context: dict,
    threshold: float = TABPFN_THRESHOLD,
    log_cb: Optional[Callable[[str], None]] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, object]:
    """
    Classify every valid pixel's 9-feature vector (C1-C9) using classify.FloodClassifier.
    Returns prob_grid (H, W), mask_grid (H, W), classifier_used ("tabpfn" | "fallback").
    """
    rows, cols, n_feat = descriptors_3d.shape
    assert n_feat == 9, f"Expected 9 features C1-C9, got {n_feat}"

    if log_cb:
        log_cb(
            f"Initializing FloodClassifier (n_estimators={TABPFN_N_ESTIMATORS}, "
            f"random_state={TABPFN_RANDOM_STATE}, device='cpu') with {context['n_total']} "
            f"Guangxi context samples ({context['n_flood']} flood / {context['n_nonflood']} non-flood)..."
        )
    if progress_cb:
        progress_cb(0.15, "Fitting in-context classifier")

    clf = FloodClassifier(
        n_estimators=TABPFN_N_ESTIMATORS,
        random_state=TABPFN_RANDOM_STATE,
        device="cpu",
        use_fallback_if_unlicensed=True,
    )
    clf.fit_context(context["X_context"], context["y_context"])
    classifier_used = "fallback" if clf._is_fallback else "tabpfn"

    if log_cb:
        if classifier_used == "fallback":
            log_cb("WARNING: TabPFN weights unavailable; using Fallback classifier (HistGradientBoostingClassifier).")
        else:
            log_cb("TabPFN pretrained in-context model active.")

    flat_X = descriptors_3d.reshape(-1, 9)
    valid = ~np.any(np.isnan(flat_X), axis=1)
    prob_flat = np.zeros(flat_X.shape[0], dtype=np.float64)

    # Predict in batches so progress updates cleanly
    valid_idx = np.where(valid)[0]
    batch_size = 5000
    t0 = time.time()
    for start in range(0, len(valid_idx), batch_size):
        sl = valid_idx[start:start + batch_size]
        prob_flat[sl] = clf.predict_proba_flood(flat_X[sl])
        if progress_cb:
            frac = min(1.0, (start + len(sl)) / max(1, len(valid_idx)))
            progress_cb(0.25 + 0.70 * frac, f"Predicting flood extent ({start + len(sl)}/{len(valid_idx)} px)")

    prob_grid = prob_flat.reshape(rows, cols)
    mask_grid = (prob_grid >= threshold).astype(np.uint8)

    if log_cb:
        n_flood_px = int(mask_grid.sum())
        pct = 100.0 * n_flood_px / max(1, rows * cols)
        log_cb(
            f"Classification complete in {time.time() - t0:.2f}s using '{classifier_used}': "
            f"{n_flood_px}/{rows * cols} pixels ({pct:.1f}%) inside P >= {threshold} mask."
        )

    return {
        "prob_grid": prob_grid,
        "mask_grid": mask_grid,
        "classifier_used": classifier_used,
        "flood_pixel_count": int(mask_grid.sum()),
        "total_pixels": int(rows * cols),
    }
