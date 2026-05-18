/**
 * app.js — Main application controller.
 * Initializes all modules and manages global state.
 */

import { initMap, setLayer, drawAOI, fitToAOI, onDrawComplete } from './map.js';
import { initSidebar, refreshDims, refreshScales, refreshTileInfo, setSatSource,
         getState, showProgress, showResult, updateRealScales, renderReferenceTable,
         getScaleLock, getNativeM, snapToCurrentNative } from './sidebar.js';
import { squareBounds } from './utils.js';
import { fetchDEM, processDEM, fetchSatellite, extractBuildings, extractRoads,
         extractRivers, extractPower,
         exportOSMTiles, fetchNDVI, processNDVIFromUpload, uploadSentinel2,
         mergeBathymetry, previewWaterMask, uploadBathymetry,
         subscribeProgress, downloadUrl } from './api.js';

// ─── Global state ─────────────────────────────────────────

const UE_SIZES = [127, 253, 505, 1009, 2017, 4033, 8129];
const SAT_SIZES = [505, 1009, 2017, 4033, 8129];

let aoi = { cLat: 7.0, cLon: 80.25, sideM: 2016 };

// ─── Refresh all panels ───────────────────────────────────

function refreshAll() {
  document.getElementById('inCLat').value = aoi.cLat.toFixed(6);
  document.getElementById('inCLon').value = aoi.cLon.toFixed(6);
  document.getElementById('inSideKm').value = (aoi.sideM / 1000).toFixed(1);
  drawAOI(aoi);
  refreshDims(aoi);
  refreshScales(aoi);
  refreshTileInfo(aoi);
}

// ─── Map zoom callback ───────────────────────────────────

window._onMapZoom = () => refreshTileInfo(aoi);

// ─── Section collapse/expand ─────────────────────────────

window.toggleSection = function (id) {
  document.querySelector(`[data-section="${id}"]`)?.classList.toggle('collapsed');
};

// ─── AOI inputs ──────────────────────────────────────────

// ─── AOI inputs ──────────────────────────────────────────

window.updateFromInputs = function () {
  aoi.cLat = Number(document.getElementById('inCLat').value) || 7.0;
  aoi.cLon = Number(document.getElementById('inCLon').value) || 80.25;
  let newSideM = (parseFloat(document.getElementById('inSideKm').value) || 30) * 1000;

  // If scale lock is on, snap to nearest native size
  if (getScaleLock()) {
    const nativeM = getNativeM();
    newSideM = nativeM;
    document.getElementById('inSideKm').value = (nativeM / 1000).toFixed(3);
  }

  aoi.sideM = newSideM;
  refreshAll();
  fitToAOI(aoi);
};

// ─── Layer switching ─────────────────────────────────────

window.setLayer = setLayer;

// ─── Satellite source switch ─────────────────────────────

window.setSatSource = function (src) {
  setSatSource(src, () => refreshTileInfo(aoi));
};

// ─── DEM Fetch ───────────────────────────────────────────

window.startDEMFetch = async function () {
  const st = getState();
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const apiKey = document.getElementById('apiKeyInput')?.value || '';

  try {
    showProgress('demProgress', 0, 'Starting DEM fetch...');

    const resp = await fetchDEM({
      source: st.demSource,
      bbox: b,
      apiKey,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('demProgress', data.progress, data.message),
      (data) => {
        showResult('demProgress',
          '<div style="color:#52c41a;font-size:12px">✓ DEM downloaded</div>'
        );
        window._lastFetchJobId = resp.job_id;
      },
      (err) => showResult('demProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('demProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── DEM Process → Heightmap ─────────────────────────────

window.startDEMProcess = async function () {
  const st = getState();
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);

  try {
    showProgress('processProgress', 0, 'Starting processing...');

    const resp = await processDEM({
      jobId: window._lastFetchJobId,
      bbox: b,
      ueSize: st.ueSize,
      normalize: 'regular',
      smoothSigma: 0,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('processProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const hmFile = r.heightmap_path?.split('/').pop();

        let html = '<div style="color:#52c41a;font-size:12px;margin-bottom:4px">✓ Heightmap ready</div>';
        if (hmFile) {
          html += `<a href="${downloadUrl(hmFile)}" class="download-link" download>⬇ ${hmFile}</a>`;
        }
        showResult('processProgress', html);

        // Store job ID for bathymetry merge
        window._lastProcessJobId = resp.job_id;

        // Update bathymetry prereq notice
        const prereq = document.getElementById('bathPrereq');
        if (prereq) {
          prereq.className = 'bath-prereq ready';
          prereq.innerHTML = '<span style="color:#52c41a">✓</span> DEM processed. Ready for bathymetry merge.';
        }

        // Update scales with real elevation data
        if (r.norm_min !== undefined && r.norm_max !== undefined) {
          updateRealScales(aoi, r);
        }
      },
      (err) => showResult('processProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('processProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── Satellite Imagery ───────────────────────────────────

window.startSatelliteFetch = async function () {
  const st = getState();
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const mapboxToken = document.getElementById('mapboxToken')?.value || '';

  try {
    showProgress('satProgress', 0, 'Starting satellite download...');

    const resp = await fetchSatellite({
      bbox: b,
      targetSize: st.satSize,
      source: st.satSource,
      mapboxToken: st.satSource === 'mapbox' ? mapboxToken : undefined,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('satProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const file = r.png_path?.split('/').pop();

        let html = '<div style="color:#52c41a;font-size:12px;margin-bottom:4px">✓ Satellite imagery ready</div>';
        if (file) {
          html += `<a href="${downloadUrl(file)}" class="download-link" download>⬇ ${file}</a>`;
        }
        showResult('satProgress', html);
      },
      (err) => showResult('satProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('satProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── OSM Tile Export (HOT / No-Labels) ───────────────────

window.startOSMTileExport = async function () {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const source = document.querySelector('input[name="osmTileSource"]:checked')?.value || 'dark_nolabels';
  const targetSize = parseInt(document.querySelector('input[name="osmTileSize"]:checked')?.value || '2017');

  try {
    showProgress('osmTileProgress', 0, 'Starting OSM tile export...');

    const resp = await exportOSMTiles({
      bbox: b,
      targetSize,
      source,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('osmTileProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const file = r.png_path?.split('/').pop();
        const zoom = r.zoom || '?';
        const nativeRes = r.native_res_m || '?';

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:4px">
          ✓ OSM tiles exported (zoom ${zoom}, ~${nativeRes}m/px)
        </div>`;
        if (file) {
          html += `<a href="${downloadUrl(file)}" class="download-link" download>⬇ ${file}</a>`;
        }
        showResult('osmTileProgress', html);
      },
      (err) => showResult('osmTileProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('osmTileProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── Building Extraction ─────────────────────────────────

window.startBuildingExtract = async function () {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const defaultHeight = parseFloat(document.getElementById('buildingDefaultHeight')?.value) || 5.0;

  try {
    showProgress('buildingProgress', 0, 'Starting building extraction...');

    const resp = await extractBuildings({
      bbox: b,
      defaultHeight,
      includeGeojson: true,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('buildingProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const csvFile = r.csv_path?.split('/').pop();
        const geojsonFile = r.geojson_path?.split('/').pop();
        const count = r.building_count || 0;
        const stats = r.stats || {};

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:6px">✓ ${count} buildings extracted</div>`;
        if (stats.avg_width_m) {
          html += `<div style="font-size:11px;color:#8b949e;margin-bottom:4px">
            Avg: ${stats.avg_width_m}m × ${stats.avg_length_m}m × ${stats.avg_height_m}m
          </div>`;
        }
        if (csvFile) html += `<a href="${downloadUrl(csvFile)}" class="download-link" download>⬇ ${csvFile}</a> `;
        if (geojsonFile) html += `<a href="${downloadUrl(geojsonFile)}" class="download-link" download>⬇ GeoJSON</a>`;
        showResult('buildingProgress', html);
      },
      (err) => showResult('buildingProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('buildingProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── Road Extraction ─────────────────────────────────────

window.startRoadExtract = async function () {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const netType = document.querySelector('input[name="roadNetType"]:checked')?.value || 'all';

  // Collect road type filters
  const filterChecks = document.querySelectorAll('input[name="roadFilter"]:checked');
  let roadFilter = null;
  if (filterChecks.length > 0 && filterChecks.length < 4) {
    roadFilter = Array.from(filterChecks).map((c) => c.value);
  }

  try {
    showProgress('roadProgress', 0, 'Starting road extraction...');

    const resp = await extractRoads({
      bbox: b,
      networkType: netType,
      roadFilter,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('roadProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const csvFile = r.csv_path?.split('/').pop();
        const roads = r.road_count || 0;
        const points = r.point_count || 0;
        const km = r.total_length_km || 0;

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:6px">
          ✓ ${roads} roads → ${points} spline points
        </div>`;
        html += `<div style="font-size:11px;color:#8b949e;margin-bottom:4px">
          Total: ${km} km of road network
        </div>`;
        if (csvFile) html += `<a href="${downloadUrl(csvFile)}" class="download-link" download>⬇ ${csvFile}</a>`;
        showResult('roadProgress', html);
      },
      (err) => showResult('roadProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('roadProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── River / Waterway Extraction ─────────────────────────

window.startRiverExtract = async function () {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);

  // Collect waterway type filters
  const filterChecks = document.querySelectorAll('input[name="waterwayFilter"]:checked');
  let waterwayFilter = null;
  if (filterChecks.length > 0 && filterChecks.length < 3) {
    waterwayFilter = Array.from(filterChecks).map((c) => c.value);
  }

  const includeDEM = document.getElementById('riverDemAnalysis')?.checked !== false;
  const minLen = parseFloat(document.getElementById('riverMinLength')?.value) || 0;

  try {
    showProgress('riverProgress', 0, 'Starting river extraction...');

    const resp = await extractRivers({
      bbox: b,
      waterwayFilter,
      includeDemAnalysis: includeDEM,
      minSegmentLengthM: minLen,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('riverProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const csvFile = r.csv_path?.split('/').pop();
        const manningFile = r.manning_csv_path?.split('/').pop();
        const rivers = r.river_count || 0;
        const points = r.point_count || 0;
        const km = r.total_length_km || 0;
        const hasDem = r.has_dem_analysis;
        const stats = r.stats || {};

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:6px">
          ✓ ${rivers} waterways → ${points} spline points
        </div>`;
        html += `<div style="font-size:11px;color:#8b949e;margin-bottom:4px">
          Total: ${km} km of waterway network
        </div>`;
        if (stats.avg_width_m) {
          html += `<div style="font-size:10px;color:#6e7681;margin-bottom:2px">
            Avg width: ${stats.avg_width_m} m &nbsp;|&nbsp;
            Avg depth: ${stats.avg_depth_m} m &nbsp;|&nbsp;
            Avg slope: ${stats.avg_slope}
          </div>`;
        }
        html += `<div style="font-size:10px;color:#6e7681;margin-bottom:6px">
          DEM analysis: ${hasDem ? '<span style="color:#52c41a">✓ enabled</span>' : '<span style="color:#d29922">⚠ fallback estimates</span>'}
        </div>`;
        if (csvFile) html += `<a href="${downloadUrl(csvFile)}" class="download-link" download>⬇ ${csvFile}</a><br>`;
        if (manningFile) html += `<a href="${downloadUrl(manningFile)}" class="download-link" download style="margin-top:4px">⬇ ${manningFile}</a>`;
        showResult('riverProgress', html);
      },
      (err) => showResult('riverProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('riverProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── Power Infrastructure Extraction ────────────────────

window.startPowerExtract = async function () {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);

  // Collect infra type filters
  const filterChecks = document.querySelectorAll('input[name="powerFilter"]:checked');
  let infraFilter = null;
  if (filterChecks.length > 0 && filterChecks.length < 3) {
    infraFilter = Array.from(filterChecks).map((c) => c.value);
  }

  try {
    showProgress('powerProgress', 0, 'Starting power infrastructure extraction...');

    const resp = await extractPower({
      bbox: b,
      infraFilter,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('powerProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const csvFile = r.csv_path?.split('/').pop();
        const total = r.total_count || 0;
        const poles = r.pole_count || 0;
        const towers = r.tower_count || 0;
        const subs = r.substation_count || 0;

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:6px">
          ✓ ${total} power features extracted
        </div>`;
        html += `<div style="font-size:11px;color:#8b949e;margin-bottom:4px">
          Poles: ${poles} &nbsp;|&nbsp; Towers: ${towers} &nbsp;|&nbsp; Substations: ${subs}
        </div>`;
        if (csvFile) html += `<a href="${downloadUrl(csvFile)}" class="download-link" download>⬇ ${csvFile}</a>`;
        showResult('powerProgress', html);
      },
      (err) => showResult('powerProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('powerProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── NDVI Vegetation Map (OpenEO) ───────────────────────

window.startNDVIFetch = async function () {
  const st = getState();

  // CRITICAL: For NDVI we need the user's ACTUAL intended bbox, not the Scale Lock snapped one.
  // The user's side length (from input field) is what they want to fetch.
  // The target_size only controls output resolution, NOT the fetch area.
  const actualSideM = parseFloat(document.getElementById('inSideKm').value) * 1000 || aoi.sideM;
  const b = squareBounds(aoi.cLat, aoi.cLon, actualSideM);

  const temporalStart = document.getElementById('ndviStartDate')?.value || '2024-06-01';
  const temporalEnd = document.getElementById('ndviEndDate')?.value || '2024-09-01';
  const cloudMaskMode = document.querySelector('input[name="ndviCloudMask"]:checked')?.value || 'none';

  // Show the user what bbox is actually being sent
  const sideKm = (actualSideM / 1000).toFixed(2);
  showProgress('ndviProgress', 0,
    'Fetching NDVI for ' + sideKm + 'km\u00B2 at (' + aoi.cLat.toFixed(4) + ', ' + aoi.cLon.toFixed(4) + ')...');

  try {
    const resp = await fetchNDVI({
      bbox: b,
      targetSize: st.ueSize,
      temporalStart,
      temporalEnd,
      cloudMaskMode,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('ndviProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const coloredFile = r.colored_path?.split('/').pop();
        const grayFile = r.grayscale_path?.split('/').pop();
        const classFile = r.classid_path?.split('/').pop();
        const stats = r.class_stats || [];
        const ndviStd = r.ndvi_std || 0;
        const uniqueClasses = r.unique_classes || 0;
        const validPct = r.valid_pct || 0;
        const fetchMethod = r.fetch_method || 'unknown';

        let html = '<div style="color:#52c41a;font-size:12px;margin-bottom:6px">' +
          '\u2713 NDVI: ' + (r.ndvi_min || '?') + ' to ' + (r.ndvi_max || '?') +
          ' (\u03C3=' + ndviStd.toFixed(3) + ', ' + uniqueClasses + ' classes, ' +
          validPct.toFixed(0) + '% valid)</div>';

        // Only warn if truly degenerate
        if (uniqueClasses <= 1 && ndviStd < 0.005) {
          html += '<div style="color:#f85149;font-size:11px;margin-bottom:6px;padding:4px 6px;background:#2d1111;border:1px solid #5c2a2a;border-radius:4px">' +
            '\u2717 Flat result. Try: cloud mask=None, wider date range, or verify AOI side length.' +
            '</div>';
        }

        // Land cover breakdown
        const topN = stats.filter(s => s.coverage_pct > 0).sort((a, b) => b.coverage_pct - a.coverage_pct).slice(0, 5);
        if (topN.length > 0) {
          html += '<div style="font-size:11px;color:#8b949e;margin-bottom:6px">';
          topN.forEach(s => {
            html += '<span style="display:inline-block;width:10px;height:10px;background:' + s.color +
              ';border-radius:2px;margin-right:3px;vertical-align:middle"></span>' +
              s.label + ': ' + s.coverage_pct + '% &nbsp;';
          });
          html += '</div>';
        }

        html += '<div style="font-size:10px;color:#6e7681;margin-bottom:4px">' +
          'Area: ' + sideKm + 'km | Res: ' + st.ueSize + '\u00B2 | ' + fetchMethod + '</div>';

        if (coloredFile) html += '<a href="' + downloadUrl(coloredFile) + '" class="download-link" download>\u2B07 Colored Map</a> ';
        if (grayFile) html += '<a href="' + downloadUrl(grayFile) + '" class="download-link" download>\u2B07 Grayscale</a> ';
        if (classFile) html += '<a href="' + downloadUrl(classFile) + '" class="download-link" download>\u2B07 Class ID</a>';
        showResult('ndviProgress', html);
      },
      (err) => showResult('ndviProgress',
        '<div style="color:#f85149;font-size:12px">\u2717 ' + err + '</div>'
      ),
    );
  } catch (err) {
    showResult('ndviProgress',
      '<div style="color:#f85149;font-size:12px">\u2717 ' + err.message + '</div>'
    );
  }
};

// ─── NDVI from uploaded Sentinel-2 file ─────────────────

window.startNDVIFromUpload = async function () {
  const st = getState();
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const fileInput = document.getElementById('sentinel2FileInput');
  if (!fileInput || !fileInput.files[0]) {
    showResult('ndviProgress',
      '<div style="color:#f85149;font-size:12px">✗ No file selected. Upload a Sentinel-2 GeoTIFF.</div>'
    );
    return;
  }

  try {
    showProgress('ndviProgress', 0, 'Uploading Sentinel-2 file...');

    const uploadResp = await uploadSentinel2(fileInput.files[0]);
    showProgress('ndviProgress', 0.1, 'Processing uploaded file...');

    const resp = await processNDVIFromUpload({
      inputPath: uploadResp.path,
      bbox: b,
      targetSize: st.ueSize,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('ndviProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const coloredFile = r.colored_path?.split('/').pop();
        const grayFile = r.grayscale_path?.split('/').pop();
        const classFile = r.classid_path?.split('/').pop();

        let html = '<div style="color:#52c41a;font-size:12px;margin-bottom:4px">✓ NDVI maps ready</div>';
        if (coloredFile) html += '<a href="' + downloadUrl(coloredFile) + '" class="download-link" download>⬇ Colored</a> ';
        if (grayFile) html += '<a href="' + downloadUrl(grayFile) + '" class="download-link" download>⬇ Grayscale</a> ';
        if (classFile) html += '<a href="' + downloadUrl(classFile) + '" class="download-link" download>⬇ Class ID</a>';
        showResult('ndviProgress', html);
      },
      (err) => showResult('ndviProgress',
        '<div style="color:#f85149;font-size:12px">✗ ' + err + '</div>'
      ),
    );
  } catch (err) {
    showResult('ndviProgress',
      '<div style="color:#f85149;font-size:12px">✗ ' + err.message + '</div>'
    );
  }
};

// ─── Bathymetry Mode Toggle ─────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('input[name="bathMode"]').forEach((r) => {
    r.addEventListener('change', () => {
      const showUpload = r.value === 'upload' && r.checked;
      const uploadSection = document.getElementById('bathUploadSection');
      if (uploadSection) uploadSection.style.display = showUpload ? 'block' : 'none';
    });
  });
});

// ─── Water Mask Preview ─────────────────────────────────

window.startWaterPreview = async function () {
  const st = getState();
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);

  try {
    showProgress('bathPreviewProgress', 0, 'Fetching OSM water polygons...');

    const resp = await previewWaterMask({
      bbox: b,
      targetSize: st.ueSize,
      demJobId: window._lastProcessJobId,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('bathPreviewProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const maskFile = r.water_mask_path?.split('/').pop();
        const features = r.water_features || 0;
        const coverage = r.coverage_pct || 0;
        const types = r.type_counts || {};

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:4px">✓ ${features} water features (${coverage}% coverage)</div>`;

        // Type breakdown
        const typeLabels = Object.entries(types);
        if (typeLabels.length > 0) {
          html += '<div style="font-size:11px;color:#8b949e;margin-bottom:4px">';
          typeLabels.forEach(([type, count]) => {
            html += `<span style="color:#79c0ff">${type}</span>: ${count} &nbsp;`;
          });
          html += '</div>';
        }

        if (features === 0) {
          html += '<div style="color:#f0a500;font-size:11px">No water features found in this area.</div>';
        }

        if (maskFile) html += `<a href="${downloadUrl(maskFile)}" class="download-link" download>⬇ ${maskFile}</a>`;
        showResult('bathPreviewProgress', html);
      },
      (err) => showResult('bathPreviewProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('bathPreviewProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── Bathymetry Merge ───────────────────────────────────

window.startBathymetryMerge = async function () {
  const st = getState();
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);

  const mode = document.querySelector('input[name="bathMode"]:checked')?.value || 'synthetic';
  const blendWidth = parseFloat(document.getElementById('bathBlendWidth')?.value) || 10;
  const depthPower = parseFloat(document.getElementById('bathDepthPower')?.value) || 1.5;
  const maxDepthVal = document.getElementById('bathMaxDepth')?.value;
  const maxDepth = maxDepthVal ? parseFloat(maxDepthVal) : null;
  const depthColumn = document.getElementById('bathDepthCol')?.value || 'depth';
  const interpolation = document.getElementById('bathInterp')?.value || 'cubic';

  // Check if DEM was processed
  if (!window._lastProcessJobId) {
    showResult('bathProgress',
      '<div style="color:#f85149;font-size:12px">✗ Process a DEM first before merging bathymetry.</div>'
    );
    return;
  }

  try {
    let bathPointsPath = null;

    // Upload bathymetry points if mode is upload
    if (mode === 'upload') {
      const fileInput = document.getElementById('bathFileInput');
      if (!fileInput || !fileInput.files[0]) {
        showResult('bathProgress',
          '<div style="color:#f85149;font-size:12px">✗ No bathymetry file selected.</div>'
        );
        return;
      }

      showProgress('bathProgress', 0, 'Uploading bathymetry data...');
      const uploadResp = await uploadBathymetry(fileInput.files[0]);
      bathPointsPath = uploadResp.path;
      showProgress('bathProgress', 0.05, 'Upload complete. Starting merge...');
    } else {
      showProgress('bathProgress', 0, 'Starting synthetic bathymetry merge...');
    }

    const resp = await mergeBathymetry({
      bbox: b,
      demJobId: window._lastProcessJobId,
      bathPointsPath,
      targetSize: st.ueSize,
      depthColumn,
      interpolationMethod: interpolation,
      maxDepthM: maxDepth,
      depthPower,
      blendWidthM: blendWidth,
    });

    subscribeProgress(
      resp.job_id,
      (data) => showProgress('bathProgress', data.progress, data.message),
      (data) => {
        const r = data.result || {};
        const hmFile = r.heightmap_path?.split('/').pop();
        const maskFile = r.water_mask_path?.split('/').pop();
        const source = r.bathymetry_source || 'synthetic';
        const waterFeatures = r.water_features || 0;
        const coverage = r.water_coverage_pct || 0;
        const maxD = r.max_depth_m;
        const meanD = r.mean_depth_m;

        let html = `<div style="color:#52c41a;font-size:12px;margin-bottom:6px">✓ Bathymetry merged (${source})</div>`;

        html += '<div style="font-size:11px;color:#8b949e;margin-bottom:6px">';
        html += `Water: ${waterFeatures} features, ${coverage}% coverage`;
        if (maxD != null) html += ` | Max depth: ${maxD}m`;
        if (meanD != null) html += ` | Mean: ${meanD}m`;
        html += '</div>';

        if (hmFile) html += `<a href="${downloadUrl(hmFile)}" class="download-link" download>⬇ ${hmFile}</a> `;
        if (maskFile) html += `<a href="${downloadUrl(maskFile)}" class="download-link" download>⬇ Water Mask</a>`;

        showResult('bathProgress', html);

        // Update prerequisite notice
        const prereq = document.getElementById('bathPrereq');
        if (prereq) {
          prereq.className = 'bath-prereq ready';
          prereq.innerHTML = '<span style="color:#52c41a">✓</span> Bathymetry merged successfully.';
        }
      },
      (err) => showResult('bathProgress',
        `<div style="color:#f85149;font-size:12px">✗ ${err}</div>`
      ),
    );
  } catch (err) {
    showResult('bathProgress',
      `<div style="color:#f85149;font-size:12px">✗ ${err.message}</div>`
    );
  }
};

// ─── Init ─────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  initMap('map');

  // Snap callback: when sidebar requests an AOI size change
  const onSnapAoi = (newSideM) => {
    aoi.sideM = newSideM;
    document.getElementById('inSideKm').value = (newSideM / 1000).toFixed(3);
    refreshAll();
    fitToAOI(aoi);
  };

  initSidebar(UE_SIZES, SAT_SIZES, () => refreshAll(), onSnapAoi);

  onDrawComplete((newAoi) => {
    // If scale lock is on, snap the drawn AOI to nearest native size
    if (getScaleLock()) {
      const nativeM = getNativeM();
      newAoi.sideM = nativeM;
    }
    aoi = newAoi;
    refreshAll();
  });

  // Start with native size for default resolution (2017 → 2.016 km)
  aoi.sideM = 2016;
  document.getElementById('inSideKm').value = '2.016';
  refreshAll();
  fitToAOI(aoi);
});