"""
Satellite imagery download and stitching service.
Downloads map tiles in parallel, stitches, crops to bbox, and exports.
"""

import math
import os
import time
import json
import random
import concurrent.futures
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image

from app.core.constants import ALL_TILE_SOURCES, SATELLITE_SOURCES, MAX_SATELLITE_TILES
from app.core.geo import (
    deg2tile, tile2latlon_nw, tile_pixel_offset,
    auto_zoom_for_size, native_resolution_m,
)


def _download_tile(args):
    """Worker: download a single tile. Returns (grid_x, grid_y, Image|None)."""
    tx, ty, zoom, gx, gy, url_template, headers, tile_size, retries, subdomains = args
    s = random.choice(subdomains) if subdomains else "a"
    url = url_template.format(z=zoom, x=tx, y=ty, s=s, token="")

    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            return gx, gy, Image.open(BytesIO(data)).convert("RGB")
        except Exception:
            if attempt < retries - 1:
                time.sleep(0.3 * (attempt + 1))
    return gx, gy, None


def fetch_satellite_imagery(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    target_size: int = 8129,
    source: str = "esri",
    mapbox_token: str = None,
    zoom_override: int = None,
    workers: int = 12,
    save_geotiff: bool = True,
    output_prefix: str = "satellite",
    progress_callback: Callable = None,
) -> dict:
    """
    Download, stitch, crop tiles into a single image.
    Works with satellite sources AND OSM tile sources (HOT, CartoDB, etc.)

    Returns dict with output file paths and metadata.
    """
    os.makedirs(output_dir, exist_ok=True)

    src = ALL_TILE_SOURCES.get(source)
    if not src:
        raise ValueError(f"Unknown source '{source}'. Options: {list(ALL_TILE_SOURCES.keys())}")

    tile_size = src["tile_size"]
    max_zoom = src["max_zoom"]
    url_template = src["url"]

    if source == "mapbox":
        if not mapbox_token:
            raise ValueError("Mapbox token required for Mapbox satellite source.")
        url_template = url_template.replace("{token}", mapbox_token)

    if progress_callback:
        progress_callback(0.02, f"Preparing {src['name']} download...")

    # Auto-select zoom
    if zoom_override:
        zoom = min(zoom_override, max_zoom)
    else:
        zoom = auto_zoom_for_size(south, north, west, east, target_size, tile_size, max_zoom)

    # Tile range
    x0, y0_s = deg2tile(south, west, zoom)
    x1, y0_n = deg2tile(north, east, zoom)
    tx_min, tx_max = min(x0, x1), max(x0, x1)
    ty_min, ty_max = min(y0_s, y0_n), max(y0_s, y0_n)
    nx = tx_max - tx_min + 1
    ny = ty_max - ty_min + 1
    total_tiles = nx * ny
    canvas_w = nx * tile_size
    canvas_h = ny * tile_size

    approx_res_m = native_resolution_m((south + north) / 2, zoom)

    if progress_callback:
        progress_callback(0.05, f"Zoom {zoom}: {nx}×{ny} = {total_tiles} tiles")

    # Build download tasks
    tasks = []
    for ty in range(ty_min, ty_max + 1):
        for tx in range(tx_min, tx_max + 1):
            gx = tx - tx_min
            gy = ty - ty_min
            tasks.append((tx, ty, zoom, gx, gy, url_template, src["headers"], tile_size, 3, src.get("subdomains", "")))

    # Download in parallel
    canvas = Image.new("RGB", (canvas_w, canvas_h), color=(30, 30, 30))
    done = 0
    failed = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_download_tile, t) for t in tasks]
        for fut in concurrent.futures.as_completed(futures):
            gx, gy, img = fut.result()
            done += 1
            if img is not None:
                canvas.paste(img, (gx * tile_size, gy * tile_size))
            else:
                failed += 1
            if progress_callback:
                pct = 0.05 + 0.70 * (done / total_tiles)
                progress_callback(pct, f"Downloading tiles... {done}/{total_tiles}")

    if progress_callback:
        progress_callback(0.78, "Reprojecting Mercator → Geographic grid...")

    # ─── Reproject from Web Mercator to Geographic (WGS84) ───
    #
    # Output uses VERTEX registration (matching UE5 texture UV convention):
    #   pixel 0     = exactly at north / west edge
    #   pixel N-1   = exactly at south / east edge
    #
    # Source canvas uses AREA registration (tile pixel = area, not point):
    #   canvas pixel (py, px) CENTER is at:
    #     merc_y = nw_merc - (py + 0.5) / canvas_h * (nw_merc - se_merc)
    #     lon    = nw_lon  + (px + 0.5) / canvas_w * (se_lon  - nw_lon)
    #
    # The -0.5 correction ensures we sample at pixel CENTERS.
    # Without it, there's a half-canvas-pixel shift (~5-10m) that
    # creates visible misalignment with the DEM heightmap.

    from app.core.geo import (
        lat_to_mercator_y, geographic_to_canvas_pixel,
        tile2latlon_nw,
    )

    # Compute Mercator bounds of the full stitched canvas (outer edges)
    canvas_nw_lat, canvas_nw_lon = tile2latlon_nw(tx_min, ty_min, zoom)
    canvas_se_lat, canvas_se_lon = tile2latlon_nw(tx_max + 1, ty_max + 1, zoom)
    canvas_nw_merc_y = lat_to_mercator_y(canvas_nw_lat)
    canvas_se_merc_y = lat_to_mercator_y(canvas_se_lat)

    # Convert canvas to numpy array for fast sampling
    canvas_arr = np.array(canvas)  # shape: (canvas_h, canvas_w, 3)

    # Build the output geographic grid (vertex registration for UE5)
    out_lats = np.linspace(north, south, target_size)   # row 0 = north
    out_lons = np.linspace(west, east, target_size)      # col 0 = west

    # Map to canvas pixel coordinates with area-registration correction.
    # Canvas pixel py has its CENTER at:
    #   merc_y = nw_merc - (py + 0.5) / canvas_h * merc_range
    # Solving for py:
    #   py = (nw_merc - merc_y) / merc_range * canvas_h - 0.5
    out_merc_y = np.array([lat_to_mercator_y(lat) for lat in out_lats])
    canvas_rows = (canvas_nw_merc_y - out_merc_y) / (canvas_nw_merc_y - canvas_se_merc_y) * canvas_h - 0.5

    # Same for longitude (linear in Mercator):
    #   px = (lon - nw_lon) / lon_range * canvas_w - 0.5
    canvas_cols = (out_lons - canvas_nw_lon) / (canvas_se_lon - canvas_nw_lon) * canvas_w - 0.5

    # Build 2D coordinate grids
    row_grid, col_grid = np.meshgrid(canvas_rows, canvas_cols, indexing='ij')

    # Clip to valid canvas bounds
    row_grid = np.clip(row_grid, 0, canvas_h - 1)
    col_grid = np.clip(col_grid, 0, canvas_w - 1)

    # Bilinear interpolation for each RGB channel
    from scipy.ndimage import map_coordinates

    reprojected = np.zeros((target_size, target_size, 3), dtype=np.uint8)
    for ch in range(3):
        channel = canvas_arr[:, :, ch].astype(np.float32)
        sampled = map_coordinates(
            channel, [row_grid, col_grid],
            order=1, mode='nearest'
        )
        reprojected[:, :, ch] = np.clip(sampled, 0, 255).astype(np.uint8)

    if progress_callback:
        progress_callback(0.90, "Saving reprojected image...")

    final = Image.fromarray(reprojected)

    # Export PNG
    png_path = Path(output_dir) / f"{output_prefix}_{target_size}x{target_size}.png"
    final.save(str(png_path), "PNG")

    # World file (.pgw)
    lon_range = east - west
    lat_range = north - south
    pixel_lon = lon_range / target_size
    pixel_lat = -lat_range / target_size
    pgw_path = png_path.with_suffix(".pgw")
    with open(pgw_path, "w") as f:
        f.write(f"{pixel_lon:.12f}\n0.000000000000\n0.000000000000\n")
        f.write(f"{pixel_lat:.12f}\n")
        f.write(f"{west + pixel_lon * 0.5:.12f}\n")
        f.write(f"{north + pixel_lat * 0.5:.12f}\n")

    # GeoTIFF (optional)
    geotiff_path = None
    if save_geotiff:
        try:
            import rasterio
            from rasterio.transform import from_bounds

            geotiff_path = str(Path(output_dir) / f"{output_prefix}_{target_size}x{target_size}.tif")
            transform = from_bounds(west, south, east, north, target_size, target_size)
            arr = np.array(final)
            with rasterio.open(
                geotiff_path, "w", driver="GTiff",
                height=target_size, width=target_size, count=3,
                dtype="uint8", crs="EPSG:4326", transform=transform,
                compress="deflate", photometric="RGB",
            ) as dst:
                dst.write(arr[:, :, 0], 1)
                dst.write(arr[:, :, 1], 2)
                dst.write(arr[:, :, 2], 3)
        except ImportError:
            geotiff_path = None

    if progress_callback:
        progress_callback(0.95, "Writing metadata...")

    # Metadata
    meta = {
        "source": src["name"],
        "zoom": zoom,
        "native_res_m_per_px": round(approx_res_m, 2),
        "output_size_px": target_size,
        "tiles_downloaded": total_tiles - failed,
        "tiles_failed": failed,
        "attribution": src["attribution"],
        "bounds": {"south": south, "north": north, "west": west, "east": east},
    }
    meta_path = Path(output_dir) / f"{output_prefix}_metadata.json"
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    return {
        "png_path": str(png_path),
        "pgw_path": str(pgw_path),
        "geotiff_path": geotiff_path,
        "metadata_path": str(meta_path),
        "zoom": zoom,
        "native_res_m": round(approx_res_m, 2),
        "tiles_total": total_tiles,
        "tiles_failed": failed,
        "output_size": target_size,
        "source": src["name"],
        "attribution": src["attribution"],
    }
