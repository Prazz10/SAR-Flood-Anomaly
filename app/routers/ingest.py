"""Ingestion, background job status, and acquisition timeline routes."""

import json
from typing import List, Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.config import CACHE_DIR, get_region_presets
from app.jobs import job_manager
from app.services.gee_ingest import check_gee_authenticated
from app.services.orchestrator import run_region_pipeline

router = APIRouter(prefix="/api", tags=["ingest"])


class IngestRequest(BaseModel):
    region: str
    mode: str = "demo"  # "demo" | "real"
    pass_direction: Optional[str] = None
    relative_orbit: Optional[int] = None
    seasonal_months: Optional[List[int]] = None
    baseline_years: Optional[List[int]] = None


@router.post("/ingest")
def start_ingest(req: IngestRequest):
    presets = get_region_presets()
    if req.region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{req.region}'")
    if req.mode not in ("demo", "real"):
        raise HTTPException(status_code=400, detail="mode must be 'demo' or 'real'")

    if req.mode == "real":
        gee = check_gee_authenticated()
        if not gee["gee_ok"]:
            raise HTTPException(
                status_code=400,
                detail=f"GEE is not authenticated ({gee['message']}). Switch to Demo Mode or run 'earthengine authenticate'.",
            )

    override_cfg = {}
    if req.pass_direction:
        override_cfg["pass_direction"] = req.pass_direction
    if req.relative_orbit is not None:
        override_cfg["relative_orbit"] = req.relative_orbit
    if req.seasonal_months:
        override_cfg["seasonal_months"] = req.seasonal_months
    if req.baseline_years and len(req.baseline_years) == 2:
        override_cfg["baseline_years"] = tuple(req.baseline_years)

    job_id = job_manager.submit(
        "ingest",
        req.region,
        run_region_pipeline,
        region=req.region,
        mode=req.mode,
        override_cfg=override_cfg or None,
    )
    return {"job_id": job_id, "region": req.region, "mode": req.mode}


@router.get("/jobs/{job_id}")
def get_job(job_id: str):
    job = job_manager.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return job


@router.get("/jobs")
def list_jobs():
    return {"jobs": job_manager.list_recent()}


@router.get("/timeline/{region}")
def get_timeline(region: str):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    tl_path = CACHE_DIR / region / "timeline.json"
    if not tl_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"No ingested timeline for '{region}'. Run ingestion in Event Setup first.",
        )

    with open(tl_path, "r", encoding="utf-8") as f:
        acquisitions = json.load(f)

    kept_count = sum(1 for a in acquisitions if a.get("kept"))
    dropped_count = len(acquisitions) - kept_count
    event_dates = [a["date"] for a in acquisitions if a.get("is_event")]

    return {
        "region": region,
        "pass_direction": presets[region]["pass_direction"],
        "relative_orbit": presets[region]["relative_orbit"],
        "seasonal_months": presets[region]["seasonal_months"],
        "season_label": presets[region]["season_label"],
        "total_acquisitions": len(acquisitions),
        "kept_count": kept_count,
        "dropped_count": dropped_count,
        "event_dates": event_dates,
        "acquisitions": acquisitions,
    }
