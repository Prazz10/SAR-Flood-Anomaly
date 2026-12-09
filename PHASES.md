# FloodTwin roadmap

The project changed direction from charts of a SAR anomaly pipeline to a **rendered 3D place** where you can see
how water would spread and check it against history. See [README.md](README.md) for how it works.

```
[ Phase 1 ] 3D place rendering (terrain + imagery + buildings)        🟢 done
[ Phase 2 ] Terrain flood model (HAND, spill levels, reach scaling)  🟢 done
[ Phase 3 ] Historical evidence (JRC 1984–2021, GloFAS 1984–today)   🟢 done
[ Phase 4 ] Severity & "has it happened before?" verdict              🟢 done
[ Phase 5 ] Sentinel-1 TCEV radar history at a point (Ta et al.)      🟡 implemented; needs an authenticated GEE account to run
[ Phase 6 ] Validation against mapped events (CEMS)                   🟢 done: see docs/validation.md
[ Phase 7 ] 30-day ensemble flood forecast (GloFAS)                   🟢 done
```

| Phase | Modules | Status / next step |
|---|---|---|
| 1. Rendering | `web/app.js`, `web/index.html` | MapLibre GL 5 terrain, Esri imagery, OSM 3D buildings, water draped live |
| 2. Flood model | `floodtwin/terrain.py`, `floodtwin/tiles.py` | Priority-flood, HAND, depression spill levels, √(area) reach scaling; unit-tested on synthetic valleys |
| 3. History | `floodtwin/history.py` | JRC occurrence per cell; GloFAS annual peaks → Gumbel (L-moments); calibrated rating curve |
| 4. Verdict | `web/app.js` | Return period, severity class, years exceeded, recurring vs. never-flooded share |
| 5. SAR TCEV | `floodtwin/sar/` | Leave-one-year-out seasonal TCEV scoring of every S1 VH pass. Next: run it with GEE credentials and compare with dated floods |
| 6. Validation | `floodtwin/validate.py` | Montería (EMSR865): blind F1 0.39 vs ceiling 0.40. Larissa (EMSR692): blind 0.41 vs ceiling 0.54. History-only 0.03. EMSR570 (NSW) has no public archive (404) |
| 7. Forecast | `history.ensemble_forecast`, `web/app.js` | Chance of 2/10/100-yr flows in 30 days; likely and worst-case peaks shown as water on the map |

## Ideas after validation
* Rasterise per-reach stages from GloFAS flow at several river cells, not one main-river rating.
* Use a bare-earth DEM (e.g. FABDEM / Copernicus GLO-30 DTM) where available to reduce urban roof and tree bias.
* Export the current scenario as GeoTIFF / GeoJSON for GIS users.
