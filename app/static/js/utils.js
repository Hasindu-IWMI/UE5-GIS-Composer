/**
 * utils.js — Client-side geographic math (WGS84 ellipsoid)
 * Mirrors app/core/geo.py for instant UI calculations.
 */

const WGS84 = { a: 6378137.0, b: 6356752.3142 };
WGS84.e2 = 1 - (WGS84.b * WGS84.b) / (WGS84.a * WGS84.a);

export function geoConstants(lat) {
  const rl = (lat * Math.PI) / 180;
  const sl = Math.sin(rl), cl = Math.cos(rl);
  const d = Math.sqrt(1 - WGS84.e2 * sl * sl);
  const Rm = (WGS84.a * (1 - WGS84.e2)) / (d * d * d);
  const Rn = WGS84.a / d;
  return {
    mPerDegLat: (Rm * Math.PI) / 180,
    mPerDegLon: (Rn * cl * Math.PI) / 180,
  };
}

export function squareBounds(cLat, cLon, sideM) {
  const g = geoConstants(cLat);
  const halfLat = sideM / 2 / g.mPerDegLat;
  const halfLon = sideM / 2 / g.mPerDegLon;
  return {
    south: cLat - halfLat,
    north: cLat + halfLat,
    west: cLon - halfLon,
    east: cLon + halfLon,
  };
}

export function deg2tile(lat, lon, zoom) {
  const n = Math.pow(2, zoom);
  const x = Math.floor(((lon + 180) / 360) * n);
  const y = Math.floor(
    ((1 - Math.log(Math.tan((lat * Math.PI) / 180) + 1 / Math.cos((lat * Math.PI) / 180)) / Math.PI) / 2) * n
  );
  return { x: Math.max(0, Math.min(n - 1, x)), y: Math.max(0, Math.min(n - 1, y)) };
}

export function estimateTiles(south, north, west, east, zoom) {
  const t0 = deg2tile(north, west, zoom);
  const t1 = deg2tile(south, east, zoom);
  const nx = Math.abs(t1.x - t0.x) + 1;
  const ny = Math.abs(t1.y - t0.y) + 1;
  return { nx, ny, total: nx * ny };
}

export function nativeResM(lat, zoom) {
  return (156543.03 * Math.cos((lat * Math.PI) / 180)) / Math.pow(2, zoom);
}

export function autoZoom(south, north, west, east, targetPx, tileSize, maxZoom, maxTiles = 600) {
  for (let z = 7; z <= maxZoom; z++) {
    const { nx, ny, total } = estimateTiles(south, north, west, east, z);
    const widerPx = Math.max(nx, ny) * tileSize;
    if (widerPx >= targetPx || total >= maxTiles) {
      if (total >= maxTiles && z > 7) return z - 1;
      return z;
    }
  }
  return maxZoom;
}
