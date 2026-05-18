/**
 * api.js — API client for communicating with FastAPI backend.
 * Handles REST endpoints and WebSocket progress streaming.
 */

const API_BASE = '/api';

// ─── REST helpers ─────────────────────────────────────────

async function apiGet(path) {
  const resp = await fetch(`${API_BASE}${path}`);
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || `HTTP ${resp.status}`);
  }
  return resp.json();
}

async function apiPost(path, body) {
  const resp = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || `HTTP ${resp.status}`);
  }
  return resp.json();
}

// ─── Endpoints ────────────────────────────────────────────

export async function getPresets() {
  return apiGet('/presets');
}

export async function getConfig() {
  return apiGet('/config');
}

export async function getJobStatus(jobId) {
  return apiGet(`/job/${jobId}`);
}

export async function fetchDEM({ source, bbox, apiKey }) {
  return apiPost('/dem/fetch', {
    source,
    bbox,
    api_key: apiKey || undefined,
  });
}

export async function processDEM({ inputPath, jobId, bbox, ueSize, normalize, smoothSigma }) {
  return apiPost('/dem/process', {
    input_path: inputPath || undefined,
    job_id: jobId || undefined,
    bbox: bbox || undefined,
    ue_size: ueSize,
    normalize,
    smooth_sigma: smoothSigma,
  });
}

export async function uploadDEM(file) {
  const form = new FormData();
  form.append('file', file);
  const resp = await fetch(`${API_BASE}/dem/upload`, { method: 'POST', body: form });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || `Upload failed: HTTP ${resp.status}`);
  }
  return resp.json();
}

export async function fetchSatellite({ bbox, targetSize, source, mapboxToken, zoomOverride }) {
  return apiPost('/satellite/fetch', {
    bbox,
    target_size: targetSize,
    source,
    mapbox_token: mapboxToken || undefined,
    zoom_override: zoomOverride || undefined,
  });
}

// ─── OSM Extraction ──────────────────────────────────────

export async function extractBuildings({ bbox, defaultHeight, includeGeojson }) {
  return apiPost('/osm/buildings', {
    bbox,
    default_height: defaultHeight || 5.0,
    include_geojson: includeGeojson !== false,
  });
}

export async function extractRoads({ bbox, networkType, roadFilter, simplify }) {
  return apiPost('/osm/roads', {
    bbox,
    network_type: networkType || 'all',
    road_filter: roadFilter || null,
    simplify: simplify !== false,
  });
}

export async function extractRivers({ bbox, waterwayFilter, includeDemAnalysis, minSegmentLengthM }) {
  return apiPost('/osm/rivers', {
    bbox,
    waterway_filter: waterwayFilter || null,
    include_dem_analysis: includeDemAnalysis !== false,
    min_segment_length_m: minSegmentLengthM || 0.0,
  });
}

export async function extractPower({ bbox, infraFilter, includeGeojson }) {
  return apiPost('/osm/power', {
    bbox,
    infra_filter: infraFilter || null,
    include_geojson: includeGeojson || false,
  });
}

export async function exportOSMTiles({ bbox, targetSize, source, zoomOverride }) {
  return apiPost('/osm/tiles', {
    bbox,
    target_size: targetSize,
    source: source || 'voyager_nolabels',
    zoom_override: zoomOverride || null,
  });
}

// ─── NDVI Vegetation ────────────────────────────────────

export async function fetchNDVI({ bbox, targetSize, temporalStart, temporalEnd, cloudMaskMode }) {
  return apiPost('/ndvi/process', {
    bbox,
    target_size: targetSize,
    temporal_start: temporalStart || '2024-06-01',
    temporal_end: temporalEnd || '2024-09-01',
    cloud_mask_mode: cloudMaskMode || 'scl',
  });
}

export async function processNDVIFromUpload({ inputPath, jobId, bbox, targetSize }) {
  return apiPost('/ndvi/from-upload', {
    input_path: inputPath || undefined,
    job_id: jobId || undefined,
    bbox: bbox || undefined,
    target_size: targetSize,
  });
}

export async function uploadSentinel2(file) {
  const form = new FormData();
  form.append('file', file);
  const resp = await fetch(`${API_BASE}/ndvi/upload`, { method: 'POST', body: form });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || `Upload failed: HTTP ${resp.status}`);
  }
  return resp.json();
}

// ─── Bathymetry ─────────────────────────────────────────

export async function mergeBathymetry({ bbox, demPath, demJobId, bathPointsPath, targetSize,
    depthColumn, interpolationMethod, maxDepthM, depthPower, blendWidthM }) {
  return apiPost('/bathymetry/merge', {
    bbox,
    dem_path: demPath || undefined,
    dem_job_id: demJobId || undefined,
    bathymetry_points_path: bathPointsPath || undefined,
    target_size: targetSize,
    depth_column: depthColumn || 'depth',
    interpolation_method: interpolationMethod || 'cubic',
    max_depth_m: maxDepthM || null,
    depth_power: depthPower || 1.5,
    blend_width_m: blendWidthM || 10.0,
    normalize: 'regular',
    smooth_sigma: 0,
  });
}

export async function previewWaterMask({ bbox, targetSize, demPath, demJobId }) {
  return apiPost('/bathymetry/water-preview', {
    bbox,
    target_size: targetSize,
    dem_path: demPath || undefined,
    dem_job_id: demJobId || undefined,
  });
}

export async function uploadBathymetry(file) {
  const form = new FormData();
  form.append('file', file);
  const resp = await fetch(`${API_BASE}/bathymetry/upload`, { method: 'POST', body: form });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(err.detail || `Upload failed: HTTP ${resp.status}`);
  }
  return resp.json();
}

// ─── WebSocket Progress ───────────────────────────────────

export function subscribeProgress(jobId, onUpdate, onComplete, onError) {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(`${protocol}//${window.location.host}/ws/progress/${jobId}`);

  ws.onmessage = (event) => {
    const data = JSON.parse(event.data);
    if (data.ping) return; // keepalive

    if (data.status === 'completed') {
      onUpdate(data);
      if (onComplete) onComplete(data);
      ws.close();
    } else if (data.status === 'failed') {
      if (onError) onError(data.error || data.message);
      ws.close();
    } else {
      onUpdate(data);
    }
  };

  ws.onerror = () => {
    if (onError) onError('WebSocket connection error');
  };

  return ws; // caller can call ws.close() to cancel
}

// ─── Download URL builder ─────────────────────────────────

export function downloadUrl(filename) {
  return `${API_BASE}/download/${encodeURIComponent(filename)}`;
}
