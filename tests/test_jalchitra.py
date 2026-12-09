"""Offline tests for the flood model and the historical-evidence maths (no network needed)."""

import math

import numpy as np
import pytest

from jalchitra import history, terrain
from jalchitra.sar.features import pixel_features, empirical_cdf_sorted
from jalchitra.sar.tcev import fit_tcev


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
    monkeypatch.setattr(history, "_get_json", lambda *a, **k: fake)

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
    from jalchitra.validate import scores
    truth = np.array([[1, 1, 0, 0]], bool)
    pred = np.array([[1, 0, 1, 0]], bool)
    s = scores(pred, truth, np.ones_like(truth))
    assert s["precision"] == 0.5 and s["recall"] == 0.5 and s["f1"] == 0.5 and s["iou"] == pytest.approx(1 / 3, abs=1e-3)


# ---------------------------------------------------------------- rain, rivers, exposure, export, alerts
def test_rolling_sum_three_day_totals():
    x = np.array([1.0, 2.0, np.nan, 4.0, 5.0])
    out = history._rolling_sum(x, 3)
    assert np.isnan(out[:2]).all()
    assert out[2:].tolist() == [3.0, 6.0, 9.0]  # missing days count as dry


def test_rainfall_record_return_levels(monkeypatch):
    rng = np.random.default_rng(3)
    days = np.arange(np.datetime64("1950-01-01"), np.datetime64("2000-01-01"))
    rain = rng.gamma(0.4, 8.0, len(days)).round(1)
    fake = {"daily": {"time": [str(d) for d in days], "precipitation_sum": rain.tolist()}}
    monkeypatch.setattr(history, "_get_json", lambda *a, **k: fake)
    rec = history.rainfall_record(0.0, 0.0)
    assert len(rec["annual_peaks"]) == 50
    lv = rec["return_levels"]
    assert lv["2"] < lv["10"] < lv["100"]


def test_assign_rivers_follows_drainage():
    dem = valley()
    hy = terrain.analyse(dem, stream_area_km2=0.02, cell_m=30.0, main_river_km2=0.0001)
    label = np.zeros(dem.shape, np.int32)
    label[hy.drainage] = 3
    out = terrain.assign_rivers(hy.order, hy.receiver, label)
    mid = dem.shape[1] // 2
    assert out[30, mid] == 3 and out[30, mid + 8] == 3  # hillslope cells inherit the river they drain to


def test_same_river_detection():
    from jalchitra.analysis import _same_river
    a = {"station": {"lat": 1.0, "lon": 1.0}, "return_levels": {"10": 1000.0}}
    b = {"station": {"lat": 1.05, "lon": 1.0}, "return_levels": {"10": 1150.0}}
    c = {"station": {"lat": 1.05, "lon": 1.0}, "return_levels": {"10": 50.0}}
    assert _same_river(a, b) and not _same_river(a, c)


def test_overpass_parsing():
    from jalchitra.exposure import parse_overpass
    raw = {"elements": [
        {"type": "node", "id": 1, "lon": 1.0, "lat": 2.0, "tags": {"amenity": "hospital", "name": "General"}},
        {"type": "way", "id": 2, "center": {"lon": 1.1, "lat": 2.1}, "tags": {"amenity": "school"}},
        {"type": "way", "id": 3, "geometry": [{"lon": 1.0, "lat": 2.0}, {"lon": 1.01, "lat": 2.0}], "tags": {"highway": "primary"}},
        {"type": "node", "id": 4, "lon": 0, "lat": 0, "tags": {"amenity": "bench"}},
    ]}
    out = parse_overpass(raw)
    assert [(f["kind"], f["name"]) for f in out["facilities"]] == [("hospital", "General"), ("school", None)]
    assert len(out["roads"]) == 1 and out["roads"][0]["class"] == "primary"


def test_alert_watchlist_roundtrip(tmp_path, monkeypatch):
    from jalchitra import alerts
    monkeypatch.setattr(alerts, "WATCHLIST", tmp_path / "w.json")
    p = alerts.add_place("Test town", 10.0, 20.0)
    assert alerts.add_place("dup", 10.0, 20.0)["id"] == p["id"]  # same spot is not added twice
    assert len(alerts.load_places()) == 1
    alerts.remove_place(p["id"])
    assert alerts.load_places() == []


# ---------------------------------------------------------------- snow
def test_mixed_gumbel_handles_snow_free_winters():
    # half the winters have no snow: the 2-year level must be zero, rarer levels positive and increasing
    assert history._mixed_gumbel_level(2, 0.5, 20.0, 5.0) == 0.0
    l10, l100 = history._mixed_gumbel_level(10, 0.5, 20.0, 5.0), history._mixed_gumbel_level(100, 0.5, 20.0, 5.0)
    assert 0 < l10 < l100


def test_snow_record_winters_and_snowline(monkeypatch):
    rng = np.random.default_rng(5)
    days = np.arange(np.datetime64("1950-07-01"), np.datetime64("2000-07-01"))
    month = (days.astype("datetime64[M]").astype(int) % 12) + 1
    winter = np.isin(month, [12, 1, 2])
    snow = np.where(winter & (rng.random(len(days)) < 0.15), rng.gamma(2.0, 6.0, len(days)), 0.0).round(1)
    temp = np.where(winter, -3.0, 12.0)
    fake = {"elevation": 2500.0, "daily": {"time": [str(d) for d in days], "snowfall_sum": snow.tolist(),
                                           "temperature_2m_mean": temp.tolist()}}
    monkeypatch.setattr(history, "_get_json", lambda *a, **k: fake)
    rec = history.snow_record(77.0, 32.0)
    assert rec["snowy"] and len(rec["annual_peaks"]) == 50
    assert rec["annual_peaks"][0]["label"] == "1950–51"          # Dec–Feb kept in one winter
    lv = rec["return_levels"]
    assert lv["2"] < lv["10"] < lv["100"]
    # storms at −3 °C: the 1 °C snow level sits (1 − (−3)) / 0.0065 ≈ 615 m below the reference
    assert rec["storm_snowline_m"] == pytest.approx(2500 - 4 / 0.0065, abs=5)


def test_snow_record_reports_no_snow_climate(monkeypatch):
    days = np.arange(np.datetime64("1950-01-01"), np.datetime64("1990-01-01"))
    fake = {"elevation": 20.0, "daily": {"time": [str(d) for d in days], "snowfall_sum": [0.0] * len(days),
                                         "temperature_2m_mean": [27.0] * len(days)}}
    monkeypatch.setattr(history, "_get_json", lambda *a, **k: fake)
    assert history.snow_record(-75.0, 8.0)["snowy"] is False
