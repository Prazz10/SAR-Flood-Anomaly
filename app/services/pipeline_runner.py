"""
Chunked multiprocessing batch runner wrapping features.py and tcev.py.

Calls the existing 1D functions (pixel_features, empirical_cdf_sorted, fit_tcev,
event_anomaly_score) over pixel chunks and records per-chunk failure counts and
TCEV parameter bound hits.
"""

from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Callable, Dict, List, Optional

import numpy as np

from app.config import MIN_SEGMENT_LEN, TCEV_SLOPE_EPS
from features import empirical_cdf_sorted, pixel_features
from tcev import TCEVParams, event_anomaly_score, fit_tcev, initial_guess_from_piecewise


def _process_chunk(args) -> dict:
    """Worker entrypoint for one chunk of pixel histories."""
    np.seterr(over="ignore", invalid="ignore")
    chunk_idx, start_idx, histories_chunk, event_chunk, min_segment, eps = args
    n = histories_chunk.shape[0]
    descriptors = np.full((n, 9), np.nan, dtype=np.float64)
    tcev_params = np.full((n, 4), np.nan, dtype=np.float64)
    bound_hit = np.zeros(n, dtype=bool)
    fit_failed = np.zeros(n, dtype=bool)
    event_scores = np.full(n, np.nan, dtype=np.float64)

    failed_count = 0
    bound_count = 0

    for i in range(n):
        hist = histories_chunk[i]
        valid = hist[np.isfinite(hist)]
        if len(valid) < 2 * min_segment:
            fit_failed[i] = True
            failed_count += 1
            continue

        try:
            desc, fit = pixel_features(valid, min_segment=min_segment)
            sigma_prime = -valid
            x_sorted, F = empirical_cdf_sorted(sigma_prime)
            params = fit_tcev(x_sorted, F, fit)

            # Detect bound hits on lower slope constraint (eps = 1e-3 in tcev.py)
            hit = (params.a1 <= eps + 1e-6) or (params.a2 <= eps + 1e-6)
            descriptors[i] = desc
            tcev_params[i] = (params.a1, params.b1, params.a2, params.b2)
            bound_hit[i] = hit
            if hit:
                bound_count += 1

            if event_chunk is not None and np.isfinite(event_chunk[i]):
                event_scores[i] = event_anomaly_score(params, float(event_chunk[i]))
        except Exception:
            fit_failed[i] = True
            failed_count += 1

    return {
        "chunk_idx": chunk_idx,
        "start_idx": start_idx,
        "end_idx": start_idx + n,
        "descriptors": descriptors,
        "tcev_params": tcev_params,
        "bound_hit": bound_hit,
        "fit_failed": fit_failed,
        "event_scores": event_scores,
        "failed_count": failed_count,
        "bound_count": bound_count,
    }


def run_chunked_pixel_pipeline(
    histories_2d: np.ndarray,
    event_obs_1d: Optional[np.ndarray] = None,
    min_segment: int = MIN_SEGMENT_LEN,
    chunk_size: int = 1000,
    max_workers: Optional[int] = None,
    log_cb: Optional[Callable[[str], None]] = None,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, object]:
    """
    Run features.py + tcev.py over (N, T) pixel histories in parallel chunks.

    Returns dict with:
      - descriptors: (N, 9)
      - tcev_params: (N, 4)
      - bound_hit: (N,) bool
      - fit_failed: (N,) bool
      - event_scores: (N,) float
      - chunk_failures: list of per-chunk summary dicts
      - elapsed_s: float
    """
    n_pixels = histories_2d.shape[0]
    workers = max_workers or max(1, min((os.cpu_count() or 4) - 2, 12))

    descriptors = np.full((n_pixels, 9), np.nan, dtype=np.float64)
    tcev_params = np.full((n_pixels, 4), np.nan, dtype=np.float64)
    bound_hit = np.zeros(n_pixels, dtype=bool)
    fit_failed = np.zeros(n_pixels, dtype=bool)
    event_scores = np.full(n_pixels, np.nan, dtype=np.float64)

    chunks = []
    for c_idx, start in enumerate(range(0, n_pixels, chunk_size)):
        end = min(n_pixels, start + chunk_size)
        ev = event_obs_1d[start:end] if event_obs_1d is not None else None
        chunks.append((c_idx, start, histories_2d[start:end], ev, min_segment, TCEV_SLOPE_EPS))

    n_chunks = len(chunks)
    if log_cb:
        log_cb(f"Batch TCEV: {n_pixels} pixels in {n_chunks} chunks (chunk_size={chunk_size}, workers={workers})")

    t0 = time.time()
    chunk_summaries: List[dict] = []
    done_chunks = 0

    if workers <= 1 or n_chunks == 1:
        for ch in chunks:
            res = _process_chunk(ch)
            s, e = res["start_idx"], res["end_idx"]
            descriptors[s:e] = res["descriptors"]
            tcev_params[s:e] = res["tcev_params"]
            bound_hit[s:e] = res["bound_hit"]
            fit_failed[s:e] = res["fit_failed"]
            event_scores[s:e] = res["event_scores"]
            chunk_summaries.append({
                "chunk_idx": res["chunk_idx"],
                "start": s,
                "end": e,
                "failed_count": res["failed_count"],
                "bound_hit_count": res["bound_count"],
            })
            done_chunks += 1
            if progress_cb:
                progress_cb(done_chunks / n_chunks, f"TCEV chunk {done_chunks}/{n_chunks}")
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_process_chunk, ch) for ch in chunks]
            for fut in as_completed(futures):
                res = fut.result()
                s, e = res["start_idx"], res["end_idx"]
                descriptors[s:e] = res["descriptors"]
                tcev_params[s:e] = res["tcev_params"]
                bound_hit[s:e] = res["bound_hit"]
                fit_failed[s:e] = res["fit_failed"]
                event_scores[s:e] = res["event_scores"]
                chunk_summaries.append({
                    "chunk_idx": res["chunk_idx"],
                    "start": s,
                    "end": e,
                    "failed_count": res["failed_count"],
                    "bound_hit_count": res["bound_count"],
                })
                done_chunks += 1
                if progress_cb:
                    progress_cb(done_chunks / n_chunks, f"TCEV chunk {done_chunks}/{n_chunks}")
                if log_cb and (done_chunks % max(1, n_chunks // 5) == 0 or done_chunks == n_chunks):
                    elapsed = time.time() - t0
                    log_cb(
                        f"  Chunk {done_chunks}/{n_chunks} complete "
                        f"({int(done_chunks * 100 / n_chunks)}%, {elapsed:.1f}s)"
                    )

    chunk_summaries.sort(key=lambda c: c["chunk_idx"])
    elapsed_s = time.time() - t0
    total_failed = int(fit_failed.sum())
    total_bound = int(bound_hit.sum())

    if log_cb:
        log_cb(
            f"Batch TCEV done in {elapsed_s:.1f}s: "
            f"{n_pixels - total_failed}/{n_pixels} converged, "
            f"{total_bound} bound-hit pixels, {total_failed} failed."
        )

    return {
        "descriptors": descriptors,
        "tcev_params": tcev_params,
        "bound_hit": bound_hit,
        "fit_failed": fit_failed,
        "event_scores": event_scores,
        "chunk_failures": chunk_summaries,
        "total_failed": total_failed,
        "total_bound_hit": total_bound,
        "elapsed_s": elapsed_s,
    }


def evaluate_tcev_grid(tcev_params_grid: np.ndarray, vh_event_grid: np.ndarray) -> np.ndarray:
    """
    Evaluate Eq. 9 F_TCEV(-vh_event) across an (H, W) grid using TCEVParams from tcev.py.
    """
    a1 = tcev_params_grid[..., 0]
    b1 = tcev_params_grid[..., 1]
    a2 = tcev_params_grid[..., 2]
    b2 = tcev_params_grid[..., 3]
    valid = np.isfinite(a1) & np.isfinite(b1) & np.isfinite(a2) & np.isfinite(b2) & np.isfinite(vh_event_grid)
    out = np.zeros(vh_event_grid.shape, dtype=np.float64)
    if np.any(valid):
        x = -vh_event_grid[valid]
        params = TCEVParams(a1=a1[valid], b1=b1[valid], a2=a2[valid], b2=b2[valid])
        out[valid] = np.clip(params.cdf(x), 0.0, 1.0)
    return out
