"""Export ZIP and Method Notes (/api/about) routes."""

import csv
import io
import json
import zipfile
from typing import Optional
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.config import (
    CACHE_DIR,
    EQUATION_MODULE_MAP,
    FEATURE_SPECS,
    HONESTY_CAVEATS,
    PAPER_BALLPARK,
    get_region_presets,
)
from app.services.eval_svc import evaluate_region_date

router = APIRouter(prefix="/api", tags=["about-export"])


@router.get("/about")
def get_about():
    return {
        "paper": {
            "title": "SAR Flood Anomaly Mapping Through Statistical Time-Series Feature Classification and Pixel-Wise TCEV Modeling",
            "authors": "Ta, L.; Liu, Q.; Yu, C.; Valdes-Abellan, J.",
            "journal": "Remote Sens. 2026, 18, 3323",
            "doi": "https://doi.org/10.3390/rs18193323",
            "repo_url": "https://github.com/Prazz10/SAR-Flood-Anomaly",
            "authors_repo_url": "https://github.com/Liangyu2021/Temporal-Flood-Anomaly-Maps-TFAMs",
        },
        "honesty_caveats": HONESTY_CAVEATS,
        "equation_module_map": EQUATION_MODULE_MAP,
        "feature_specs": FEATURE_SPECS,
        "paper_ballpark": PAPER_BALLPARK,
    }


@router.get("/export/{region}")
def export_region_bundle(
    region: str,
    date: Optional[str] = Query(default=None),
    items: str = Query(default="geotiff,png,metrics,config"),
):
    presets = get_region_presets()
    if region not in presets:
        raise HTTPException(status_code=404, detail=f"Unknown region '{region}'")

    reg_dir = CACHE_DIR / region
    meta_path = reg_dir / "meta.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail=f"Region '{region}' has no cached results to export.")

    with open(meta_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    cfg = presets[region]
    target_date = date or cfg["primary_event_date"]
    wanted = {s.strip().lower() for s in items.split(",") if s.strip()}

    buf = io.BytesIO()
    included = []

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if "geotiff" in wanted:
            for tif_name in [f"tfam_{target_date}.tif", "mask.tif", "prob.tif"]:
                p = reg_dir / tif_name
                if p.exists():
                    zf.write(p, arcname=f"geotiff/{tif_name}")
                    included.append(f"geotiff/{tif_name}")

        if "png" in wanted:
            for png_name in [f"tfam_{target_date}.png", f"vh_{target_date}.png", "mask.png", "prob.png", "bound_hit.png"]:
                p = reg_dir / png_name
                if p.exists():
                    zf.write(p, arcname=f"maps/{png_name}")
                    included.append(f"maps/{png_name}")

        if "metrics" in wanted:
            try:
                ev = evaluate_region_date(region, target_date)
                csv_io = io.StringIO()
                writer = csv.writer(csv_io)
                if ev.get("has_direct_reference"):
                    writer.writerow(["threshold", "precision", "recall", "f1", "iou", "kappa"])
                    for row in ev["sweep"]:
                        writer.writerow([row["t"], row["precision"], row["recall"], row["f1"], row["iou"], row["kappa"]])
                    zf.writestr(f"metrics/sweep_{target_date}.csv", csv_io.getvalue())
                    included.append(f"metrics/sweep_{target_date}.csv")
                else:
                    zf.writestr(f"metrics/indirect_evidence_{target_date}.json", json.dumps(ev, indent=2))
                    included.append(f"metrics/indirect_evidence_{target_date}.json")
            except FileNotFoundError:
                pass

        if "config" in wanted:
            run_cfg = {
                "region_preset": cfg,
                "cache_meta": meta,
                "exported_date": target_date,
                "included_files": included,
                "honesty_caveats": HONESTY_CAVEATS,
            }
            zf.writestr("run_config.json", json.dumps(run_cfg, indent=2))

    buf.seek(0)
    filename = f"tfam_{region}_{target_date}.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
