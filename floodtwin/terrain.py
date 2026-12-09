"""
Terrain hydrology for the flood simulation.

One priority-flood pass over the DEM (Barnes et al. 2014) gives us everything:

  * pop order     — a topological order in which every cell comes after the cell it drains into
  * receiver      — the neighbour each cell drains to (the cell that "flooded" it)
  * accumulation  — upstream contributing area (cells), summed in reverse pop order
  * drainage      — the stream network: cells with large accumulation, plus permanent water
  * HAND          — Height Above Nearest Drainage (Rennó et al. 2008; Nobre et al. 2011):
                    elevation of a cell minus the elevation of the stream cell it drains to.

A cell is inundated when the water in its stream rises above it, so for a water
stage h (metres above normal water level) the simulated depth is simply

        depth = h - HAND      where h > HAND, else dry.

This is the same terrain-only inundation model used by NOAA's National Water
Model / OWP HAND-FIM; it gives a fast, physically interpretable, steady-state
flood extent (it does not model flow timing, levees or drainage infrastructure).
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass

import numpy as np

NAN = float("nan")
UNKNOWN_HAND = 9999.0  # cells whose nearest drainage lies outside the analysed window
_NEIGHBOURS = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))


@dataclass
class Hydrology:
    hand: np.ndarray          # metres above nearest drainage, float32 (H, W)
    pond: np.ndarray          # extra depth inside filled depressions (filled - ground), metres (H, W)
    reach_factor: np.ndarray  # share of the main-river stage rise felt by the stream this cell drains to (H, W)
    accumulation: np.ndarray  # contributing cells, float64 (H, W)
    drainage: np.ndarray      # bool (H, W)
    receiver: np.ndarray      # flat index of downstream cell, -1 at outlets (H*W,)
    order: np.ndarray         # topological order: every cell after the cell it drains into
    stream_threshold: int


def priority_flood(dem: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (pop_order, receiver, filled_dem) for a DEM whose border cells are outlets."""
    h, w = dem.shape
    z = dem.ravel().tolist()
    n = h * w
    filled = list(z)
    closed = bytearray(n)
    receiver = [-1] * n
    order: list[int] = []
    heap: list[tuple[float, int, int]] = []
    counter = 0
    for r in range(h):
        for c in (0, w - 1) if w > 1 else (0,):
            i = r * w + c
            if not closed[i]:
                closed[i] = 1
                heap.append((z[i], counter, i)); counter += 1
    for c in range(1, w - 1):
        for r in (0, h - 1) if h > 1 else (0,):
            i = r * w + c
            if not closed[i]:
                closed[i] = 1
                heap.append((z[i], counter, i)); counter += 1
    heapq.heapify(heap)
    push, pop = heapq.heappush, heapq.heappop
    while heap:
        zi, _, i = pop(heap)
        order.append(i)
        r, c = divmod(i, w)
        for dr, dc in _NEIGHBOURS:
            rr, cc = r + dr, c + dc
            if 0 <= rr < h and 0 <= cc < w:
                j = rr * w + cc
                if not closed[j]:
                    closed[j] = 1
                    receiver[j] = i
                    # depressions are filled up to the spill level; counter keeps flats draining outward
                    zj = z[j] if z[j] > zi else zi
                    filled[j] = zj
                    push(heap, (zj, counter, j)); counter += 1
    return (np.asarray(order, dtype=np.int64), np.asarray(receiver, dtype=np.int64),
            np.asarray(filled).reshape(h, w))


def _smooth3(a: np.ndarray) -> np.ndarray:
    p = np.pad(a, 1, mode="edge")
    return sum(p[1 + dr:1 + dr + a.shape[0], 1 + dc:1 + dc + a.shape[1]]
               for dr in (-1, 0, 1) for dc in (-1, 0, 1)) / 9.0


def analyse(dem: np.ndarray, permanent_water: np.ndarray | None = None,
            stream_area_km2: float = 1.0, cell_m: float = 30.0, main_river_km2: float = 100.0) -> Hydrology:
    """
    `reach_factor`: a flood that raises the main river by h does not raise a 1 km² ditch by h.
    Using Q ∝ A^0.8 (catchment area) and stage ∝ Q^0.6, a stream's rise scales ≈ sqrt(A / A_main);
    permanent water (the main rivers/lakes) feels the full rise. This mirrors how operational
    HAND flood mapping assigns a different stage to every reach.
    """
    h, w = dem.shape
    # light smoothing removes the 1 m quantisation steps / speckle of the source tiles
    dem = _smooth3(dem)
    order, receiver, filled = priority_flood(dem)

    acc = np.ones(h * w)
    rec = receiver.tolist()
    acc_l = acc.tolist()
    for i in reversed(order.tolist()):
        j = rec[i]
        if j >= 0:
            acc_l[j] += acc_l[i]
    acc = np.asarray(acc_l)

    threshold = max(20, int(stream_area_km2 * 1e6 / (cell_m * cell_m)))
    drainage = acc >= threshold
    if permanent_water is not None:
        drainage |= permanent_water.ravel()

    cell_km2 = cell_m * cell_m / 1e6
    factor_d = np.minimum(1.0, np.sqrt(acc * cell_km2 / main_river_km2))
    if permanent_water is not None:
        factor_d[permanent_water.ravel()] = 1.0
    fac_d_l = factor_d.tolist()
    fac_l = [0.0] * (h * w)

    # thresholds use the depression-filled surface: a hollow only floods once water reaches
    # its spill point; it is then deeper by (filled - ground)
    z = filled.ravel()
    base = np.empty(h * w)
    base_l = base.tolist()
    z_l = z.tolist()
    drain_l = drainage.tolist()
    for i in order.tolist():
        j = rec[i]
        if drain_l[i]:
            base_l[i] = z_l[i]
            fac_l[i] = fac_d_l[i]
        elif j < 0:
            base_l[i] = NAN  # drains off the map before reaching a stream: unknown
        else:
            base_l[i] = base_l[j]
            fac_l[i] = fac_l[j]
    hand = z - np.asarray(base_l)
    hand = np.where(np.isnan(hand), UNKNOWN_HAND, np.maximum(hand, 0.0)).astype(np.float32)

    return Hydrology(
        hand=hand.reshape(h, w),
        pond=(filled - dem).astype(np.float32),
        reach_factor=np.asarray(fac_l, dtype=np.float32).reshape(h, w),
        accumulation=acc.reshape(h, w),
        drainage=drainage.reshape(h, w),
        receiver=receiver,
        order=order,
        stream_threshold=threshold,
    )


def assign_rivers(order: np.ndarray, receiver: np.ndarray, river_label: np.ndarray) -> np.ndarray:
    """
    Which labelled river each cell ultimately drains into (0 = none inside the window).
    Labelled cells keep their label; every other cell inherits its receiver's (pop order is topological).
    """
    lab = river_label.ravel().astype(np.int32).tolist()
    rec = receiver.tolist()
    out = [0] * len(lab)
    for i in order.tolist():
        if lab[i]:
            out[i] = lab[i]
        else:
            j = rec[i]
            out[i] = out[j] if j >= 0 else 0
    return np.asarray(out, dtype=np.int32).reshape(river_label.shape)
