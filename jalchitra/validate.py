"""
Validate Jalchitra against official Copernicus EMS Rapid Mapping flood delineations.

    python -m jalchitra.validate            → prints a table and writes docs/validation.md + .json

For each event the CEMS observed flood polygons ("Flooded area" + "Flood trace", every monitoring
product unioned = maximum observed extent) are rasterised onto the exact Jalchitra grid and compared,
inside the CEMS area of interest, with:

  1. **Blind prediction** — the water level Jalchitra derives from the GloFAS river-flow peak during the
     event window (rating curve; no knowledge of the CEMS map). This is what a user would have seen.
  2. **Best level (oracle)** — the single water level with the highest F1: the ceiling of the terrain
     model itself, separating terrain-model error from level-estimation error.
  3. **History-only baseline** — "it floods where satellites saw water in 1984–2021" (JRC ever-wet).

Permanent water (JRC occurrence ≥ 75 %) and cells the model cannot simulate are excluded.
CEMS archives are expected in cache/cems/ (see EVENTS for the file names and download URLs).
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from . import analysis, history, terrain, tiles

CEMS_DIR = tiles.CACHE_DIR / "cems"
DOCS = Path(__file__).resolve().parent.parent / "docs"


@dataclass
class Event:
    code: str
    name: str
    archive: str            # file in cache/cems/
    inner: tuple[str, ...]  # nested product zips (empty = layers directly in archive)
    lon: float
    lat: float
    window: tuple[str, str]  # event dates for the GloFAS peak
    size_km: float = 12.0
    url: str = ""


EVENTS = [
    Event("EMSR865", "Montería, Colombia (Feb 2026)", "EMSR865_products.zip",
          ("EMSR865_AOI01_DEL_PRODUCT_v2.zip", "EMSR865_AOI01_DEL_MONIT01_v1.zip", "EMSR865_AOI01_DEL_MONIT02_v1.zip"),
          -75.882, 8.757, ("2026-01-25", "2026-02-28"),
          url="https://rapidmapping.emergency.copernicus.eu/backend/EMSR865/EMSR865_products.zip"),
    Event("EMSR692", "Larissa, Greece (Storm Daniel, Sep 2023)", "EMSR692_AOI03_DEL_MONIT03.zip", (),
          22.418, 39.637, ("2023-09-04", "2023-09-30"),
          url="https://rapidmapping.emergency.copernicus.eu/backend/EMSR692/AOI03/DEL_MONIT03/EMSR692_AOI03_DEL_MONIT03_v1.zip"),
]


def _layers(ev: Event) -> dict[str, list[dict]]:
    """Collect GeoJSON features by layer kind across all products of the event."""
    out: dict[str, list[dict]] = {"aoi": [], "flood": []}
    outer = zipfile.ZipFile(CEMS_DIR / ev.archive)
    zips = [zipfile.ZipFile(io.BytesIO(outer.read(n))) for n in ev.inner] if ev.inner else [outer]
    for z in zips:
        for n in z.namelist():
            if not n.endswith(".json"):
                continue
            if "areaOfInterest" in n:
                out["aoi"] += json.loads(z.read(n))["features"]
            elif "observedEvent" in n or "previousObservedEvent" in n:
                for f in json.loads(z.read(n))["features"]:
                    if f["properties"].get("notation") in ("Flooded area", "Flood trace"):
                        out["flood"].append(f)
    return out


def rasterise(features: list[dict], grid: tiles.Grid) -> np.ndarray:
    img = Image.new("L", (grid.width, grid.height), 0)
    draw = ImageDraw.Draw(img)

    def px(ring):
        pts = []
        for lon, lat, *_ in ring:
            x, y = tiles.lonlat_to_global_px(lon, lat, grid.z)
            pts.append((x - grid.x0, y - grid.y0))
        return pts

    for f in features:
        g = f["geometry"]
        polys = [g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"] if g["type"] == "MultiPolygon" else []
        for poly in polys:
            if len(poly[0]) >= 3:
                draw.polygon(px(poly[0]), fill=1)
            for hole in poly[1:]:
                if len(hole) >= 3:
                    draw.polygon(px(hole), fill=0)
    return np.asarray(img, dtype=bool)


def scores(pred: np.ndarray, truth: np.ndarray, mask: np.ndarray) -> dict:
    p, t = pred[mask], truth[mask]
    tp, fp, fn = int((p & t).sum()), int((p & ~t).sum()), int((~p & t).sum())
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    iou = tp / (tp + fp + fn) if tp + fp + fn else 0.0
    return {"f1": round(f1, 3), "iou": round(iou, 3), "precision": round(prec, 3), "recall": round(rec, 3)}


def decode(area: dict) -> tuple[np.ndarray, np.ndarray]:
    w, h = area["grid"]["width"], area["grid"]["height"]
    stage = np.frombuffer(__import__("base64").b64decode(area["layers"]["flood_stage_cm_u16"]), "<u2").reshape(h, w)
    occ = np.frombuffer(__import__("base64").b64decode(area["layers"]["occurrence_u8"]), np.uint8).reshape(h, w)
    flood_stage = np.where(stage == 65535, terrain.UNKNOWN_HAND, stage / 100.0)
    return flood_stage, occ


def stage_for_flow(rating: dict, q: float) -> float:
    return rating["h_ref"] * (max(q - rating["q_normal"], 0.0) / (rating["q_ref"] - rating["q_normal"])) ** rating["exponent"]


def event_peak_flow(area: dict, window: tuple[str, str]) -> tuple[float, str] | None:
    st = area["discharge"]["station"] if area.get("discharge") else None
    if not st:
        return None
    rec = history.fetch_discharge(st["lon"], st["lat"])
    if not rec:
        return None
    best = None
    for t, q in zip(rec["time"], rec["q"]):
        if window[0] <= t <= window[1] and np.isfinite(q) and (best is None or q > best[0]):
            best = (float(q), t)
    return best


def validate(ev: Event, dem_source: str = analysis.DEFAULT_DEM) -> dict:
    area = analysis.analyse_area(ev.lon, ev.lat, ev.size_km, dem_source=dem_source)
    g = area["grid"]
    tl = tiles.lonlat_to_global_px(*g["corners"][0], g["zoom"])
    grid = tiles.Grid(g["zoom"], int(round(tl[0])), int(round(tl[1])), g["width"], g["height"])

    layers = _layers(ev)
    truth = rasterise(layers["flood"], grid)
    aoi = rasterise(layers["aoi"], grid)
    flood_stage, occ = decode(area)
    mask = aoi & (flood_stage < terrain.UNKNOWN_HAND) & (occ < 75)
    truth &= mask

    sweep = []
    for h in np.arange(0.1, 15.01, 0.1):
        s = scores(flood_stage <= h, truth, mask)
        sweep.append({"stage_m": round(float(h), 2), **s})
    best = max(sweep, key=lambda r: r["f1"])

    out = {
        "code": ev.code, "name": ev.name,
        "cells_evaluated": int(mask.sum()), "observed_flooded_km2": round(float(truth.sum()) * g["cell_m"] ** 2 / 1e6, 2),
        "evaluated_km2": round(float(mask.sum()) * g["cell_m"] ** 2 / 1e6, 2),
        "oracle": best,
        "history_baseline": scores(occ > 0, truth, mask),
        "blind": None,
        "sweep": sweep,
    }
    peak = event_peak_flow(area, ev.window)
    if peak and area.get("rating"):
        q, day = peak
        h = stage_for_flow(area["rating"], q)
        loc, scale = area["rating"]["gumbel"]["loc"], area["rating"]["gumbel"]["scale"]
        F = np.exp(-np.exp(-(q - loc) / scale))
        out["blind"] = {"glofas_peak_q": round(q, 1), "peak_date": day, "stage_m": round(h, 2),
                        "return_period_yr": None if F >= 1 else round(float(1 / (1 - F)), 1),
                        **scores(flood_stage <= h, truth, mask)}
    return out


def radar_check(ev: Event, n_points: int = 8, seed: int = 0) -> dict | None:
    """
    Does the Sentinel-1 TCEV history flag the event at points CEMS mapped as flooded?
    Points are sampled inside the largest "Flooded area" polygons (holes excluded).
    """
    from .sar import history as sar
    if not sar.earth_engine_status()["available"]:
        return None
    rng = np.random.default_rng(seed)
    polys = [f for f in _layers(ev)["flood"] if f["properties"].get("notation") == "Flooded area"]
    polys.sort(key=lambda f: -float(f["properties"].get("area") or 0))
    pts = []
    for f in polys[: n_points * 3]:
        g = f["geometry"]
        rings = g["coordinates"] if g["type"] == "Polygon" else g["coordinates"][0]
        outer = np.array([p[:2] for p in rings[0]])
        xmin, ymin = outer.min(0)
        xmax, ymax = outer.max(0)
        for _ in range(200):
            x, y = rng.uniform(xmin, xmax), rng.uniform(ymin, ymax)
            if _inside(x, y, rings[0]) and not any(_inside(x, y, h) for h in rings[1:]):
                pts.append((x, y))
                break
        if len(pts) >= n_points:
            break
    lo, hi = ev.window
    rows = []
    for x, y in pts:
        r = sar.anomaly_history(x, y)
        hit = [a for a in r.get("anomalies", []) if lo <= a["date"] <= hi]
        best = max(hit, key=lambda a: a["score"]) if hit else None
        rows.append({"lon": round(x, 5), "lat": round(y, 5), "detected": bool(hit),
                     "date": best["date"] if best else None, "score": best["score"] if best else None,
                     "other_anomalies": len(r.get("anomalies", [])) - len(hit)})
    return {"points": rows, "detected": sum(r["detected"] for r in rows), "n": len(rows), "window": list(ev.window)}


def _inside(x: float, y: float, ring: list) -> bool:
    """Even-odd point-in-polygon test."""
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i][:2]
        x2, y2 = ring[(i + 1) % n][:2]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def report(results: list[dict]) -> str:
    lines = ["# Jalchitra validation against Copernicus EMS flood maps", "",
             "Generated by `python -m jalchitra.validate`. The truth is the union of the CEMS observed",
             "\"Flooded area\" and \"Flood trace\" polygons, rasterised onto the Jalchitra grid inside the CEMS area of interest.",
             "Permanent water and cells the model cannot simulate are excluded.", "",
             "| Event | Method | Water level | F1 | IoU | Precision | Recall |", "|---|---|---|---|---|---|---|"]
    for r in results:
        b, o, hb = r["blind"], r["oracle"], r["history_baseline"]
        if b:
            rp = f", ≈1-in-{b['return_period_yr']} yr" if b["return_period_yr"] else ""
            lines.append(f"| {r['name']} | **Blind prediction** from GloFAS peak {b['glofas_peak_q']} m³/s ({b['peak_date']}{rp}) | "
                         f"{b['stage_m']} m | {b['f1']} | {b['iou']} | {b['precision']} | {b['recall']} |")
        else:
            lines.append(f"| {r['name']} | Blind prediction | n/a (no river-flow record or rating) | – | – | – | – |")
        lines.append(f"| | Best single level (terrain-model ceiling) | {o['stage_m']} m | {o['f1']} | {o['iou']} | {o['precision']} | {o['recall']} |")
        lines.append(f"| | History only (JRC 1984–2021 ever-wet) | – | {hb['f1']} | {hb['iou']} | {hb['precision']} | {hb['recall']} |")
    lines += ["", "| Event | Area evaluated | Observed flooded |", "|---|---|---|"]
    lines += [f"| {r['name']} | {r['evaluated_km2']} km² | {r['observed_flooded_km2']} km² |" for r in results]
    lines += ["", "## Elevation model comparison", "",
              "| Event | DEM | Blind F1 | Best-level F1 |", "|---|---|---|---|"]
    names = {"terrarium": "AWS Terrain Tiles (SRTM era, ~2000)", "glo30": "Copernicus GLO-30 (2011–2015) · default"}
    for r in results:
        for src, v in r.get("dem_compare", {}).items():
            lines.append(f"| {r['name']} | {names[src]} | {v['blind_f1']} | {v['oracle_f1']} |")
    radar = [r for r in results if r.get("radar")]
    if radar:
        lines += ["", "## Sentinel-1 radar (TCEV) check", "",
                  "Points sampled inside CEMS \"Flooded area\" polygons. Each Sentinel-1 VH pass is scored against the same-season",
                  "TCEV distribution of other years; *detected* means a score ≥ 0.95 inside the event window.", "",
                  "| Event | Points detected | Detection dates (score) |", "|---|---|---|"]
        for r in radar:
            rd = r["radar"]
            dates = ", ".join(f"{p['date']} ({p['score']})" for p in rd["points"] if p["detected"])
            lines.append(f"| {r['name']} | {rd['detected']} / {rd['n']} | {dates or '–'} |")
    lines += ["", "For context, the paper's SAR-based TFAM reached F1 ≈ 0.81 in its best case (NSW). That number is for",
              "*mapping a flood from radar after it happened*, a different and easier task than predicting it from terrain and river flow.", ""]
    return "\n".join(lines)


def main() -> None:
    results = []
    for ev in EVENTS:
        if not (CEMS_DIR / ev.archive).exists():
            print(f"skip {ev.code}: put {ev.archive} in {CEMS_DIR} (from {ev.url})")
            continue
        r = validate(ev)
        r["dem_compare"] = {}
        for src in ("terrarium", "glo30"):
            v = r if src == analysis.DEFAULT_DEM else validate(ev, src)
            r["dem_compare"][src] = {"blind_f1": v["blind"]["f1"] if v["blind"] else None, "oracle_f1": v["oracle"]["f1"]}
        r["radar"] = radar_check(ev)
        results.append(r)
        b = r["blind"]
        print(f"{ev.code}: oracle F1 {r['oracle']['f1']} @ {r['oracle']['stage_m']} m | "
              f"blind F1 {b['f1'] if b else 'n/a'} @ {b['stage_m'] if b else '-'} m | history F1 {r['history_baseline']['f1']}")
        if r["radar"]:
            print(f"   radar: {r['radar']['detected']}/{r['radar']['n']} flooded points flagged in the event window")
    if results:
        DOCS.mkdir(exist_ok=True)
        (DOCS / "validation.md").write_text(report(results), encoding="utf-8")
        slim = [{k: v for k, v in r.items() if k != "sweep"} for r in results]
        (DOCS / "validation.json").write_text(json.dumps(slim, indent=2), encoding="utf-8")
        print(f"wrote {DOCS / 'validation.md'}")


if __name__ == "__main__":
    main()
