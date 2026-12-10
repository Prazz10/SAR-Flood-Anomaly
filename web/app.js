/* Jalchitra — 3D flood digital twin front end.
 *
 * The server returns, for a square area, per-cell grids on a Web-Mercator pixel window:
 *   HAND (height above nearest drainage), elevation, historical water occurrence, stream cells.
 * Everything interactive (water rising, building impact, "has this happened before?")
 * is computed here in the browser from those grids, so the slider is instant.
 */
(() => {
  "use strict";

  const PRESETS = [
    { name: "Montería, Colombia", sub: "Sinú river", lon: -75.882, lat: 8.757 },
    { name: "Larissa, Greece", sub: "Pineios · Storm Daniel 2023", lon: 22.418, lat: 39.637 },
    { name: "Windsor, Australia", sub: "Hawkesbury · 2022 floods", lon: 150.818, lat: -33.608 },
    { name: "Wuzhou, China", sub: "Xi River", lon: 111.300, lat: 23.478 },
    { name: "Guwahati, Assam, India", sub: "Brahmaputra · monsoon floods", lon: 91.745, lat: 26.180 },
    { name: "Silchar, Assam, India", sub: "Barak river · June 2022 flood", lon: 92.797, lat: 24.823 },
    { name: "Gulmarg, Kashmir, India", sub: "ski slopes", lon: 74.380, lat: 34.048, hazard: "snow" },
    { name: "Manali, Himachal, India", sub: "Beas valley", lon: 77.189, lat: 32.243, hazard: "snow" },
    { name: "Shimla, Himachal, India", sub: "hill town", lon: 77.173, lat: 31.104, hazard: "snow" },
  ];
  const UNKNOWN = 655.35;           // HAND sentinel (cells that drain out of the window)
  const PERMANENT = 75;             // % occurrence treated as normal river/lake water
  const RATING_EXP = 0.6;
  const BLD_MIN_DEPTH = 0.15;      // a building counts as reached when water around it is ≥ 15 cm

  const $ = (id) => document.getElementById(id);
  const fmt = (v, d = 1) => (v == null || !isFinite(v) ? "–" : Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }));

  const state = {
    area: null, place: "", stage: 2, rain: 0, mode: "depth", hazard: "flood",
    snowCm: 0, snowline: 0, snowRef: 0, snowRec: null,
    hand: null, elev: null, occ: null, drain: null, n: 0,
    buildings: null, bHand: null, playing: false, popup: null,
  };

  // ---------------------------------------------------------------- map
  const map = new maplibregl.Map({
    container: "map",
    hash: false,
    attributionControl: { compact: true },
    center: [20, 20], zoom: 1.6, pitch: 0, maxPitch: 80,
    style: {
      version: 8,
      sources: {
        sat: {
          type: "raster", tileSize: 256, maxzoom: 18,
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
          attribution: "Imagery © Esri, Maxar, Earthstar Geographics",
        },
        labels: {
          type: "raster", tileSize: 256, maxzoom: 18,
          tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}"],
        },
        dem: {
          type: "raster-dem", encoding: "terrarium", tileSize: 256, maxzoom: 14,
          tiles: ["https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"],
          attribution: "Terrain: Mapzen/AWS Terrain Tiles",
        },
      },
      layers: [
        { id: "bg", type: "background", paint: { "background-color": "#0b1118" } },
        { id: "sat", type: "raster", source: "sat" },
        { id: "labels", type: "raster", source: "labels", paint: { "raster-opacity": 0.85 } },
      ],
    },
  });
  map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "bottom-right");
  map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
  window.jalchitra = { map, state };   // handy for debugging from the console

  const canvases = {};
  function makeCanvas(id, w, h) {
    const c = canvases[id] || document.createElement("canvas");
    c.width = w; c.height = h; canvases[id] = c;
    return c;
  }

  // ---------------------------------------------------------------- welcome
  const hzTag = (p) => `<span class="hz-tag ${p.hazard || "flood"}">${p.hazard === "snow" ? "Snow" : "Flood"}</span>`;
  for (const p of PRESETS) {
    const b = document.createElement("button");
    b.className = "chip"; b.type = "button";
    b.innerHTML = `${hzTag(p)}${p.name} <small>· ${p.sub}</small>`;
    b.onclick = () => { setHazard(p.hazard || "flood"); loadArea(p.lon, p.lat, p.name); };
    $("presets").append(b);
  }

  // ---------------------------------------------------------------- places menu (examples + saved watchlist)
  for (const p of PRESETS) {
    const b = document.createElement("button");
    b.className = "menu-item"; b.type = "button";
    b.innerHTML = `<span class="grow">${p.name}<small>${hzTag(p)}${p.sub}</small></span>`;
    b.onclick = () => { closeMenu(); setHazard(p.hazard || "flood"); loadArea(p.lon, p.lat, p.name); };
    $("menu-presets").append(b);
  }
  const closeMenu = () => { $("places-menu").hidden = true; $("places-btn").setAttribute("aria-expanded", "false"); };
  $("places-btn").onclick = (e) => {
    e.stopPropagation();
    const open = $("places-menu").hidden;
    $("places-menu").hidden = !open; $("places-btn").setAttribute("aria-expanded", String(open));
    if (open) renderSaved();
  };
  document.addEventListener("click", (e) => { if (!e.target.closest(".places")) closeMenu(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenu(); });

  let saved = [];
  async function refreshSaved() {
    try { saved = await (await fetch("/api/places")).json(); } catch { saved = []; }
    markSaveButton();
  }
  function markSaveButton() {
    const a = state.area; if (!a) return;
    const hit = saved.some((p) => Math.abs(p.lon - a.center[0]) < 1e-4 && Math.abs(p.lat - a.center[1]) < 1e-4);
    $("save-place").classList.toggle("saved", hit);
    $("save-place").textContent = hit ? "★ Saved" : "☆ Save";
  }
  async function renderSaved() {
    await refreshSaved();
    const box = $("menu-saved");
    if (!saved.length) { box.innerHTML = "<small>None yet. Use ☆ Save on a modelled place.</small>"; return; }
    box.innerHTML = "";
    for (const p of saved) {
      const row = document.createElement("div");
      row.className = "menu-item"; row.tabIndex = 0; row.setAttribute("role", "button");
      row.innerHTML = `<span class="badge none" data-badge>…</span><span class="grow">${escapeHtml(p.name)}<small data-sub>checking forecast…</small></span><span class="del" title="Remove" role="button" aria-label="Remove ${escapeHtml(p.name)}">✕</span>`;
      row.onclick = (e) => {
        if (e.target.classList.contains("del")) { e.stopPropagation(); fetch(`/api/places/${p.id}`, { method: "DELETE" }).then(renderSaved); return; }
        closeMenu(); loadArea(p.lon, p.lat, p.name);
      };
      row.onkeydown = (e) => { if (e.key === "Enter") row.onclick(e); };
      box.append(row);
      fetch(`/api/watch?lon=${p.lon}&lat=${p.lat}`).then((r) => r.json()).then((s) => {
        const badge = row.querySelector("[data-badge]"), sub = row.querySelector("[data-sub]");
        if (!s.available) { badge.textContent = "n/a"; sub.textContent = s.reason; return; }
        badge.className = `badge ${s.level}`; badge.textContent = { low: "Low", watch: "Watch", high: "High" }[s.level];
        sub.textContent = `2-yr flood ${pct(s.chance["2"])} · 10-yr ${pct(s.chance["10"])} in 30 days`;
      }).catch(() => { row.querySelector("[data-sub]").textContent = "forecast unavailable"; });
    }
  }
  const pct = (p) => (p === 0 ? "<2%" : `${Math.round(p * 100)}%`);
  const escapeHtml = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  $("save-place").onclick = async () => {
    const a = state.area; if (!a) return;
    const hit = saved.find((p) => Math.abs(p.lon - a.center[0]) < 1e-4 && Math.abs(p.lat - a.center[1]) < 1e-4);
    if (hit) await fetch(`/api/places/${hit.id}`, { method: "DELETE" });
    else await fetch("/api/places", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: state.place, lon: a.center[0], lat: a.center[1] }) });
    refreshSaved();
  };
  refreshSaved();

  // ---------------------------------------------------------------- search
  let searchTimer;
  $("q").addEventListener("input", () => {
    clearTimeout(searchTimer);
    const q = $("q").value.trim();
    if (q.length < 3) { $("results").hidden = true; return; }
    searchTimer = setTimeout(() => runSearch(q), 350);
  });
  $("search").addEventListener("submit", (e) => { e.preventDefault(); const q = $("q").value.trim(); if (q) runSearch(q, true); });
  async function runSearch(q, pickFirst = false) {
    try {
      const r = await fetch(`/api/geocode?q=${encodeURIComponent(q)}`);
      if (!r.ok) throw new Error((await r.json()).detail);
      const rows = await r.json();
      const ul = $("results"); ul.innerHTML = "";
      if (!rows.length) { ul.innerHTML = "<li>No places found</li>"; ul.hidden = false; return; }
      if (pickFirst) { ul.hidden = true; return loadArea(rows[0].lon, rows[0].lat, shortName(rows[0].name)); }
      for (const row of rows) {
        const li = document.createElement("li"); li.tabIndex = 0; li.textContent = row.name;
        li.onclick = li.onkeydown = (e) => { if (e.type === "keydown" && e.key !== "Enter") return; ul.hidden = true; $("q").value = shortName(row.name); loadArea(row.lon, row.lat, shortName(row.name)); };
        ul.append(li);
      }
      ul.hidden = false;
    } catch (err) { $("results").innerHTML = `<li>${err.message}</li>`; $("results").hidden = false; }
  }
  const shortName = (s) => s.split(",").slice(0, 2).join(",");
  document.addEventListener("click", (e) => { if (!$("search").contains(e.target)) $("results").hidden = true; });

  // ---------------------------------------------------------------- load an area
  let loadSeq = 0;   // only the most recent click/search may install its area
  async function loadArea(lon, lat, name) {
    const seq = ++loadSeq;
    if (state.popup) state.popup.remove();
    $("welcome").hidden = true;
    $("loading").hidden = false;
    const steps = ["Downloading terrain", "Reading 1984–2021 satellite water record", "Tracing rivers and drainage", "Fetching 40 years of river flow"];
    let si = 0; $("loading-step").textContent = steps[0];
    const tick = setInterval(() => { si = Math.min(si + 1, steps.length - 1); $("loading-step").textContent = steps[si]; }, 2500);
    map.flyTo({ center: [lon, lat], zoom: 12.5, pitch: 45, duration: 2500 });
    try {
      const size = $("size").value;
      const r = await fetch(`/api/area?lon=${lon}&lat=${lat}&size_km=${size}`);
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      const area = await r.json();
      if (seq !== loadSeq) return;   // a newer place was picked while this one was building
      state.place = name || `${Math.abs(lat).toFixed(3)}°${lat >= 0 ? "N" : "S"}, ${Math.abs(lon).toFixed(3)}°${lon >= 0 ? "E" : "W"}`;
      installArea(area);
    } catch (err) {
      if (seq !== loadSeq) return;
      if (!state.area) $("welcome").hidden = false;
      alertBox(`Could not model this place: ${escapeHtml(String(err.message))}`);
    } finally {
      clearInterval(tick);
      if (seq === loadSeq) $("loading").hidden = true;
    }
  }

  function alertBox(msg) {
    new maplibregl.Popup({ closeOnClick: true }).setLngLat(map.getCenter()).setHTML(`<div class="say">${msg}</div>`).addTo(map);
  }

  function decode(b64, Type) {
    const bin = atob(b64); const u8 = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
    return new Type(u8.buffer);
  }

  function installArea(area) {
    state.area = area;
    const { width: w, height: h } = area.grid;
    state.n = w * h;
    const handCm = decode(area.layers.flood_stage_cm_u16, Uint16Array);
    const pondCm = decode(area.layers.pond_cm_u16, Uint16Array);
    const fac = decode(area.layers.reach_factor_u8, Uint8Array);
    state.fac = new Float32Array(state.n); state.pond = new Float32Array(state.n);
    const elevDm = decode(area.layers.elev_dm_u16, Uint16Array);
    state.hand = new Float32Array(state.n);
    state.elev = new Float32Array(state.n);
    for (let i = 0; i < state.n; i++) {
      state.hand[i] = handCm[i] === 65535 ? UNKNOWN : handCm[i] / 100;
      state.elev[i] = area.layers.elev_min_m + elevDm[i] / 10;
      state.fac[i] = fac[i] / 255; state.pond[i] = pondCm[i] / 100;
    }
    state.occ = decode(area.layers.occurrence_u8, Uint8Array);
    computeSlope();
    state.basin = decode(area.layers.basin_i32, Int32Array);
    state.river = area.layers.river_u8 ? decode(area.layers.river_u8, Uint8Array) : new Uint8Array(state.n);
    state.riverStages = new Float32Array(1 + (area.rivers || []).length);
    state.people = null;
    if (area.layers.people_dp_u16) { const pd = decode(area.layers.people_dp_u16, Uint16Array); state.people = Float32Array.from(pd, (v) => v / 10); }
    setupBasins();
    state.drain = decode(area.layers.drainage_u8, Uint8Array);
    // totals the impact meters are measured against
    let land = 0, ppl = 0;
    for (let i = 0; i < state.n; i++) { if (state.occ[i] < PERMANENT) land++; if (state.people) ppl += state.people[i]; }
    state.landKm2 = land * (area.grid.cell_m ** 2) / 1e6;
    state.peopleTotal = state.people ? ppl : null;
    for (const k of ["area", "people", "deep"]) setStat(k, "–");
    const note = $("area-note");
    note.hidden = !area.incomplete;
    if (area.incomplete) {
      note.innerHTML = "<span>Part of the history (river flow or rainfall) could not be downloaded: the free data service is busy. Results without it are shown.</span>";
      const b = document.createElement("button"); b.type = "button"; b.className = "chip"; b.textContent = "Retry";
      const [lon, lat] = area.center, name = state.place;
      b.onclick = () => loadArea(lon, lat, name);
      note.append(b);
    }

    const coords = area.grid.corners;
    for (const id of ["hist", "water", "streams"]) {
      const c = makeCanvas(id, w, h);
      if (map.getSource(id)) { map.removeLayer(id); map.removeSource(id); }
      map.addSource(id, { type: "canvas", canvas: c, coordinates: coords, animate: false });
    }
    map.addLayer({ id: "hist", type: "raster", source: "hist", layout: { visibility: "none" }, paint: { "raster-fade-duration": 0, "raster-resampling": "linear" } }, "labels");
    map.addLayer({ id: "water", type: "raster", source: "water", paint: { "raster-fade-duration": 0, "raster-resampling": "linear" } }, "labels");
    map.addLayer({ id: "streams", type: "raster", source: "streams", layout: { visibility: "none" }, paint: { "raster-fade-duration": 0 } }, "labels");

    const ring = [...coords, coords[0]];
    const outline = { type: "Feature", geometry: { type: "LineString", coordinates: ring } };
    if (map.getSource("aoi")) map.getSource("aoi").setData(outline);
    else {
      map.addSource("aoi", { type: "geojson", data: outline });
      map.addLayer({ id: "aoi", type: "line", source: "aoi", paint: { "line-color": "#ffffff", "line-opacity": 0.7, "line-width": 1.5, "line-dasharray": [3, 2] } });
    }

    if (!map.getTerrain()) map.setTerrain({ source: "dem", exaggeration: +$("exag").value });

    drawHistory(); drawStreams();
    setupScenarios();
    $("place").textContent = state.place;
    $("panel").hidden = false; $("legend").hidden = false;
    writeMethod();
    applyVisibility();

    const lons = coords.map((c) => c[0]), lats = coords.map((c) => c[1]);
    map.fitBounds([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]],
      { pitch: state.elevRange && state.elevRange[1] - state.elevRange[0] > 800 ? 50 : 60, bearing: -18, padding: { top: 70, bottom: 40, left: 40, right: window.innerWidth > 720 ? 400 : 40 }, duration: 2000 });

    loadBuildings(coords);
    loadExposure(coords);
    loadForecast();
    state.snowRec = null; loadSnow();
    markSaveButton();
  }

  // ---------------------------------------------------------------- forecast (GloFAS 51-member ensemble)
  async function loadForecast() {
    const a = state.area, box = $("forecast");
    box.hidden = true;
    const id = a.id;
    loadRainForecast(id);
    if (!a.discharge) {
      box.hidden = false;
      $("fc-badge").className = "badge none"; $("fc-badge").textContent = "n/a";
      $("fc-title").textContent = "No river forecast here";
      $("fc-text").textContent = "No GloFAS river matches this area. Rain forecast below."; $("fc-probs").innerHTML = ""; $("fc-actions").innerHTML = ""; $("fc-src").textContent = "";
      return;
    }
    try {
      const st = a.discharge.station;
      const r = await fetch(`/api/forecast?lon=${st.lon}&lat=${st.lat}`);
      if (!r.ok) throw new Error((await r.json()).detail);
      const fc = await r.json();
      if (!state.area || state.area.id !== id) return;
      renderForecast(fc);
      box.hidden = false;
    } catch (err) {
      box.hidden = false;
      $("fc-badge").className = "badge none"; $("fc-badge").textContent = "n/a";
      $("fc-title").textContent = "Forecast unavailable";
      $("fc-text").textContent = err.message; $("fc-probs").innerHTML = ""; $("fc-actions").innerHTML = ""; $("fc-src").textContent = "";
    }
  }

  function renderForecast(fc) {
    const a = state.area, rl = a.discharge.return_levels;
    const peaks = fc.member_peaks.map((p) => p.q).sort((x, y) => x - y);
    const n = peaks.length, pctl = (p) => peaks[Math.min(n - 1, Math.floor(p * n))];
    const chance = (q) => fc.member_peaks.filter((p) => p.q >= q).length / n;
    const likely = pctl(0.5), worst = pctl(0.9);
    const likelyDate = fc.member_peaks.slice().sort((x, y) => Math.abs(x.q - likely) - Math.abs(y.q - likely))[0].date;
    $("fc-days").textContent = fc.time.length - 1;

    const probs = [["2", "2-year flood"], ["10", "10-year flood"], ["100", "100-year flood"]].map(([T, label]) => ({ T, label, p: chance(rl[T]) }));
    probTiles($("fc-probs"), probs.map((x) => ({ p: x.p, label: `chance of a ${x.label}`,
      tip: a.rating ? `Show a ${x.label} on the map (${fmt(a.rating.stage_for_return_period[x.T])} m)` : null,
      go: a.rating ? () => animateTo(a.rating.stage_for_return_period[x.T]) : null })));

    const T = returnPeriod(likely), Tw = returnPeriod(worst);
    const p2 = probs[0].p;
    const badge = $("fc-badge");
    if (p2 >= 0.5) { badge.className = "badge severe"; badge.textContent = "Flood likely"; }
    else if (p2 >= 0.2) { badge.className = "badge moderate"; badge.textContent = "Watch"; }
    else { badge.className = "badge common"; badge.textContent = "Low risk"; }
    $("fc-title").textContent = p2 >= 0.2 ? `${Math.round(p2 * 100)}% of forecasts reach flood level` : "No flood expected";

    const rating = a.rating;
    const hLikely = rating ? qToStage(likely) : null, hWorst = rating ? qToStage(worst) : null;
    $("fc-text").innerHTML = `Most likely peak: <strong>${fmt(likely, 0)} m³/s</strong> around ${niceDate(likelyDate)}`
      + (rating ? `, about <strong>${fmt(hLikely)} m</strong> above normal (${tText(T)}).` : ".")
      + ` In the worst 10% of forecasts the river reaches ${fmt(worst, 0)} m³/s` + (rating ? ` (${fmt(hWorst)} m, ${tText(Tw)}).` : ".");
    const acts = $("fc-actions"); acts.innerHTML = "";
    if (rating) for (const [label, h] of [["Show likely peak", hLikely], ["Show worst case", hWorst]]) {
      const b = document.createElement("button"); b.type = "button"; b.className = "chip"; b.dataset.h = h;
      b.innerHTML = `${label} <small>${fmt(h)} m</small>`; b.onclick = () => animateTo(h); acts.append(b);
    }
    $("fc-src").textContent = `${fc.members}-member ${fc.source}, issued ${niceDate(fc.issued)}. Ensemble spread shows uncertainty; local rain and flash floods are not included.`;
  }
  // forecast probability tiles: a fill bar shows the chance; clicking one shows that event on the map
  function probTiles(box, tiles) {
    box.innerHTML = "";
    for (const t of tiles) {
      const el = document.createElement(t.go ? "button" : "div");
      if (t.go) { el.type = "button"; el.onclick = t.go; el.title = t.tip; }
      el.className = `prob ${t.p >= 0.2 ? "hot" : ""} ${t.go ? "clickable" : ""}`;
      el.innerHTML = `<span>${pct(t.p)}</span><small>${t.label}</small><i class="pfill" style="width:${Math.max(t.p * 100, t.p > 0 ? 3 : 0)}%"></i>`;
      box.append(el);
    }
  }
  async function loadRainForecast(id) {
    $("fc-rain").textContent = ""; $("fc-rain-actions").innerHTML = "";
    const a = state.area; if (!a.rainfall) return;
    try {
      const r = await fetch(`/api/rain-forecast?lon=${a.center[0]}&lat=${a.center[1]}`);
      if (!r.ok) return;
      const fc = await r.json();
      if (!state.area || state.area.id !== id) return;
      const mm = fc.member_peaks.map((p) => p.mm).sort((x, y) => x - y), n = mm.length;
      const likely = mm[Math.floor(n / 2)], worst = mm[Math.min(n - 1, Math.floor(0.9 * n))];
      const p10 = fc.member_peaks.filter((p) => p.mm >= a.rainfall.return_levels["10"]).length / n;
      $("fc-rain").innerHTML = `<strong>Rain, next ${fc.days} days:</strong> wettest ${fc.window_days} days most likely ${fmt(likely, 0)} mm (${rainWord(likely)} storm), worst 10% of forecasts ${fmt(worst, 0)} mm. Chance of a 10-year storm: ${pct(p10)}. <small>${fc.members}-member ${fc.source}.</small>`;
      for (const [label, v] of [["Show likely rain", likely], ["Show worst-case rain", worst]]) {
        const b = document.createElement("button"); b.type = "button"; b.className = "chip";
        b.innerHTML = `${label} <small>${fmt(v, 0)} mm</small>`;
        b.onclick = () => { state.rain = v; $("rain").value = v; update(); };
        $("fc-rain-actions").append(b);
      }
    } catch { /* rain forecast is optional */ }
  }
  function qToStage(q) {
    const r = rating(); if (!r) return null;
    return r.h_ref * Math.pow(Math.max(q - r.q_normal, 0) / (r.q_ref - r.q_normal), RATING_EXP);
  }

  // ---------------------------------------------------------------- scenarios & history math
  function rating() { return state.area && state.area.rating; }
  function stageToQ(hm) {
    const r = rating(); if (!r) return null;
    return r.q_normal + (r.q_ref - r.q_normal) * Math.pow(Math.max(hm, 0) / r.h_ref, 1 / RATING_EXP);
  }
  function returnPeriod(q) {
    const r = rating(); if (!r || q == null) return null;
    const F = Math.exp(-Math.exp(-(q - r.gumbel.loc) / r.gumbel.scale));
    return F >= 1 ? Infinity : 1 / (1 - F);
  }
  function severityOf(T) {
    if (T == null) return { cls: "none", label: "No river record" };
    if (T < 2) return { cls: "common", label: "Common" };
    if (T < 10) return { cls: "moderate", label: "Moderate" };
    if (T < 50) return { cls: "severe", label: "Severe" };
    return { cls: "extreme", label: "Extreme" };
  }
  const tText = (T) => (T == null ? "" : !isFinite(T) || T > 10000 ? "rarer than 1-in-10,000 yr" : T < 1.05 ? "a typical flow" : `≈ 1-in-${T < 10 ? T.toFixed(1) : Math.round(T)}-year`);

  function setupScenarios() {
    const a = state.area, r = rating();
    const chips = [{ label: "Normal river", h: 0 }];
    let maxH = 6;
    if (r) {
      for (const T of ["2", "10", "100"]) chips.push({ label: `${T}-year flood`, h: r.stage_for_return_period[T] });
      const peaks = a.discharge.annual_peaks;
      const top = peaks.reduce((m, p) => (p.q > m.q ? p : m), peaks[0]);
      chips.push({ label: `Record (${top.year})`, h: top.stage_m });
      maxH = Math.max(maxH, r.stage_for_return_period["500"] * 1.4, top.stage_m * 1.3);
      state.stage = r.stage_for_return_period["10"];
    } else if (a.calibration && a.calibration.calibrated) {
      chips.push({ label: "Largest seen 1984–2021", h: a.calibration.stage_m });
      maxH = Math.max(maxH, a.calibration.stage_m * 1.6);
      state.stage = a.calibration.stage_m;
    } else state.stage = 2;
    maxH = Math.min(Math.ceil(maxH), 25);
    setupRain();
    $("stage").max = maxH; $("stage").value = state.stage;
    const box = $("scenarios"); box.innerHTML = "";
    for (const c of chips) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "chip"; b.dataset.h = c.h;
      b.innerHTML = `${c.label} <small>${fmt(c.h)} m</small>`;
      b.onclick = () => animateTo(c.h);
      box.append(b);
    }
    update();
  }

  // ---------------------------------------------------------------- rain scenarios
  function rainT(mm) {
    const r = state.area.rainfall; if (!r || mm <= 0) return null;
    const F = Math.exp(-Math.exp(-(mm - r.gumbel.loc) / r.gumbel.scale));
    return F >= 1 ? Infinity : 1 / (1 - F);
  }
  function rainWord(mm) { const T = rainT(mm); return T == null || T < 1.05 ? "an ordinary" : `a ${tText(T)}`; }
  function setupRain() {
    const r = state.area.rainfall, box = $("rain-chips");
    box.innerHTML = ""; state.rain = 0;
    const chips = [{ label: "No rain", mm: 0 }];
    let max = 200;
    if (r) {
      for (const T of ["2", "10", "100"]) chips.push({ label: `${T}-year storm`, mm: r.return_levels[T] });
      const top = r.annual_peaks.reduce((m, p) => (p.mm > m.mm ? p : m), r.annual_peaks[0]);
      chips.push({ label: `Record (${top.year})`, mm: top.mm });
      max = Math.ceil(Math.max(r.return_levels["500"] * 1.3, top.mm * 1.2, 100) / 10) * 10;
    }
    $("rain").max = max; $("rain").value = 0;
    for (const c of chips) {
      const b = document.createElement("button");
      b.type = "button"; b.className = "chip"; b.dataset.mm = c.mm;
      b.innerHTML = `${c.label} <small>${fmt(c.mm, 0)} mm</small>`;
      b.onclick = () => { state.rain = c.mm; $("rain").value = c.mm; update(); };
      box.append(b);
    }
  }
  function renderRain() {
    const r = state.area.rainfall, mm = state.rain;
    if (!r) { $("rain-rp").innerHTML = "<small>No rainfall record here</small>"; $("rain-hist").textContent = ""; peakChart($("rain-years"), null); return; }
    const nHit = mm > 0 ? r.annual_peaks.filter((p) => p.mm >= mm).length : 0;
    peakChart($("rain-years"), r.annual_peaks, {
      aria: `Wettest ${r.window_days} days of each year`, value: (p) => p.mm, threshold: mm,
      capHit: mm > 0 ? `${nHit} year${nHit === 1 ? "" : "s"} were this wet` : "wettest spell each year",
      tip: (p) => `<b>${p.year}: ${fmt(p.mm, 0)} mm</b>${r.window_days} days to ${niceDate(p.date)}<small>click to rain this storm</small>`,
      pick: (p) => { state.rain = p.mm; $("rain").value = p.mm; update(); },
    });
    const T = rainT(mm);
    $("rain-rp").innerHTML = mm <= 0 ? "<small>dry weather</small>" : `<strong>${rainWord(mm)}</strong>storm, ${r.window_days}-day total`;
    if (mm <= 0) { $("rain-hist").textContent = `Rain fills low hollows from their whole catchment (${Math.round(state.area.runoff_coefficient * 100)}% runs off). Record: ${r.period[0].slice(0, 4)}–${r.period[1].slice(0, 4)}.`; return; }
    const hits = r.annual_peaks.filter((p) => p.mm >= mm);
    const yrs = `${r.period[0].slice(0, 4)}–${r.period[1].slice(0, 4)}`;
    $("rain-hist").innerHTML = hits.length
      ? `<strong>Happened before:</strong> ${hits.length} of ${r.annual_peaks.length} years had a ${r.window_days}-day storm this heavy (${yrs}), most recently ${niceDate(hits.reduce((m, p) => (p.date > m.date ? p : m)).date)}.`
      : `<strong>Unprecedented:</strong> no ${r.window_days}-day storm this heavy since ${yrs.slice(0, 4)} (wettest: ${fmt(Math.max(...r.annual_peaks.map((p) => p.mm)), 0)} mm).`;
  }

  function renderRiverNote() {
    const rivers = state.area.rivers || [], el = $("river-note");
    if (!rivers.length || !rating()) { el.textContent = ""; return; }
    el.innerHTML = `Other rivers rise to their own level for the same return period: ` + rivers.map((rv, k) =>
      `${rv.return_levels["10"] < 500 ? "tributary" : "river"} near ${rv.lat.toFixed(3)}, ${rv.lon.toFixed(3)} <strong>${fmt(state.riverStages[k + 1])} m</strong>`).join("; ") + ".";
  }

  // ---------------------------------------------------------------- snow
  // Fresh-snow model: the 3-day snowfall S (ERA5, at the record's reference elevation) falls above the snowline Z,
  // with a ±100 m rain/snow mixing band and an orographic increase of +50 % per 1000 m above the reference.
  const SNOW_BAND = 100, OROGRAPHIC = 0.5;
  function snowDepth(i) {
    const S = state.snowCm / 100; if (S <= 0) return 0;
    const e = state.elev[i];
    const band = Math.max(0, Math.min(1, (e - (state.snowline - SNOW_BAND)) / (2 * SNOW_BAND)));
    if (band <= 0) return 0;
    const oro = Math.max(0.3, Math.min(2.5, 1 + OROGRAPHIC * (e - state.snowRef) / 1000));
    return S * band * oro;
  }
  const isAvalanche = (i, d) => d >= 0.3 && state.slope[i] >= 30 && state.slope[i] <= 45;
  function computeSlope() {   // degrees, central differences on the elevation grid
    const { width: w, height: h, cell_m } = state.area.grid, e = state.elev, sl = new Float32Array(w * h);
    let lo = Infinity, hi = -Infinity;
    for (let r = 0; r < h; r++) for (let c = 0; c < w; c++) {
      const i = r * w + c, v = e[i];
      if (v < lo) lo = v; if (v > hi) hi = v;
      const dx = (e[r * w + Math.min(w - 1, c + 1)] - e[r * w + Math.max(0, c - 1)]) / (2 * cell_m);
      const dy = (e[Math.min(h - 1, r + 1) * w + c] - e[Math.max(0, r - 1) * w + c]) / (2 * cell_m);
      sl[i] = Math.atan(Math.hypot(dx, dy)) * 180 / Math.PI;
    }
    state.slope = sl; state.elevRange = [lo, hi];
  }
  const snowLUT = (() => {
    const lut = new Uint32Array(256);
    const stops = [[0, [200, 220, 240, 150]], [0.5, [232, 240, 250, 205]], [1, [255, 255, 255, 240]]];
    for (let i = 0; i < 256; i++) lut[i] = rgba(ramp(stops, i / 255));
    return lut;
  })();
  const C_AVAL = rgba([255, 120, 40, 225]);

  function setHazard(h) {
    state.hazard = h;
    document.body.dataset.hazard = h;
    for (const b of document.querySelectorAll(".hz-btn")) { const on = b.dataset.hazard === h; b.classList.toggle("on", on); b.setAttribute("aria-checked", String(on)); }
    const L = h === "snow"
      ? { area: "km² under snow", people: "people in snowed-in areas", bld: "buildings snowed in", deep: "km² avalanche-prone", road: "km of road under snow" }
      : { area: "km² flooded", people: "people in flooded areas", bld: "buildings reached", deep: "km² deeper than 1.5 m", road: "km of road under water" };
    for (const [k, v] of Object.entries(L)) $(`l-${k}`).textContent = v;
    state.facListKey = null;
    if (state.area) { if (h === "snow" && !state.snowRec && state.snowLoading !== state.area.id) loadSnow(); update(); }
  }

  function snowT(cm) {
    const r = state.snowRec; if (!r || !r.snowy || cm <= 0) return null;
    const G = Math.exp(-Math.exp(-(cm - r.gumbel.loc) / r.gumbel.scale));
    const F = 1 - r.p_snow_winter + r.p_snow_winter * G;
    return F >= 1 ? Infinity : 1 / (1 - F);
  }
  function snowWord(cm) { const T = snowT(cm); return T == null ? "a hypothetical" : T < 1.05 ? "an ordinary" : `a ${tText(T)}`; }

  async function loadSnow() {
    const a = state.area, id = a.id;
    state.snowLoading = id;
    try {
      const r = await fetch(`/api/snow?lon=${a.center[0]}&lat=${a.center[1]}`);
      if (!r.ok) throw new Error((await r.json()).detail);
      const rec = await r.json();
      if (!state.area || state.area.id !== id) return;
      state.snowRec = rec; setupSnow(rec);
    } catch (err) {
      if (!state.area || state.area.id !== id) return;
      state.snowRec = { snowy: false, error: err.message }; setupSnow(state.snowRec);
    } finally {
      if (state.snowLoading === id) state.snowLoading = null;
    }
    loadSnowForecast(id);
  }

  function setupSnow(rec) {
    const [lo, hi] = state.elevRange;
    state.snowRef = rec.elevation_m != null ? rec.elevation_m : (lo + hi) / 2;
    $("snow-ref").textContent = Math.round(state.snowRef).toLocaleString();
    const chips = [{ label: "No snow", cm: 0 }];
    let max = 100;
    if (rec.snowy) {
      for (const T of ["2", "10", "100"]) chips.push({ label: `${T}-year snowfall`, cm: rec.return_levels[T] });
      const top = rec.annual_peaks.reduce((m, p) => (p.cm > m.cm ? p : m), rec.annual_peaks[0]);
      chips.push({ label: `Record (${top.label})`, cm: top.cm });
      max = Math.ceil(Math.max(rec.return_levels["100"] * 1.4, top.cm * 1.25, 30) / 10) * 10;
      state.snowCm = rec.return_levels["10"];
    } else state.snowCm = 0;
    $("snow").max = max; $("snow").value = state.snowCm;
    const box = $("snow-chips"); box.innerHTML = "";
    for (const c of chips) {
      const b = document.createElement("button"); b.type = "button"; b.className = "chip"; b.dataset.cm = c.cm;
      b.innerHTML = `${c.label} <small>${fmt(c.cm, 0)} cm</small>`;
      b.onclick = () => { state.snowCm = c.cm; $("snow").value = c.cm; update(); };
      box.append(b);
    }
    // snowline: slider spans the terrain; default = typical snowline in this place's biggest storms
    const zmin = Math.floor((lo - 300) / 100) * 100, zmax = Math.ceil((hi + 300) / 100) * 100;
    $("snowline").min = zmin; $("snowline").max = zmax;
    const storm = rec.snowy ? Math.min(Math.max(rec.storm_snowline_m, zmin), zmax) : Math.round((lo + hi) / 2);
    state.snowline = storm; $("snowline").value = storm;
    const sorted = Float32Array.from(state.elev).sort(), q = (p) => sorted[Math.floor(p * (sorted.length - 1))];
    const zc = [{ label: rec.snowy ? "Big-storm snowline" : "Mid-slope", z: storm }, { label: "Valley floor", z: Math.round(q(0.02) - 120) }, { label: "Peaks only", z: Math.round(q(0.85)) }];
    const zb = $("snowline-chips"); zb.innerHTML = "";
    for (const c of zc) {
      const b = document.createElement("button"); b.type = "button"; b.className = "chip"; b.dataset.z = c.z;
      b.innerHTML = `${c.label} <small>${c.z.toLocaleString()} m</small>`;
      b.onclick = () => { state.snowline = c.z; $("snowline").value = c.z; update(); };
      zb.append(b);
    }
    $("snowline-note").innerHTML = rec.snowy ? `<small>big storms: ≈${rec.storm_temperature_c} °C at ${Math.round(state.snowRef)} m</small>` : "";
    update();
  }

  function renderSnow() {
    if (!snowMode()) return;
    const rec = state.snowRec, cm = state.snowCm;
    const badge = $("snow-badge");
    if (!rec) { $("snow-title").textContent = "Loading snowfall record…"; $("snow-text").textContent = ""; return; }
    if (!rec.snowy) {
      badge.className = "badge none"; badge.textContent = "No snow climate";
      $("snow-title").textContent = rec.error ? "Snowfall record unavailable" : "It practically never snows here";
      $("snow-text").textContent = rec.error || `Only ${rec.snow_winters} of ${rec.winters} winters since 1940 had even 1 cm of snow in 3 days. The sliders still let you explore a hypothetical snowfall.`;
      peakChart($("snow-years"), null); $("snow-rp").innerHTML = "<small>hypothetical</small>"; return;
    }
    const T = snowT(cm), sev = severityOf(cm > 0 ? T : null);
    $("snow-rp").innerHTML = cm <= 0 ? "<small>no fresh snow</small>" : `<strong>${snowWord(cm)}</strong>snowfall, 3-day total`;
    badge.className = `badge ${cm > 0 ? sev.cls : "none"}`; badge.textContent = cm > 0 ? sev.label : "–";
    const peaks = rec.annual_peaks, yrs = `${rec.period[0].slice(0, 4)}–${rec.period[1].slice(0, 4)}`;
    const hits = peaks.filter((p) => p.cm >= cm && cm > 0);
    if (cm <= 0) { $("snow-title").textContent = "No fresh snow"; $("snow-text").textContent = "Raise the snowfall or pick a scenario."; }
    else if (hits.length) {
      const last = hits.reduce((m, p) => (p.date > m.date ? p : m), hits[0]);
      $("snow-title").textContent = `Yes, in ${hits.length} of ${peaks.length} winters`;
      $("snow-text").innerHTML = `A 3-day snowfall this heavy happened in ${hits.length} winter${hits.length > 1 ? "s" : ""} of the ${yrs} record, most recently around ${niceDate(last.date)}. Big storms here usually bring snow down to about <strong>${rec.storm_snowline_m.toLocaleString()} m</strong>.`;
    } else {
      const top = peaks.reduce((m, p) => (p.cm > m.cm ? p : m), peaks[0]);
      $("snow-title").textContent = "Not in the snowfall record";
      $("snow-text").innerHTML = `More than any winter of the ${yrs} record (heaviest: ${fmt(top.cm, 0)} cm around ${niceDate(top.date)}), so it would be unprecedented.`;
    }
    peakChart($("snow-years"), peaks, {
      aria: "Largest 3-day snowfall of each winter", value: (p) => p.cm, threshold: cm, tick: (p) => p.label,
      capHit: cm > 0 ? `${hits.length} winter${hits.length === 1 ? "" : "s"} had this much snow` : "biggest snowfall each winter",
      tip: (p) => `<b>${p.label}: ${fmt(p.cm, 0)} cm</b>3 days to ${niceDate(p.date)}<small>click to show this snowfall</small>`,
      pick: (p) => { state.playing = false; state.snowCm = p.cm; $("snow").value = p.cm; update(); },
    });
  }

  async function loadSnowForecast(id) {
    const box = $("snow-forecast"), rec = state.snowRec, a = state.area;
    box.hidden = true;
    try {
      const r = await fetch(`/api/snow-forecast?lon=${a.center[0]}&lat=${a.center[1]}`);
      if (!r.ok) throw new Error((await r.json()).detail);
      const fc = await r.json();
      if (!state.area || state.area.id !== id) return;
      const cms = fc.member_peaks.map((p) => p.cm).sort((x, y) => x - y), n = cms.length;
      const likely = cms[Math.floor(n / 2)], worst = cms[Math.min(n - 1, Math.floor(0.9 * n))];
      const likelyDate = fc.member_peaks.slice().sort((x, y) => Math.abs(x.cm - likely) - Math.abs(y.cm - likely))[0].date;
      $("sfc-days").textContent = fc.days;
      const chance = (cm) => fc.member_peaks.filter((p) => p.cm >= cm).length / n;
      const probs = rec && rec.snowy ? ["2", "10", "100"].map((T) => ({ T, p: chance(rec.return_levels[T]) })) : [];
      probTiles($("sfc-probs"), probs.map((x) => ({ p: x.p, label: `chance of a ${x.T}-year snowfall`,
        tip: `Show a ${x.T}-year snowfall on the map (${fmt(rec.return_levels[x.T], 0)} cm)`,
        go: () => { state.playing = false; state.snowCm = rec.return_levels[x.T]; $("snow").value = state.snowCm; update(); } })));
      const p2 = probs.length ? probs[0].p : 0, p10 = probs.length ? probs[1].p : 0, badge = $("sfc-badge");
      if (p10 >= 0.3) { badge.className = "badge severe"; badge.textContent = "Heavy snow likely"; }
      else if (p2 >= 0.2 || likely >= 10) { badge.className = "badge moderate"; badge.textContent = "Snow expected"; }
      else if (worst >= 2) { badge.className = "badge common"; badge.textContent = "Light snow possible"; }
      else { badge.className = "badge common"; badge.textContent = "No snow"; }
      $("sfc-title").textContent = worst < 2 ? "No significant snow in the forecast" : `Most likely ${fmt(likely, 0)} cm, worst case ${fmt(worst, 0)} cm`;
      $("sfc-text").innerHTML = worst < 2 ? "" : `Wettest 3 days most likely around ${niceDate(likelyDate)}: <strong>${fmt(likely, 0)} cm</strong> of fresh snow (${snowWord(likely)} snowfall). In the worst 10% of forecasts: ${fmt(worst, 0)} cm.`;
      const acts = $("sfc-actions"); acts.innerHTML = "";
      if (worst >= 1) for (const [label, v] of [["Show likely snow", likely], ["Show worst case", worst]]) {
        const b = document.createElement("button"); b.type = "button"; b.className = "chip";
        b.innerHTML = `${label} <small>${fmt(v, 0)} cm</small>`; b.onclick = () => { state.snowCm = v; $("snow").value = v; update(); };
        acts.append(b);
      }
      $("sfc-src").textContent = `${fc.members}-member ${fc.source}, issued ${niceDate(fc.issued)}.`;
      box.hidden = false;
    } catch { /* forecast optional */ }
  }

  function snowInspector(node, cell) {
    const i = cell.i, d = snowDepth(i), sl = state.slope[i];
    node.querySelector("dl").innerHTML = `<dt>Ground elevation</dt><dd>${fmt(state.elev[i])} m</dd><dt>Slope</dt><dd>${fmt(sl, 0)}°</dd>
      <dt>Fresh snow in this scenario</dt><dd>${d >= 0.02 ? `${fmt(d * 100, 0)} cm` : "none"}</dd><dt>Snowline</dt><dd>${Math.round(state.snowline).toLocaleString()} m</dd>`;
    let say;
    if (d < 0.02) say = state.elev[i] < state.snowline - SNOW_BAND ? `Below the snowline: precipitation falls as rain here. Snow would need the snowline to drop below ${Math.round(state.elev[i] + SNOW_BAND).toLocaleString()} m.` : "No fresh snow in this scenario.";
    else if (isAvalanche(i, d)) say = `<strong>Avalanche-prone:</strong> a ${fmt(sl, 0)}° slope with ${fmt(d * 100, 0)} cm of fresh snow. Slopes of 30–45° release most avalanches; keep clear after heavy snowfall.`;
    else say = `About <strong>${fmt(d * 100, 0)} cm</strong> of fresh snow${d >= 0.3 ? ", enough to block ordinary roads" : d >= 0.15 ? ", difficult for vehicles without chains" : ""}.`;
    node.querySelector("[data-k=say]").innerHTML = say;
    node.querySelector(".sar-btn").remove();
    return node;
  }

  // ---------------------------------------------------------------- drawing
  const depthLUT = (() => {   // 0 → 6 m, light → deep blue
    const lut = new Uint32Array(256);
    const stops = [[0, [170, 225, 255, 140]], [0.15, [90, 180, 245, 175]], [0.4, [35, 110, 215, 205]], [1, [12, 35, 120, 230]]];
    for (let i = 0; i < 256; i++) lut[i] = rgba(ramp(stops, i / 255));
    return lut;
  })();
  const histLUT = (() => {   // 1 → 100 %
    const lut = new Uint32Array(101);
    const stops = [[0, [255, 236, 140, 150]], [0.25, [250, 150, 80, 180]], [0.6, [200, 60, 120, 205]], [1, [90, 30, 140, 230]]];
    for (let i = 0; i <= 100; i++) lut[i] = rgba(ramp(stops, i / 100));
    return lut;
  })();
  function ramp(stops, t) {
    for (let k = 1; k < stops.length; k++) {
      if (t <= stops[k][0]) {
        const [t0, a] = stops[k - 1], [t1, b] = stops[k], f = (t - t0) / (t1 - t0);
        return a.map((v, j) => Math.round(v + (b[j] - v) * f));
      }
    }
    return stops[stops.length - 1][1];
  }
  function rgba([r, g, b, a]) { return ((a << 24) | (b << 16) | (g << 8) | r) >>> 0; }
  const C_RECUR = rgba([47, 127, 224, 200]), C_NEW = rgba([242, 104, 60, 215]), C_PERM = rgba([40, 90, 170, 170]);

  function paint(id, fill) {
    const c = canvases[id], ctx = c.getContext("2d");
    const img = ctx.createImageData(c.width, c.height);
    fill(new Uint32Array(img.data.buffer));
    ctx.putImageData(img, 0, 0);
    const src = map.getSource(id);
    // play()+pause() makes a non-animated canvas source re-upload its texture exactly once
    if (src) { src.play(); src.pause(); map.triggerRepaint(); }
  }

  function drawWater() {
    const { occ, n } = state, mode = state.mode;
    if (mode === "none") return paint("water", () => {});
    if (snowMode()) {
      const aval = $("t-aval").checked;
      return paint("water", (px) => {
        for (let i = 0; i < n; i++) {
          const d = snowDepth(i);
          if (d < 0.02) continue;
          px[i] = aval && isAvalanche(i, d) ? C_AVAL : snowLUT[Math.min(255, (d / 1.5) * 255) | 0];
        }
      });
    }
    paint("water", (px) => {
      for (let i = 0; i < n; i++) {
        if (!isWet(i)) continue;
        if (mode === "depth") px[i] = depthLUT[Math.min(255, (totalDepth(i) / 6) * 255) | 0];
        else px[i] = occ[i] >= PERMANENT ? C_PERM : occ[i] > 0 ? C_RECUR : C_NEW;
      }
    });
  }
  // `hand` holds the main-river rise at which a cell floods; local depth scales with its stream's share
  // each cell follows the level of the river it drains to (index 0 = main river = the slider)
  const stageOf = (i) => state.riverStages[state.river[i]];
  function depthAt(i) { return state.fac[i] * (stageOf(i) - state.hand[i]) + state.pond[i]; }
  const riverWet = (i) => state.hand[i] < stageOf(i) && state.hand[i] < UNKNOWN;
  function computeRiverStages() {
    const st = state.riverStages, s = state.stage, rivers = state.area.rivers || [];
    st.fill(s);
    const r = rating(); if (!r || !rivers.length) return;
    const q = stageToQ(s), dqMain = q - r.q_normal;
    let T = returnPeriod(q); if (T == null) return;
    T = Math.min(Math.max(T, 1.0001), 1e4);
    const y = -Math.log(-Math.log(1 - 1 / T));
    rivers.forEach((rv, k) => {
      const qk = rv.gumbel.loc + rv.gumbel.scale * y, dq = qk - rv.q_normal;
      st[k + 1] = dqMain > 0 && dq > 0 ? s * Math.pow(dq / dqMain, rv.depth_exponent) : 0;
    });
  }
  function rainDepth(i) { const b = state.basin[i]; return b ? Math.max(0, state.pond[i] - state.drawdown[b]) : 0; }
  function floodDepth(i) { return Math.max(riverWet(i) ? depthAt(i) : 0, rainDepth(i)); }
  const floodWet = (i) => riverWet(i) || rainDepth(i) > 0.02;
  const snowMode = () => state.hazard === "snow";
  function totalDepth(i) { return snowMode() ? snowDepth(i) : floodDepth(i); }
  const isWet = (i) => (snowMode() ? snowDepth(i) >= 0.02 : floodWet(i));

  // ---------------------------------------------------------------- rain ponding in hollows
  // Each hollow (filled depression) collects runoff C·R from its whole catchment and fills from the
  // bottom up. drawdown[b] = how far its water surface sits below the spill level (0 = full).
  function setupBasins() {
    const { basin, pond, n } = state, up = state.area.layers.basin_upstream_cells;
    const nb = up.length, lists = Array.from({ length: nb + 1 }, () => []);
    for (let i = 0; i < n; i++) if (basin[i]) lists[basin[i]].push(pond[i]);
    state.basins = lists.map((l, b) => {
      const sorted = Float32Array.from(l).sort().reverse();
      const pre = new Float64Array(sorted.length + 1);
      for (let k = 0; k < sorted.length; k++) pre[k + 1] = pre[k] + sorted[k];
      return { sorted, pre, up: b ? up[b - 1] : 0 };
    });
    state.drawdown = new Float32Array(nb + 1).fill(1e6);
    computeRain();
  }
  function computeRain() {
    const C = state.area.runoff_coefficient, R = state.rain / 1000, D = state.drawdown;
    for (let b = 1; b < state.basins.length; b++) {
      const { sorted, pre, up } = state.basins[b], m = sorted.length;
      const V = C * R * up;                      // runoff volume in "metres × cells"
      if (V <= 0 || !m) { D[b] = 1e6; continue; }
      if (V >= pre[m]) { D[b] = 0; continue; }  // full: the rest spills on downstream
      let d = sorted[0];
      for (let k = 1; k <= m; k++) {             // water over the k deepest cells
        d = (pre[k] - V) / k;
        if (k === m || d >= sorted[k]) break;
      }
      D[b] = Math.max(0, d);
    }
  }
  function drawHistory() {
    const { occ, n } = state;
    paint("hist", (px) => { for (let i = 0; i < n; i++) if (occ[i]) px[i] = histLUT[occ[i]]; });
  }
  function drawStreams() {
    const { drain, n } = state, c = rgba([120, 230, 255, 230]);
    paint("streams", (px) => { for (let i = 0; i < n; i++) if (drain[i]) px[i] = c; });
  }

  // ---------------------------------------------------------------- impact + verdict
  function computeStats() {
    const { occ, n } = state;
    let flooded = 0, recur = 0, deep = 0, people = 0;
    const pop = state.people;
    for (let i = 0; i < n; i++) {
      if (occ[i] >= PERMANENT || !isWet(i)) continue;
      flooded++; if (occ[i] > 0) recur++;
      if (snowMode() ? isAvalanche(i, snowDepth(i)) : totalDepth(i) > 1.5) deep++;
      if (pop) people += pop[i];
    }
    const km2 = (state.area.grid.cell_m ** 2) / 1e6;
    let bld = null;
    if (state.bCells) {   // pairs: [lowest cell, hollow cell] per building
      bld = 0; const c = state.bCells;
      for (let k = 0; k < c.length; k += 2) if (snowMode() ? snowDepth(c[k]) > BLD_MIN_DEPTH : riverWet(c[k]) || rainDepth(c[k + 1]) > BLD_MIN_DEPTH) bld++;
    }
    return { flooded: flooded * km2, recur: recur * km2, fresh: (flooded - recur) * km2, deep: deep * km2, share: flooded ? recur / flooded : 0, bld, people: pop ? people : null };
  }

  function update() {
    if (!state.area) return;
    const s = state.stage;
    $("stage-num").textContent = fmt(s);
    for (const b of $("scenarios").children) b.classList.toggle("on", Math.abs(+b.dataset.h - s) < 0.03);
    computeRain();
    computeRiverStages();
    renderRiverNote();
    $("rain-num").textContent = fmt(state.rain, 0);
    for (const b of $("rain-chips").children) b.classList.toggle("on", Math.abs(+b.dataset.mm - state.rain) < 0.6);
    $("snow-num").textContent = fmt(state.snowCm, 0);
    $("snowline-num").textContent = Math.round(state.snowline).toLocaleString();
    for (const b of $("snow-chips").children) b.classList.toggle("on", Math.abs(+b.dataset.cm - state.snowCm) < 0.6);
    for (const b of $("snowline-chips").children) b.classList.toggle("on", Math.abs(+b.dataset.z - state.snowline) < 6);
    drawWater();
    updateBuildingsPaint();
    updatePanel();
  }

  let panelTimer = null;
  function updatePanel() {   // stats loop over every cell: throttle while dragging
    if (panelTimer) return;
    panelTimer = setTimeout(() => { panelTimer = null; renderPanel(); }, 60);
  }

  // ---------------------------------------------------------------- interactive stat tiles
  // Numbers glide to their new value instead of jumping; a thin meter shows the share of the area's total.
  function setStat(key, v, f, total, totalText) {
    const el = $(`s-${key}`), tile = el.closest(".stat");
    tile.classList.remove("na"); tile._retry = null;
    if (typeof v !== "number" || !isFinite(v)) {
      el._cur = null; el._to = null; el.textContent = v == null ? "–" : v; el._final = el.textContent;
      $(`m-${key}`).style.width = "0%"; $(`t-${key}`).textContent = "";
      return;
    }
    el._final = f(v); el._fmt = f;
    const share = total ? Math.min(1, v / total) : 0;
    $(`m-${key}`).style.width = `${(share * 100).toFixed(1)}%`;
    $(`t-${key}`).textContent = total ? `${share > 0 && share < 0.01 ? "<1" : Math.round(share * 100)}% of ${totalText}` : "";
    if (el._cur == null) { el._cur = v; el.textContent = el._final; return; }
    el._from = el._cur; el._to = v; el._t0 = performance.now();
    if (!el._raf) el._raf = requestAnimationFrame(function step(now) {
      const t = Math.min(1, (now - el._t0) / 280), e = 1 - Math.pow(1 - t, 3);
      el._cur = el._from + (el._to - el._from) * e;
      el.textContent = t >= 1 ? el._final : el._fmt(el._cur);
      el._raf = t < 1 ? requestAnimationFrame(step) : null;
    });
  }
  function statNA(key, why, retry) {
    const el = $(`s-${key}`), tile = el.closest(".stat");
    el._cur = null; el.textContent = "n/a"; el._final = "n/a";
    tile.classList.add("na"); tile.title = `${why}\nClick to try again.`; tile._retry = retry;
    $(`m-${key}`).style.width = "0%"; $(`t-${key}`).textContent = "click to retry";
  }
  const statText = (key) => $(`s-${key}`)._final || $(`s-${key}`).textContent;
  const STAT_TIPS = {
    area: "Land under water (or snow) in this scenario, excluding normal river and lake water.",
    people: "Residents of the affected cells (Meta HRSL 30 m population).",
    bld: "OpenStreetMap buildings with ≥ 15 cm of water (or snow) around them.",
    deep: "Area deeper than 1.5 m (snow mode: avalanche-prone slopes).",
    road: "Length of OpenStreetMap roads under ≥ 15 cm.",
    fac: "Hospitals, schools, fire/police stations, shelters and utilities reached.",
  };
  for (const tile of document.querySelectorAll(".stat")) {
    tile.title = STAT_TIPS[tile.dataset.stat] + "\nClick to zoom the map to them.";
    tile.onclick = () => {
      if (tile.classList.contains("na") && tile._retry) { tile._retry(); return; }
      zoomToStat(tile.dataset.stat, tile);
    };
  }

  function cellLngLat(i) {
    const a = state.area, w = a.grid.width, h = a.grid.height;
    const tl = maplibregl.MercatorCoordinate.fromLngLat(a.grid.corners[0]);
    const br = maplibregl.MercatorCoordinate.fromLngLat(a.grid.corners[2]);
    const r = Math.floor(i / w), c = i % w;
    return new maplibregl.MercatorCoordinate(tl.x + ((c + 0.5) / w) * (br.x - tl.x), tl.y + ((r + 0.5) / h) * (br.y - tl.y)).toLngLat();
  }
  function zoomToStat(kind, tile) {
    if (!state.area) return;
    let lo = [Infinity, Infinity], hi = [-Infinity, -Infinity], any = false;
    const add = (lon, lat) => { any = true; lo = [Math.min(lo[0], lon), Math.min(lo[1], lat)]; hi = [Math.max(hi[0], lon), Math.max(hi[1], lat)]; };
    const wetEnough = (i) => isWet(i) && totalDepth(i) > BLD_MIN_DEPTH;
    if (kind === "road") { for (const g of state.roadSegs || []) if (wetEnough(g.i)) { add(...g.a); add(...g.b); } }
    else if (kind === "fac") { for (const f of state.facilities || []) if (wetEnough(f.cell.i)) add(f.lon, f.lat); }
    else if (kind === "bld") {
      const c = state.bCells || [];
      for (let k = 0; k < c.length; k += 2) if (snowMode() ? snowDepth(c[k]) > BLD_MIN_DEPTH : riverWet(c[k]) || rainDepth(c[k + 1]) > BLD_MIN_DEPTH) { const p = cellLngLat(c[k]); add(p.lng, p.lat); }
    } else {
      const deep = kind === "deep";
      const w = state.area.grid.width; let r0 = Infinity, r1 = -1, c0 = Infinity, c1 = -1;
      for (let i = 0; i < state.n; i++) {
        if (state.occ[i] >= PERMANENT || !isWet(i)) continue;
        if (deep && !(snowMode() ? isAvalanche(i, snowDepth(i)) : totalDepth(i) > 1.5)) continue;
        if (kind === "people" && !(state.people && state.people[i] > 0)) continue;
        const r = Math.floor(i / w), c = i % w;
        if (r < r0) r0 = r; if (r > r1) r1 = r; if (c < c0) c0 = c; if (c > c1) c1 = c;
      }
      if (r1 >= 0) { const p = cellLngLat(r0 * w + c0), q = cellLngLat(r1 * w + c1); add(p.lng, p.lat); add(q.lng, q.lat); }
    }
    if (!any) { tile.classList.remove("empty"); void tile.offsetWidth; tile.classList.add("empty"); return; }
    const pad = 0.002;
    map.fitBounds([[lo[0] - pad, lo[1] - pad], [hi[0] + pad, hi[1] + pad]], { padding: { top: 80, bottom: 60, left: 60, right: window.innerWidth > 720 ? 410 : 60 },
      pitch: map.getPitch(), bearing: map.getBearing(), duration: 1200, maxZoom: 16 });
  }

  // ---------------------------------------------------------------- annual-peak chart (hover + click to replay a year)
  // One bar per year/winter; bars that reach the current scenario are highlighted, the scenario is a dashed line.
  function peakChart(el, peaks, o) {
    if (!peaks || !peaks.length) { el.innerHTML = ""; el._chart = null; return; }
    const W = 340, H = 84, top = 12, bottom = 16, n = peaks.length;
    let ch = el._chart;
    if (!ch || ch.peaks !== peaks) {
      const maxV = Math.max(...peaks.map(o.value)) * 1.08 || 1, bw = W / n, gap = n > 60 ? 0.5 : 1;
      const y = (v) => H - bottom - (Math.max(v, 0) / maxV) * (H - top - bottom);
      const ticks = [0, Math.floor((n - 1) / 2), n - 1];
      const tickLabel = o.tick || ((p) => p.year);
      el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${o.aria}">
        <line class="base" x1="0" x2="${W}" y1="${H - bottom}" y2="${H - bottom}"/>
        ${peaks.map((p, k) => `<g class="col" data-k="${k}"><rect class="hitbox" x="${k * bw}" y="0" width="${bw}" height="${H - bottom}"/><rect class="bar-m" x="${k * bw + gap / 2}" y="${y(o.value(p))}" width="${Math.max(bw - gap, 0.8)}" height="${H - bottom - y(o.value(p))}"/></g>`).join("")}
        <line class="thr" x1="0" x2="${W}" y1="0" y2="0" vector-effect="non-scaling-stroke"/>
        <text class="thr-label" x="2" y="0">this scenario</text>
        ${ticks.map((k) => `<text class="axis" x="${Math.min(Math.max((k + 0.5) * bw, 14), W - 14)}" y="${H - 3}" text-anchor="middle">${tickLabel(peaks[k])}</text>`).join("")}
      </svg><div class="cap"><span></span><span>hover a bar · click to replay it</span></div><div class="tip" hidden></div>`;
      ch = el._chart = { peaks, y, maxV, cols: [...el.querySelectorAll(".col")], bars: [...el.querySelectorAll(".bar-m")],
        thr: el.querySelector(".thr"), lab: el.querySelector(".thr-label"), tip: el.querySelector(".tip"), cap: el.querySelector(".cap span"), o };
      const svg = el.querySelector("svg");
      svg.addEventListener("mousemove", (e) => {
        const g = e.target.closest(".col"); if (!g) return;
        const k = +g.dataset.k, box = svg.getBoundingClientRect();
        ch.cols.forEach((c, j) => c.classList.toggle("sel", j === k));
        ch.tip.hidden = false;
        ch.tip.innerHTML = ch.o.tip(peaks[k]);
        const x = ((k + 0.5) / n) * box.width;
        ch.tip.style.left = `${Math.min(Math.max(x, 90), box.width - 90)}px`;
      });
      svg.addEventListener("mouseleave", () => { ch.tip.hidden = true; ch.cols.forEach((c) => c.classList.remove("sel")); });
      svg.addEventListener("click", (e) => { const g = e.target.closest(".col"); if (g) ch.o.pick(peaks[+g.dataset.k]); });
    }
    ch.o = o;
    const t = o.threshold, show = t != null && t > 0;
    ch.bars.forEach((b, k) => b.classList.toggle("hit", show && o.value(peaks[k]) >= t));
    const ty = show ? ch.y(Math.min(t, ch.maxV)) : -100;
    ch.thr.setAttribute("y1", ty); ch.thr.setAttribute("y2", ty);
    ch.lab.setAttribute("y", Math.max(ty - 3, 9));
    ch.thr.style.display = ch.lab.style.display = show ? "" : "none";
    ch.cap.innerHTML = show ? `<i></i>${o.capHit}` : o.capHit;
  }

  function renderPanel() {
    const a = state.area, s = state.stage, st = computeStats();
    const snowy = snowMode();
    setStat("area", st.flooded, (v) => fmt(v, 2), state.landKm2, `${fmt(state.landKm2, 0)} km² of land`);
    setStat("deep", st.deep, (v) => fmt(v, 2), st.flooded, snowy ? "snowed area" : "flooded area");
    if (st.bld == null) { if (!$("s-bld").closest(".stat").classList.contains("na")) setStat("bld", "…"); }
    else setStat("bld", st.bld, (v) => Math.round(v).toLocaleString(), state.bCells.length / 2, `${(state.bCells.length / 2).toLocaleString()} buildings`);
    if (st.people == null) setStat("people", "n/a");
    else setStat("people", st.people, roundPeople, state.peopleTotal, `${roundPeople(state.peopleTotal)} residents`);
    renderExposure();

    const q = stageToQ(s), T = returnPeriod(q), sev = severityOf(T);
    $("rp").innerHTML = q == null ? "<small>No river-flow record for this area</small>"
      : `<strong>${tText(T)}</strong>river flow ≈ ${fmt(q, 0)} m³/s`;

    const badge = $("sev-badge"); badge.className = `badge ${sev.cls}`; badge.textContent = sev.label;
    $("bar-recur").style.width = `${(st.share * 100).toFixed(1)}%`;
    $("bar-new").style.width = st.flooded ? `${(100 - st.share * 100).toFixed(1)}%` : "0%";

    const where = st.flooded > 0
      ? `${Math.round(st.share * 100)}% of the land it floods has been seen under water by satellites since 1984; <strong>${fmt(st.fresh, 2)} km²</strong> would be flooded for the first time on record.`
      : "At this level the water stays within the normal river channel.";

    let title, text;
    if (s <= 0.01) {
      title = "Normal conditions"; text = "Water at its usual level. Raise the slider, pick a scenario, or click a year below to replay its flood.";
      if (a.discharge && a.rating) renderYears(a.discharge.annual_peaks.filter((p) => p.complete), null, 0); else $("years").innerHTML = "";
    }
    else if (a.discharge && a.rating) {
      const peaks = a.discharge.annual_peaks.filter((p) => p.complete);
      const hits = peaks.filter((p) => p.q >= q);
      const years = `${a.discharge.period[0].slice(0, 4)}–${a.discharge.period[1].slice(0, 4)}`;
      if (hits.length) {
        const last = hits.reduce((m, p) => (p.date > m.date ? p : m), hits[0]);
        title = `Yes, in ${hits.length} of ${peaks.length} years`;
        text = `The river reached flows this high in ${hits.length} year${hits.length > 1 ? "s" : ""} of the ${years} record, most recently on ${niceDate(last.date)}. ${where}`;
      } else {
        const top = peaks.reduce((m, p) => (p.q > m.q ? p : m), peaks[0]);
        title = "Not in the river record";
        text = `This needs more water than any year of the ${years} record (highest: ${fmt(top.q, 0)} m³/s on ${niceDate(top.date)}), so it would be unprecedented. ${where}`;
      }
      renderYears(peaks, q, hits.length);
    } else {
      title = st.share > 0.6 ? "Mostly ground that has flooded before" : st.flooded ? "Mostly ground never seen flooded" : "No flooding";
      text = `${where} No river-flow record could be matched to this area, so the scenario cannot be ranked by return period.`;
      peakChart($("years"), null);
    }
    $("verdict-title").textContent = title;
    $("verdict-text").innerHTML = text;
    renderRain();
    renderSnow();
    renderLegend();
  }

  function renderYears(peaks, q, nHits) {
    peakChart($("years"), peaks, {
      aria: "Largest river flow of each year", value: (p) => p.q, threshold: q,
      capHit: q ? `${nHits} year${nHits === 1 ? "" : "s"} reached this flow` : "largest flow each year",
      tip: (p) => `<b>${p.year}: ${fmt(p.q, 0)} m³/s</b>${niceDate(p.date)} · ≈ ${fmt(p.stage_m)} m above normal<small>click to show this flood</small>`,
      pick: (p) => animateTo(p.stage_m),
    });
  }
  const niceDate = (d) => new Date(d + "T00:00:00Z").toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

  function renderLegend() {
    const L = $("legend");
    let html = "";
    if (snowMode()) {
      if (state.mode !== "none") html += `<div class="eyebrow">Fresh snow depth</div><div class="ramp" style="background:linear-gradient(90deg,rgb(200,220,240),rgb(232,240,250),rgb(255,255,255))"></div><div class="ends"><span>2 cm</span><span>75 cm</span><span>1.5 m+</span></div>`;
      if ($("t-aval").checked) html += `<div class="row" style="margin-top:6px"><i class="sw" style="background:rgb(255,120,40)"></i>Avalanche-prone: 30–45° slope, ≥ 30 cm snow</div>`;
      if ($("t-bld").checked && state.buildings) html += `<div class="eyebrow" style="margin-top:10px">Buildings</div><div class="row"><i class="sw" style="background:#e8e4dc"></i>Clear</div><div class="row"><i class="sw" style="background:#5aa8ff"></i>Snowed in (≥ 15 cm)</div>`;
      L.innerHTML = html || "<small>No overlays shown</small>";
      return;
    }
    if (state.mode === "depth") html += `<div class="eyebrow">Water depth</div><div class="ramp" style="background:linear-gradient(90deg,rgb(170,225,255),rgb(90,180,245),rgb(35,110,215),rgb(12,35,120))"></div><div class="ends"><span>0 m</span><span>3 m</span><span>6 m+</span></div>`;
    if (state.mode === "novelty") html += `<div class="eyebrow">Simulated flood</div><div class="row"><i class="sw recur"></i>Flooded before (1984–2021)</div><div class="row"><i class="sw new"></i>Never seen wet: new flooding</div>`;
    if ($("t-hist").checked) html += `<div class="eyebrow" style="margin-top:10px">Water record 1984–2021</div><div class="ramp" style="background:linear-gradient(90deg,rgb(255,236,140),rgb(250,150,80),rgb(200,60,120),rgb(90,30,140))"></div><div class="ends"><span>rarely wet</span><span>always</span></div>`;
    if ($("t-bld").checked && state.buildings) html += `<div class="eyebrow" style="margin-top:10px">Buildings</div><div class="row"><i class="sw" style="background:#e8e4dc"></i>Dry</div><div class="row"><i class="sw" style="background:#f2683c"></i>Water reaches it</div>`;
    L.innerHTML = html || "<small>No overlays shown</small>";
  }

  // ---------------------------------------------------------------- people, facilities, roads
  const roundPeople = (v) => (v < 50 ? Math.round(v).toLocaleString() : v < 1000 ? `≈${Math.round(v / 10) * 10}` : `≈${(Math.round(v / 100) * 100).toLocaleString()}`);
  const FAC_STYLE = {
    hospital: { color: "#ff5d7a", label: "health facilities" }, school: { color: "#ffd166", label: "schools" },
    emergency: { color: "#7bdff2", label: "fire / police stations" }, shelter: { color: "#b8f2a1", label: "shelters / community centres" },
    power: { color: "#f4a261", label: "power substations" }, water: { color: "#9ab8ff", label: "water / sewage works" },
  };
  async function loadExposure(coords) {
    state.facilities = null; state.roadSegs = null; state.facListKey = null;
    setStat("fac", "…"); setStat("road", "…");
    for (const id of ["fac", "roads-wet"]) if (map.getLayer(id)) { map.removeLayer(id); map.removeSource(id); }
    const lons = coords.map((c) => c[0]), lats = coords.map((c) => c[1]), id = state.area.id;
    try {
      const r = await fetch(`/api/facilities?west=${Math.min(...lons)}&south=${Math.min(...lats)}&east=${Math.max(...lons)}&north=${Math.max(...lats)}`);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      const d = await r.json();
      if (!state.area || state.area.id !== id) return;
      state.facilities = d.facilities.map((f) => ({ ...f, cell: cellAt(f.lon, f.lat) })).filter((f) => f.cell);
      const segs = [];
      for (const road of d.roads) for (let k = 1; k < road.coords.length; k++) {
        const a = road.coords[k - 1], b = road.coords[k];
        const cell = cellAt((a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
        if (cell) segs.push({ a, b, i: cell.i, km: haversine(a, b) });
      }
      state.roadSegs = segs; state.roadKm = segs.reduce((t, g) => t + g.km, 0); state.facListKey = null;
      map.addSource("roads-wet", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      map.addLayer({ id: "roads-wet", type: "line", source: "roads-wet", paint: { "line-color": "#ff3b30", "line-width": ["interpolate", ["linear"], ["zoom"], 11, 1.5, 16, 5], "line-opacity": 0.95 } });
      map.addSource("fac", { type: "geojson", data: facGeo() });
      map.addLayer({ id: "fac", type: "circle", source: "fac", paint: {
        "circle-color": ["match", ["get", "kind"], ...Object.entries(FAC_STYLE).flatMap(([k, v]) => [k, v.color]), "#fff"],
        "circle-radius": ["case", ["get", "wet"], 8, 4.5], "circle-stroke-width": ["case", ["get", "wet"], 3, 1],
        "circle-stroke-color": ["case", ["get", "wet"], "#ff3b30", "#0e141c"] } });
      applyVisibility(); renderPanel();
    } catch (err) {
      if (!state.area || state.area.id !== id) return;
      const why = `OpenStreetMap facilities and roads could not be loaded: ${err.message}`;
      statNA("fac", why, () => loadExposure(coords)); statNA("road", why, () => loadExposure(coords));
      $("fac-list").textContent = "";
    }
  }
  function haversine(a, b) {
    const R = 6371, rad = Math.PI / 180, dLat = (b[1] - a[1]) * rad, dLon = (b[0] - a[0]) * rad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * rad) * Math.cos(b[1] * rad) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }
  const facGeo = () => ({ type: "FeatureCollection", features: (state.facilities || []).map((f) => ({ type: "Feature",
    properties: { kind: f.kind, name: f.name || f.type, wet: isWet(f.cell.i) && totalDepth(f.cell.i) > BLD_MIN_DEPTH },
    geometry: { type: "Point", coordinates: [f.lon, f.lat] } })) });
  function renderExposure() {
    if (!state.facilities || !state.roadSegs) { $("fac-list").innerHTML = ""; return; }
    const wetFac = state.facilities.filter((f) => isWet(f.cell.i) && totalDepth(f.cell.i) > BLD_MIN_DEPTH);
    setStat("fac", wetFac.length, (v) => `${Math.round(v)} / ${state.facilities.length}`, state.facilities.length, `${state.facilities.length} places`);
    let km = 0; const feats = [];
    for (const sgm of state.roadSegs) if (isWet(sgm.i) && totalDepth(sgm.i) > BLD_MIN_DEPTH) {
      km += sgm.km; feats.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [sgm.a, sgm.b] } });
    }
    setStat("road", km, (v) => fmt(v, 1), state.roadKm, `${fmt(state.roadKm, 0)} km of road`);
    map.getSource("roads-wet")?.setData({ type: "FeatureCollection", features: feats });
    map.getSource("fac")?.setData(facGeo());
    const key = wetFac.map((f) => `${f.lon},${f.lat}`).join("|") + state.facilities.length + state.hazard;
    if (key === state.facListKey) return;   // unchanged: keep the list (and its focus) while sliders move
    state.facListKey = key;
    if (!wetFac.length) { $("fac-list").innerHTML = state.facilities.length ? (snowMode() ? "No hospitals, schools or emergency services snowed in." : "No hospitals, schools or emergency services reached.") : ""; return; }
    const by = {};
    for (const f of wetFac) (by[f.kind] ||= []).push(f);
    const totals = {}; for (const f of state.facilities) totals[f.kind] = (totals[f.kind] || 0) + 1;
    const box = $("fac-list"); box.innerHTML = "";
    for (const [k, list] of Object.entries(by)) {
      const row = document.createElement("div");
      row.innerHTML = `<i class="fac-dot" style="background:${(FAC_STYLE[k] || {}).color || "#fff"}"></i><strong>${list.length} of ${totals[k]}</strong> ${(FAC_STYLE[k] || { label: k }).label}: `;
      list.slice(0, 4).forEach((f, j) => {
        const b = document.createElement("button"); b.type = "button"; b.className = "fac-item";
        b.textContent = facName(f); b.title = "Show on the map";
        b.onclick = () => showFacility(f);
        if (j) row.append(", ");
        row.append(b);
      });
      if (list.length > 4) row.append(` +${list.length - 4} more`);
      box.append(row);
    }
  }
  const facName = (f) => String(f.name || f.type || f.kind || "unnamed");
  function showFacility(f) {
    if (state.popup) state.popup.remove();
    const d = totalDepth(f.cell.i);
    map.flyTo({ center: [f.lon, f.lat], zoom: Math.max(map.getZoom(), 15.5), duration: 1200 });
    state.popup = new maplibregl.Popup({ maxWidth: "260px" }).setLngLat([f.lon, f.lat])
      .setHTML(`<div class="eyebrow">${escapeHtml((FAC_STYLE[f.kind] || { label: f.kind }).label)}</div><div class="say"><strong>${escapeHtml(facName(f))}</strong><br>${snowMode() ? `About ${fmt(d * 100, 0)} cm of fresh snow here.` : `About ${fmt(d)} m of water here.`}</div>`).addTo(map);
  }

  // ---------------------------------------------------------------- buildings
  async function loadBuildings(coords) {
    state.buildings = null; state.bHand = null; state.bCells = null;
    setStat("bld", "…");
    if (map.getLayer("bld")) { map.removeLayer("bld"); map.removeSource("bld"); }
    const lons = coords.map((c) => c[0]), lats = coords.map((c) => c[1]);
    const q = `west=${Math.min(...lons)}&south=${Math.min(...lats)}&east=${Math.max(...lons)}&north=${Math.max(...lats)}`;
    const areaId = state.area.id;
    try {
      const r = await fetch(`/api/buildings?${q}`);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      const fc = await r.json();
      if (!state.area || state.area.id !== areaId) return;
      const cells = [];
      for (const f of fc.features) {
        const ring = f.geometry.coordinates[0];
        let x = 0, y = 0; for (const p of ring) { x += p[0]; y += p[1]; }
        const cell = cellAt(x / ring.length, y / ring.length);
        // 3×3 window around the footprint (SRTM partly includes rooftops): river uses the lowest
        // cell, rain uses the deepest hollow cell
        let h = UNKNOWN, low = -1, pondCell = -1;
        if (cell) {
          const w = state.area.grid.width, H = state.area.grid.height;
          for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) {
            const rr = cell.r + dr, cc = cell.c + dc;
            if (rr < 0 || rr >= H || cc < 0 || cc >= w) continue;
            const j = rr * w + cc;
            if (low < 0 || state.hand[j] < h) { h = state.hand[j]; low = j; }
            if (state.basin[j] && (pondCell < 0 || state.pond[j] > state.pond[pondCell])) pondCell = j;
          }
        }
        f.properties.hand = h;
        f.properties.r = low >= 0 ? state.river[low] : 0;
        f.properties.e = low >= 0 ? state.elev[low] : -9999;
        f.properties.b = pondCell >= 0 ? state.basin[pondCell] : 0;
        f.properties.p = pondCell >= 0 ? state.pond[pondCell] : 0;
        if (low >= 0) cells.push(low, pondCell >= 0 ? pondCell : low);
      }
      state.buildings = fc; state.bCells = Int32Array.from(cells);
      map.addSource("bld", { type: "geojson", data: fc });
      map.addLayer({ id: "bld", type: "fill-extrusion", source: "bld", minzoom: 12,
        paint: { "fill-extrusion-height": ["get", "h"], "fill-extrusion-opacity": 0.92, "fill-extrusion-color": "#e8e4dc" } });
      applyVisibility(); updateBuildingsPaint(); renderPanel();
    } catch (err) {
      if (!state.area || state.area.id !== areaId) return;
      statNA("bld", `OpenStreetMap buildings could not be loaded: ${err.message}`, () => loadBuildings(coords));
    }
  }
  function updateBuildingsPaint() {
    if (!map.getLayer("bld")) return;
    if (snowMode()) {   // same snow model as snowDepth(), evaluated per building from its ground elevation
      const S = state.snowCm / 100, Z = state.snowline, e = ["get", "e"];
      const band = ["max", 0, ["min", 1, ["/", ["-", e, Z - SNOW_BAND], 2 * SNOW_BAND]]];
      const oro = ["max", 0.3, ["min", 2.5, ["+", 1, ["*", OROGRAPHIC, ["/", ["-", e, state.snowRef], 1000]]]]];
      const depth = ["*", S, ["*", band, oro]];
      map.setPaintProperty("bld", "fill-extrusion-color", state.mode === "none" ? "#e8e4dc" : ["case", [">", depth, BLD_MIN_DEPTH],
        ["interpolate", ["linear"], depth, 0.15, "#9fd0ff", 0.6, "#5aa8ff", 1.5, "#1f6fd1"], "#e8e4dc"]);
      return;
    }
    const s = state.stage;
    const sr = ["at", ["get", "r"], ["literal", Array.from(state.riverStages)]];
    const river = ["case", ["<", ["get", "hand"], sr], ["-", sr, ["get", "hand"]], -1];
    const rain = ["case", [">", ["get", "b"], 0], ["-", ["get", "p"], ["at", ["get", "b"], ["literal", Array.from(state.drawdown, (d) => Math.min(d, 1e6))]]], -1];
    const depth = ["max", river, rain];
    const color = state.mode === "none" ? "#e8e4dc" : ["case", [">", depth, BLD_MIN_DEPTH],
      ["interpolate", ["linear"], depth, 0, "#ffb38a", 1, "#f2683c", 3, "#b3122e"], "#e8e4dc"];
    map.setPaintProperty("bld", "fill-extrusion-color", color);
  }

  // ---------------------------------------------------------------- grid lookup
  function cellAt(lon, lat) {
    const a = state.area; if (!a) return null;
    const m = maplibregl.MercatorCoordinate.fromLngLat([lon, lat]);
    const tl = maplibregl.MercatorCoordinate.fromLngLat(a.grid.corners[0]);
    const br = maplibregl.MercatorCoordinate.fromLngLat(a.grid.corners[2]);
    const c = Math.floor(((m.x - tl.x) / (br.x - tl.x)) * a.grid.width);
    const r = Math.floor(((m.y - tl.y) / (br.y - tl.y)) * a.grid.height);
    if (r < 0 || c < 0 || r >= a.grid.height || c >= a.grid.width) return null;
    return { r, c, i: r * a.grid.width + c };
  }

  // ---------------------------------------------------------------- click: inspect or model new area
  map.on("click", (e) => {
    const { lng, lat } = e.lngLat;
    if (state.popup) state.popup.remove();
    if (!state.area) return loadArea(lng, lat);
    const cell = cellAt(lng, lat);
    if (!cell) {
      const div = document.createElement("div");
      div.innerHTML = `<div class="say">This point is outside the modelled area.</div>`;
      const b = document.createElement("button"); b.className = "go-btn"; b.textContent = "Model this place instead";
      b.onclick = () => loadArea(lng, lat); div.append(b);
      state.popup = new maplibregl.Popup({ maxWidth: "260px" }).setLngLat(e.lngLat).setDOMContent(div).addTo(map);
      return;
    }
    state.popup = new maplibregl.Popup({ maxWidth: "300px" }).setLngLat(e.lngLat).setDOMContent(inspector(cell, lng, lat)).addTo(map);
  });

  function inspector(cell, lon, lat) {
    const node = $("tpl-inspect").content.firstElementChild.cloneNode(true);
    const set = (k, v) => (node.querySelector(`[data-k=${k}]`).innerHTML = v);
    if (snowMode()) return snowInspector(node, cell, lon, lat);
    const h = state.hand[cell.i], o = state.occ[cell.i], s = state.stage;
    set("elev", `${fmt(state.elev[cell.i])} m`);
    set("hand", h >= UNKNOWN ? "outside model" : `${fmt(h * state.fac[cell.i])} m`);
    const rd = rainDepth(cell.i);
    const depth = h < UNKNOWN || rd > 0 ? (isWet(cell.i) ? totalDepth(cell.i) : 0) : null;
    const ownRiver = state.river[cell.i] > 0;
    set("depth", depth == null ? "–" : depth > 0 ? `${fmt(depth)} m` : "dry");
    set("occ", o ? `${o}% of the time` : "never");
    let say;
    if (o >= PERMANENT) say = "This is normally water: a river channel, lake or reservoir.";
    else if (h >= UNKNOWN && !(rd > 0.02)) say = "Water here drains out of the modelled area before reaching a stream, so it is not simulated. Model a place centred here to include it.";
    else if (depth > 0) say = `Under about <strong>${fmt(depth)} m</strong> of water in this scenario${rd > 0.02 && !riverWet(cell.i) ? " (rain ponding in a hollow)" : ""}. ` + (o
      ? `Satellites saw this spot under water ${o}% of the time since 1984, so <strong>it has flooded before</strong>.`
      : `Satellites never saw it under water (1984–2021), so flooding here <strong>would be unprecedented</strong>.`);
    else {
      const q = stageToQ(h), T = returnPeriod(q);
      say = ownRiver ? `Stays dry for now: it drains to a smaller river with its own flow record, which rises ${fmt(stageOf(cell.i))} m in this scenario and would need to rise ${fmt(h)} m. ` : `Stays dry until the main river rises <strong>${fmt(h)} m</strong> above normal (${fmt(h - s)} m more than this scenario)${T && T >= 1.05 ? `, ${tText(T)} flood` : ""}. ` + (o ? `It was seen under water ${o}% of the time since 1984.` : "");
    }
    set("say", say);
    const btn = node.querySelector(".sar-btn"), out = node.querySelector(".sar-out");
    btn.onclick = async () => {
      btn.disabled = true; btn.textContent = "Querying Sentinel-1 archive…";
      try {
        const r = await fetch(`/api/sar/history?lon=${lon}&lat=${lat}`);
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail);
        btn.remove();
        out.innerHTML = sarHtml(d);
      } catch (err) { btn.disabled = false; btn.textContent = "Retry Sentinel-1 radar history"; out.textContent = err.message; }
    };
    return node;
  }

  function sarHtml(d) {
    if (!d.available) return `Google Earth Engine isn't connected, so the radar archive can't be read. In a terminal run <code>python -c "import ee; ee.Authenticate(auth_mode='localhost', force=True)"</code>, click Allow in the browser, then restart Jalchitra (set <code>JALCHITRA_GEE_PROJECT</code> if your Cloud project isn't <code>sar-flood-anomaly-mapping</code>).`;
    if (!d.observations) return "No Sentinel-1 VH observations cover this point.";
    const n = d.anomalies.length;
    let html = `<strong>${n ? `${n} flood-like radar anomal${n > 1 ? "ies" : "y"}` : "No flood-like anomalies"}</strong> in ${d.observations} Sentinel-1 passes (${d.period[0].slice(0, 4)}–${d.period[1].slice(0, 4)}, orbit ${d.geometry.relative_orbit} ${d.geometry.pass.toLowerCase()}). Each pass is scored against the TCEV distribution of the same season in other years.`;
    if (n) html += `<ul>${d.anomalies.slice().reverse().map((a) => `<li>${niceDate(a.date)}: ${a.severity} (score ${a.score.toFixed(3)}, ${a.vh_db} dB)</li>`).join("")}</ul>`;
    return html;
  }

  // ---------------------------------------------------------------- export & report
  function currentDepthCm() {
    const out = new Uint16Array(state.n);
    for (let i = 0; i < state.n; i++) if (isWet(i)) out[i] = Math.min(65535, Math.round(Math.max(totalDepth(i), 0.01) * 100));
    return out;
  }
  function b64(u16) {
    const u8 = new Uint8Array(u16.buffer); let s = "";
    for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    return btoa(s);
  }
  function scenarioMeta() {
    const q = stageToQ(state.stage), T = returnPeriod(q), Tr = state.rain > 0 ? rainT(state.rain) : null;
    return { place: state.place, center: state.area.center.join(","), stage_m: +state.stage.toFixed(2), river_flow_m3s: q == null ? null : Math.round(q),
      river_return_period_yr: T == null || !isFinite(T) ? null : +T.toFixed(1), rain_mm_3day: Math.round(state.rain), rain_return_period_yr: Tr == null || !isFinite(Tr) ? null : +Tr.toFixed(1),
      hazard: state.hazard, snow_cm_3day: snowMode() ? Math.round(state.snowCm) : null, snowline_m: snowMode() ? Math.round(state.snowline) : null,
      generated: new Date().toISOString() };
  }
  async function exportFile(format) {
    if (!state.area) return;
    $("exp-msg").textContent = "Preparing file…";
    try {
      const meta = scenarioMeta();
      const r = await fetch("/api/export", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ area_id: state.area.id, format, depth_cm_u16: b64(currentDepthCm()), meta }) });
      if (!r.ok) throw new Error((await r.json()).detail);
      const blob = await r.blob();
      const name = (r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/)?.[1] || `jalchitra.${format === "geotiff" ? "tif" : "geojson"}`;
      const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = name; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
      $("exp-msg").textContent = `Saved ${name} (${(blob.size / 1024).toFixed(0)} KB). Opens in QGIS / ArcGIS.`;
    } catch (err) { $("exp-msg").textContent = `Export failed: ${err.message}`; }
  }
  $("exp-tif").onclick = () => exportFile("geotiff");
  $("exp-json").onclick = () => exportFile("geojson");
  $("exp-report").onclick = () => {
    if (!state.area) return;
    map.once("render", () => {
      let img = "";
      try { img = map.getCanvas().toDataURL("image/jpeg", 0.85); } catch { /* tainted or unavailable */ }
      openReport(img);
    });
    map.triggerRepaint();
  };
  function openReport(img) {
    const a = state.area, st = computeStats(), m = scenarioMeta();
    const txt = (id) => $(id).innerText.trim();
    const facHtml = escapeHtml($("fac-list").innerText.trim()).replace(/\n/g, "<br>");
    const lab = (k) => escapeHtml($(`l-${k}`).textContent);
    const html = `<!doctype html><html><head><meta charset="utf-8"><title>Jalchitra report: ${escapeHtml(state.place)}</title>
<style>body{font:14px/1.5 system-ui,Segoe UI,sans-serif;color:#111;margin:28px auto;max-width:820px;padding:0 20px}h1{font-size:22px;margin:0}
.sub{color:#555;margin:2px 0 16px}img{width:100%;border-radius:8px;border:1px solid #ccc}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0}
.k{border:1px solid #ddd;border-radius:8px;padding:8px 10px}.k b{display:block;font-size:20px}h2{font-size:15px;margin:18px 0 6px;border-bottom:1px solid #ddd;padding-bottom:4px}
small{color:#666}.fac-dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px}@media print{body{margin:0}}</style></head><body>
<h1><img src="${location.origin}/static/img/logo.svg" alt="" width="34" height="34" style="vertical-align:-8px;margin-right:8px">${snowMode() ? "Snow" : "Flood"} scenario: ${escapeHtml(state.place)}</h1>
<div class="sub">${a.center[1].toFixed(4)}, ${a.center[0].toFixed(4)} · ${a.size_km} km area · generated ${new Date().toLocaleString()}</div>
${img ? `<img src="${img}" alt="3D map of the scenario">` : ""}
<h2>Scenario</h2>
${snowMode() ? `<p><b>${fmt(state.snowCm, 0)} cm</b> of fresh snow in 3 days at ${Math.round(state.snowRef)} m (${snowWord(state.snowCm)} snowfall), snowline at <b>${Math.round(state.snowline)} m</b>. ${escapeHtml(txt("snow-title"))}: ${escapeHtml(txt("snow-text"))}</p>` : ""}<p ${snowMode() ? 'hidden' : ''}>River <b>${fmt(state.stage)} m</b> above normal${m.river_flow_m3s != null ? ` (≈${m.river_flow_m3s.toLocaleString()} m³/s, ${tText(returnPeriod(stageToQ(state.stage)))})` : ""}${state.rain > 0 ? `, plus <b>${fmt(state.rain, 0)} mm</b> of rain in 3 days (${rainWord(state.rain)} storm)` : ""}.</p>
<div class="grid"><div class="k"><b>${fmt(st.flooded, 2)}</b>${lab("area")}</div><div class="k"><b>${st.people == null ? "n/a" : roundPeople(st.people)}</b>${lab("people")}</div>
<div class="k"><b>${st.bld == null ? "n/a" : st.bld.toLocaleString()}</b>${lab("bld")}</div><div class="k"><b>${fmt(st.deep, 2)}</b>${lab("deep")}</div>
<div class="k"><b>${escapeHtml(statText("road"))}</b>${lab("road")}</div><div class="k"><b>${escapeHtml(statText("fac"))}</b>critical places reached</div></div>
${facHtml ? `<div>${facHtml}</div>` : ""}
${snowMode() ? `${$("snow-forecast").hidden ? "" : `<h2>Snow forecast</h2><p><b>${escapeHtml(txt("sfc-title"))}.</b> ${escapeHtml(txt("sfc-text"))}</p>`}`
  : `<h2>Has this happened before?</h2><p><b>${escapeHtml(txt("verdict-title"))}.</b> ${escapeHtml(txt("verdict-text"))}</p>${state.rain > 0 ? `<p>${escapeHtml(txt("rain-hist"))}</p>` : ""}
${$("forecast").hidden ? "" : `<h2>Forecast</h2><p><b>${escapeHtml(txt("fc-title"))}.</b> ${escapeHtml(txt("fc-text"))}</p><p>${escapeHtml(txt("fc-rain"))}</p>`}`}
<h2>Method and limits</h2><div><small>${$("method").innerHTML}</small></div>
<p><small>Data: AWS Terrain Tiles, Esri World Imagery, EC JRC Global Surface Water, Copernicus GloFAS, ECMWF/ERA5 via Open-Meteo, Meta HRSL population, © OpenStreetMap contributors. For exploration only, not for emergency, planning or insurance decisions.</small></p>
<script>setTimeout(()=>print(),400)<\/script></body></html>`;
    const w = window.open("", "_blank");
    if (!w) { $("exp-msg").textContent = "Allow pop-ups for this page to open the report."; return; }
    w.document.write(html); w.document.close();
  }

  // ---------------------------------------------------------------- controls
  $("stage").addEventListener("input", () => { state.playing = false; state.stage = +$("stage").value; update(); });
  $("play").onclick = () => {
    if (state.playing) { state.playing = false; return; }
    const target = +$("stage").value > 0.05 ? +$("stage").value : +$("stage").max / 2;
    state.stage = 0; animateTo(target, 5000);
  };
  function animateTo(target, ms = 1400) {
    const from = state.stage, t0 = performance.now();
    state.playing = true; $("play").textContent = "❚❚";
    const step = (now) => {
      if (!state.playing) { $("play").textContent = "▶"; return; }
      const f = Math.min(1, (now - t0) / ms), e = f < 0.5 ? 2 * f * f : 1 - Math.pow(-2 * f + 2, 2) / 2;
      state.stage = from + (target - from) * e; $("stage").value = state.stage; update();
      if (f < 1) requestAnimationFrame(step); else { state.playing = false; $("play").textContent = "▶"; }
    };
    requestAnimationFrame(step);
  }
  $("rain").addEventListener("input", () => { state.rain = +$("rain").value; update(); });
  for (const r of document.querySelectorAll("input[name=wmode]")) r.addEventListener("change", () => { state.mode = r.value; update(); });
  for (const id of ["t-hist", "t-bld", "t-streams", "t-fac"]) $(id).addEventListener("change", () => { applyVisibility(); renderLegend(); });
  function applyVisibility() {
    const vis = (id, on) => map.getLayer(id) && map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
    vis("hist", $("t-hist").checked); vis("bld", $("t-bld").checked); vis("streams", $("t-streams").checked);
    vis("fac", $("t-fac").checked); vis("roads-wet", $("t-fac").checked);
  }
  for (const b of document.querySelectorAll(".hz-btn")) b.onclick = () => setHazard(b.dataset.hazard);
  $("t-aval").addEventListener("change", () => { drawWater(); renderLegend(); });
  $("snow").addEventListener("input", () => { state.playing = false; state.snowCm = +$("snow").value; update(); });
  $("snowline").addEventListener("input", () => { state.snowline = +$("snowline").value; update(); });
  $("snow-play").onclick = () => {
    if (state.playing) { state.playing = false; return; }   // second click pauses
    const target = state.snowCm > 0.5 ? state.snowCm : +$("snow").max / 2, t0 = performance.now(), ms = 4000;
    state.snowCm = 0; state.playing = true; $("snow-play").textContent = "❚❚";
    const step = (now) => {
      if (!state.playing) { $("snow-play").textContent = "▶"; return; }
      const f = Math.min(1, (now - t0) / ms);
      state.snowCm = target * f; $("snow").value = state.snowCm; update();
      if (f < 1) requestAnimationFrame(step); else { state.playing = false; $("snow-play").textContent = "▶"; }
    };
    requestAnimationFrame(step);
  };
  $("exag").addEventListener("input", () => {
    $("exag-val").textContent = $("exag").value;
    if (map.getTerrain()) map.setTerrain({ source: "dem", exaggeration: +$("exag").value });
  });
  $("collapse").onclick = () => { $("panel").classList.toggle("collapsed"); $("collapse").textContent = $("panel").classList.contains("collapsed") ? "▴" : "▾"; };

  function writeMethod() {
    const a = state.area, c = a.calibration, d = a.discharge;
    $("method").innerHTML = `<ul>
      <li><strong>Terrain and flooding.</strong> Elevation comes from global ~30 m terrain tiles (${a.grid.cell_m} m cells here). Each cell's <em>height above the nearest stream</em> (HAND) is traced along its drainage path. When water rises <em>h</em> metres, every cell less than <em>h</em> above its stream floods to depth <em>h − HAND</em>. This is the terrain-only method behind NOAA's HAND flood maps: it shows where water can reach, not how fast. It ignores levees, drains and culverts.</li>
      <li><strong>Where water has been.</strong> The 1984–2021 record is the EC JRC Global Surface Water occurrence layer from Landsat. ${a.stats.ever_wet_pct}% of this area was ever seen wet and ${a.stats.permanent_water_pct}% is permanent water.</li>
      <li><strong>How big floods have been.</strong> ${d ? `Daily river flow ${d.period[0].slice(0, 4)}–${d.period[1].slice(0, 4)} comes from the Copernicus GloFAS v4 reanalysis, taken at the grid cell ${fmt(d.station.lat, 3)}, ${fmt(d.station.lon, 3)}. Annual peaks are fitted with a Gumbel distribution to give return periods.` : "No GloFAS river-flow record could be matched here."}</li>
      <li><strong>Linking level to flow.</strong> ${c.calibrated ? `Satellite-observed wet ground implies the largest 1984–2021 flood reached about ${fmt(c.stage_m)} m (${c.method}).${a.rating ? ` That level is tied to the largest flow of the period (${fmt(a.rating.q_ref, 0)} m³/s), and other flows follow a Manning rating curve, h ∝ (Q − Q<sub>normal</sub>)<sup>0.6</sup>.` : ""}` : c.reason} Return periods are therefore approximate.</li>
      <li><strong>Radar anomalies (optional).</strong> With Google Earth Engine connected, clicking a spot scores every Sentinel-1 VH pass against that pixel's TCEV distribution, following Ta et al. (2026). This flags past flood-like events directly.</li>
      <li><strong>Limits.</strong> SRTM-era terrain includes some trees and roofs. Rivers wider than the model window, tidal or coastal surge, flash-flood timing and flood defences are not modelled. Use this for exploration, not for emergency or insurance decisions.</li>
      <li><strong>Snow mode.</strong> ERA5 daily snowfall since 1940 gives each winter's largest 3-day fresh-snow total, fitted with a Gumbel distribution that allows for snow-free winters. The snowfall falls above the chosen snowline, with a ±100 m rain/snow mixing band, and increases by 50% per 1,000 m above the record's reference elevation. The default snowline comes from the temperature during this place's ten biggest storms (1 °C level, 6.5 °C/km lapse rate). Slopes of 30–45° with at least 30 cm of fresh snow are marked avalanche-prone. Wind drifting, melt and snowpack layering are not modelled.</li></ul>`;
  }
})();
