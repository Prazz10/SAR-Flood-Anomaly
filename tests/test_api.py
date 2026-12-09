"""API smoke tests for the TFAM FastAPI multi-window backend."""

import io
import zipfile
import numpy as np
from fastapi.testclient import TestClient

from app.main import app
from app.services.orchestrator import run_region_pipeline
from features import empirical_cdf_sorted, pixel_features
from tcev import event_anomaly_score, fit_tcev

client = TestClient(app)


def test_regions_status_and_about():
    r = client.get("/api/regions")
    assert r.status_code == 200
    regions = r.json()["regions"]
    ids = {reg["id"] for reg in regions}
    assert ids == {"zagora", "cordoba", "guangxi", "nsw"}

    st = client.get("/api/status")
    assert st.status_code == 200
    body = st.json()
    assert "gee_ok" in body
    assert "tabpfn_ok" in body
    assert body["classifier_in_use"] in ("tabpfn", "fallback")

    ab = client.get("/api/about")
    assert ab.status_code == 200
    assert len(ab.json()["honesty_caveats"]) == 8
    assert len(ab.json()["equation_module_map"]) == 8


def test_shell_and_all_nine_windows_serve():
    assert client.get("/app").status_code == 200
    windows = [
        "event-setup",
        "timeline",
        "pixel-inspector",
        "feature-lab",
        "flood-extent",
        "tfam-viewer",
        "accuracy",
        "export",
        "method-notes",
    ]
    for w in windows:
        resp = client.get(f"/window/{w}")
        assert resp.status_code == 200, f"Window {w} failed"
        assert "shared.css" in resp.text


def test_demo_pipeline_and_all_region_endpoints():
    # Run demo pipeline synchronously for cordoba so tests are deterministic
    logs = []
    meta = run_region_pipeline(
        log_cb=logs.append,
        progress_cb=lambda p, s: None,
        region="cordoba",
        mode="demo",
    )
    assert meta["ready"] is True
    assert meta["classifier_used"] in ("tabpfn", "fallback")
    assert meta["total_elapsed_s"] < 90.0

    # Timeline
    tl = client.get("/api/timeline/cordoba")
    assert tl.status_code == 200
    tl_data = tl.json()
    assert tl_data["kept_count"] > 0
    assert tl_data["dropped_count"] > 0
    assert "2026-02-02" in tl_data["event_dates"]

    # Pixel Inspector exact match with features.py + tcev.py
    px_resp = client.get("/api/pixel/cordoba?date=2026-02-02")
    assert px_resp.status_code == 200
    px = px_resp.json()
    vh_arr = np.array(px["series"]["vh_db"], dtype=float)
    desc, fit = pixel_features(vh_arr)
    x_s, F_e = empirical_cdf_sorted(-vh_arr)
    tcev_p = fit_tcev(x_s, F_e, fit)
    expected_score = event_anomaly_score(tcev_p, px["event_vh_db"])
    assert np.isclose(px["event_tcev_cdf"], expected_score, atol=1e-4)
    for idx, feat in enumerate(px["features"]):
        assert np.isclose(feat["value"], desc[idx], atol=1e-3)

    # Feature Lab
    f1 = client.get("/api/feature/cordoba/c1")
    assert f1.status_code == 200
    assert f1.json()["reconstructed"] is False
    f8 = client.get("/api/feature/cordoba/c8")
    assert f8.status_code == 200
    assert f8.json()["reconstructed"] is True
    bh = client.get("/api/feature/cordoba/bound_hit")
    assert bh.status_code == 200
    assert "bound_hit_count" in bh.json()

    # Flood Extent
    ext = client.get("/api/extent/cordoba")
    assert ext.status_code == 200
    assert ext.json()["classifier_used"] in ("tabpfn", "fallback")
    assert ext.json()["context_samples"] == 83

    # TFAM Viewer
    tf = client.get("/api/tfam/cordoba?date=2026-02-02")
    assert tf.status_code == 200
    tf_data = tf.json()
    assert tf_data["classifier_used"] in ("tabpfn", "fallback")
    assert client.get(tf_data["tfam_url"]).status_code == 200
    assert client.get(tf_data["vh_url"]).status_code == 200

    # Evaluate (full validation boundary + 0.05..0.95 sweep)
    ev = client.get("/api/evaluate/cordoba?date=2026-02-02&t=0.50")
    assert ev.status_code == 200
    ev_data = ev.json()
    assert ev_data["has_direct_reference"] is True
    assert ev_data["validation_pixels"] == meta["rows"] * meta["cols"]
    assert len(ev_data["sweep"]) == 91  # 0.05..0.95 step 0.01
    assert 0.0 <= ev_data["continuous"]["roc_auc"] <= 1.0

    # Export ZIP
    exp = client.get("/api/export/cordoba?date=2026-02-02&items=geotiff,png,metrics,config")
    assert exp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(exp.content))
    names = zf.namelist()
    assert "run_config.json" in names
    assert any(n.endswith(".tif") for n in names)
    assert any(n.endswith(".csv") for n in names)


def test_guangxi_indirect_evaluation_notice():
    run_region_pipeline(
        log_cb=lambda m: None,
        progress_cb=lambda p, s: None,
        region="guangxi",
        mode="demo",
    )
    ev = client.get("/api/evaluate/guangxi?date=2025-10-01")
    assert ev.status_code == 200
    data = ev.json()
    assert data["has_direct_reference"] is False
    assert "not validated against a reference mask" in data["notice"].lower()
    assert len(data["indirect_evidence"]["gpm_precip_mm_day"]) > 0
