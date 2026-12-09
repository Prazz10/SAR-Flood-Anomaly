"""
Sentinel-1 SAR anomaly history at a point — the TCEV method of Ta et al. (2026)
applied as a "has this happened before?" detector.

For every Sentinel-1 VH acquisition at the point we ask: how extreme is this
backscatter compared with the same season in *other* years?

  1. Group the series by meteorological season (DJF, MAM, JJA, SON) — Sec. 3.1.
  2. For each acquisition, fit the pixel's TCEV distribution (Eq. 7) on the
     same-season observations of all other years (leave-one-year-out, so an
     event never explains itself away).
  3. Anomaly score = F_TCEV(−σ_dB) (Eq. 9). Open water is dark in VH, so a flood
     shows up as a very high score. Scores ≥ 0.95 are reported as anomalies,
     ≥ 0.99 as severe.

Requires an authenticated Google Earth Engine account (`earthengine authenticate`)
and a Cloud project in JALCHITRA_GEE_PROJECT.
"""

from __future__ import annotations

import os
from collections import Counter
from datetime import datetime, timezone

import numpy as np

from .features import empirical_cdf_sorted, pixel_features
from .tcev import fit_tcev

ANOMALY = 0.95
SEVERE = 0.99
SEASONS = {12: "DJF", 1: "DJF", 2: "DJF", 3: "MAM", 4: "MAM", 5: "MAM",
           6: "JJA", 7: "JJA", 8: "JJA", 9: "SON", 10: "SON", 11: "SON"}

_ee_ready: bool | None = None
_ee_error: str | None = None


def earth_engine_status() -> dict:
    global _ee_ready, _ee_error
    if _ee_ready is None:
        try:
            import ee
            ee.Initialize(project=os.environ.get("JALCHITRA_GEE_PROJECT", "sar-flood-anomaly-mapping"))
            _ee_ready = True
        except Exception as e:  # not installed, not authenticated, no project…
            _ee_ready, _ee_error = False, str(e).splitlines()[0][:300]
    return {"available": _ee_ready, "error": _ee_error}


def _point_series(lon: float, lat: float) -> tuple[np.ndarray, np.ndarray, dict]:
    import ee
    pt = ee.Geometry.Point([lon, lat])
    col = (ee.ImageCollection("COPERNICUS/S1_GRD")
           .filterBounds(pt)
           .filter(ee.Filter.eq("instrumentMode", "IW"))
           .filter(ee.Filter.listContains("transmitterReceiverPolarisation", "VH")))
    # one consistent viewing geometry (Sec. 3.1): the most frequent pass + relative orbit
    orbits = col.aggregate_array("relativeOrbitNumber_start").getInfo()
    passes = col.aggregate_array("orbitProperties_pass").getInfo()
    if not orbits:
        return np.array([]), np.array([]), {}
    (orbit, pdir), _ = Counter(zip(orbits, passes)).most_common(1)[0]
    col = (col.filter(ee.Filter.eq("relativeOrbitNumber_start", orbit))
              .filter(ee.Filter.eq("orbitProperties_pass", pdir)).select("VH"))
    raw = col.getRegion(pt, 30).getInfo()
    hdr = raw[0]
    ti, vi = hdr.index("time"), hdr.index("VH")
    rows = sorted((r[ti], r[vi]) for r in raw[1:] if r[vi] is not None)
    t = np.array([r[0] for r in rows], dtype=np.int64)
    v = np.array([r[1] for r in rows], dtype=float)
    return t, v, {"relative_orbit": orbit, "pass": pdir}


def anomaly_history(lon: float, lat: float, min_baseline: int = 12) -> dict:
    status = earth_engine_status()
    if not status["available"]:
        return {"available": False, "error": status["error"]}
    t, v, geometry = _point_series(lon, lat)
    if len(t) == 0:
        return {"available": True, "observations": 0, "anomalies": [], "geometry": geometry}
    dates = [datetime.fromtimestamp(x / 1000, timezone.utc) for x in t]
    years = np.array([d.year for d in dates])
    seasons = np.array([SEASONS[d.month] for d in dates])
    scores = np.full(len(v), np.nan)
    for s in np.unique(seasons):
        in_s = seasons == s
        for y in np.unique(years[in_s]):
            test = in_s & (years == y)
            base = v[in_s & (years != y)]
            if len(base) < min_baseline:
                continue
            _, fit = pixel_features(base)
            xs, F = empirical_cdf_sorted(-base)
            params = fit_tcev(xs, F, fit)
            scores[test] = params.cdf(-v[test])
    out = []
    for d, val, sc, sea in zip(dates, v, scores, seasons):
        if np.isfinite(sc) and sc >= ANOMALY:
            out.append({"date": d.date().isoformat(), "vh_db": round(float(val), 2), "score": round(float(sc), 4),
                        "season": str(sea), "severity": "severe" if sc >= SEVERE else "anomalous"})
    return {
        "available": True,
        "geometry": geometry,
        "observations": int(len(v)),
        "scored": int(np.isfinite(scores).sum()),
        "period": [dates[0].date().isoformat(), dates[-1].date().isoformat()],
        "series": [{"date": d.date().isoformat(), "vh_db": round(float(val), 2),
                    "score": None if not np.isfinite(sc) else round(float(sc), 4)}
                   for d, val, sc in zip(dates, v, scores)],
        "anomalies": out,
    }
