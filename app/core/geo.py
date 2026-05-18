"""
Geographic utilities — WGS84 ellipsoid math, OSM tile calculations,
and Mercator projections used by both DEM and satellite services.
"""

import math
from typing import Tuple


# ─── WGS84 Ellipsoid Constants ─────────────────────────────

WGS84_A = 6378137.0        # Semi-major axis (m)
WGS84_B = 6356752.3142     # Semi-minor axis (m)
WGS84_E2 = 1 - (WGS84_B ** 2) / (WGS84_A ** 2)


def geo_constants(lat_deg: float) -> Tuple[float, float]:
    """
    Return (meters_per_deg_lat, meters_per_deg_lon) at the given latitude.
    Uses WGS84 ellipsoid for accuracy.
    """
    lat_r = math.radians(lat_deg)
    sin_lat = math.sin(lat_r)
    cos_lat = math.cos(lat_r)
    denom = math.sqrt(1 - WGS84_E2 * sin_lat ** 2)

    R_meridian = WGS84_A * (1 - WGS84_E2) / (denom ** 3)
    R_prime = WGS84_A / denom

    m_per_deg_lat = R_meridian * math.pi / 180.0
    m_per_deg_lon = R_prime * cos_lat * math.pi / 180.0
    return m_per_deg_lat, m_per_deg_lon


def calc_geo_distances(south: float, north: float, west: float, east: float):
    """
    Calculate real-world dimensions of a bounding box in meters.
    Returns (ns_meters, ew_meters, m_per_deg_lat, m_per_deg_lon).
    """
    mid_lat = (south + north) / 2.0
    m_per_deg_lat, m_per_deg_lon = geo_constants(mid_lat)
    ns_m = abs(north - south) * m_per_deg_lat
    ew_m = abs(east - west) * m_per_deg_lon
    return ns_m, ew_m, m_per_deg_lat, m_per_deg_lon


def square_bounds(center_lat: float, center_lon: float, side_m: float) -> dict:
    """
    Compute a square bounding box centered on (lat, lon) with given side length.
    Returns dict with south, north, west, east.
    """
    m_lat, m_lon = geo_constants(center_lat)
    half_lat = (side_m / 2) / m_lat
    half_lon = (side_m / 2) / m_lon
    return {
        "south": center_lat - half_lat,
        "north": center_lat + half_lat,
        "west": center_lon - half_lon,
        "east": center_lon + half_lon,
    }


# ─── OSM Tile Math (WebMercator) ──────────────────────────

def deg2tile(lat_deg: float, lon_deg: float, zoom: int) -> Tuple[int, int]:
    """Convert WGS84 lat/lon → OSM tile (x, y) at zoom level."""
    lat_r = math.radians(lat_deg)
    n = 2 ** zoom
    x = int((lon_deg + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    x = max(0, min(n - 1, x))
    y = max(0, min(n - 1, y))
    return x, y


def tile2latlon_nw(x: int, y: int, zoom: int) -> Tuple[float, float]:
    """Return the NW corner (lat, lon) of tile (x, y) at zoom."""
    n = 2 ** zoom
    lon = x / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    return lat, lon


def tile_pixel_offset(
    lat: float, lon: float,
    tile_x: int, tile_y: int,
    zoom: int, tile_size: int,
) -> Tuple[int, int]:
    """
    Pixel offset of a lat/lon within a stitched tile grid
    where (tile_x, tile_y) is the top-left tile.
    """
    nw_lat, nw_lon = tile2latlon_nw(tile_x, tile_y, zoom)
    se_lat, se_lon = tile2latlon_nw(tile_x + 1, tile_y + 1, zoom)

    deg_lon_per_tile = se_lon - nw_lon
    merc_nw = math.asinh(math.tan(math.radians(nw_lat)))
    merc_se = math.asinh(math.tan(math.radians(se_lat)))
    merc_per_tile = merc_nw - merc_se

    merc_pt = math.asinh(math.tan(math.radians(lat)))
    px = (lon - nw_lon) / deg_lon_per_tile * tile_size
    py = (merc_nw - merc_pt) / merc_per_tile * tile_size
    return int(round(px)), int(round(py))


def auto_zoom_for_size(
    south: float, north: float, west: float, east: float,
    target_px: int, tile_size: int,
    max_zoom: int = 18, max_tiles: int = 600,
) -> int:
    """
    Select the zoom level that produces approximately target_px pixels
    across the wider dimension without exceeding max_tiles.
    """
    for zoom in range(6, max_zoom + 1):
        x0, y1 = deg2tile(south, west, zoom)
        x1, y0 = deg2tile(north, east, zoom)
        nx = abs(x1 - x0) + 1
        ny = abs(y1 - y0) + 1
        total_tiles = nx * ny
        wider_px = max(nx, ny) * tile_size

        if wider_px >= target_px or total_tiles >= max_tiles:
            if total_tiles >= max_tiles and zoom > 6:
                zoom -= 1
            return zoom
    return max_zoom


def estimate_tiles(south: float, north: float, west: float, east: float, zoom: int):
    """Estimate tile grid dimensions at a given zoom."""
    t0 = deg2tile(north, west, zoom)
    t1 = deg2tile(south, east, zoom)
    nx = abs(t1[0] - t0[0]) + 1
    ny = abs(t1[1] - t0[1]) + 1
    return {"nx": nx, "ny": ny, "total": nx * ny}


def native_resolution_m(lat: float, zoom: int) -> float:
    """Native meters/pixel at given latitude and zoom."""
    return 156543.03 * math.cos(math.radians(lat)) / (2 ** zoom)


# ─── UTM / UE5 Coordinate Helpers ─────────────────────────

# ─── Web Mercator ↔ Geographic Helpers ────────────────────

def lat_to_mercator_y(lat_deg: float) -> float:
    """Convert latitude (degrees) to Web Mercator Y (radians-like)."""
    return math.asinh(math.tan(math.radians(lat_deg)))


def mercator_y_to_lat(merc_y: float) -> float:
    """Convert Web Mercator Y back to latitude (degrees)."""
    return math.degrees(math.atan(math.sinh(merc_y)))


def pixel_to_mercator(
    px: float, py: float,
    canvas_w: int, canvas_h: int,
    nw_lon: float, nw_merc_y: float,
    se_lon: float, se_merc_y: float,
) -> Tuple[float, float]:
    """
    Convert canvas pixel position → (Mercator Y, longitude).
    Canvas origin is top-left (NW).
    """
    lon = nw_lon + (px / canvas_w) * (se_lon - nw_lon)
    merc_y = nw_merc_y - (py / canvas_h) * (nw_merc_y - se_merc_y)
    return merc_y, lon


def geographic_to_canvas_pixel(
    lat: float, lon: float,
    canvas_w: int, canvas_h: int,
    nw_lon: float, nw_merc_y: float,
    se_lon: float, se_merc_y: float,
) -> Tuple[float, float]:
    """
    Convert geographic (lat, lon) → fractional canvas pixel (px, py).
    Uses Mercator projection for Y axis.
    """
    merc_y = lat_to_mercator_y(lat)
    px = (lon - nw_lon) / (se_lon - nw_lon) * canvas_w
    py = (nw_merc_y - merc_y) / (nw_merc_y - se_merc_y) * canvas_h
    return px, py


# ─── UTM EPSG Helpers ─────────────────────────────────────

def auto_utm_epsg(lat: float, lon: float) -> str:
    """
    Determine the correct UTM EPSG code for a given lat/lon.
    Returns string like 'EPSG:32644' (UTM Zone 44N for Sri Lanka).
    """
    zone_number = int((lon + 180) / 6) + 1

    # Handle special zones for Norway/Svalbard
    if 56 <= lat < 64 and 3 <= lon < 12:
        zone_number = 32
    elif 72 <= lat < 84:
        if 0 <= lon < 9:
            zone_number = 31
        elif 9 <= lon < 21:
            zone_number = 33
        elif 21 <= lon < 33:
            zone_number = 35
        elif 33 <= lon < 42:
            zone_number = 37

    if lat >= 0:
        return f"EPSG:326{zone_number:02d}"  # Northern hemisphere
    else:
        return f"EPSG:327{zone_number:02d}"  # Southern hemisphere


def auto_utm_for_bbox(south: float, north: float, west: float, east: float) -> str:
    """Determine UTM EPSG from a bounding box centroid."""
    center_lat = (south + north) / 2
    center_lon = (west + east) / 2
    return auto_utm_epsg(center_lat, center_lon)
