"""Offline tests for the flood model and the historical-evidence maths (no network needed)."""

import math

import numpy as np
import pytest

from floodtwin import history, terrain
from floodtwin.sar.features import pixel_features, empirical_cdf_sorted
from floodtwin.sar.tcev import fit_tcev


def valley(h=60, w=41, side_slope=0.5, along_slope=0.05):
    """V-shaped valley: river down the centre column, flowing toward row h-1."""
    r, c = np.mgrid[0:h, 0:w]
    return 100.0 - along_slope * r + side_slope * np.abs(c - w // 2)


def test_hand_in_a_valley_is_height_above_the_river():
    dem = valley()
    hy = terrain.analyse(dem, stream_area_km2=0.02, cell_m=30.0, main_river_km2=0.0001)
    mid = dem.shape[1] // 2
    assert hy.drainage[10:-2, mid].all(), "river should run down the valley floor"
    # 10 cells from the river on a 0.5 m/cell side slope → ~5 m above it (smoothing blurs by < 1 m)
    assert hy.hand[30, mid + 10] == pytest.approx(5.0, abs=1.0)
    assert hy.hand[30, mid] == pytest.approx(0.0, abs=0.3)
    # hillslopes rise monotonically away from the river
    row = hy.hand[30, mid:mid + 15]
    assert np.all(np.diff(row) >= -1e-6)


def test_depression_floods_only_from_its_spill_point():
    dem = valley()
    mid = dem.shape[1] // 2
    dem[28:33, mid + 8:mid + 13] -= 3.0  # a 3 m hollow on the hillside
    # threshold high enough that only the valley floor is a stream, not the hillside hollow
    hy = terrain.analyse(dem, stream_area_km2=0.5, cell_m=30.0, main_river_km2=0.0001)
    assert not hy.drainage[30, mid + 10]
    # the hollow sits on a slope, so it spills over its downhill rim: ponded depth < 3 m but > 0
    assert 0.5 < hy.pond[30, mid + 10] < 3.0, "hollow should hold ponded water once reached"
    assert hy.hand[30, mid + 10] > 2.0, "hollow must not flood at the first centimetre of rise"


def test_small_streams_feel_less_of_the_main_river_rise():
    dem = valley()
    perm = np.zeros(dem.shape, bool)
    perm[:, dem.shape[1] // 2] = True  # main river = permanent water
    hy = terrain.analyse(dem, permanent_water=perm, stream_area_km2=0.02, cell_m=30.0)
    assert hy.reach_factor[30, dem.shape[1] // 2] == 1.0
    known = hy.hand < terrain.UNKNOWN_HAND
    f = hy.reach_factor[known]
    assert f.min() > 0 and f.max() <= 1.0
    side_streams = hy.drainage & ~perm
    if side_streams.any():
        assert hy.reach_factor[side_streams].min() < 1.0


def test_cells_draining_off_the_map_are_unknown():
    dem = np.fromfunction(lambda r, c: 50.0 + 0.1 * c, (20, 20))  # tilted plane, no stream inside
    hy = terrain.analyse(dem, stream_area_km2=1000.0, cell_m=30.0)
    assert (hy.hand == terrain.UNKNOWN_HAND).mean() > 0.9


def test_gumbel_lmoments_recovers_parameters():
    rng = np.random.default_rng(0)
    loc, scale = 1000.0, 300.0
    x = loc - scale * np.log(-np.log(rng.random(20000)))
    est_loc, est_scale = history.gumbel_lmoments(x)
    assert est_loc == pytest.approx(loc, rel=0.02)
    assert est_scale == pytest.approx(scale, rel=0.03)


def _discharge():
    loc, scale = 1000.0, 300.0
    return {
        "q_normal": 200.0,
        "gumbel": {"loc": loc, "scale": scale},
        "reference_peak": {"q": 2500.0},
        "return_levels": {str(T): loc - scale * math.log(-math.log(1 - 1 / T)) for T in (2, 10, 100)},
        "annual_peaks": [{"year": 2000 + i, "q": q} for i, q in enumerate([900.0, 2500.0, 1500.0])],
    }


def test_rating_curve_is_anchored_and_monotonic():
    rating = history.link_stage_to_discharge({"calibrated": True, "stage_m": 4.0}, _discharge())
    levels = rating["stage_for_return_period"]
    assert levels["2"] < levels["10"] < levels["100"]
    d = _discharge()
    history.link_stage_to_discharge({"calibrated": True, "stage_m": 4.0}, d)
    by_q = {p["q"]: p["stage_m"] for p in d["annual_peaks"]}
    assert by_q[2500.0] == pytest.approx(4.0)  # the reference flood sits at the calibrated stage
    assert by_q[900.0] < by_q[1500.0] < by_q[2500.0]


def test_rating_needs_calibration_and_record():
    assert history.link_stage_to_discharge({"calibrated": False}, _discharge()) is None
    assert history.link_stage_to_discharge({"calibrated": True, "stage_m": 2.0}, None) is None


def test_calibration_uses_historically_wet_floodplain():
    stage = np.tile(np.linspace(0, 10, 100), (100, 1))  # flood level rises left → right
    occ = np.zeros((100, 100), np.uint8)
    occ[:, :30] = 20  # floodplain seen wet up to ~3 m
    cal = history.calibrate_stage(stage, occ)
    assert cal["calibrated"]
    assert 2.0 < cal["stage_m"] < 3.2


def test_tcev_flags_a_flood_like_sar_drop():
    """Core of the SAR history: a very dark VH return scores near 1 against the seasonal TCEV."""
    rng = np.random.default_rng(1)
    baseline = rng.normal(-15.0, 1.0, 60)  # typical land VH backscatter (dB)
    _, fit = pixel_features(baseline)
    xs, F = empirical_cdf_sorted(-baseline)
    params = fit_tcev(xs, F, fit)
    assert params.cdf(-(-24.0)) > 0.99   # open water: very low backscatter
    assert params.cdf(-(-15.0)) < 0.8    # normal day


def test_ensemble_forecast_parses_members(monkeypatch):
    days = ["2026-01-01", "2026-01-02", "2026-01-03"]
    fake = {"daily": {"time": days, "river_discharge": [10, 30, 20],
                      "river_discharge_member01": [10, 15, 50], "river_discharge_member02": [None, None, None]}}
    monkeypatch.setattr(history, "_get_json", lambda url, name: fake)

    class FakeNow:
        @staticmethod
        def now(tz=None):
            from datetime import datetime as _dt
            return _dt(2026, 1, 1, 6, tzinfo=tz)
    monkeypatch.setattr(history, "datetime", FakeNow)
    fc = history.ensemble_forecast(0.0, 0.0)
    assert fc["members"] == 2  # the all-missing member is dropped
    assert sorted(p["q"] for p in fc["member_peaks"]) == [30.0, 50.0]
    assert {p["date"] for p in fc["member_peaks"]} == {"2026-01-02", "2026-01-03"}


def test_validation_scores():
    from floodtwin.validate import scores
    truth = np.array([[1, 1, 0, 0]], bool)
    pred = np.array([[1, 0, 1, 0]], bool)
    s = scores(pred, truth, np.ones_like(truth))
    assert s["precision"] == 0.5 and s["recall"] == 0.5 and s["f1"] == 0.5 and s["iou"] == pytest.approx(1 / 3, abs=1e-3)
