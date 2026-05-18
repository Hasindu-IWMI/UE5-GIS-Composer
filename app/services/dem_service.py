"""
DEM download and processing service.
Handles OpenTopography API fetching, GeoTIFF loading, clipping, and resampling.
"""

import os
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import requests
import rasterio
from rasterio.transform import from_bounds
from scipy.ndimage import gaussian_filter, zoom as scipy_zoom

from app.core.constants import OT_SOURCES, OT_API_URL


def fetch_dem_from_opentopography(
    dem_type: str,
    south: float, north: float, west: float, east: float,
    api_key: str,
    output_dir: str,
    progress_callback: Callable = None,
) -> dict:
    """
    Download DEM from OpenTopography REST API.

    Returns dict with path to downloaded GeoTIFF and metadata.
    """
    info = OT_SOURCES.get(dem_type)
    if not info:
        raise ValueError(f"Unknown DEM type: {dem_type}. Available: {list(OT_SOURCES.keys())}")

    if progress_callback:
        progress_callback(0.05, f"Requesting {info['name']} from OpenTopography...")

    params = {
        "demtype": info["id"],
        "south": south, "north": north,
        "west": west, "east": east,
        "outputFormat": "GTiff",
        "API_Key": api_key,
    }

    try:
        resp = requests.get(OT_API_URL, params=params, timeout=120, stream=True)
    except requests.exceptions.Timeout:
        raise TimeoutError("OpenTopography request timed out. Try a smaller region.")
    except requests.exceptions.ConnectionError:
        raise ConnectionError("Cannot reach OpenTopography. Check internet.")

    if resp.status_code == 401:
        raise PermissionError("Invalid API key. Get one at: https://portal.opentopography.org/myopentopo")
    elif resp.status_code != 200:
        raise RuntimeError(f"OpenTopography HTTP {resp.status_code}: {resp.text[:200]}")

    ct = resp.headers.get("Content-Type", "")
    if "tiff" not in ct.lower() and "octet" not in ct.lower():
        raise RuntimeError(f"Unexpected response type: {ct}")

    out_path = Path(output_dir) / f"dem_{dem_type}_raw.tif"
    total_bytes = 0
    content_length = int(resp.headers.get("Content-Length", 0))

    with open(out_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)
            total_bytes += len(chunk)
            if progress_callback and content_length > 0:
                pct = 0.05 + 0.55 * (total_bytes / content_length)
                progress_callback(pct, f"Downloading... {total_bytes / 1024 / 1024:.1f} MB")

    if progress_callback:
        progress_callback(0.6, "Download complete")

    return {
        "path": str(out_path),
        "source": dem_type,
        "source_name": info["name"],
        "resolution": info["res"],
        "size_mb": round(total_bytes / 1024 / 1024, 2),
    }


def load_dem(filepath: str) -> tuple[np.ndarray, dict]:
    """
    Load a GeoTIFF DEM.
    Returns (elevation_array, info_dict).
    """
    with rasterio.open(filepath) as src:
        elev = src.read(1).astype(np.float32)
        nodata = src.nodata
        bounds = src.bounds
        crs = src.crs
        res = src.res

    # Clean nodata and extreme values
    if nodata is not None:
        elev[elev == nodata] = np.nan
    elev[elev < -500] = np.nan
    elev[elev > 9000] = np.nan

    info = {
        "shape": list(elev.shape),
        "bounds": {
            "south": bounds.bottom, "north": bounds.top,
            "west": bounds.left, "east": bounds.right,
        },
        "crs": str(crs),
        "resolution_m": [round(r * 111320, 1) for r in res],
        "elevation_min": float(np.nanmin(elev)),
        "elevation_max": float(np.nanmax(elev)),
        "elevation_mean": float(np.nanmean(elev)),
        "nan_pct": round(float(np.isnan(elev).sum() / elev.size * 100), 2),
    }
    return elev, info


def clip_dem(elev: np.ndarray, src_bounds: dict, clip_bounds: dict) -> tuple[np.ndarray, dict]:
    """
    Clip elevation array to a sub-region.
    Returns (clipped_array, actual_bounds) where actual_bounds reflect the
    true geographic extent of the clipped pixels (not the requested bounds).
    """
    h, w = elev.shape
    s, n = src_bounds["south"], src_bounds["north"]
    we, e = src_bounds["west"], src_bounds["east"]
    cs, cn = clip_bounds["south"], clip_bounds["north"]
    cw, ce = clip_bounds["west"], clip_bounds["east"]

    # Use round() instead of int() to minimize clip error
    col_start = max(0, round((cw - we) / (e - we) * w))
    col_end = min(w, round((ce - we) / (e - we) * w))
    row_start = max(0, round((n - cn) / (n - s) * h))
    row_end = min(h, round((n - cs) / (n - s) * h))

    # Compute the ACTUAL geographic bounds of the clipped pixel region
    # (pixel-edge registration: pixel covers from its index to index+1)
    actual_bounds = {
        "west": we + col_start / w * (e - we),
        "east": we + col_end / w * (e - we),
        "north": n - row_start / h * (n - s),
        "south": n - row_end / h * (n - s),
    }

    return elev[row_start:row_end, col_start:col_end], actual_bounds


def resample_dem(elev: np.ndarray, target_size: int) -> np.ndarray:
    """Bicubic resample to target square size."""
    h, w = elev.shape

    # Fill NaN for interpolation
    nan_mask = np.isnan(elev)
    if nan_mask.any():
        filled = elev.copy()
        filled[nan_mask] = np.nanmean(elev)
        elev = filled

    zy = target_size / h
    zx = target_size / w
    resampled = scipy_zoom(elev, (zy, zx), order=3)
    return resampled[:target_size, :target_size]


def resample_dem_to_geographic_grid(
    elev: np.ndarray,
    src_bounds: dict,
    target_bounds: dict,
    target_size: int,
    src_crs: str = "EPSG:4326",
) -> np.ndarray:
    """
    Resample DEM to a precise geographic grid for the target bounding box.

    Output uses VERTEX registration (matching UE5 heightmap convention):
        pixel 0     = exactly at north / west edge
        pixel N-1   = exactly at south / east edge

    Source GeoTIFF uses AREA registration (rasterio convention):
        bounds = outer edges of corner pixels
        pixel i center = bounds_north - (i + 0.5) / height * range

    The -0.5 correction ensures we sample at pixel CENTERS, not edges.
    Without it, there's a half-source-pixel shift (~15m for COP30).

    Handles CRS mismatch: if the source raster is in a projected CRS
    (e.g. UTM), the target WGS84 lat/lon coordinates are transformed
    into the source CRS before pixel interpolation.

    Uses scipy map_coordinates for sub-pixel interpolation (bicubic).
    """
    from scipy.ndimage import map_coordinates

    h, w = elev.shape

    # Fill NaN for interpolation
    nan_mask = np.isnan(elev)
    if nan_mask.any():
        filled = elev.copy()
        filled[nan_mask] = np.nanmean(elev)
        elev = filled

    src_top = src_bounds["north"]
    src_bot = src_bounds["south"]
    src_left = src_bounds["west"]
    src_right = src_bounds["east"]

    tgt_n = target_bounds["north"]
    tgt_s = target_bounds["south"]
    tgt_w = target_bounds["west"]
    tgt_e = target_bounds["east"]

    # Output pixel positions (vertex registration for UE5)
    # Pixel 0 = north/west edge, Pixel N-1 = south/east edge
    out_lats = np.linspace(tgt_n, tgt_s, target_size)
    out_lons = np.linspace(tgt_w, tgt_e, target_size)
    lon_grid, lat_grid = np.meshgrid(out_lons, out_lats)

    # Transform target coordinates into the source raster's CRS
    if src_crs and src_crs != "EPSG:4326":
        from pyproj import Transformer
        transformer = Transformer.from_crs("EPSG:4326", src_crs, always_xy=True)
        x_grid, y_grid = transformer.transform(lon_grid, lat_grid)
    else:
        x_grid, y_grid = lon_grid, lat_grid

    # Map to SOURCE pixel coordinates with area-registration correction.
    # Source pixel i has its CENTER at (i + 0.5) in pixel-index space,
    # so we subtract 0.5 for correct interpolation.
    col_grid = (x_grid - src_left) / (src_right - src_left) * w - 0.5
    row_grid = (src_top - y_grid) / (src_top - src_bot) * h - 0.5

    # Bicubic interpolation
    resampled = map_coordinates(
        elev, [row_grid, col_grid],
        order=3, mode='nearest'
    )

    return resampled


def smooth_dem(elev: np.ndarray, sigma: float = 1.0) -> np.ndarray:
    """Apply Gaussian smoothing."""
    return gaussian_filter(elev, sigma=sigma)


def normalize_elevation(
    elev: np.ndarray, mode: str = "regular"
) -> tuple[np.ndarray, float, float]:
    """
    Normalize elevation to 0-65535 (16-bit).
    Returns (normalized_uint16, mapped_min_m, mapped_max_m).
    """
    elev = np.nan_to_num(elev, nan=0.0)

    if mode == "none":
        elev = np.clip(elev, 0, None)
        if elev.max() > 0:
            normed = (elev / elev.max() * 65535).astype(np.uint16)
        else:
            normed = np.zeros_like(elev, dtype=np.uint16)
        return normed, 0.0, float(elev.max())

    elif mode == "regular":
        emin, emax = elev.min(), elev.max()
        if emax > emin:
            normed = ((elev - emin) / (emax - emin) * 65535).astype(np.uint16)
        else:
            normed = np.full_like(elev, 32768, dtype=np.uint16)
        return normed, float(emin), float(emax)

    elif mode == "smart":
        p_low = np.percentile(elev, 0.5)
        p_high = np.percentile(elev, 99.5)
        std = np.std(elev)
        t_min, t_max = elev.min(), elev.max()
        if t_min >= p_low - std:
            p_low = t_min
        if t_max <= p_high + std:
            p_high = t_max
        if p_high > p_low:
            clipped = np.clip(elev, p_low, p_high)
            normed = ((clipped - p_low) / (p_high - p_low) * 65535).astype(np.uint16)
        else:
            normed = np.full_like(elev, 32768, dtype=np.uint16)
        return normed, float(p_low), float(p_high)

    raise ValueError(f"Unknown normalize mode: {mode}")


def save_processed_geotiff(
    elev: np.ndarray, bounds: dict, output_path: str
):
    """Save processed float32 elevation as a GeoTIFF."""
    h, w = elev.shape
    transform = from_bounds(
        bounds["west"], bounds["south"],
        bounds["east"], bounds["north"],
        w, h,
    )
    with rasterio.open(
        output_path, "w", driver="GTiff",
        height=h, width=w, count=1,
        dtype="float32", crs="EPSG:4326",
        transform=transform, compress="deflate",
    ) as dst:
        dst.write(elev, 1)


def process_dem_pipeline(
    input_path: str,
    output_dir: str,
    ue_size: int = 2017,
    normalize_mode: str = "regular",
    smooth_sigma: float = 0.0,
    clip_bbox: dict = None,
    progress_callback: Callable = None,
) -> dict:
    """
    Full DEM processing pipeline: load → resample to geographic grid → smooth → normalize → export.

    Uses precise geographic-grid resampling so every output pixel (i, j) maps
    to the exact same geographic point as the corresponding satellite texture pixel.
    This ensures pixel-perfect alignment in UE5.

    Returns dict with output file paths and UE5 metadata.
    """
    os.makedirs(output_dir, exist_ok=True)

    if progress_callback:
        progress_callback(0.65, "Loading DEM...")

    elev, dem_info = load_dem(input_path)
    src_bounds = dem_info["bounds"]
    src_crs = dem_info["crs"]
    src_shape = elev.shape

    # Determine the target bounds
    target_bounds = clip_bbox if clip_bbox else src_bounds

    # Resample directly to the target geographic grid (precise alignment)
    if progress_callback:
        progress_callback(0.75, f"Resampling to {ue_size}×{ue_size} (geographic grid)...")

    elev_resized = resample_dem_to_geographic_grid(
        elev, src_bounds, target_bounds, ue_size, src_crs=src_crs
    )

    # Update dem_info bounds to the exact target bounds
    dem_info["bounds"] = target_bounds

    # Smooth
    if smooth_sigma > 0:
        if progress_callback:
            progress_callback(0.82, f"Smoothing (σ={smooth_sigma})...")
        elev_resized = smooth_dem(elev_resized, sigma=smooth_sigma)

    # Normalize
    if progress_callback:
        progress_callback(0.88, "Normalizing to 16-bit...")
    elev_16bit, norm_min, norm_max = normalize_elevation(elev_resized, mode=normalize_mode)

    # Export heightmap PNG
    if progress_callback:
        progress_callback(0.92, "Writing heightmap PNG...")

    from app.core.png_writer import write_png_16bit
    heightmap_path = str(Path(output_dir) / f"heightmap_{ue_size}x{ue_size}.png")
    png_info = write_png_16bit(heightmap_path, elev_16bit)

    # Export processed GeoTIFF
    geotiff_path = str(Path(output_dir) / "elevation_processed.tif")
    save_processed_geotiff(elev_resized, target_bounds, geotiff_path)

    if progress_callback:
        progress_callback(0.98, "Generating metadata...")

    # Compute actual UE5 scales from real elevation data
    from app.core.geo import calc_geo_distances
    from app.services.ue5_service import calc_ue5_scales

    bounds = target_bounds
    ns_m, ew_m, _, _ = calc_geo_distances(
        bounds["south"], bounds["north"],
        bounds["west"], bounds["east"],
    )
    elev_range = norm_max - norm_min
    ue5_scales = calc_ue5_scales(ns_m, ew_m, elev_range, norm_min, norm_max, ue_size)

    return {
        "heightmap_path": heightmap_path,
        "geotiff_path": geotiff_path,
        "heightmap_size": png_info,
        "dem_info": dem_info,
        "src_shape": list(src_shape),
        "ue_size": ue_size,
        "norm_min": norm_min,
        "norm_max": norm_max,
        "norm_mode": normalize_mode,
        "ue5_scales": ue5_scales,
    }
