/* FloodTwin — 3D flood digital twin front end.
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
  ];
  const UNKNOWN = 655.35;           // HAND sentinel (cells that drain out of the window)
  const PERMANENT = 75;             // % occurrence treated as normal river/lake water
  const RATING_EXP = 0.6;

  const $ = (id) => document.getElementById(id);
  const fmt = (v, d = 1) => (v == null || !isFinite(v) ? "–" : Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }));

  const state = {
    area: null, place: "", stage: 2, mode: "depth",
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
  window.floodTwin = { map, state };   // handy for debugging from the console

  const canvases = {};
  function makeCanvas(id, w, h) {
    const c = canvases[id] || document.createElement("canvas");
    c.width = w; c.height = h; canvases[id] = c;
    return c;
  }

  // ---------------------------------------------------------------- welcome
  for (const p of PRESETS) {
    const b = document.createElement("button");
    b.className = "chip"; b.type = "button";
    b.innerHTML = `${p.name} <small>· ${p.sub}</small>`;
    b.onclick = () => loadArea(p.lon, p.lat, p.name);
    $("presets").append(b);
  }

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
  async function loadArea(lon, lat, name) {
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
      state.place = name || `${Math.abs(lat).toFixed(3)}°${lat >= 0 ? "N" : "S"}, ${Math.abs(lon).toFixed(3)}°${lon >= 0 ? "E" : "W"}`;
      installArea(area);
    } catch (err) {
      $("welcome").hidden = false;
      alertBox(`Could not model this place: ${err.message}`);
    } finally {
      clearInterval(tick); $("loading").hidden = true;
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
    state.drain = decode(area.layers.drainage_u8, Uint8Array);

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
      { pitch: 60, bearing: -18, padding: { top: 70, bottom: 40, left: 40, right: window.innerWidth > 720 ? 400 : 40 }, duration: 2000 });

    loadBuildings(coords);
    loadForecast();
  }

  // ---------------------------------------------------------------- forecast (GloFAS 51-member ensemble)
  async function loadForecast() {
    const a = state.area, box = $("forecast");
    box.hidden = true;
    if (!a.discharge) return;
    const id = a.id;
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
    $("fc-probs").innerHTML = probs.map((x) => `<div class="prob ${x.p >= 0.2 ? "hot" : ""}"><span>${x.p === 0 ? "<2" : Math.round(x.p * 100)}%</span><small>chance of a ${x.label}</small></div>`).join("");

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
    const { hand, occ, n } = state, s = state.stage, mode = state.mode;
    if (mode === "none") return paint("water", () => {});
    paint("water", (px) => {
      for (let i = 0; i < n; i++) {
        const h = hand[i];
        if (h >= s || h >= UNKNOWN) continue;
        if (mode === "depth") px[i] = depthLUT[Math.min(255, (depthAt(i, s) / 6) * 255) | 0];
        else px[i] = occ[i] >= PERMANENT ? C_PERM : occ[i] > 0 ? C_RECUR : C_NEW;
      }
    });
  }
  // `hand` holds the main-river rise at which a cell floods; local depth scales with its stream's share
  function depthAt(i, s) { return state.fac[i] * (s - state.hand[i]) + state.pond[i]; }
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
    const { hand, occ, n } = state, s = state.stage;
    let flooded = 0, recur = 0, deep = 0;
    for (let i = 0; i < n; i++) {
      const h = hand[i];
      if (h >= s || h >= UNKNOWN || occ[i] >= PERMANENT) continue;
      flooded++; if (occ[i] > 0) recur++; if (depthAt(i, s) > 1.5) deep++;
    }
    const km2 = (state.area.grid.cell_m ** 2) / 1e6;
    let bld = null;
    if (state.bHand) { bld = 0; for (const h of state.bHand) if (h < s) bld++; }
    return { flooded: flooded * km2, recur: recur * km2, fresh: (flooded - recur) * km2, deep: deep * km2, share: flooded ? recur / flooded : 0, bld };
  }

  function update() {
    if (!state.area) return;
    const s = state.stage;
    $("stage-num").textContent = fmt(s);
    for (const b of $("scenarios").children) b.classList.toggle("on", Math.abs(+b.dataset.h - s) < 0.03);
    drawWater();
    updateBuildingsPaint();
    updatePanel();
  }

  let panelTimer = null;
  function updatePanel() {   // stats loop over every cell: throttle while dragging
    if (panelTimer) return;
    panelTimer = setTimeout(() => { panelTimer = null; renderPanel(); }, 60);
  }

  function renderPanel() {
    const a = state.area, s = state.stage, st = computeStats();
    $("s-area").textContent = fmt(st.flooded, 2);
    $("s-deep").textContent = fmt(st.deep, 2);
    $("s-bld").textContent = st.bld == null ? "…" : st.bld.toLocaleString();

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
    if (s <= 0.01) { title = "Normal conditions"; text = "Water at its usual level. Raise the slider or pick a scenario to see what floods."; }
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
      renderYears(peaks, q);
    } else {
      title = st.share > 0.6 ? "Mostly ground that has flooded before" : st.flooded ? "Mostly ground never seen flooded" : "No flooding";
      text = `${where} No river-flow record could be matched to this area, so the scenario cannot be ranked by return period.`;
      $("years").innerHTML = "";
    }
    $("verdict-title").textContent = title;
    $("verdict-text").innerHTML = text;
    renderLegend();
  }

  function renderYears(peaks, q) {
    $("years").innerHTML = peaks.map((p) => `<span class="yr ${p.q >= q ? "hit" : ""}" title="${niceDate(p.date)} · ${fmt(p.q, 0)} m³/s · ≈ ${fmt(p.stage_m)} m">${p.year}</span>`).join("");
  }
  const niceDate = (d) => new Date(d + "T00:00:00Z").toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });

  function renderLegend() {
    const L = $("legend");
    let html = "";
    if (state.mode === "depth") html += `<div class="eyebrow">Water depth</div><div class="ramp" style="background:linear-gradient(90deg,rgb(170,225,255),rgb(90,180,245),rgb(35,110,215),rgb(12,35,120))"></div><div class="ends"><span>0 m</span><span>3 m</span><span>6 m+</span></div>`;
    if (state.mode === "novelty") html += `<div class="eyebrow">Simulated flood</div><div class="row"><i class="sw recur"></i>Flooded before (1984–2021)</div><div class="row"><i class="sw new"></i>Never seen wet: new flooding</div>`;
    if ($("t-hist").checked) html += `<div class="eyebrow" style="margin-top:10px">Water record 1984–2021</div><div class="ramp" style="background:linear-gradient(90deg,rgb(255,236,140),rgb(250,150,80),rgb(200,60,120),rgb(90,30,140))"></div><div class="ends"><span>rarely wet</span><span>always</span></div>`;
    if ($("t-bld").checked && state.buildings) html += `<div class="eyebrow" style="margin-top:10px">Buildings</div><div class="row"><i class="sw" style="background:#e8e4dc"></i>Dry</div><div class="row"><i class="sw" style="background:#f2683c"></i>Water reaches it</div>`;
    L.innerHTML = html || "<small>No overlays shown</small>";
  }

  // ---------------------------------------------------------------- buildings
  async function loadBuildings(coords) {
    state.buildings = null; state.bHand = null;
    if (map.getLayer("bld")) { map.removeLayer("bld"); map.removeSource("bld"); }
    const lons = coords.map((c) => c[0]), lats = coords.map((c) => c[1]);
    const q = `west=${Math.min(...lons)}&south=${Math.min(...lats)}&east=${Math.max(...lons)}&north=${Math.max(...lats)}`;
    const areaId = state.area.id;
    try {
      const r = await fetch(`/api/buildings?${q}`);
      if (!r.ok) throw new Error();
      const fc = await r.json();
      if (!state.area || state.area.id !== areaId) return;
      const hands = [];
      for (const f of fc.features) {
        const ring = f.geometry.coordinates[0];
        let x = 0, y = 0; for (const p of ring) { x += p[0]; y += p[1]; }
        const cell = cellAt(x / ring.length, y / ring.length);
        let h = UNKNOWN;
        if (cell) {   // lowest ground in a 3×3 window: SRTM partly includes rooftops
          const w = state.area.grid.width, H = state.area.grid.height;
          for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) {
            const rr = cell.r + dr, cc = cell.c + dc;
            if (rr >= 0 && rr < H && cc >= 0 && cc < w) h = Math.min(h, state.hand[rr * w + cc]);
          }
        }
        f.properties.hand = h;
        if (h < UNKNOWN) hands.push(h);
      }
      state.buildings = fc; state.bHand = Float32Array.from(hands);
      map.addSource("bld", { type: "geojson", data: fc });
      map.addLayer({ id: "bld", type: "fill-extrusion", source: "bld", minzoom: 12,
        paint: { "fill-extrusion-height": ["get", "h"], "fill-extrusion-opacity": 0.92, "fill-extrusion-color": "#e8e4dc" } });
      applyVisibility(); updateBuildingsPaint(); renderPanel();
    } catch {
      $("s-bld").textContent = "n/a";
    }
  }
  function updateBuildingsPaint() {
    if (!map.getLayer("bld")) return;
    const s = state.stage;
    const color = state.mode === "none" ? "#e8e4dc" : ["case", ["<", ["get", "hand"], s],
      ["interpolate", ["linear"], ["-", s, ["get", "hand"]], 0, "#ffb38a", 1, "#f2683c", 3, "#b3122e"], "#e8e4dc"];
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
    const h = state.hand[cell.i], o = state.occ[cell.i], s = state.stage;
    set("elev", `${fmt(state.elev[cell.i])} m`);
    set("hand", h >= UNKNOWN ? "outside model" : `${fmt(h * state.fac[cell.i])} m`);
    const depth = h < UNKNOWN ? (s > h ? depthAt(cell.i, s) : 0) : null;
    set("depth", depth == null ? "–" : depth > 0 ? `${fmt(depth)} m` : "dry");
    set("occ", o ? `${o}% of the time` : "never");
    let say;
    if (o >= PERMANENT) say = "This is normally water: a river channel, lake or reservoir.";
    else if (h >= UNKNOWN) say = "Water here drains out of the modelled area before reaching a stream, so it is not simulated. Model a place centred here to include it.";
    else if (depth > 0) say = `Under about <strong>${fmt(depth)} m</strong> of water in this scenario. ` + (o
      ? `Satellites saw this spot under water ${o}% of the time since 1984, so <strong>it has flooded before</strong>.`
      : `Satellites never saw it under water (1984–2021), so flooding here <strong>would be unprecedented</strong>.`);
    else {
      const q = stageToQ(h), T = returnPeriod(q);
      say = `Stays dry until the main river rises <strong>${fmt(h)} m</strong> above normal (${fmt(h - s)} m more than this scenario)${T && T >= 1.05 ? `, ${tText(T)} flood` : ""}. ` + (o ? `It was seen under water ${o}% of the time since 1984.` : "");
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
    if (!d.available) return `Google Earth Engine isn't connected, so the radar archive can't be read. Run <code>earthengine authenticate</code>, set <code>FLOODTWIN_GEE_PROJECT</code> to your Cloud project, and restart the server.`;
    if (!d.observations) return "No Sentinel-1 VH observations cover this point.";
    const n = d.anomalies.length;
    let html = `<strong>${n ? `${n} flood-like radar anomal${n > 1 ? "ies" : "y"}` : "No flood-like anomalies"}</strong> in ${d.observations} Sentinel-1 passes (${d.period[0].slice(0, 4)}–${d.period[1].slice(0, 4)}, orbit ${d.geometry.relative_orbit} ${d.geometry.pass.toLowerCase()}). Each pass is scored against the TCEV distribution of the same season in other years.`;
    if (n) html += `<ul>${d.anomalies.slice().reverse().map((a) => `<li>${niceDate(a.date)}: ${a.severity} (score ${a.score.toFixed(3)}, ${a.vh_db} dB)</li>`).join("")}</ul>`;
    return html;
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
  for (const r of document.querySelectorAll("input[name=wmode]")) r.addEventListener("change", () => { state.mode = r.value; update(); });
  for (const id of ["t-hist", "t-bld", "t-streams"]) $(id).addEventListener("change", () => { applyVisibility(); renderLegend(); });
  function applyVisibility() {
    const vis = (id, on) => map.getLayer(id) && map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
    vis("hist", $("t-hist").checked); vis("bld", $("t-bld").checked); vis("streams", $("t-streams").checked);
  }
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
      <li><strong>Limits.</strong> SRTM-era terrain includes some trees and roofs. Rivers wider than the model window, tidal or coastal surge, flash-flood timing and flood defences are not modelled. Use this for exploration, not for emergency or insurance decisions.</li></ul>`;
  }
})();
