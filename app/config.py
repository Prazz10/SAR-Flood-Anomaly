"""
Configuration, constants, region presets, and honesty metadata for the TFAM web app.
Follows Ta et al. (2026), Remote Sens. 2026, 18, 3323.
"""

from pathlib import Path
from gee_pipeline import REGIONAL_PRESETS

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = BASE_DIR / "app" / "cache"
WEB_DIR = BASE_DIR / "web"

CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Paper constants (Section 1 & Section 3.3)
PIXEL_SPACING_M = 30
MIN_SEGMENT_LEN = 5
TCEV_SLOPE_EPS = 1e-3
TABPFN_THRESHOLD = 0.5
TABPFN_N_ESTIMATORS = 8
TABPFN_RANDOM_STATE = 0
CONTEXT_TOTAL_SAMPLES = 83
CONTEXT_FLOOD_SAMPLES = 44
CONTEXT_NONFLOOD_SAMPLES = 39

# Threshold sweep (Section 3.4.2, Eq. 14)
SWEEP_MIN = 0.05
SWEEP_MAX = 0.95
SWEEP_STEP = 0.01

# Demo AOI dimensions (120x120 = 14,400 pixels at 30 m = 3.6 km x 3.6 km, runs < 1 min offline)
DEMO_ROWS = 120
DEMO_COLS = 120

REGION_METADATA = {
    "cordoba": {
        "short_name": "Córdoba, Colombia",
        "season_label": "Dec to Feb (DJF)",
        "reference_source": "CEMS EMSR865 (Sentinel-1 derived; events 2, 8, 14 Feb 2026)",
        "has_direct_reference": True,
        "reference_not_independent": True,
        "reference_note": "CEMS EMSR865 is Sentinel-1 derived, so it is not independent of S1.",
        "cems_sensors": "Sentinel-1",
    },
    "zagora": {
        "short_name": "Zagora / Thessaly, Greece",
        "season_label": "Sep to Nov (SON)",
        "reference_source": "CEMS EMSR692 (Sentinel-1 and WorldView-2; 7 and 19 Sep 2023)",
        "has_direct_reference": True,
        "reference_not_independent": False,
        "reference_note": "CEMS EMSR692 semi-automatic/manual product (Sentinel-1 & WorldView-2).",
        "cems_sensors": "Sentinel-1, WorldView-2",
    },
    "nsw": {
        "short_name": "New South Wales, Australia",
        "season_label": "Mar to May (MAM)",
        "reference_source": "CEMS EMSR570 (COSMO-SkyMed; 31 Mar 2022)",
        "has_direct_reference": True,
        "reference_not_independent": False,
        "reference_note": "CEMS EMSR570 semi-automatic/manual product (COSMO-SkyMed).",
        "cems_sensors": "COSMO-SkyMed",
    },
    "guangxi": {
        "short_name": "Guangxi, China",
        "season_label": "Sep to Nov (SON)",
        "reference_source": "No direct reference. Indirect check with GPM precipitation & ERA5-Land soil moisture (1 Oct 2025)",
        "has_direct_reference": False,
        "reference_not_independent": False,
        "reference_note": (
            "No direct flood reference mask. Guangxi is presented as indirect hydro-meteorological "
            "evidence only; its 83 Planet-interpreted points (1 Oct 2025) are the TabPFN context set."
        ),
        "cems_sensors": "Planet 3 m (context labels only)",
    },
}

PAPER_BALLPARK = {
    "roc_auc_max": 0.87,
    "ap_max": 0.81,
    "f1_max": 0.81,
    "iou_max": 0.69,
    "kappa_max": 0.72,
    "label": "Paper ballpark (NSW best case, Ta et al. 2026) — sanity reference only, not our results",
}

FEATURE_SPECS = [
    {
        "id": "c1", "index": 0, "name": "C1: Slope ratio (k2 / k1)",
        "equation": "Eq. 6", "reconstructed": False,
        "description": "Ratio of extreme-segment slope to regular-segment slope in Gumbel space.",
    },
    {
        "id": "c2", "index": 1, "name": "C2: Regular slope (k1)",
        "equation": "Eq. 6", "reconstructed": False,
        "description": "OLS slope of the first (regular variation) linear segment; initializes TCEV alpha1.",
    },
    {
        "id": "c3", "index": 2, "name": "C3: Regular intercept (b1)",
        "equation": "Eq. 6", "reconstructed": False,
        "description": "OLS intercept of the first linear segment; -C3/C2 initializes TCEV beta1.",
    },
    {
        "id": "c4", "index": 3, "name": "C4: Extreme slope (k2)",
        "equation": "Eq. 6", "reconstructed": False,
        "description": "OLS slope of the second (extreme upper-tail) linear segment; initializes TCEV alpha2.",
    },
    {
        "id": "c5", "index": 4, "name": "C5: Extreme intercept (b2)",
        "equation": "Eq. 6", "reconstructed": False,
        "description": "OLS intercept of the second linear segment; -C5/C4 initializes TCEV beta2.",
    },
    {
        "id": "c6", "index": 5, "name": "C6: Breakpoint x (sigma'_dB)",
        "equation": "Eq. 6", "reconstructed": True,
        "description": "Reconstructed: sign-inverted backscatter value at the piecewise transition point.",
    },
    {
        "id": "c7", "index": 6, "name": "C7: Breakpoint y (Gumbel variate)",
        "equation": "Eq. 6", "reconstructed": True,
        "description": "Reconstructed: double-log Gumbel reduced variate y = -ln(-ln F) at the breakpoint.",
    },
    {
        "id": "c8", "index": 7, "name": "C8: Temporal variation amplitude",
        "equation": "Eq. 6 (prose)", "reconstructed": True,
        "description": "Reconstructed: max(sigma'_dB) - min(sigma'_dB) over the seasonal series.",
    },
    {
        "id": "c9", "index": 8, "name": "C9: Mean of upper 10% responses",
        "equation": "Eq. 6 (prose)", "reconstructed": True,
        "description": "Reconstructed: arithmetic mean of the top 10% sign-inverted seasonal observations.",
    },
]

HONESTY_CAVEATS = [
    {
        "id": 1,
        "title": "C8 and C9 are reconstructed, not quoted",
        "detail": (
            "The paper describes C8 ('temporal variation amplitude') and C9 ('mean of the upper 10% SAR responses') "
            "in prose without closed-form equations. The repo uses max-min range and top-10% mean of sigma'_dB."
        ),
    },
    {
        "id": 2,
        "title": "C6 and C7 breakpoint descriptors are reconstructed",
        "detail": (
            "The paper names C6 and C7 as breakpoint descriptors without specifying exact units; "
            "the repo takes the (x, y) coordinates (sigma'_dB, -ln(-ln F)) at the minimum-SSE transition."
        ),
    },
    {
        "id": 3,
        "title": "TCEV fitting is fragile with few extreme samples",
        "detail": (
            "With few historical flood observations, the second Gumbel slope alpha2 can collapse toward the lower "
            "bound (1e-3). Pixels hitting parameter bounds are explicitly flagged, counted, and mapped."
        ),
    },
    {
        "id": 4,
        "title": "SAR preprocessing choices from the paper",
        "detail": (
            "No spatial speckle filtering, no layover/shadow mask, no local incidence-angle correction, "
            "and permanent water is retained. These are the paper's choices and remain limitations."
        ),
    },
    {
        "id": 5,
        "title": "TCEV is a distribution approximation, not a return-period model",
        "detail": (
            "Routine seasonal acquisitions are not block maxima. TFAM is a relative rarity score (0 to 1), "
            "not a flood probability or return period; low VH can also reflect soil moisture, vegetation, or geometry."
        ),
    },
    {
        "id": 6,
        "title": "TFAM is gated by the TabPFN maximum-extent mask",
        "detail": (
            "TFAM is computed only inside the TabPFN mask (P >= 0.5). Pixels outside get 0 during evaluation, "
            "so omission errors outside the mask count as false negatives over the full validation boundary."
        ),
    },
    {
        "id": 7,
        "title": "CEMS reference products are not ground truth",
        "detail": (
            "CEMS EMSR activations are semi-automatic or manual delineations. Cordoba's EMSR865 reference is "
            "itself Sentinel-1 derived, so it is not independent."
        ),
    },
    {
        "id": 8,
        "title": "30 m grid spacing may miss narrow inundation",
        "detail": (
            "Resampling GRD scenes and reference masks to 30 m bilinear/nearest grids omits narrow channels "
            "and blurs flood boundaries."
        ),
    },
]

EQUATION_MODULE_MAP = [
    {"step": "1. S1 GRD Ingest (dB)", "equation": "Sec 2.2, 3.1, Eq. 1", "module": "gee_pipeline.py", "function": "get_sentinel1_seasonal_collection"},
    {"step": "2. Seasonal Filtering", "equation": "Sec 3.1 (3-mo window)", "module": "gee_pipeline.py", "function": "get_sentinel1_seasonal_collection"},
    {"step": "3. Sign Inversion, Rank CDF, Double-Log", "equation": "Sec 3.2, Eqs. 2-5", "module": "features.py", "function": "empirical_cdf_sorted, gumbel_transform"},
    {"step": "4. Piecewise Linear Fit & C1-C9", "equation": "Sec 3.2, Eq. 6", "module": "features.py", "function": "fit_piecewise_linear, compute_descriptors, pixel_features"},
    {"step": "5. Pixel-Wise TCEV Fit", "equation": "Sec 3.2, Eq. 7", "module": "tcev.py", "function": "initial_guess_from_piecewise, fit_tcev"},
    {"step": "6. TabPFN In-Context Classification", "equation": "Sec 3.3, Eq. 8", "module": "classify.py", "function": "FloodClassifier, recode_labels"},
    {"step": "7. TFAM Anomaly Score", "equation": "Sec 3.3, Eq. 9", "module": "tcev.py / tfam.py", "function": "event_anomaly_score, build_tfam"},
    {"step": "8. ROC-AUC, AP, Threshold Sweep", "equation": "Sec 3.4, Eqs. 10-17", "module": "metrics.py / tfam.py", "function": "continuous_scores, sweep_thresholds, best_f1_result, binary_flood_map"},
]


def get_region_presets() -> dict:
    """Merge gee_pipeline.REGIONAL_PRESETS with Section 1 metadata."""
    merged = {}
    for key, base in REGIONAL_PRESETS.items():
        meta = REGION_METADATA.get(key, {})
        merged[key] = {
            **base,
            "id": key,
            "baseline_years": list(base["baseline_years"]),
            **meta,
        }
    return merged
