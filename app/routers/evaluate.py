"""Accuracy evaluation API route (Section 3.4 & Guangxi indirect check)."""

from typing import Optional
from fastapi import APIRouter, HTTPException, Query

from app.config import CACHE_DIR, get_region_presets
from app.services.eval_svc import evaluate_region_date, render_bfem_preview_png

router = APIRouter(prefix="/api", tags=["evaluate"])


@router.get("/evaluate/{region}")
def evaluate_region(
    region: str,
    date: Optional[str] = Query(default=None),
    t: Optional[float] = Query(default=None, ge=0.01, le=0.99),
):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    cfg = presets[region]
    target_date = date or cfg["primary_event_date"]

    try:
        report = evaluate_region_date(region, target_date, threshold=t)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    if report.get("has_direct_reference") and t is not None:
        bfem_path = render_bfem_preview_png(region, target_date, float(t))
        report["bfem_preview_url"] = f"/cache/{region}/{bfem_path.name}"
    elif report.get("has_direct_reference"):
        best_t = report["best_f1"]["threshold"]
        bfem_path = render_bfem_preview_png(region, target_date, float(best_t))
        report["bfem_preview_url"] = f"/cache/{region}/{bfem_path.name}"

    return report
