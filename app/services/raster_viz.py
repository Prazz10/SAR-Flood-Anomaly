"""
Raster visualization and GeoTIFF I/O using rasterio + matplotlib.

Generates pre-rendered transparent/colourized PNG overlays with geographic bounds
for Leaflet L.imageOverlay, and georeferenced GeoTIFFs for export.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.colors as mcolors
import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_bounds
from scipy.ndimage import binary_erosion

# Light-to-deep blue ramp matching Section 5 design tokens
BLUE_RAMP_CMAP = mcolors.LinearSegmentedColormap.from_list(
    "tfam_blue",
    ["#F4F8FC", "#CFE2FA", "#7FB2E5", "#2563A8", "#16324F"],
    N=256,
)

# SAR VH dB ramp: very dark blue-black for specular water (-26 dB) to bright silver-slate for urban/forest (-8 dB)
SAR_VH_CMAP = mcolors.LinearSegmentedColormap.from_list(
    "sar_vh_db",
    ["#0A192F", "#1B3B6F", "#4A607A", "#8A9BB0", "#CBD5E1", "#F8FAFC"],
    N=256,
)

# Feature C1-C9 sequential scientific ramp (colorblind-safe)
FEATURE_CMAP = mcolors.LinearSegmentedColormap.from_list(
    "tfam_feature",
    ["#F4F8FC", "#B8D4F4", "#5B93D6", "#2563A8", "#16324F"],
    N=256,
)


def make_transform(bbox: List[float], rows: int, cols: int):
    """Build rasterio Affine transform from [west, south, east, north]."""
    west, south, east, north = bbox
    return from_bounds(west, south, east, north, cols, rows)


def leaflet_bounds(bbox: List[float]) -> List[List[float]]:
    """Convert [west, south, east, north] to Leaflet [[south, west], [north, east]]."""
    west, south, east, north = bbox
    return [[float(south), float(west)], [float(north), float(east)]]


def save_geotiff(
    array: np.ndarray,
    out_path: Path,
    bbox: List[float],
    nodata: float = -9999.0,
) -> Path:
    """Write a 2-D float32 GeoTIFF using rasterio."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows, cols = array.shape
    transform = make_transform(bbox, rows, cols)
    clean = np.where(np.isfinite(array), array.astype(np.float32), np.float32(nodata))

    with rasterio.open(
        out_path,
        "w",
        driver="GTiff",
        height=rows,
        width=cols,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
        nodata=nodata,
    ) as dst:
        dst.write(clean, 1)
    return out_path


def _save_rgba_png(rgba: np.ndarray, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.fromarray(rgba, mode="RGBA")
    img.save(out_path, format="PNG", optimize=True)
    return out_path


def render_sar_vh_png(
    vh_db: np.ndarray,
    out_path: Path,
    vmin: float = -26.0,
    vmax: float = -8.0,
) -> Tuple[Path, dict]:
    """Render a raw Sentinel-1 VH dB scene as a crisp scientific grayscale/water PNG."""
    norm = np.clip((vh_db - vmin) / max(1e-6, vmax - vmin), 0.0, 1.0)
    rgba_f = SAR_VH_CMAP(norm)
    rgba_f[..., 3] = np.where(np.isfinite(vh_db), 0.94, 0.0)
    rgba = (np.clip(rgba_f, 0.0, 1.0) * 255).astype(np.uint8)
    _save_rgba_png(rgba, out_path)
    valid = vh_db[np.isfinite(vh_db)]
    stats = {
        "vmin": float(vmin),
        "vmax": float(vmax),
        "min": float(np.min(valid)) if valid.size else None,
        "max": float(np.max(valid)) if valid.size else None,
        "mean": float(np.mean(valid)) if valid.size else None,
    }
    return out_path, stats


def render_tfam_png(
    tfam_grid: np.ndarray,
    out_path: Path,
    mask_grid: Optional[np.ndarray] = None,
) -> Tuple[Path, dict]:
    """
    Render continuous TFAM (0..1) using the light-to-deep blue ramp.
    Pixels outside the TabPFN mask (or <= 0) are semi-transparent pale tint so terrain shows.
    """
    norm = np.clip(tfam_grid, 0.0, 1.0)
    rgba_f = BLUE_RAMP_CMAP(norm)
    if mask_grid is not None:
        inside = mask_grid.astype(bool) & np.isfinite(tfam_grid)
        rgba_f[..., 3] = np.where(inside, 0.25 + 0.70 * norm, 0.08)
    else:
        rgba_f[..., 3] = np.where(tfam_grid > 0.0, 0.25 + 0.70 * norm, 0.08)
    rgba = (np.clip(rgba_f, 0.0, 1.0) * 255).astype(np.uint8)
    _save_rgba_png(rgba, out_path)

    valid = tfam_grid[np.isfinite(tfam_grid)]
    nonzero = tfam_grid[tfam_grid > 0]
    stats = {
        "min": float(np.min(valid)) if valid.size else 0.0,
        "max": float(np.max(valid)) if valid.size else 0.0,
        "mean_all": float(np.mean(valid)) if valid.size else 0.0,
        "mean_masked": float(np.mean(nonzero)) if nonzero.size else 0.0,
        "masked_pixels": int(nonzero.size),
    }
    return out_path, stats


def render_probability_png(prob_grid: np.ndarray, out_path: Path) -> Path:
    """Render TabPFN P(flood) probability [0, 1] using light-to-deep blue ramp."""
    norm = np.clip(prob_grid, 0.0, 1.0)
    rgba_f = BLUE_RAMP_CMAP(norm)
    rgba_f[..., 3] = np.where(np.isfinite(prob_grid), 0.15 + 0.78 * norm, 0.0)
    rgba = (np.clip(rgba_f, 0.0, 1.0) * 255).astype(np.uint8)
    return _save_rgba_png(rgba, out_path)


def render_binary_mask_png(
    mask_grid: np.ndarray,
    out_path: Path,
    fill_rgba: Tuple[int, int, int, int] = (37, 99, 168, 175),
    edge_rgba: Tuple[int, int, int, int] = (22, 50, 79, 245),
) -> Path:
    """Render binary flood extent mask with crisp edge boundary."""
    b = mask_grid.astype(bool)
    eroded = binary_erosion(b, structure=np.ones((3, 3), dtype=bool), border_value=0)
    edge = b & ~eroded
    rgba = np.zeros((*b.shape, 4), dtype=np.uint8)
    rgba[b] = fill_rgba
    rgba[edge] = edge_rgba
    return _save_rgba_png(rgba, out_path)


def render_outline_png(
    mask_grid: np.ndarray,
    out_path: Path,
    color_rgba: Tuple[int, int, int, int] = (22, 50, 79, 255),
) -> Path:
    """Render contrasting dark navy outline for reference flood mask overlay."""
    b = mask_grid.astype(bool)
    eroded = binary_erosion(b, structure=np.ones((3, 3), dtype=bool), border_value=0)
    edge = b & ~eroded
    rgba = np.zeros((*b.shape, 4), dtype=np.uint8)
    rgba[edge] = color_rgba
    return _save_rgba_png(rgba, out_path)


def render_feature_png(feature_grid: np.ndarray, out_path: Path) -> Tuple[Path, dict]:
    """Render a C1-C9 feature grid with robust percentile clipping."""
    valid = feature_grid[np.isfinite(feature_grid)]
    if valid.size == 0:
        rgba = np.zeros((*feature_grid.shape, 4), dtype=np.uint8)
        _save_rgba_png(rgba, out_path)
        return out_path, {"vmin": 0.0, "vmax": 1.0, "mean": 0.0, "std": 0.0}

    vmin = float(np.percentile(valid, 2))
    vmax = float(np.percentile(valid, 98))
    if vmax <= vmin:
        vmax = vmin + 1e-6

    norm = np.clip((feature_grid - vmin) / (vmax - vmin), 0.0, 1.0)
    rgba_f = FEATURE_CMAP(np.nan_to_num(norm, nan=0.0))
    rgba_f[..., 3] = np.where(np.isfinite(feature_grid), 0.90, 0.0)
    rgba = (np.clip(rgba_f, 0.0, 1.0) * 255).astype(np.uint8)
    _save_rgba_png(rgba, out_path)

    stats = {
        "vmin": round(vmin, 4),
        "vmax": round(vmax, 4),
        "min": round(float(np.min(valid)), 4),
        "max": round(float(np.max(valid)), 4),
        "mean": round(float(np.mean(valid)), 4),
        "std": round(float(np.std(valid)), 4),
    }
    return out_path, stats


def render_bound_hit_png(bound_hit_grid: np.ndarray, fit_failed_grid: np.ndarray, out_path: Path) -> Path:
    """Render TCEV optimizer bound-hit (amber) and failed-fit (red) flags."""
    rgba = np.zeros((*bound_hit_grid.shape, 4), dtype=np.uint8)
    rgba[bound_hit_grid.astype(bool)] = (183, 121, 31, 200)   # #B7791F warning amber
    rgba[fit_failed_grid.astype(bool)] = (180, 68, 60, 230)   # #B4443C error red
    return _save_rgba_png(rgba, out_path)
