# FloodTwin — see how a flood would spread over a place, and whether it has happened before

FloodTwin renders any location as a **3D model**: satellite imagery draped on terrain, with 3D buildings.
You raise the water and watch it spread over the streets, fields and buildings.
Every scenario is checked against **historical records** to answer two questions:

* **Has this happened here before?** It compares the scenario with the years the river actually got that high, and with the ground satellites saw under water from 1984 to 2021.
* **How severe is it?** It gives a return period ("≈ 1-in-25-year") and a severity class, and splits the flooded land into *flooded before* and *never seen wet*.

It also **predicts**. The panel's *Forecast* section reads the Copernicus GloFAS 51-member ensemble river-flow forecast
for the next 30 days. It gives the chance of a 2-, 10- or 100-year flood, the most likely and worst-case (90th percentile) peak with its date,
and one click to show either peak as water on the map.

The Sentinel-1 SAR / TCEV anomaly method of Ta et al. (2026), which this repo started as a reproduction of,
is kept as the point-level radar history ("flood-like radar anomalies at this spot since 2015").

## Run it

```bash
pip install -r requirements.txt
python -m floodtwin        # starts the server and opens http://127.0.0.1:8000 in your browser
```

If port 8000 is busy (for example, an old server is still running), it moves to the next free port and prints the address.
Run it from the project folder. `python -m floodtwin` works even when the `uvicorn` command isn't on your PATH.

Click anywhere on the map, search for a place, or pick one of the four documented flood regions.
Building a new area takes about 10 s the first time. Afterwards the area is cached in `cache/`.

Optional, for the Sentinel-1 radar history at a clicked point:

```bash
earthengine authenticate
export FLOODTWIN_GEE_PROJECT=<your-cloud-project>   # PowerShell: $env:FLOODTWIN_GEE_PROJECT="..."
```

## What you see

| On the map | Meaning |
|---|---|
| Blue water, shaded by depth | Simulated flood at the chosen water level |
| *Before vs. never* mode | Blue = land satellites saw under water 1984–2021; orange = would be flooded for the first time on record |
| 1984–2021 water record | How often each spot was water (JRC Global Surface Water, Landsat) |
| Orange / red buildings | OSM buildings the water reaches (darker = deeper) |
| Click a spot | Elevation, height above the nearest stream, depth in this scenario, historical wetness, and the level at which it would start to flood |

The side panel shows the water level, the return period and river flow, the flooded area, the buildings reached,
and the verdict: whether the river reached this level before, how many times, and the most recent time.
It also lists every year of the record, with the years that reached this level highlighted.

## How it works

```
terrain tiles (AWS Terrarium, ~30 m)      JRC water occurrence 1984–2021      GloFAS river flow 1984–today
            │                                         │                                   │
  priority-flood → flow directions,            "ever wet" footprint              annual peaks → Gumbel (L-moments)
  accumulation, streams, HAND,                        │                                   │
  depression spill levels, reach scaling              └──── calibration ──── stage ↔ flow rating curve
            │                                                                             │
            └──────── browser: depth = f·(h − stage₀) + pond, per cell, live ──── return period, years exceeded
```

* **Flood model (`floodtwin/terrain.py`).** One priority-flood pass over the DEM gives flow directions and drainage area.
  It also gives **HAND** (Height Above Nearest Drainage), the terrain-only inundation model behind NOAA's OWP HAND flood maps.
  A cell floods when the water in the stream it drains to rises above it.
  Two refinements are applied:
  * Hollows flood only once water reaches their spill point.
  * A small stream feels only part of the main river's rise. The share is about √(catchment / main-river catchment), from Q ∝ A^0.8 and stage ∝ Q^0.6.
* **Historical evidence (`floodtwin/history.py`).**
  * The stage of the largest 1984–2021 flood is calibrated from the satellite-observed wet floodplain.
  * Daily GloFAS v4 reanalysis flow for the main river gives annual peaks and a Gumbel fit.
  * A Manning-type rating curve, h ∝ (Q − Q_normal)^0.6, anchored at the calibrated flood, converts any water level to a flow, a return period and the list of years that reached it.
* **Radar anomaly history (`floodtwin/sar/`).** These are the original reproduction modules: `features.py` (C1–C9), `tcev.py` (Eq. 7, 9) and `gee_pipeline.py`.
  `sar/history.py` scores every Sentinel-1 VH pass at a point against the TCEV distribution of the same season in other years (leave-one-year-out).
  Scores ≥ 0.95 are anomalies and ≥ 0.99 are severe.
* **Front end (`web/`).** MapLibre GL 5 with 3D terrain. All flood maths for the slider runs in the browser on the grids the server sends, so it reacts instantly.

## Validation against real floods

`python -m floodtwin.validate` compares the model with official Copernicus EMS flood maps.
Results are in [docs/validation.md](docs/validation.md). The *blind* row uses only the GloFAS river-flow peak, with no knowledge of the flood map:

| Event | Blind prediction F1 | Best single level F1 | History-only F1 |
|---|---|---|---|
| Montería, Colombia, Feb 2026 (EMSR865) | 0.39 (GloFAS: ≈1-in-9-yr flow) | 0.40 | 0.03 |
| Larissa, Greece, Storm Daniel 2023 (EMSR692) | 0.41 (GloFAS: ≈1-in-780-yr flow) | 0.54 | 0.03 |

What this means:
* Estimating the water level from river flow works: Montería's blind level gets almost the best F1 possible for the terrain model.
* The remaining error comes from the terrain-only model: SRTM roofs and trees, rain falling directly on the plain (Daniel), and drainage works.
* Satellite history alone almost completely misses these floods. That is why the "never seen wet" share in the app is high.

To rerun, download the CEMS products into `cache/cems/`. The file names and URLs are in `floodtwin/validate.py`.

## Data sources (all public, no API keys)

* Terrain: AWS Terrain Tiles (Terrarium), from SRTM, ALOS and other DEMs
* Imagery: Esri World Imagery
* Historical surface water: EC JRC Global Surface Water v1.4 occurrence (Pekel et al. 2016)
* River flow: Copernicus GloFAS v4 reanalysis and 51-member ensemble forecast via the Open-Meteo Flood API
* Validation: Copernicus EMS Rapid Mapping delineations (EMSR865, EMSR692)
* Buildings and place search: © OpenStreetMap contributors (Overpass, Nominatim)
* Sentinel-1 GRD: Google Earth Engine (optional)

## Honest limits

* **Steady-state, terrain-only model.** It shows where water can reach, not how fast. Levees, drains, culverts, coastal surge and flash-flood timing are not modelled.
* **The terrain is a ~30 m surface model.** It partly includes trees and roofs, so urban depths are approximate.
* **The level-to-flow link is a calibrated approximation.** Landsat misses floods under cloud, and JRC ends in 2021: Larissa's 2023 Storm Daniel flood is not in its footprint. Treat return periods as indicative.
* **GloFAS flow is a 0.05° model reanalysis**, not a gauge. Small rivers may be poorly represented.
* **The TCEV radar score is a relative rarity score** (Ta et al. 2026, Sec. 5), not a probability. Dark VH can also come from smooth soil or shadow.
* **Not for emergency, planning or insurance decisions.**

## Tests

```bash
python -m pytest -q
```

The tests are offline. They cover HAND in a synthetic valley, depression spill levels, reach scaling, unknown cells,
Gumbel L-moments, the rating curve, calibration, forecast parsing, validation scores, and TCEV flagging a flood-like SAR drop.

## Reference

Ta, L.; Liu, Q.; Yu, C.; Valdes-Abellan, J. "SAR Flood Anomaly Mapping Through Statistical Time-Series Feature
Classification and Pixel-Wise TCEV Modeling." *Remote Sens.* 2026, 18, 3323. https://doi.org/10.3390/rs18193323
(The extracted paper text is in `docs/reference/`.)
