"""
Jalchitra web server.

    uvicorn jalchitra.server:app --reload      →  http://127.0.0.1:8000
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel

from . import alerts, analysis, exposure, history
from .sar import history as sar_history
from .tiles import CACHE_DIR, USER_AGENT

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# Overpass mirrors, queried in parallel (first valid answer wins). Responses are cached per area,
# so each place is fetched once. Public mirrors go down often, hence several.
OVERPASS_URLS = [
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
]
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
MAX_BUILDINGS = 20000

app = FastAPI(title="Jalchitra", description="3D flood digital twin with historical anomaly evidence")
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def _fetch_one(url: str, data: bytes | None, timeout: int) -> bytes:
    """One request; a 200 that is not JSON (busy Overpass servers send an HTML error page) is an error."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    try:
        json.loads(body)
    except ValueError as e:
        raise RuntimeError(f"{urllib.parse.urlparse(url).netloc} returned an error page instead of data") from e
    return body


# Areas whose OSM request failed recently: answered at once instead of waiting on every mirror again.
_RECENT_FAILURES: dict[str, tuple[float, str]] = {}
FAILURE_TTL_S = 120


def _cached_fetch(url: str | list[str], data: bytes | None, name: str, timeout: int = 60) -> bytes:
    """
    GET/POST with a disk cache. With several mirrors they are all queried at once and the first
    valid answer wins, so one broken or slow mirror no longer adds minutes of waiting.
    """
    path = CACHE_DIR / "api" / name
    if path.exists():
        return path.read_bytes()
    failed = _RECENT_FAILURES.get(name)
    if failed and time.time() - failed[0] < FAILURE_TTL_S:
        raise RuntimeError(f"{failed[1]} (retry in {int(FAILURE_TTL_S - (time.time() - failed[0]))} s)")
    urls = [url] if isinstance(url, str) else url
    errors: list[str] = []
    body = None
    pool = ThreadPoolExecutor(max_workers=len(urls))
    try:
        futures = [pool.submit(_fetch_one, u, data, timeout) for u in urls]
        for fut in as_completed(futures):
            try:
                body = fut.result()
                break
            except Exception as e:  # noqa: BLE001 - every mirror failing is reported together below
                errors.append(str(e))
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # don't wait for slower mirrors once one answered
    if body is None:
        msg = "all servers failed: " + "; ".join(errors)
        _RECENT_FAILURES[name] = (time.time(), msg)
        raise RuntimeError(msg)
    _RECENT_FAILURES.pop(name, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return body


@app.get("/")
def index():
    return FileResponse(str(WEB_DIR / "index.html"))


@app.get("/api/area")
def area(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-80, le=80),
         size_km: float = Query(8.0, ge=2, le=16), stream_km2: float = Query(1.0, ge=0.1, le=50)):
    try:
        return analysis.analyse_area(lon, lat, size_km, stream_km2)
    except Exception as e:
        raise HTTPException(502, f"Could not build the terrain model for this area: {e}") from e


@app.get("/api/geocode")
def geocode(q: str = Query(..., min_length=2, max_length=200)):
    url = f"{NOMINATIM_URL}?{urllib.parse.urlencode({'q': q, 'format': 'json', 'limit': 6})}"
    name = "geo_" + hashlib.sha1(q.lower().encode()).hexdigest()[:16] + ".json"
    try:
        rows = json.loads(_cached_fetch(url, None, name, timeout=20))
    except Exception as e:
        raise HTTPException(502, f"Place search unavailable: {e}") from e
    return [{"name": r["display_name"], "lon": float(r["lon"]), "lat": float(r["lat"])} for r in rows]


@app.get("/api/buildings")
def buildings(west: float, south: float, east: float, north: float):
    if (east - west) * (north - south) > 0.06:
        raise HTTPException(400, "Area too large for building footprints")
    bbox = f"{south:.5f},{west:.5f},{north:.5f},{east:.5f}"
    query = f'[out:json][timeout:60];way["building"]({bbox});out tags geom {MAX_BUILDINGS};'
    name = "osm_" + hashlib.sha1(bbox.encode()).hexdigest()[:16] + ".json"
    try:
        raw = json.loads(_cached_fetch(OVERPASS_URLS, urllib.parse.urlencode({"data": query}).encode(), name))
    except Exception as e:
        raise HTTPException(502, f"OpenStreetMap buildings unavailable: {e}") from e
    feats = []
    for el in raw.get("elements", []):
        geom = el.get("geometry")
        if not geom or len(geom) < 4:
            continue
        tags = el.get("tags", {})
        height = None
        try:
            height = float(str(tags.get("height", "")).replace("m", "").strip())
        except ValueError:
            pass
        if height is None:
            try:
                height = 3.2 * float(tags.get("building:levels", ""))
            except ValueError:
                height = 6.0
        ring = [[p["lon"], p["lat"]] for p in geom]
        feats.append({"type": "Feature", "id": el["id"],
                      "properties": {"h": round(min(max(height, 3.0), 300.0), 1), "kind": tags.get("building", "yes"),
                                     "name": tags.get("name")},
                      "geometry": {"type": "Polygon", "coordinates": [ring]}})
    return {"type": "FeatureCollection", "features": feats}


@app.get("/api/forecast")
def forecast(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-80, le=80)):
    """Ensemble river-flow forecast at a GloFAS river cell (use the area's discharge station)."""
    fc = history.ensemble_forecast(lon, lat)
    if fc is None:
        raise HTTPException(502, "No river-flow forecast is available for this river right now")
    return fc


class PlaceIn(BaseModel):
    name: str
    lon: float
    lat: float


@app.get("/api/places")
def places_list():
    return alerts.load_places()


@app.post("/api/places")
def places_add(p: PlaceIn):
    return alerts.add_place(p.name, p.lon, p.lat)


@app.delete("/api/places/{pid}")
def places_remove(pid: str):
    alerts.remove_place(pid)
    return {"ok": True}


@app.get("/api/watch")
def watch(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-80, le=80)):
    try:
        return alerts.status(lon, lat)
    except Exception as e:
        return {"available": False, "reason": str(e)[:200]}


@app.get("/api/rain-forecast")
def rain_fc(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-80, le=80)):
    fc = history.rain_forecast(lon, lat)
    if fc is None:
        raise HTTPException(502, "No rainfall forecast is available right now")
    return fc


@app.get("/api/facilities")
def facilities(west: float, south: float, east: float, north: float):
    """Critical facilities and roads from OpenStreetMap inside the area."""
    if (east - west) * (north - south) > 0.06:
        raise HTTPException(400, "Area too large")
    q = exposure.overpass_query(west, south, east, north)
    name = "fac_" + hashlib.sha1(q.encode()).hexdigest()[:16] + ".json"
    try:
        raw = json.loads(_cached_fetch(OVERPASS_URLS, urllib.parse.urlencode({"data": q}).encode(), name))
    except Exception as e:
        raise HTTPException(502, f"OpenStreetMap facilities unavailable: {e}") from e
    return exposure.parse_overpass(raw)


class ExportIn(BaseModel):
    area_id: str
    format: str  # "geotiff" | "geojson"
    depth_cm_u16: str  # base64 little-endian uint16, row-major, same grid as the area
    meta: dict = {}


@app.post("/api/export")
def export(req: ExportIn):
    import base64

    import numpy as np
    from fastapi.responses import Response

    area = analysis.load_area(req.area_id)
    if area is None:
        raise HTTPException(404, "Unknown area: model it again first")
    if req.format not in ("geotiff", "geojson"):
        raise HTTPException(400, "format must be geotiff or geojson")
    depth = np.frombuffer(base64.b64decode(req.depth_cm_u16), "<u2")
    if depth.size != area["grid"]["width"] * area["grid"]["height"]:
        raise HTTPException(400, "Depth grid does not match the area")
    body, mime, filename = analysis.export_flood(area, depth, req.format, req.meta)
    return Response(body, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/snow")
def snow(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-80, le=80)):
    rec = history.snow_record(lon, lat)
    if rec is None:
        raise HTTPException(502, "No snowfall record is available for this place right now")
    return rec


@app.get("/api/snow-forecast")
def snow_fc(lon: float = Query(..., ge=-180, le=180), lat: float = Query(..., ge=-80, le=80)):
    fc = history.snow_forecast(lon, lat)
    if fc is None:
        raise HTTPException(502, "No snowfall forecast is available right now")
    return fc


@app.get("/api/sar/status")
def sar_status():
    return sar_history.earth_engine_status()


@app.get("/api/sar/history")
def sar_point(lon: float, lat: float):
    try:
        return sar_history.anomaly_history(lon, lat)
    except Exception as e:
        raise HTTPException(502, f"Sentinel-1 history failed: {e}") from e
