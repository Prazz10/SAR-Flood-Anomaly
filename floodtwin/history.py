"""
Historical evidence: has this flood happened here before, and how rare is it?

Two independent historical records are combined:

1. **Where water has been** — JRC Global Surface Water occurrence (Landsat, 1984–2021),
   loaded per-pixel in tiles.py. A simulated flooded cell with occurrence > 0 has been
   seen under water before ("recurring"); occurrence = 0 means the scenario floods
   ground that satellites never saw wet in 38 years ("unprecedented").

2. **How big floods have been** — daily river discharge for the main river in the area,
   1984–present, from the Copernicus GloFAS v4 reanalysis (served by the Open-Meteo
   Flood API). Annual maxima are fitted with a Gumbel (EV1) distribution by
   L-moments to give return periods.

Linking the two (the stage–discharge link) is done by calibration, not assumption:
the HAND stage whose flood extent best matches the JRC "ever-wet" footprint is taken as
the stage of the largest flood in the JRC period. Other discharges are mapped to
stage with a wide-channel Manning rating curve, h ∝ (Q − Q_normal)^0.6.
All of these are approximations and are reported as such in the UI.
"""

from __future__ import annotations

import json
import math
import urllib.parse
import urllib.error
import urllib.request
import time
from datetime import date, datetime, timezone

import numpy as np

from .terrain import UNKNOWN_HAND
from .tiles import CACHE_DIR, USER_AGENT

GLOFAS_URL = "https://flood-api.open-meteo.com/v1/flood"
RECORD_START = "1984-01-01"
JRC_PERIOD = (1984, 2021)
EULER = 0.5772156649
RATING_EXPONENT = 0.6  # Manning, wide rectangular channel: Q ∝ h^(5/3)


def calibrate_stage(flood_stage: np.ndarray, occurrence: np.ndarray, main_river: np.ndarray | None = None) -> dict:
    """
    Estimate the main-river stage of the largest flood in the satellite record.
    `flood_stage` = main-river rise at which each cell starts to flood (HAND / reach factor).
    Only the main river's floodplain is used when it is large enough: ponds along small
    streams say little about how high the river itself rose.
    """
    valid = flood_stage < UNKNOWN_HAND
    permanent = occurrence >= 75
    ever_wet = (occurrence > 0) & ~permanent & valid
    if main_river is not None and (ever_wet & main_river).sum() >= 50:
        ever_wet &= main_river
    hand = flood_stage
    n_wet = int(ever_wet.sum())
    if n_wet < 50:
        return {"calibrated": False, "reason": "Too little historical surface water in this area to calibrate.",
                "ever_wet_cells": n_wet}
    # The largest historical flood must have reached (at least) most of the cells that satellites
    # saw wet. Its stage is estimated as the 90th percentile of HAND over those cells — robust to
    # the DEM noise (trees/buildings in SRTM) that makes a best-overlap fit unstable in flat towns.
    stage = float(np.percentile(hand[ever_wet], 90))
    stage = round(min(max(stage, 0.25), 25.0), 2)
    sim = (hand <= stage) & valid & ~permanent
    union = int((sim | ever_wet).sum())
    iou = int((sim & ever_wet).sum()) / union if union else 0.0
    return {
        "calibrated": True,
        "stage_m": stage,
        "method": "90th percentile of the flooding level of main-river floodplain cells seen wet 1984–2021",
        "recall": 0.9,
        "iou": round(iou, 3),
        "ever_wet_cells": n_wet,
        "reason": None,
    }


def _get_json(url: str, cache_name: str) -> dict:
    path = CACHE_DIR / "api" / cache_name
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 2:
                raise
            time.sleep(6 * (attempt + 1))  # free API rate limit: back off and retry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def fetch_discharge(lon: float, lat: float) -> dict | None:
    """Daily GloFAS discharge for the strongest river cell within ~5 km of (lon, lat)."""
    end = date.today().isoformat()
    # GloFAS cells are 0.05°; the river may sit in a neighbouring cell, so try the centre + 4 neighbours
    pts = [(lat, lon), (lat + 0.05, lon), (lat - 0.05, lon), (lat, lon + 0.05), (lat, lon - 0.05)]
    q = urllib.parse.urlencode({
        "latitude": ",".join(f"{p[0]:.4f}" for p in pts),
        "longitude": ",".join(f"{p[1]:.4f}" for p in pts),
        "daily": "river_discharge",
        "start_date": RECORD_START,
        "end_date": end,
    })
    try:
        data = _get_json(f"{GLOFAS_URL}?{q}", f"glofas_{lat:.3f}_{lon:.3f}_{end[:7]}.json")
    except Exception as e:  # offline / rate-limited: the map still works without the record
        print(f"[history] discharge unavailable: {e}")
        return None
    series = data if isinstance(data, list) else [data]
    best = None
    for s in series:
        vals = np.array([np.nan if v is None else v for v in s["daily"]["river_discharge"]], dtype=float)
        if np.isfinite(vals).sum() < 365 * 5:
            continue
        mean = float(np.nanmean(vals))
        if best is None or mean > best[0]:
            best = (mean, s, vals)
    if best is None or best[0] <= 0.5:
        return None
    _, s, vals = best
    return {"lat": s["latitude"], "lon": s["longitude"], "time": s["daily"]["time"], "q": vals}


def gumbel_lmoments(x: np.ndarray) -> tuple[float, float]:
    """Gumbel location/scale from sample L-moments (Hosking 1990)."""
    x = np.sort(x)
    n = len(x)
    b0 = x.mean()
    b1 = np.sum((np.arange(1, n + 1) - 1) / (n - 1) * x) / n
    l2 = 2 * b1 - b0
    scale = l2 / math.log(2)
    loc = b0 - EULER * scale
    return float(loc), float(scale)


def discharge_record(lon: float, lat: float) -> dict | None:
    rec = fetch_discharge(lon, lat)
    if rec is None:
        return None
    years = np.array([int(t[:4]) for t in rec["time"]])
    q = rec["q"]
    this_year = date.today().year
    peaks = []
    for y in np.unique(years):
        m = (years == y) & np.isfinite(q)
        if m.sum() < 300 and y != this_year:
            continue
        if m.sum() == 0:
            continue
        idx = np.flatnonzero(m)[np.nanargmax(q[m])]
        peaks.append({"year": int(y), "date": rec["time"][idx], "q": round(float(q[idx]), 2),
                      "complete": bool(m.sum() >= 300)})
    complete = np.array([p["q"] for p in peaks if p["complete"]])
    if len(complete) < 10:
        return None
    loc, scale = gumbel_lmoments(complete)
    jrc_peaks = [p for p in peaks if JRC_PERIOD[0] <= p["year"] <= JRC_PERIOD[1]]
    q_ref = max(jrc_peaks, key=lambda p: p["q"]) if jrc_peaks else max(peaks, key=lambda p: p["q"])
    return {
        "station": {"lat": rec["lat"], "lon": rec["lon"], "source": "Copernicus GloFAS v4 reanalysis via Open-Meteo"},
        "period": [rec["time"][0], rec["time"][-1]],
        "q_normal": round(float(np.nanmedian(q)), 2),
        "q_mean_annual_max": round(float(complete.mean()), 2),
        "gumbel": {"loc": loc, "scale": scale},
        "annual_peaks": peaks,
        "reference_peak": q_ref,
        "return_levels": {str(T): round(loc - scale * math.log(-math.log(1 - 1 / T)), 2)
                          for T in (2, 5, 10, 25, 50, 100, 500)},
    }


def link_stage_to_discharge(calibration: dict, discharge: dict | None) -> dict | None:
    """Rating curve h = h_ref · ((Q − Q_normal)/(Q_ref − Q_normal))^0.6, anchored by calibration."""
    if not discharge or not calibration.get("calibrated"):
        return None
    q_ref = discharge["reference_peak"]["q"]
    q_norm = discharge["q_normal"]
    if q_ref <= q_norm:
        return None
    h_ref = calibration["stage_m"]
    loc, scale = discharge["gumbel"]["loc"], discharge["gumbel"]["scale"]

    def stage(qv: float) -> float:
        return h_ref * (max(qv - q_norm, 0.0) / (q_ref - q_norm)) ** RATING_EXPONENT

    levels = {T: round(stage(qv), 2) for T, qv in discharge["return_levels"].items()}
    for p in discharge["annual_peaks"]:
        p["stage_m"] = round(stage(p["q"]), 2)
    return {
        "h_ref": h_ref,
        "q_ref": q_ref,
        "q_normal": q_norm,
        "exponent": RATING_EXPONENT,
        "gumbel": {"loc": loc, "scale": scale},
        "stage_for_return_period": levels,
    }


def ensemble_forecast(lon: float, lat: float, days: int = 30) -> dict | None:
    """
    GloFAS 51-member ensemble river-flow forecast for the record's river cell (Open-Meteo Flood API).
    Cached per hour; each member's peak flow and date are what the UI turns into water levels.
    """
    now = datetime.now(timezone.utc)
    q = urllib.parse.urlencode({"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}",
                                "daily": "river_discharge", "forecast_days": days, "ensemble": "true"})
    try:
        data = _get_json(f"{GLOFAS_URL}?{q}", f"forecast_{lat:.3f}_{lon:.3f}_{now:%Y%m%d%H}.json")
    except Exception as e:
        print(f"[history] forecast unavailable: {e}")
        return None
    daily = data["daily"]
    times = daily["time"]
    members = [k for k in daily if k.startswith("river_discharge_member")] or ["river_discharge"]
    if "river_discharge" in daily and members[0] != "river_discharge":
        members = ["river_discharge"] + members  # the control run is a member too
    m = np.array([[np.nan if v is None else v for v in daily[k]] for k in members], dtype=float)
    ok = np.isfinite(m).any(axis=1)
    m = m[ok]
    if m.size == 0:
        return None
    today = now.date().isoformat()
    future = np.array([t >= today for t in times])
    if not future.any():
        return None
    mf = np.where(future[None, :], m, np.nan)
    peak_idx = np.nanargmax(mf, axis=1)
    peaks = [{"q": round(float(mf[i, j]), 2), "date": times[j]} for i, j in enumerate(peak_idx)]
    pct = lambda p: [None if not np.isfinite(v) else round(float(v), 2) for v in np.nanpercentile(m, p, axis=0)]
    return {
        "issued": times[0] if not future[0] else today,
        "source": "Copernicus GloFAS v4 ensemble forecast via Open-Meteo",
        "members": int(m.shape[0]),
        "time": times,
        "p10": pct(10), "p50": pct(50), "p90": pct(90),
        "member_peaks": peaks,
    }
