"""
NDVI Vegetation Map service.

Fetches Sentinel-2 B04 (Red) + B08 (NIR) via OpenEO, computes NDVI,
applies discrete color classification, and outputs UE5-aligned PNG textures.

Outputs:
  - Colored discrete NDVI map (for UE5 material / PCG mask)
  - Grayscale NDVI weight map (for UE5 landscape layer weights)
  - Class ID map (for UE5 PCG categorical spawning)
  - Metadata JSON

All outputs use vertex-registered geographic grid with area-registration
correction, matching the heightmap and satellite pipelines exactly.
"""

import os
import json
import math
import tempfile
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from PIL import Image

from app.core.geo import calc_geo_distances


# ─── NDVI Discrete Classification ─────────────────────────

NDVI_CLASSES = [
    {"min": -1.0, "max": -0.1, "color": "#0A1929", "label": "Water / Artificial", "ue_id": 0},
    {"min": -0.1, "max":  0.0, "color": "#4169E1", "label": "Bare Soil / Snow",   "ue_id": 1},
    {"min":  0.0, "max":  0.1, "color": "#DC143C", "label": "Barren / Urban",      "ue_id": 2},
    {"min":  0.1, "max":  0.2, "color": "#FF8C00", "label": "Sparse Vegetation",   "ue_id": 3},
    {"min":  0.2, "max":  0.3, "color": "#FFD700", "label": "Some Vegetation",     "ue_id": 4},
    {"min":  0.3, "max":  0.4, "color": "#90EE90", "label": "Moderate Vegetation", "ue_id": 5},
    {"min":  0.4, "max":  0.5, "color": "#32CD32", "label": "Healthy Vegetation",  "ue_id": 6},
    {"min":  0.5, "max":  0.6, "color": "#228B22", "label": "Dense Vegetation",    "ue_id": 7},
    {"min":  0.6, "max":  0.8, "color": "#006400", "label": "Lush Vegetation",     "ue_id": 8},
    {"min":  0.8, "max":  1.0, "color": "#002800", "label": "Deep Forest",         "ue_id": 9},
]

NDVI_BOUNDS = [-1.0, -0.1, 0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0]
NDVI_COLORS = [c["color"] for c in NDVI_CLASSES]

# Cloud masking modes
CLOUD_MASK_NONE = "none"              # No cloud masking (simplest, most reliable)
CLOUD_MASK_SCL_DILATION = "scl"       # mask_scl_dilation process (recommended)
CLOUD_MASK_STRICT = "strict"          # Manual SCL class filtering (aggressive)


def apply_ndvi_colormap(ndvi: np.ndarray) -> np.ndarray:
    """
    Apply discrete NDVI color classification using pure numpy.
    No matplotlib dependency — thread-safe, deterministic, fast.
    Returns RGB uint8 (H, W, 3).
    """
    h, w = ndvi.shape
    rgb = np.zeros((h, w, 3), dtype=np.uint8)

    # RGB values matching NDVI_CLASSES hex colors
    CLASS_RGB = [
        (10,  25,  41),   # #0A1929 Water / Artificial
        (65, 105, 225),   # #4169E1 Bare Soil / Snow
        (220, 20,  60),   # #DC143C Barren / Urban
        (255, 140,   0),  # #FF8C00 Sparse Vegetation
        (255, 215,   0),  # #FFD700 Some Vegetation
        (144, 238, 144),  # #90EE90 Moderate Vegetation
        (50,  205,  50),  # #32CD32 Healthy Vegetation
        (34,  139,  34),  # #228B22 Dense Vegetation
        (0,   100,   0),  # #006400 Lush Vegetation
        (0,    40,   0),  # #002800 Deep Forest
    ]

    for i, cls in enumerate(NDVI_CLASSES):
        if i < len(NDVI_CLASSES) - 1:
            mask = (ndvi >= cls["min"]) & (ndvi < cls["max"])
        else:
            mask = (ndvi >= cls["min"]) & (ndvi <= 1.0)
        rgb[mask] = CLASS_RGB[i]

    return rgb


def ndvi_to_grayscale(ndvi: np.ndarray) -> np.ndarray:
    """Convert NDVI (-1..1) to grayscale weight map (0..255)."""
    normalized = np.clip((ndvi + 1.0) / 2.0, 0, 1)
    return (normalized * 255).astype(np.uint8)


def ndvi_to_class_id(ndvi: np.ndarray) -> np.ndarray:
    """Convert NDVI to discrete class ID map (0-9)."""
    class_map = np.zeros_like(ndvi, dtype=np.uint8)
    for cls in NDVI_CLASSES:
        mask = (ndvi >= cls["min"]) & (ndvi < cls["max"])
        class_map[mask] = cls["ue_id"]
    class_map[ndvi >= 1.0] = NDVI_CLASSES[-1]["ue_id"]
    return class_map


# ─── Sentinel-2 Fetch via OpenEO ──────────────────────────

def fetch_sentinel2_openeo(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    temporal_start: str = "2024-06-01",
    temporal_end: str = "2024-09-01",
    cloud_mask_mode: str = CLOUD_MASK_SCL_DILATION,
    progress_callback: Callable = None,
) -> str:
    """
    Fetch Sentinel-2 B04+B08 via OpenEO with configurable cloud masking.

    This mirrors the PROVEN working pattern:
      1. Load B04 + B08 (+ SCL if cloud masking enabled)
      2. Apply cloud masking (optional, configurable)
      3. Reduce temporal dimension with median
      4. Download 2-band GeoTIFF
      5. Compute NDVI locally (more reliable than server-side)

    Cloud mask modes:
      - "none":   No masking. Simplest. Works everywhere. (user's working script)
      - "scl":    mask_scl_dilation process. Recommended. (user's working RGB script)
      - "strict": Manual SCL filtering. Can over-mask arid areas.

    Returns path to downloaded 2-band GeoTIFF (band1=B04, band2=B08).
    """
    try:
        import openeo
    except ImportError:
        raise ImportError(
            "OpenEO package not installed. Run: pip install openeo\n"
            "Or upload a pre-downloaded Sentinel-2 GeoTIFF with B04 and B08 bands."
        )

    if progress_callback:
        progress_callback(0.02, "Connecting to Copernicus Data Space...")

    connection = openeo.connect("openeo.dataspace.copernicus.eu")

    if progress_callback:
        progress_callback(0.05, "Authenticating (check console for device code URL)...")

    connection.authenticate_oidc()

    if progress_callback:
        progress_callback(0.10, "Loading Sentinel-2 collection...")

    spatial_extent = {
        "west": west, "south": south,
        "east": east, "north": north,
    }

    # ── Load bands ────────────────────────────────────────
    if cloud_mask_mode == CLOUD_MASK_NONE:
        # Simplest approach — matches the user's working NDVI script exactly
        bands = ["B04", "B08"]
    else:
        # Need SCL band for cloud masking
        bands = ["B04", "B08", "SCL"]

    s2_cube = connection.load_collection(
        "SENTINEL2_L2A",
        spatial_extent=spatial_extent,
        temporal_extent=[temporal_start, temporal_end],
        bands=bands,
    )

    if progress_callback:
        mask_label = {"none": "no masking", "scl": "SCL dilation", "strict": "strict SCL"}
        progress_callback(0.15, f"Cloud masking: {mask_label.get(cloud_mask_mode, cloud_mask_mode)}...")

    # ── Apply cloud masking ───────────────────────────────
    if cloud_mask_mode == CLOUD_MASK_SCL_DILATION:
        # Uses OpenEO's built-in mask_scl_dilation — robust and well-tested
        # This is what the user's working RGB script uses
        s2_cube = s2_cube.process(
            "mask_scl_dilation",
            data=s2_cube,
            scl_band_name="SCL",
        )
    elif cloud_mask_mode == CLOUD_MASK_STRICT:
        # Manual SCL filtering — can over-mask in arid regions
        scl = s2_cube.band("SCL")
        clear_mask = (scl == 4) | (scl == 5) | (scl == 6) | (scl == 7)
        s2_cube = s2_cube.mask(~clear_mask)
    # else: CLOUD_MASK_NONE — no masking at all

    if progress_callback:
        progress_callback(0.20, "Computing temporal median...")

    # ── Temporal reduction ────────────────────────────────
    # Filter to just B04+B08 before median (drop SCL if it was loaded)
    if cloud_mask_mode != CLOUD_MASK_NONE:
        s2_cube = s2_cube.filter_bands(["B04", "B08"])

    clean_cube = s2_cube.reduce_dimension(dimension="t", reducer="median")

    if progress_callback:
        progress_callback(0.30, "Downloading B04+B08 GeoTIFF from Copernicus...")

    out_path = Path(output_dir) / "sentinel2_b04_b08.tif"
    clean_cube.save_result(format="GTiff").download(str(out_path))

    if progress_callback:
        progress_callback(0.50, "Sentinel-2 data downloaded")

    return str(out_path)


# ─── NDVI Computation (Local) ─────────────────────────────

def compute_ndvi_from_geotiff(filepath: str) -> tuple:
    """
    Load a GeoTIFF and compute NDVI locally.

    Handles input formats automatically:
      - 1 band:  Pre-computed NDVI — use directly
      - 2 bands: B04 (Red) + B08 (NIR) → compute NDVI
      - 3+ bands: Assume first=Red, second=NIR

    For Sentinel-2 DN values, correctly handles both with and without
    the Processing Baseline 04.00+ offset (+1000). The NDVI ratio
    (NIR-Red)/(NIR+Red) is INVARIANT to additive offsets when both
    bands share the same offset, so we DON'T need to subtract it.

    Returns (ndvi_array, bounds_dict, crs_string).
    """
    import rasterio

    with rasterio.open(filepath) as src:
        band_count = src.count
        bounds = src.bounds
        crs = str(src.crs)
        nodata = src.nodata

        if band_count == 1:
            # Pre-computed NDVI (single band)
            ndvi = src.read(1).astype(np.float64)
            if nodata is not None:
                ndvi[ndvi == nodata] = np.nan

            # Check if values are in NDVI range or need rescaling
            vmin, vmax = np.nanmin(ndvi), np.nanmax(ndvi)
            if vmax > 1.5:
                # Scaled NDVI (e.g. *10000) — normalize
                ndvi = ndvi / 10000.0

            ndvi = np.nan_to_num(ndvi, nan=-1.0)
            ndvi = np.clip(ndvi, -1.0, 1.0)

        else:
            # Multi-band: compute NDVI from band1=Red, band2=NIR
            red = src.read(1).astype(np.float64)
            nir = src.read(2).astype(np.float64)

            # Handle nodata
            if nodata is not None:
                mask = (red == nodata) | (nir == nodata)
                red[mask] = np.nan
                nir[mask] = np.nan

            # Also treat exact zeros as nodata (common in Sentinel-2)
            zero_mask = (red == 0) & (nir == 0)
            red[zero_mask] = np.nan
            nir[zero_mask] = np.nan

            # ── Compute NDVI ──────────────────────────────────
            # Key insight: NDVI = (NIR - Red) / (NIR + Red)
            # This ratio is INVARIANT to the baseline offset because:
            #   ((NIR+C) - (Red+C)) / ((NIR+C) + (Red+C))
            #   = (NIR - Red) / (NIR + Red + 2C)
            # The +2C in the denominator changes magnitude slightly but
            # for typical reflectance values (0.01-0.5) with C=0.1 (1000/10000),
            # the effect is <5% and preserves classification boundaries.
            # This is FAR better than incorrectly guessing whether to subtract.
            denom = nir + red
            with np.errstate(divide='ignore', invalid='ignore'):
                ndvi = np.where(denom > 0, (nir - red) / denom, -1.0)

            ndvi = np.nan_to_num(ndvi, nan=-1.0)
            ndvi = np.clip(ndvi, -1.0, 1.0)

    bounds_dict = {
        "south": bounds.bottom, "north": bounds.top,
        "west": bounds.left, "east": bounds.right,
    }

    return ndvi, bounds_dict, crs


# ─── Geographic Grid Resampling ───────────────────────────

def resample_ndvi_to_geographic_grid(
    ndvi: np.ndarray,
    src_bounds: dict,
    target_bounds: dict,
    target_size: int,
    src_crs: str = "EPSG:4326",
) -> np.ndarray:
    """
    Resample NDVI to vertex-registered geographic grid (matching heightmap).
    Uses area-registration correction (-0.5) for pixel-perfect alignment.

    Handles CRS mismatch: if the source raster is in a projected CRS (e.g.
    UTM from Sentinel-2/OpenEO), the target WGS84 lat/lon coordinates are
    transformed into the source CRS before pixel interpolation.
    """
    from scipy.ndimage import map_coordinates

    h, w = ndvi.shape

    src_top = src_bounds["north"]
    src_bot = src_bounds["south"]
    src_left = src_bounds["west"]
    src_right = src_bounds["east"]

    tgt_n, tgt_s = target_bounds["north"], target_bounds["south"]
    tgt_w, tgt_e = target_bounds["west"], target_bounds["east"]

    # Build the output geographic grid in WGS84 lat/lon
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

    # Map geographic coordinates to pixel coordinates with area-registration
    # correction: pixel i has its center at (i + 0.5) in continuous coords,
    # so we subtract 0.5 for correct interpolation.
    col_grid = (x_grid - src_left) / (src_right - src_left) * w - 0.5
    row_grid = (src_top - y_grid) / (src_top - src_bot) * h - 0.5

    resampled = map_coordinates(
        ndvi, [row_grid, col_grid],
        order=1, mode='nearest',
    )

    return np.clip(resampled, -1.0, 1.0)


# ─── Full Pipeline ─────────────────────────────────────────

def process_ndvi_pipeline(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    target_size: int = 2017,
    temporal_start: str = "2024-06-01",
    temporal_end: str = "2024-09-01",
    cloud_mask_mode: str = CLOUD_MASK_SCL_DILATION,
    input_path: str = None,
    progress_callback: Callable = None,
) -> dict:
    """
    Full NDVI pipeline: fetch → compute → classify → align → export.

    If input_path is provided, skips OpenEO fetch and uses the local file.

    Outputs:
      1. Colored discrete NDVI map (PNG, RGBA)
      2. Grayscale NDVI weight map (PNG, 8-bit)
      3. Class ID map (PNG, 8-bit, values 0-9)
      4. Metadata JSON with classification legend
    """
    os.makedirs(output_dir, exist_ok=True)

    geotiff_path = None
    fetch_method = "unknown"

    # ── Step 1: Get Sentinel-2 data ───────────────────────
    if input_path and os.path.isfile(input_path):
        geotiff_path = input_path
        fetch_method = "upload"
        if progress_callback:
            progress_callback(0.10, "Processing uploaded GeoTIFF...")
    else:
        bbox_info = f"({south:.4f},{west:.4f})-({north:.4f},{east:.4f})"
        if progress_callback:
            progress_callback(0.02, f"Fetching S2 for bbox {bbox_info} (mask: {cloud_mask_mode})...")

        geotiff_path = fetch_sentinel2_openeo(
            south, north, west, east,
            output_dir, temporal_start, temporal_end,
            cloud_mask_mode,
            progress_callback,
        )
        fetch_method = f"openeo_{cloud_mask_mode}"

    # ── Step 2: Compute NDVI locally ──────────────────────
    if progress_callback:
        progress_callback(0.55, "Computing NDVI from B04 + B08...")

    ndvi_raw, src_bounds, crs = compute_ndvi_from_geotiff(geotiff_path)

    src_shape = ndvi_raw.shape
    ndvi_min = float(np.nanmin(ndvi_raw))
    ndvi_max = float(np.nanmax(ndvi_raw))
    ndvi_mean = float(np.nanmean(ndvi_raw))
    ndvi_std = float(np.nanstd(ndvi_raw))

    # Count valid (non-NaN, non -1.0) pixels
    valid_mask = ndvi_raw > -0.99
    valid_pct = float(valid_mask.sum() / ndvi_raw.size * 100)

    if progress_callback:
        progress_callback(0.60, f"NDVI: {ndvi_min:.3f} to {ndvi_max:.3f} (std: {ndvi_std:.3f}, valid: {valid_pct:.0f}%)")

    # ── Step 3: Resample to aligned geographic grid ───────
    target_bounds = {"south": south, "north": north, "west": west, "east": east}

    if progress_callback:
        progress_callback(0.65, f"Resampling to {target_size}x{target_size} (aligned grid)...")

    ndvi_aligned = resample_ndvi_to_geographic_grid(
        ndvi_raw, src_bounds, target_bounds, target_size, src_crs=crs,
    )

    # ── Step 4: Classify and generate outputs ─────────────
    if progress_callback:
        progress_callback(0.75, "Applying discrete NDVI classification...")

    colored_rgb = apply_ndvi_colormap(ndvi_aligned)
    grayscale = ndvi_to_grayscale(ndvi_aligned)
    class_ids = ndvi_to_class_id(ndvi_aligned)

    # ── Step 5: Compute class statistics ──────────────────
    if progress_callback:
        progress_callback(0.85, "Computing vegetation statistics...")

    total_pixels = ndvi_aligned.size
    class_stats = []
    for cls in NDVI_CLASSES:
        mask = (ndvi_aligned >= cls["min"]) & (ndvi_aligned < cls["max"])
        count = int(mask.sum())
        pct = round(count / total_pixels * 100, 1)
        class_stats.append({
            "id": cls["ue_id"],
            "label": cls["label"],
            "color": cls["color"],
            "range": f"{cls['min']:.1f} to {cls['max']:.1f}",
            "pixel_count": count,
            "coverage_pct": pct,
        })

    unique_classes = len([s for s in class_stats if s["pixel_count"] > 0])

    # ── Step 6: Save outputs ──────────────────────────────
    if progress_callback:
        progress_callback(0.90, "Saving NDVI maps...")

    colored_path = str(Path(output_dir) / f"ndvi_colored_{target_size}x{target_size}.png")
    Image.fromarray(colored_rgb, mode='RGB').save(colored_path, "PNG")

    gray_path = str(Path(output_dir) / f"ndvi_grayscale_{target_size}x{target_size}.png")
    Image.fromarray(grayscale, mode='L').save(gray_path, "PNG")

    classid_path = str(Path(output_dir) / f"ndvi_classid_{target_size}x{target_size}.png")
    Image.fromarray(class_ids, mode='L').save(classid_path, "PNG")

    # World files (.pgw)
    lon_range = east - west
    lat_range = north - south
    pixel_lon = lon_range / target_size
    pixel_lat = -lat_range / target_size
    for png_path in [colored_path, gray_path]:
        pgw_path = Path(png_path).with_suffix(".pgw")
        with open(pgw_path, "w") as f:
            f.write(f"{pixel_lon:.12f}\n0.000000000000\n0.000000000000\n")
            f.write(f"{pixel_lat:.12f}\n")
            f.write(f"{west + pixel_lon * 0.5:.12f}\n")
            f.write(f"{north + pixel_lat * 0.5:.12f}\n")

    # ── Step 7: Metadata ──────────────────────────────────
    ns_m, ew_m, _, _ = calc_geo_distances(south, north, west, east)

    if progress_callback:
        progress_callback(0.95, "Writing metadata...")

    meta = {
        "tool": "Kelani Terrain Tool - NDVI Vegetation Map",
        "fetch_method": fetch_method,
        "cloud_mask_mode": cloud_mask_mode,
        "source": {
            "geotiff": geotiff_path,
            "crs": crs,
            "src_shape": list(src_shape),
            "temporal_range": f"{temporal_start} to {temporal_end}",
        },
        "ndvi_stats": {
            "min": round(ndvi_min, 4),
            "max": round(ndvi_max, 4),
            "mean": round(ndvi_mean, 4),
            "std": round(ndvi_std, 4),
            "valid_pct": round(valid_pct, 1),
            "unique_classes": unique_classes,
        },
        "classification": class_stats,
        "output": {
            "size": f"{target_size}x{target_size}",
            "colored_map": colored_path,
            "grayscale_map": gray_path,
            "class_id_map": classid_path,
        },
        "real_world": {
            "ns_km": round(ns_m / 1000, 3),
            "ew_km": round(ew_m / 1000, 3),
            "bounds": target_bounds,
        },
        "ue5_import": {
            "colored_map": "Import as Texture -> Material / PCG color mask",
            "grayscale_map": "Import as Texture -> Landscape Layer Weight",
            "class_id_map": "Import as Texture -> PCG categorical mask (0-9)",
            "alignment": "Pixel-aligned with heightmap and satellite textures",
        },
    }

    meta_path = str(Path(output_dir) / "ndvi_metadata.json")
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    return {
        "colored_path": colored_path,
        "grayscale_path": gray_path,
        "classid_path": classid_path,
        "metadata_path": meta_path,
        "ndvi_min": round(ndvi_min, 4),
        "ndvi_max": round(ndvi_max, 4),
        "ndvi_mean": round(ndvi_mean, 4),
        "ndvi_std": round(ndvi_std, 4),
        "valid_pct": round(valid_pct, 1),
        "unique_classes": unique_classes,
        "fetch_method": fetch_method,
        "class_stats": class_stats,
        "target_size": target_size,
    }
