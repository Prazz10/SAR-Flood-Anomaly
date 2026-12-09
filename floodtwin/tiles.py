"""
Area-of-interest grids built from public Web-Mercator (XYZ) raster tiles.

Every layer of the digital twin is sampled on the *same* tile pixel grid, so the
terrain, the historical water record and the simulated water line up exactly,
and the browser can drape them on the 3D map with just four corner coordinates.

Sources (no API key needed):
  * Terrain     — AWS Terrain Tiles, "terrarium" encoding (SRTM/ALOS/… ~30 m)
                  elevation = R*256 + G + B/256 - 32768
  * Water history — EC JRC Global Surface Water v1.4 "occurrence" (Landsat 1984–2021):
                  percentage of valid observations in which the pixel was water.
                  The public PNG encodes occurrence in the blue channel (B ≈ occ·2.55),
                  alpha = 0 where water was never observed.
"""

from __future__ import annotations

import io
import math
import os
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

TILE = 256
CACHE_DIR = Path(os.environ.get("FLOODTWIN_CACHE", Path(__file__).resolve().parent.parent / "cache"))
USER_AGENT = "FloodTwin/1.0 (research prototype)"

SOURCES = {
    "terrain": "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png",
    "occurrence": "https://storage.googleapis.com/global-surface-water/tiles2021/occurrence/{z}/{x}/{y}.png",
}


def lonlat_to_global_px(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = TILE * 2 ** z
    x = (lon + 180.0) / 360.0 * n
    lat = max(min(lat, 85.0511), -85.0511)
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


def global_px_to_lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    n = TILE * 2 ** z
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lon, lat


@dataclass
class Grid:
    """A pixel window of the global Web-Mercator raster at zoom z."""
    z: int
    x0: int  # global pixel column of the top-left cell
    y0: int
    width: int
    height: int

    @classmethod
    def around(cls, lon: float, lat: float, size_km: float, z: int = 13) -> "Grid":
        cx, cy = lonlat_to_global_px(lon, lat, z)
        m_per_px = cls.meters_per_pixel_at(lat, z)
        half = int(round(size_km * 1000.0 / m_per_px / 2.0))
        return cls(z, int(cx) - half, int(cy) - half, 2 * half, 2 * half)

    @staticmethod
    def meters_per_pixel_at(lat: float, z: int) -> float:
        return 156543.03392 * math.cos(math.radians(lat)) / 2 ** z

    @property
    def meters_per_pixel(self) -> float:
        _, lat = global_px_to_lonlat(self.x0 + self.width / 2, self.y0 + self.height / 2, self.z)
        return self.meters_per_pixel_at(lat, self.z)

    def corners(self) -> list[list[float]]:
        """[top-left, top-right, bottom-right, bottom-left] as [lon, lat] — MapLibre image order."""
        x1, y1 = self.x0 + self.width, self.y0 + self.height
        return [list(global_px_to_lonlat(x, y, self.z)) for x, y in
                ((self.x0, self.y0), (x1, self.y0), (x1, y1), (self.x0, y1))]

    def cell_lonlat(self, row: int, col: int) -> tuple[float, float]:
        return global_px_to_lonlat(self.x0 + col + 0.5, self.y0 + row + 0.5, self.z)

    def cell_of(self, lon: float, lat: float) -> tuple[int, int]:
        x, y = lonlat_to_global_px(lon, lat, self.z)
        return int(y - self.y0), int(x - self.x0)


def _fetch_tile(source: str, z: int, x: int, y: int) -> np.ndarray | None:
    """Return an RGBA uint8 array for one tile, cached on disk; None if the tile does not exist."""
    path = CACHE_DIR / "tiles" / source / str(z) / str(x) / f"{y}.png"
    missing = path.with_suffix(".missing")
    if missing.exists():
        return None
    if not path.exists():
        url = SOURCES[source].format(z=z, x=x, y=y)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                missing.parent.mkdir(parents=True, exist_ok=True)
                missing.touch()
                return None
            raise
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return np.array(Image.open(io.BytesIO(path.read_bytes())).convert("RGBA"))


def mosaic(source: str, grid: Grid) -> np.ndarray:
    """Assemble an RGBA (H, W, 4) mosaic covering `grid`; absent tiles are transparent."""
    tx0, ty0 = grid.x0 // TILE, grid.y0 // TILE
    tx1, ty1 = (grid.x0 + grid.width - 1) // TILE, (grid.y0 + grid.height - 1) // TILE
    jobs = [(tx, ty) for ty in range(ty0, ty1 + 1) for tx in range(tx0, tx1 + 1)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        tiles = list(pool.map(lambda t: _fetch_tile(source, grid.z, *t), jobs))
    big = np.zeros(((ty1 - ty0 + 1) * TILE, (tx1 - tx0 + 1) * TILE, 4), dtype=np.uint8)
    for (tx, ty), arr in zip(jobs, tiles):
        if arr is not None:
            big[(ty - ty0) * TILE:(ty - ty0 + 1) * TILE, (tx - tx0) * TILE:(tx - tx0 + 1) * TILE] = arr
    ox, oy = grid.x0 - tx0 * TILE, grid.y0 - ty0 * TILE
    return big[oy:oy + grid.height, ox:ox + grid.width]


def elevation(grid: Grid) -> np.ndarray:
    rgba = mosaic("terrain", grid).astype(np.float64)
    return rgba[..., 0] * 256.0 + rgba[..., 1] + rgba[..., 2] / 256.0 - 32768.0


def water_occurrence(grid: Grid) -> np.ndarray:
    """Historical surface-water occurrence in percent (0 = never seen as water, 1984–2021)."""
    rgba = mosaic("occurrence", grid)
    occ = np.rint(rgba[..., 2].astype(np.float64) * 100.0 / 255.0)
    occ[rgba[..., 3] == 0] = 0
    occ[(rgba[..., 3] > 0) & (occ < 1)] = 1
    return occ.astype(np.uint8)
