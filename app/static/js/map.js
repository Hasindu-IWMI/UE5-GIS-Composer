/**
 * map.js — Leaflet map initialization, layer management, and AOI drawing.
 */

import { geoConstants, squareBounds } from './utils.js';

let map, aoiRect, centerMarker, tempRect;
let drawStart = null;
let isDrawing = false;

// ─── Tile layers ──────────────────────────────────────────

const layers = {
  osm: L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '© OpenStreetMap', maxZoom: 19,
  }),
  satellite: L.tileLayer(
    'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    { attribution: 'Tiles © Esri', maxZoom: 19 }
  ),
  labels: L.tileLayer(
    'https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}',
    { maxZoom: 19, opacity: 0.85 }
  ),
  hot: L.tileLayer(
    'https://tile-{s}.openstreetmap.fr/hot/{z}/{x}/{y}.png',
    { attribution: 'Tiles © HOT — OSM contributors', maxZoom: 19, subdomains: 'abc' }
  ),
};

let currentMode = 'osm';

// ─── Public API ───────────────────────────────────────────

export function initMap(containerId) {
  map = L.map(containerId, {
    center: [20, 0],
    zoom: 3,
    layers: [layers.osm],
  });

  // Mouse events
  map.on('mousemove', onMouseMove);
  map.on('mousedown', onMouseDown);
  map.on('mousemove', onMouseDrag);
  map.on('mouseup', onMouseUp);
  map.on('zoomend', () => {
    const el = document.getElementById('zoomVal');
    if (el) el.textContent = map.getZoom();
    if (window._onMapZoom) window._onMapZoom();
  });

  return map;
}

export function setLayer(mode) {
  currentMode = mode;
  map.removeLayer(layers.osm);
  map.removeLayer(layers.satellite);
  map.removeLayer(layers.labels);
  map.removeLayer(layers.hot);

  if (mode === 'osm') map.addLayer(layers.osm);
  else if (mode === 'satellite') map.addLayer(layers.satellite);
  else if (mode === 'hybrid') {
    map.addLayer(layers.satellite);
    map.addLayer(layers.labels);
  } else if (mode === 'hot') {
    map.addLayer(layers.hot);
  }

  // Update button states
  document.querySelectorAll('.layer-btn').forEach((b) => {
    b.classList.remove('active', 'sat-active', 'hot-active');
  });
  const btnMap = { osm: 'btnOSM', satellite: 'btnSatellite', hybrid: 'btnHybrid', hot: 'btnHOT' };
  const btn = document.getElementById(btnMap[mode]);
  if (btn) {
    if (mode === 'osm') btn.classList.add('active');
    else if (mode === 'hot') btn.classList.add('hot-active');
    else btn.classList.add('sat-active');
  }
}

export function drawAOI(aoi) {
  if (aoiRect) map.removeLayer(aoiRect);
  if (centerMarker) map.removeLayer(centerMarker);

  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  aoiRect = L.rectangle(
    [[b.south, b.west], [b.north, b.east]],
    { color: '#58a6ff', weight: 2, fillColor: '#58a6ff', fillOpacity: 0.1 }
  ).addTo(map);

  centerMarker = L.circleMarker([aoi.cLat, aoi.cLon], {
    radius: 4, color: '#58a6ff', fillColor: '#fff', fillOpacity: 1, weight: 2,
  }).addTo(map);
}

export function fitToAOI(aoi) {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  map.fitBounds([[b.south, b.west], [b.north, b.east]], { padding: [30, 30] });
}

// ─── Drawing logic ────────────────────────────────────────

let _onDrawComplete = null;
export function onDrawComplete(cb) {
  _onDrawComplete = cb;
}

function onMouseMove(e) {
  const el = document.getElementById('coordDisplay');
  if (el) el.textContent = `${e.latlng.lat.toFixed(5)}°N, ${e.latlng.lng.toFixed(5)}°E`;
}

function onMouseDown(e) {
  if (e.originalEvent.button !== 0) return;
  drawStart = e.latlng;
  isDrawing = true;
  map.dragging.disable();
}

function onMouseDrag(e) {
  if (!isDrawing || !drawStart) return;

  const g = geoConstants((drawStart.lat + e.latlng.lat) / 2);
  const dx = Math.abs(e.latlng.lng - drawStart.lng) * g.mPerDegLon;
  const dy = Math.abs(e.latlng.lat - drawStart.lat) * g.mPerDegLat;
  const side = Math.max(dx, dy);
  const halfLat = side / 2 / g.mPerDegLat;
  const halfLon = side / 2 / g.mPerDegLon;
  const dirLat = e.latlng.lat >= drawStart.lat ? 1 : -1;
  const dirLon = e.latlng.lng >= drawStart.lng ? 1 : -1;
  const cLat = drawStart.lat + dirLat * halfLat;
  const cLon = drawStart.lng + dirLon * halfLon;
  const b = squareBounds(cLat, cLon, side);

  if (tempRect) map.removeLayer(tempRect);
  tempRect = L.rectangle(
    [[b.south, b.west], [b.north, b.east]],
    { color: '#f0a500', weight: 2, fillColor: '#f0a500', fillOpacity: 0.12, dashArray: '4,4' }
  ).addTo(map);
}

function onMouseUp(e) {
  if (!isDrawing) return;
  isDrawing = false;
  map.dragging.enable();
  if (tempRect) {
    map.removeLayer(tempRect);
    tempRect = null;
  }
  if (!drawStart) return;

  const g = geoConstants((drawStart.lat + e.latlng.lat) / 2);
  const dx = Math.abs(e.latlng.lng - drawStart.lng) * g.mPerDegLon;
  const dy = Math.abs(e.latlng.lat - drawStart.lat) * g.mPerDegLat;
  const side = Math.max(dx, dy);

  if (side < 500) {
    drawStart = null;
    return;
  }

  const halfLat = side / 2 / g.mPerDegLat;
  const halfLon = side / 2 / g.mPerDegLon;
  const dirLat = e.latlng.lat >= drawStart.lat ? 1 : -1;
  const dirLon = e.latlng.lng >= drawStart.lng ? 1 : -1;

  const aoi = {
    cLat: drawStart.lat + dirLat * halfLat,
    cLon: drawStart.lng + dirLon * halfLon,
    sideM: side,
  };

  drawStart = null;
  if (_onDrawComplete) _onDrawComplete(aoi);
}
