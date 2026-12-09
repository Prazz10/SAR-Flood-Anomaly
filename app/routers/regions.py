"""Regions & system status API routes."""

import json
from pathlib import Path
from fastapi import APIRouter

from app.config import CACHE_DIR, get_region_presets
from app.services.classifier_svc import check_tabpfn_available
from app.services.gee_ingest import check_gee_authenticated

router = APIRouter(prefix="/api", tags=["regions"])

_STATUS_CACHE = {}


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 2)


@router.get("/regions")
def list_regions():
    presets = get_region_presets()
    out = []
    for key, cfg in presets.items():
        reg_dir = CACHE_DIR / key
        meta_path = reg_dir / "meta.json"
        meta = {}
        if meta_path.exists():
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        out.append({
            **cfg,
            "cache_ready": bool(meta.get("ready", False)),
            "cache_meta": meta,
        })
    return {"regions": out}


@router.get("/status")
def get_status(refresh: bool = False):
    global _STATUS_CACHE
    if not _STATUS_CACHE or refresh:
        gee = check_gee_authenticated()
        tabpfn = check_tabpfn_available()
        _STATUS_CACHE = {
            "gee_ok": gee["gee_ok"],
            "gee_message": gee["message"],
            "tabpfn_ok": tabpfn["tabpfn_ok"],
            "classifier_in_use": tabpfn["classifier_in_use"],
        }

    presets = get_region_presets()
    cache_sizes_mb = {k: _dir_size_mb(CACHE_DIR / k) for k in presets}
    regions_ready = {
        k: (CACHE_DIR / k / "meta.json").exists()
        for k in presets
    }
    return {
        **_STATUS_CACHE,
        "cache_sizes_mb": cache_sizes_mb,
        "total_cache_mb": round(sum(cache_sizes_mb.values()), 2),
        "regions_ready": regions_ready,
    }
