/**
 * sidebar.js — Sidebar panel rendering, state management, and UE5 Scale Advisor.
 *
 * The Scale Advisor ensures the user picks AOI sizes and UE5 resolutions
 * that produce Scale ≈ 100 in Unreal Engine, preventing actor sizing mismatches.
 */

import { squareBounds, autoZoom, estimateTiles, nativeResM } from './utils.js';

// ─── State ────────────────────────────────────────────────

let state = {
  ueSize: 2017,
  satSize: 2017,
  satSource: 'esri',
  demSource: 'COP30',
  scaleLock: true,
};

let _ueSizes = [];
let _onStateChange = null;
let _currentAoi = null;
let _onSnapAoi = null;

// ─── UE5 Landscape Config Table (mirrors backend) ────────

const UE5_CONFIGS = {
  127:  { quads: 126,  native_m: 126,  native_km: 0.126,
          rec: { sec: '63x63', spc: '1x1', comp: '2x2' }},
  253:  { quads: 252,  native_m: 252,  native_km: 0.252,
          rec: { sec: '63x63', spc: '1x1', comp: '4x4' }},
  505:  { quads: 504,  native_m: 504,  native_km: 0.504,
          rec: { sec: '63x63', spc: '1x1', comp: '8x8' }},
  1009: { quads: 1008, native_m: 1008, native_km: 1.008,
          rec: { sec: '63x63', spc: '2x2', comp: '8x8' }},
  2017: { quads: 2016, native_m: 2016, native_km: 2.016,
          rec: { sec: '63x63', spc: '2x2', comp: '16x16' }},
  4033: { quads: 4032, native_m: 4032, native_km: 4.032,
          rec: { sec: '63x63', spc: '2x2', comp: '32x32' }},
  8129: { quads: 8128, native_m: 8128, native_km: 8.128,
          rec: { sec: '127x127', spc: '2x2', comp: '32x32' }},
};

export function getState() {
  return { ...state };
}

// ─── Scale Advisor Logic ──────────────────────────────────

function calcScaleAdvice(sideM, ueSize) {
  const quads = ueSize - 1;
  const scaleXY = (sideM / quads) * 100.0;
  const deviation = Math.abs(scaleXY - 100.0);
  const nativeM = quads;

  let rating, ratingLabel, ratingColor;
  if (deviation <= 2.0) {
    rating = 'perfect';
    ratingLabel = 'SCALE \u2248 100';
    ratingColor = '#52c41a';
  } else if (deviation <= 15.0) {
    rating = 'acceptable';
    ratingLabel = 'SCALE ' + scaleXY.toFixed(1);
    ratingColor = '#f0a500';
  } else {
    rating = 'mismatch';
    ratingLabel = 'SCALE ' + scaleXY.toFixed(1);
    ratingColor = '#f85149';
  }

  // Find best resolution for this AOI at Scale=100
  let bestRes = 2017, bestDiff = Infinity;
  for (const res of _ueSizes) {
    const diff = Math.abs(sideM - (res - 1));
    if (diff < bestDiff) { bestDiff = diff; bestRes = res; }
  }

  return {
    scaleXY,
    deviation,
    rating,
    ratingLabel,
    ratingColor,
    nativeM,
    nativeKm: nativeM / 1000,
    bestRes,
    bestResNativeKm: (bestRes - 1) / 1000,
  };
}

// ─── Init UI elements ─────────────────────────────────────

export function initSidebar(ueSizes, satSizes, onStateChange, onSnapAoi) {
  _ueSizes = ueSizes;
  _onStateChange = onStateChange;
  _onSnapAoi = onSnapAoi;

  rebuildUESizeButtons(null);

  // Satellite size buttons
  const satContainer = document.getElementById('satSizes');
  if (satContainer) {
    satContainer.innerHTML = '';
    satSizes.forEach((sz) => {
      const btn = document.createElement('div');
      btn.className = 'sat-size-btn' + (sz === state.satSize ? ' active' : '');
      btn.dataset.sz = sz;
      btn.textContent = sz + ' px';
      btn.onclick = () => {
        state.satSize = sz;
        document.querySelectorAll('.sat-size-btn').forEach((b) =>
          b.classList.toggle('active', parseInt(b.dataset.sz) === sz)
        );
        onStateChange();
      };
      satContainer.appendChild(btn);
    });
  }

  // DEM source radios
  document.querySelectorAll('input[name="dem"]').forEach((r) => {
    r.addEventListener('change', () => {
      state.demSource = r.value;
      onStateChange();
    });
  });

  // Scale lock toggle
  const lockBtn = document.getElementById('scaleLockToggle');
  if (lockBtn) {
    lockBtn.addEventListener('click', () => {
      state.scaleLock = !state.scaleLock;
      lockBtn.classList.toggle('active', state.scaleLock);
      lockBtn.querySelector('.lock-label').textContent = state.scaleLock ? 'Scale Lock ON' : 'Scale Lock OFF';
      lockBtn.querySelector('.lock-icon').textContent = state.scaleLock ? '\uD83D\uDD12' : '\uD83D\uDD13';
      if (state.scaleLock && _currentAoi) {
        snapToNative(_currentAoi);
      }
    });
  }

  // Build the reference table
  renderReferenceTable();
}

export function setSatSource(src, onStateChange) {
  state.satSource = src;
  document.getElementById('srcESRI')?.classList.toggle('active', src === 'esri');
  document.getElementById('srcMapbox')?.classList.toggle('active', src === 'mapbox');
  document.getElementById('mapboxField')?.classList.toggle('visible', src === 'mapbox');

  const tag = document.getElementById('satTag');
  if (tag) {
    tag.textContent = src === 'esri' ? 'FREE' : 'PREMIUM';
    tag.className = 'section-tag ' + (src === 'esri' ? 'tag-free' : 'tag-premium');
  }
  if (onStateChange) onStateChange();
}

// ─── Snap AOI to native size ──────────────────────────────

function snapToNative(aoi) {
  const native_m = UE5_CONFIGS[state.ueSize]?.native_m || (state.ueSize - 1);
  if (_onSnapAoi && Math.abs(aoi.sideM - native_m) > 1) {
    _onSnapAoi(native_m);
  }
}

export function snapToCurrentNative() {
  if (_currentAoi) snapToNative(_currentAoi);
}

export function getScaleLock() {
  return state.scaleLock;
}

export function getNativeM() {
  return UE5_CONFIGS[state.ueSize]?.native_m || (state.ueSize - 1);
}

// ─── UE Size Buttons (tier-aware with scale advisor) ──────

function classifySize(sideM, sz) {
  const advice = calcScaleAdvice(sideM, sz);
  const quads = sz - 1;
  const mPerQuad = sideM / quads;

  if (advice.rating === 'mismatch') {
    return {
      tier: 'ue-bad',
      label: advice.scaleXY.toFixed(0),
      tip: 'Scale ' + advice.scaleXY.toFixed(1) + ' \u2014 significant mismatch (need ' + (quads/1000).toFixed(2) + ' km for Scale=100)',
      disabled: true,
    };
  }
  if (advice.rating === 'acceptable') {
    if (mPerQuad > 5.0) {
      return {
        tier: 'ue-bad',
        label: mPerQuad.toFixed(0) + 'm',
        tip: mPerQuad.toFixed(0) + 'm/quad \u2014 too coarse for any gameplay',
        disabled: true,
      };
    }
    return {
      tier: 'ue-warn',
      label: '\u2248' + advice.scaleXY.toFixed(0),
      tip: 'Scale ' + advice.scaleXY.toFixed(1) + ' \u2014 acceptable (native: ' + advice.nativeKm.toFixed(3) + ' km)',
      disabled: false,
    };
  }

  // Perfect scale
  if (mPerQuad > 5.0) {
    return {
      tier: 'ue-bad',
      label: mPerQuad.toFixed(0) + 'm',
      tip: mPerQuad.toFixed(0) + 'm/quad \u2014 too coarse',
      disabled: true,
    };
  }
  if (mPerQuad > 2.0) {
    return {
      tier: 'ue-warn',
      label: mPerQuad.toFixed(1) + 'm',
      tip: 'Scale \u2248 100 \u2713 but ' + mPerQuad.toFixed(1) + 'm/quad \u2014 flight sim / overview only',
      disabled: false,
    };
  }
  if (mPerQuad >= 0.5) {
    return {
      tier: 'ue-ok',
      label: '\u2248100',
      tip: 'Scale ' + advice.scaleXY.toFixed(2) + ' \u2713 \u2014 ' + mPerQuad.toFixed(2) + 'm/quad \u2014 ideal for TPS/FPS',
      disabled: false,
    };
  }
  return {
    tier: 'ue-over',
    label: '\u2248100',
    tip: 'Scale \u2248 100 \u2713 but ' + mPerQuad.toFixed(2) + 'm/quad \u2014 oversampled (30m DEM has no sub-meter detail)',
    disabled: false,
  };
}

function rebuildUESizeButtons(aoi) {
  const ueContainer = document.getElementById('ueSizes');
  if (!ueContainer || _ueSizes.length === 0) return;

  ueContainer.innerHTML = '';
  const sideM = aoi ? aoi.sideM : 30000;

  const currentInfo = classifySize(sideM, state.ueSize);
  if (currentInfo.disabled) {
    const bestSize = _ueSizes.slice().reverse().find((sz) => {
      const info = classifySize(sideM, sz);
      return !info.disabled;
    });
    if (bestSize) state.ueSize = bestSize;
  }

  _ueSizes.forEach((sz) => {
    const info = classifySize(sideM, sz);
    const config = UE5_CONFIGS[sz];

    const btn = document.createElement('div');
    btn.className = 'ue-size-btn ' + info.tier + (sz === state.ueSize ? ' active' : '');
    btn.dataset.sz = sz;
    btn.title = info.tip;
    btn.innerHTML = sz + '<span class="ue-sub">' + info.label + '</span>';

    if (info.disabled) {
      btn.classList.add('disabled');
    } else {
      btn.onclick = () => {
        state.ueSize = sz;
        if (state.scaleLock && aoi) {
          const native_m = config ? config.native_m : (sz - 1);
          if (_onSnapAoi) _onSnapAoi(native_m);
        }
        rebuildUESizeButtons(aoi);
        refreshScales(aoi || _currentAoi);
        renderReferenceTable();
        if (_onStateChange) _onStateChange();
      };
    }
    ueContainer.appendChild(btn);
  });
}

// ─── Refresh panels ───────────────────────────────────────

export function refreshDims(aoi) {
  _currentAoi = aoi;
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const sideKm = (aoi.sideM / 1000).toFixed(2);
  const mPerQuad = aoi.sideM / (state.ueSize - 1);
  const fmt = (v) => v.toFixed(8);

  const el = document.getElementById('dimsBox');
  if (!el) return;

  let spacingClass = 'green';
  if (mPerQuad > 5) spacingClass = 'bad';
  else if (mPerQuad > 2) spacingClass = 'warn';

  el.innerHTML =
    '<div class="dims-row"><span class="k">South</span><span class="v" style="font-size:11px">' + fmt(b.south) + '\u00B0</span></div>' +
    '<div class="dims-row"><span class="k">North</span><span class="v" style="font-size:11px">' + fmt(b.north) + '\u00B0</span></div>' +
    '<div class="dims-row"><span class="k">West</span><span class="v" style="font-size:11px">' + fmt(b.west) + '\u00B0</span></div>' +
    '<div class="dims-row"><span class="k">East</span><span class="v" style="font-size:11px">' + fmt(b.east) + '\u00B0</span></div>' +
    '<div class="dims-divider"></div>' +
    '<div class="dims-row"><span class="k">Side</span><span class="v highlight">' + sideKm + ' km</span></div>' +
    '<div class="dims-row"><span class="k">Area</span><span class="v">' + (sideKm * sideKm).toFixed(1) + ' km\u00B2</span></div>' +
    '<div class="dims-row"><span class="k">Vertex spacing</span><span class="v ' + spacingClass + '">' + mPerQuad.toFixed(2) + ' m</span></div>';

  rebuildUESizeButtons(aoi);
}

export function refreshScales(aoi) {
  if (!aoi) aoi = _currentAoi;
  if (!aoi) return;

  const advice = calcScaleAdvice(aoi.sideM, state.ueSize);
  const config = UE5_CONFIGS[state.ueSize];
  const quads = state.ueSize - 1;
  const mPerQuad = aoi.sideM / quads;

  const estRange = aoi.sideM > 40000 ? 2250 : aoi.sideM > 15000 ? 800 : 300;
  const scaleZ = (estRange / 512) * 100;

  let verdict, verdictClass;
  if (advice.rating === 'perfect') {
    verdict = '\u2713 Scale \u2248 100 \u2014 actors will be correctly sized (' + mPerQuad.toFixed(2) + 'm/quad)';
    verdictClass = 'color:#52c41a';
  } else if (advice.rating === 'acceptable') {
    verdict = '\u26A0 Scale ' + advice.scaleXY.toFixed(1) + ' \u2014 minor deviation. Snap to ' + advice.nativeKm.toFixed(3) + ' km for Scale=100';
    verdictClass = 'color:#f0a500';
  } else {
    verdict = '\u2717 Scale ' + advice.scaleXY.toFixed(1) + ' \u2014 actors will appear incorrectly sized! Use ' + advice.nativeKm.toFixed(3) + ' km or switch to ' + advice.bestRes;
    verdictClass = 'color:#f85149';
  }

  const el = document.getElementById('scalesBox');
  if (!el) return;

  let snapHtml = '';
  if (advice.rating !== 'perfect') {
    snapHtml = '<div class="scale-snap-row">' +
      '<button class="snap-btn" id="snapToNativeBtn">\u21E5 Snap AOI to ' + advice.nativeKm.toFixed(3) + ' km (Scale=100)</button>';
    if (advice.bestRes !== state.ueSize) {
      snapHtml += '<button class="snap-btn snap-btn-alt" id="switchResBtn" data-res="' + advice.bestRes + '">\u21E5 Switch to ' + advice.bestRes + '\u00B2 (native: ' + advice.bestResNativeKm.toFixed(3) + ' km)</button>';
    }
    snapHtml += '</div>';
  }

  const rec = config?.rec || { sec: '63x63', spc: '2x2', comp: '\u2014' };
  const importHtml =
    '<div class="import-settings-card">' +
    '<div class="import-title">UE5 IMPORT SETTINGS</div>' +
    '<div class="import-grid">' +
    '<span class="ik">Section Size</span><span class="iv">' + rec.sec + ' Quads</span>' +
    '<span class="ik">Sections/Component</span><span class="iv">' + rec.spc + '</span>' +
    '<span class="ik">Num Components</span><span class="iv">' + rec.comp + '</span>' +
    '<span class="ik">Overall Resolution</span><span class="iv">' + state.ueSize + '\u00D7' + state.ueSize + '</span>' +
    '</div></div>';

  el.innerHTML =
    '<h3>UE5 Scales (' + state.ueSize + '\u00B2)' +
    '<span class="scale-badge" style="background:' + advice.ratingColor + '20;color:' + advice.ratingColor + ';border-color:' + advice.ratingColor + '">' +
    advice.ratingLabel + '</span></h3>' +
    '<div class="scale-row"><span class="label">Scale X =</span><span class="val" style="color:' + advice.ratingColor + '">' + advice.scaleXY.toFixed(2) + '</span></div>' +
    '<div class="scale-row"><span class="label">Scale Y =</span><span class="val" style="color:' + advice.ratingColor + '">' + advice.scaleXY.toFixed(2) + '</span></div>' +
    '<div class="scale-row"><span class="label">Scale Z \u2248</span><span class="val" style="color:#f0a500">' + scaleZ.toFixed(2) + ' ?</span></div>' +
    '<div style="margin-top:8px;font-size:10px;' + verdictClass + ';line-height:1.5">' + verdict + '</div>' +
    snapHtml +
    importHtml +
    '<div style="margin-top:6px;font-size:10px;color:#6e7681;line-height:1.5">Z estimated \u2014 run "Process DEM" for real value</div>';

  // Wire snap buttons
  const snapBtn = document.getElementById('snapToNativeBtn');
  if (snapBtn) {
    snapBtn.onclick = () => {
      if (_onSnapAoi) _onSnapAoi(config?.native_m || quads);
    };
  }
  const switchBtn = document.getElementById('switchResBtn');
  if (switchBtn) {
    switchBtn.onclick = () => {
      const newRes = parseInt(switchBtn.dataset.res);
      state.ueSize = newRes;
      rebuildUESizeButtons(aoi);
      refreshScales(aoi);
      renderReferenceTable();
      if (_onStateChange) _onStateChange();
    };
  }
}

export function updateRealScales(aoi, demResult) {
  const ueSize = demResult.ue_size || state.ueSize;
  const quads = ueSize - 1;
  const mPerQuad = aoi.sideM / quads;
  const normMin = demResult.norm_min;
  const normMax = demResult.norm_max;
  const elevRange = normMax - normMin;
  const scaleZ = (elevRange / 512) * 100;
  const locationZ = 256 * scaleZ;

  const advice = calcScaleAdvice(aoi.sideM, ueSize);
  const config = UE5_CONFIGS[ueSize];
  const rec = config?.rec || { sec: '63x63', spc: '2x2', comp: '\u2014' };

  let verdict, verdictClass;
  if (advice.rating === 'perfect') {
    verdict = '\u2713 Scale \u2248 100 \u2014 actors correctly sized (' + mPerQuad.toFixed(2) + 'm/quad)';
    verdictClass = 'color:#52c41a';
  } else if (advice.rating === 'acceptable') {
    verdict = '\u26A0 Scale ' + advice.scaleXY.toFixed(1) + ' \u2014 minor deviation from 100';
    verdictClass = 'color:#f0a500';
  } else {
    verdict = '\u2717 Scale ' + advice.scaleXY.toFixed(1) + ' \u2014 actor sizing mismatch!';
    verdictClass = 'color:#f85149';
  }

  let snapHtml = '';
  if (advice.rating !== 'perfect') {
    snapHtml = '<div class="scale-snap-row">' +
      '<button class="snap-btn" id="snapToNativeBtnReal">\u21E5 Snap to ' + advice.nativeKm.toFixed(3) + ' km (Scale=100)</button></div>';
  }

  const el = document.getElementById('scalesBox');
  if (!el) return;

  el.innerHTML =
    '<h3>UE5 Scales (' + ueSize + '\u00B2) <span style="color:#52c41a;font-size:9px;margin-left:4px">FROM DEM</span>' +
    '<span class="scale-badge" style="background:' + advice.ratingColor + '20;color:' + advice.ratingColor + ';border-color:' + advice.ratingColor + '">' +
    advice.ratingLabel + '</span></h3>' +
    '<div class="scale-row"><span class="label">Scale X =</span><span class="val" style="color:' + advice.ratingColor + '">' + advice.scaleXY.toFixed(2) + '</span></div>' +
    '<div class="scale-row"><span class="label">Scale Y =</span><span class="val" style="color:' + advice.ratingColor + '">' + advice.scaleXY.toFixed(2) + '</span></div>' +
    '<div class="scale-row"><span class="label">Scale Z =</span><span class="val">' + scaleZ.toFixed(2) + '</span></div>' +
    '<div style="border-top:1px solid #2d6a4f;margin:6px 0;padding-top:6px">' +
    '<div class="scale-row"><span class="label">Location Z =</span><span class="val">' + locationZ.toFixed(0) + ' cm</span></div></div>' +
    '<div style="margin-top:8px;font-size:10px;' + verdictClass + ';line-height:1.5">' + verdict + '</div>' +
    snapHtml +
    '<div class="import-settings-card">' +
    '<div class="import-title">UE5 IMPORT SETTINGS \u2014 COPY THESE VALUES</div>' +
    '<div class="import-grid">' +
    '<span class="ik">Section Size</span><span class="iv">' + rec.sec + ' Quads</span>' +
    '<span class="ik">Sections/Component</span><span class="iv">' + rec.spc + '</span>' +
    '<span class="ik">Num Components</span><span class="iv">' + rec.comp + '</span>' +
    '<span class="ik">Overall Resolution</span><span class="iv">' + ueSize + '\u00D7' + ueSize + '</span>' +
    '<span class="ik">Scale X</span><span class="iv iv-scale">' + advice.scaleXY.toFixed(2) + '</span>' +
    '<span class="ik">Scale Y</span><span class="iv iv-scale">' + advice.scaleXY.toFixed(2) + '</span>' +
    '<span class="ik">Scale Z</span><span class="iv iv-scale">' + scaleZ.toFixed(2) + '</span>' +
    '<span class="ik">Location Z</span><span class="iv iv-scale">' + locationZ.toFixed(0) + ' cm</span>' +
    '</div></div>' +
    '<div style="margin-top:4px;font-size:10px;color:#8b949e;line-height:1.5">' +
    'Elevation: ' + normMin.toFixed(1) + 'm \u2192 ' + normMax.toFixed(1) + 'm (range: ' + elevRange.toFixed(1) + 'm)</div>';

  const snapBtn = document.getElementById('snapToNativeBtnReal');
  if (snapBtn) {
    snapBtn.onclick = () => {
      if (_onSnapAoi) _onSnapAoi(config?.native_m || quads);
    };
  }
}

export function refreshTileInfo(aoi) {
  const b = squareBounds(aoi.cLat, aoi.cLon, aoi.sideM);
  const tileSize = state.satSource === 'mapbox' ? 512 : 256;
  const maxZoom = state.satSource === 'mapbox' ? 22 : 19;
  const zoom = autoZoom(b.south, b.north, b.west, b.east, state.satSize, tileSize, maxZoom);
  const { nx, ny, total } = estimateTiles(b.south, b.north, b.west, b.east, zoom);
  const nativeM = nativeResM((b.south + b.north) / 2, zoom).toFixed(1);
  const finalResM = (aoi.sideM / state.satSize).toFixed(1);

  const avgKB = tileSize === 512 ? 45 : 15;
  const totalKB = total * avgKB;
  const sizeStr = totalKB > 1024 ? '~' + (totalKB / 1024).toFixed(0) + ' MB' : '~' + totalKB + ' KB';
  const tileClass = total > 600 ? 'bad' : total > 400 ? 'warn' : 'ok';

  const el = document.getElementById('tileInfo');
  if (!el) return;

  el.innerHTML =
    '<div class="tile-row"><span class="k">Zoom</span><span class="v">' + zoom + '</span></div>' +
    '<div class="tile-row"><span class="k">Tiles</span><span class="v"><span class="' + tileClass + '">' + nx + '\u00D7' + ny + ' = ' + total + '</span></span></div>' +
    '<div class="tile-row"><span class="k">Download</span><span class="v">' + sizeStr + '</span></div>' +
    '<div class="tile-info-divider"></div>' +
    '<div class="tile-row"><span class="k">Native</span><span class="v">~' + nativeM + ' m/px</span></div>' +
    '<div class="tile-row"><span class="k">Output</span><span class="v">' + finalResM + ' m/px</span></div>';
}

// ─── Reference Table ──────────────────────────────────────

export function renderReferenceTable() {
  const el = document.getElementById('refTableBody');
  if (!el) return;

  el.innerHTML = '';
  for (const res of _ueSizes) {
    const cfg = UE5_CONFIGS[res];
    if (!cfg) continue;
    const row = document.createElement('tr');
    const isActive = res === state.ueSize;
    row.className = isActive ? 'ref-active' : '';
    row.innerHTML =
      '<td class="ref-res">' + res + '</td>' +
      '<td class="ref-native">' + cfg.native_km.toFixed(3) + '</td>' +
      '<td class="ref-config">' + cfg.rec.sec + ' / ' + cfg.rec.spc + '</td>' +
      '<td class="ref-config">' + cfg.rec.comp + '</td>';
    row.onclick = () => {
      state.ueSize = res;
      if (state.scaleLock && _currentAoi && _onSnapAoi) {
        _onSnapAoi(cfg.native_m);
      }
      rebuildUESizeButtons(_currentAoi);
      refreshScales(_currentAoi);
      renderReferenceTable();
      if (_onStateChange) _onStateChange();
    };
    row.style.cursor = 'pointer';
    el.appendChild(row);
  }
}

// ─── Progress bar ─────────────────────────────────────────

export function showProgress(containerId, pct, message) {
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML =
    '<div style="margin:8px 0">' +
    '<div style="font-size:12px;color:#c9d1d9;margin-bottom:4px">' + message + '</div>' +
    '<div style="background:#21262d;border-radius:4px;overflow:hidden;height:6px">' +
    '<div style="background:#58a6ff;height:100%;width:' + (pct * 100).toFixed(1) + '%;transition:width 0.3s"></div></div>' +
    '<div style="font-size:11px;color:#8b949e;margin-top:2px">' + (pct * 100).toFixed(0) + '%</div></div>';
}

export function showResult(containerId, html) {
  const el = document.getElementById(containerId);
  if (el) el.innerHTML = html;
}
