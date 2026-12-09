"""
FastAPI entrypoint for the TFAM multi-window SAR Flood Anomaly Mapping application.
Run with:
    uvicorn app.main:app --reload
"""

from fastapi import FastAPI
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import CACHE_DIR, WEB_DIR
from app.routers import about, evaluate, extent, ingest, pixel, regions, tfam

app = FastAPI(
    title="TFAM — SAR Flood Anomaly Mapping",
    description="Multi-window scientific interface wrapping Ta et al. (2026) TFAM pipeline",
    version="1.0.0",
)

app.include_router(regions.router)
app.include_router(ingest.router)
app.include_router(pixel.router)
app.include_router(extent.router)
app.include_router(tfam.router)
app.include_router(evaluate.router)
app.include_router(about.router)

# Serve cached raster PNGs & GeoTIFFs and static web assets
app.mount("/cache", StaticFiles(directory=str(CACHE_DIR)), name="cache")
app.mount("/web", StaticFiles(directory=str(WEB_DIR)), name="web")


@app.get("/")
def root():
    return RedirectResponse(url="/app")


@app.get("/app")
def shell_page():
    return FileResponse(str(WEB_DIR / "shell.html"))


@app.get("/window/{page_name}")
def window_page(page_name: str):
    allowed = {
        "event-setup",
        "timeline",
        "pixel-inspector",
        "feature-lab",
        "flood-extent",
        "tfam-viewer",
        "accuracy",
        "export",
        "method-notes",
    }
    if page_name not in allowed:
        return RedirectResponse(url="/app")
    return FileResponse(str(WEB_DIR / "pages" / f"{page_name}.html"))
