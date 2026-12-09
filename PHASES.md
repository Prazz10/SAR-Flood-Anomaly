# Jalchitra roadmap

The project changed direction from charts of a SAR anomaly pipeline to a **rendered 3D place** where you can see
how water would spread and check it against history. See [README.md](README.md) for how it works.

```
[ Phase 1 ] 3D place rendering (terrain + imagery + buildings)        🟢 done
[ Phase 2 ] Terrain flood model (HAND, spill levels, reach scaling)  🟢 done
[ Phase 3 ] Historical evidence (JRC 1984–2021, GloFAS 1984–today)   🟢 done
[ Phase 4 ] Severity & "has it happened before?" verdict              🟢 done
[ Phase 5 ] Sentinel-1 TCEV radar history at a point (Ta et al.)      🟢 done: live via GEE, validated on CEMS events
[ Phase 6 ] Validation against mapped events (CEMS)                   🟢 done: see docs/validation.md
[ Phase 7 ] 30-day ensemble flood forecast (GloFAS)                   🟢 done
[ Phase 8 ] Rain flooding, per-river levels, GLO-30 DEM                🟢 done
[ Phase 9 ] Exposure, export & report, watchlist & alerts             🟢 done
```

| Phase | Modules | Status / next step |
|---|---|---|
| 1. Rendering | `web/app.js`, `web/index.html` | MapLibre GL 5 terrain, Esri imagery, OSM 3D buildings, water draped live |
| 2. Flood model | `jalchitra/terrain.py`, `jalchitra/tiles.py` | Priority-flood, HAND, depression spill levels, √(area) reach scaling; unit-tested on synthetic valleys |
| 3. History | `jalchitra/history.py` | JRC occurrence per cell; GloFAS annual peaks → Gumbel (L-moments); calibrated rating curve |
| 4. Verdict | `web/app.js` | Return period, severity class, years exceeded, recurring vs. never-flooded share |
| 5. SAR TCEV | `jalchitra/sar/` | Leave-one-year-out seasonal TCEV scoring of every S1 VH pass. Detects EMSR865 at 8/8 and EMSR692 at 5/8 mapped-flooded points, on the event dates |
| 6. Validation | `jalchitra/validate.py` | Montería (EMSR865): blind F1 0.39 vs ceiling 0.40. Larissa (EMSR692): blind 0.41 vs ceiling 0.54. History-only 0.03. EMSR570 (NSW) has no public archive (404) |
| 7. Forecast | `history.ensemble_forecast`, `web/app.js` | Chance of 2/10/100-yr flows in 30 days; likely and worst-case peaks shown as water on the map |

| 8. Rain & rivers & DEM | `history.rainfall_record/rain_forecast`, `analysis._other_rivers`, `tiles.elevation_glo30` | Hollow-filling rain model ranked against ERA5 since 1940; each river at its own return-period level; GLO-30 default (validated) |
| 9. Exposure & sharing | `exposure.py`, `/api/export`, `alerts.py` | People (HRSL), facilities and roads (OSM); GeoTIFF/GeoJSON/printable report; saved places with forecast badges and a CLI alert |

## Possible next steps
* Route rain that overflows a full hollow on to the next one downstream (currently it is dropped).
* Learn the over-prediction correction (precision 0.25 at Montería) from more CEMS events, e.g. a per-region HAND threshold.
* Push alerts (email/Telegram) instead of only an exit code.
