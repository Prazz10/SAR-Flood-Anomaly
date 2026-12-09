// Shared Leaflet map initialization (offline-safe + optional online satellite/positron tiles)

export function createScientificMap(containerId, bounds, options = {}) {
  const map = L.map(containerId, {
    preferCanvas: true,
    zoomControl: true,
    attributionControl: false,
  });

  // Clean offline scientific background grid (always works offline)
  const offlineGrid = L.gridLayer({ tileSize: 256 });
  offlineGrid.createTile = function (coords) {
    const tile = document.createElement("canvas");
    tile.width = 256;
    tile.height = 256;
    const ctx = tile.getContext("2d");
    ctx.fillStyle = "#EAF2FB";
    ctx.fillRect(0, 0, 256, 256);
    ctx.strokeStyle = "#D3E1EF";
    ctx.lineWidth = 1;
    ctx.strokeRect(0, 0, 256, 256);
    ctx.beginPath();
    ctx.moveTo(128, 0);
    ctx.lineTo(128, 256);
    ctx.moveTo(0, 128);
    ctx.lineTo(256, 128);
    ctx.stroke();
    return tile;
  };
  offlineGrid.addTo(map);

  // Optional online basemaps in layer switcher
  const cartoLight = L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
    maxZoom: 19,
  });
  const esriSat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
    maxZoom: 19,
  });

  if (options.showLayerControl !== false) {
    L.control.layers(
      {
        "Offline Scientific Grid": offlineGrid,
        "Carto Light (online)": cartoLight,
        "Esri World Imagery (online)": esriSat,
      },
      null,
      { position: "topright", collapsed: true }
    ).addTo(map);
  }

  L.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);

  if (bounds) {
    map.fitBounds(bounds, { padding: [16, 16] });
  }

  return map;
}

export function drawPixelMarker(map, existingMarker, lat, lon) {
  if (existingMarker) {
    existingMarker.setLatLng([lat, lon]);
    return existingMarker;
  }
  return L.circleMarker([lat, lon], {
    radius: 6,
    color: "#16324F",
    weight: 2,
    fillColor: "#FFFFFF",
    fillOpacity: 0.9,
  }).addTo(map);
}
