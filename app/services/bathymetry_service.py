"""
Bathymetry service — merge underwater depth data into DEM heightmaps.

Supports three workflows:
  1. Synthetic bathymetry: OSM water polygons → distance-from-shore depth estimation
  2. Surveyed bathymetry: uploaded CSV/GeoJSON point data → interpolated surface
  3. Hybrid: surveyed points where available, synthetic fallback elsewhere

Pipeline:
  1. Fetch OSM water polygons (natural=water, waterway, water=*)
  2. Rasterize water mask aligned to DEM grid
  3. Generate depth surface (synthetic or interpolated from points)
  4. Smooth-burn into DEM with configurable bank blend zone
  5. Re-normalize and export merged 16-bit heightmap

The smooth burning algorithm prevents vertical cliff artifacts in UE5
by blending the bathymetric surface into the surrounding terrain over
a configurable transition zone at the water edges.

All outputs are pixel-aligned with heightmap, satellite, and NDVI layers.
"""

import os
import json
import math
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from app.core.geo import calc_geo_distances, auto_utm_for_bbox


# ─── Water Body Classification ────────────────────────────

WATER_TYPES = {
    "river": {
        "osm_tags": ["waterway"],
        "depth_model": "parabolic",     # cross-section shape
        "max_depth_factor": 0.08,       # fraction of width → max depth
        "min_depth_m": 0.5,
        "max_depth_cap_m": 25.0,
    },
    "lake": {
        "osm_tags": ["natural=water", "water=lake", "water=reservoir"],
        "depth_model": "bowl",          # radial bowl shape
        "max_depth_factor": 0.04,       # fraction of equivalent diameter
        "min_depth_m": 1.0,
        "max_depth_cap_m": 50.0,
    },
    "coastal": {
        "osm_tags": ["natural=coastline", "water=sea"],
        "depth_model": "shelf",         # gradual shelf slope
        "max_depth_factor": 0.02,
        "min_depth_m": 0.5,
        "max_depth_cap_m": 30.0,
    },
}

# Default depth estimation parameters
DEFAULT_BLEND_WIDTH_M = 10.0    # bank transition zone width
DEFAULT_MAX_DEPTH_M = 3.0       # fallback when width can't be estimated
DEFAULT_DEPTH_POWER = 1.5       # controls steepness of depth profile curve


# ─── OSM Water Polygon Fetching ───────────────────────────

def fetch_osm_water_polygons(
    south: float, north: float, west: float, east: float,
    progress_callback: Callable = None,
) -> dict:
    """
    Download water features from OpenStreetMap via osmnx.

    Fetches:
      - natural=water (lakes, ponds, reservoirs)
      - waterway=riverbank|river|stream|canal|drain|ditch
      - water=* (all water body types)

    Returns dict with GeoDataFrame in WGS84 and UTM, plus stats.
    """
    import osmnx as ox
    import geopandas as gpd

    ox.settings.log_console = False
    ox.settings.use_cache = True
    ox.settings.max_query_area_size = 50_000_000_000
    ox.settings.requests_timeout = 600

    if progress_callback:
        progress_callback(0.05, "Downloading water polygons from OSM...")

    # Fetch water bodies and waterways separately, then combine
    water_gdfs = []

    # 1. Natural water (lakes, ponds, reservoirs)
    try:
        natural_water = ox.features.features_from_bbox(
            bbox=(west, south, east, north),
            tags={"natural": "water"},
        )
        if not natural_water.empty:
            water_gdfs.append(natural_water)
    except Exception:
        pass

    if progress_callback:
        progress_callback(0.15, "Fetching waterway polygons...")

    # 2. Waterway polygons (riverbanks, rivers with area)
    try:
        waterways = ox.features.features_from_bbox(
            bbox=(west, south, east, north),
            tags={"waterway": True},
        )
        if not waterways.empty:
            water_gdfs.append(waterways)
    except Exception:
        pass

    if progress_callback:
        progress_callback(0.25, "Fetching additional water features...")

    # 3. Water=* tag (catches reservoirs, basins, etc.)
    try:
        water_tag = ox.features.features_from_bbox(
            bbox=(west, south, east, north),
            tags={"water": True},
        )
        if not water_tag.empty:
            water_gdfs.append(water_tag)
    except Exception:
        pass

    if not water_gdfs:
        return {
            "gdf_wgs84": None,
            "gdf_utm": None,
            "feature_count": 0,
            "message": "No water features found in this area.",
        }

    import pandas as pd
    combined = gpd.GeoDataFrame(pd.concat(water_gdfs, ignore_index=True))
    combined = combined.set_crs("EPSG:4326", allow_override=True)

    # Drop duplicates by geometry
    combined = combined.drop_duplicates(subset=["geometry"])

    # Keep only polygon / multipolygon geometries
    poly_mask = combined.geometry.geom_type.isin(["Polygon", "MultiPolygon"])
    combined = combined[poly_mask].copy()

    if combined.empty:
        # Try to buffer linestring waterways into polygons
        line_gdfs = []
        for gdf in water_gdfs:
            lines = gdf[gdf.geometry.geom_type.isin(["LineString", "MultiLineString"])]
            if not lines.empty:
                line_gdfs.append(lines)

        if line_gdfs:
            lines_combined = gpd.GeoDataFrame(pd.concat(line_gdfs, ignore_index=True))
            lines_combined = lines_combined.set_crs("EPSG:4326", allow_override=True)
            utm_crs = auto_utm_for_bbox(south, north, west, east)
            lines_utm = lines_combined.to_crs(utm_crs)

            # Buffer linestrings by estimated width (default 5m each side)
            lines_utm["geometry"] = lines_utm.geometry.buffer(5.0, cap_style=2)
            combined = lines_utm.to_crs("EPSG:4326")
        else:
            return {
                "gdf_wgs84": None,
                "gdf_utm": None,
                "feature_count": 0,
                "message": "No water polygons found (only points/other types).",
            }

    if progress_callback:
        progress_callback(0.30, f"Found {len(combined)} water features. Projecting to UTM...")

    # Project to UTM for metric operations
    utm_crs = auto_utm_for_bbox(south, north, west, east)
    combined_utm = combined.to_crs(utm_crs)

    # Classify water body type from tags
    def classify_water(row):
        tags = {}
        for col in ("natural", "waterway", "water", "landuse"):
            val = row.get(col)
            if val is not None and not (isinstance(val, float) and math.isnan(val)):
                tags[col] = str(val)

        if tags.get("waterway") in ("river", "riverbank", "stream", "canal"):
            return "river"
        if tags.get("natural") == "coastline" or tags.get("water") == "sea":
            return "coastal"
        return "lake"

    combined_utm["water_type"] = combined_utm.apply(classify_water, axis=1)

    return {
        "gdf_wgs84": combined,
        "gdf_utm": combined_utm,
        "utm_crs": utm_crs,
        "feature_count": len(combined),
        "type_counts": combined_utm["water_type"].value_counts().to_dict(),
    }


# ─── Water Mask Rasterization ─────────────────────────────

def rasterize_water_mask(
    water_gdf_utm,
    target_bounds: dict,
    target_size: int,
    utm_crs: str,
) -> np.ndarray:
    """
    Rasterize water polygons into a binary mask aligned to the DEM grid.

    Uses the same vertex-registered geographic grid as the heightmap:
      pixel (0,0)           = north-west corner
      pixel (N-1, N-1)      = south-east corner

    Returns uint8 mask: 1 = water, 0 = land.
    """
    from rasterio.features import rasterize
    from rasterio.transform import from_bounds
    from pyproj import Transformer
    from shapely.ops import transform as shapely_transform

    # Transform target bounds (WGS84) to UTM for rasterization
    transformer = Transformer.from_crs("EPSG:4326", utm_crs, always_xy=True)

    west_utm, south_utm = transformer.transform(
        target_bounds["west"], target_bounds["south"]
    )
    east_utm, north_utm = transformer.transform(
        target_bounds["east"], target_bounds["north"]
    )

    # Create rasterio transform for the output grid
    raster_transform = from_bounds(
        west_utm, south_utm, east_utm, north_utm,
        target_size, target_size,
    )

    # Extract geometries
    geometries = []
    for _, row in water_gdf_utm.iterrows():
        geom = row.geometry
        if geom is not None and not geom.is_empty:
            if geom.geom_type == "MultiPolygon":
                for poly in geom.geoms:
                    geometries.append((poly, 1))
            elif geom.geom_type == "Polygon":
                geometries.append((geom, 1))

    if not geometries:
        return np.zeros((target_size, target_size), dtype=np.uint8)

    mask = rasterize(
        geometries,
        out_shape=(target_size, target_size),
        transform=raster_transform,
        fill=0,
        dtype=np.uint8,
        all_touched=True,
    )

    return mask


# ─── Distance Transform ──────────────────────────────────

def compute_distance_from_shore(
    water_mask: np.ndarray,
    pixel_spacing_m: float,
) -> np.ndarray:
    """
    Compute signed distance from water edge for every pixel.

    Positive = inside water (distance from shore inward).
    Negative = outside water (distance from shore outward, for blending).

    Returns float64 array in meters.
    """
    from scipy.ndimage import distance_transform_edt

    # Distance inward (from land into water)
    dist_inward = distance_transform_edt(water_mask > 0) * pixel_spacing_m

    # Distance outward (from water edge into land — for blend zone)
    dist_outward = distance_transform_edt(water_mask == 0) * pixel_spacing_m

    # Signed: positive inside water, negative outside
    signed_distance = np.where(water_mask > 0, dist_inward, -dist_outward)

    return signed_distance


# ─── Synthetic Bathymetry Generation ──────────────────────

def generate_synthetic_bathymetry(
    water_mask: np.ndarray,
    signed_distance: np.ndarray,
    dem_at_surface: np.ndarray,
    pixel_spacing_m: float,
    water_gdf_utm=None,
    max_depth_m: float = None,
    depth_power: float = DEFAULT_DEPTH_POWER,
    progress_callback: Callable = None,
) -> np.ndarray:
    """
    Generate synthetic riverbed/lakebed depth using distance-from-shore
    and hydraulic geometry relationships.

    Depth profile models:
      - Parabolic (rivers): depth = max_d * (1 - (1 - d/max_d)^power)
        Creates a U-shaped cross-section, deepest at center.
      - Bowl (lakes): same formula but uses radial distance from centroid.
      - Shelf (coastal): gentle linear slope from shore.

    The surface elevation at each water pixel is estimated from the
    nearest shoreline DEM values, creating a realistic water level.

    Returns float64 array: absolute elevation (meters) at each pixel.
    Non-water pixels are NaN.
    """
    from scipy.ndimage import label, distance_transform_edt

    if progress_callback:
        progress_callback(0.45, "Generating synthetic bathymetry...")

    h, w = water_mask.shape
    bathymetry = np.full((h, w), np.nan, dtype=np.float64)

    # Label connected water bodies
    labeled, num_bodies = label(water_mask > 0)

    if progress_callback:
        progress_callback(0.50, f"Processing {num_bodies} water bodies...")

    for body_id in range(1, num_bodies + 1):
        body_mask = (labeled == body_id)
        body_pixels = body_mask.sum()

        if body_pixels < 4:
            # Too small — skip
            continue

        # Estimate water body width from pixel count and shape
        body_dist = signed_distance * body_mask
        max_internal_dist = body_dist.max()

        if max_internal_dist <= 0:
            max_internal_dist = pixel_spacing_m

        # Approximate width = 2 × max distance from shore
        approx_width_m = max_internal_dist * 2.0

        # Estimate max depth using hydraulic geometry
        if max_depth_m is not None:
            body_max_depth = max_depth_m
        else:
            # Empirical: depth ≈ 0.08 * width for rivers, 0.04 * equiv_diameter for lakes
            # Equivalent diameter from area
            area_m2 = body_pixels * pixel_spacing_m ** 2
            equiv_diameter = 2.0 * math.sqrt(area_m2 / math.pi)

            # Classify by compactness (perimeter² / area)
            # Rivers are elongated, lakes are compact
            compactness = approx_width_m / max(equiv_diameter, 1.0)

            if compactness < 0.3:
                # Elongated → river-like
                body_max_depth = min(
                    max(approx_width_m * 0.08, 0.5),
                    WATER_TYPES["river"]["max_depth_cap_m"],
                )
            else:
                # Compact → lake-like
                body_max_depth = min(
                    max(equiv_diameter * 0.04, 1.0),
                    WATER_TYPES["lake"]["max_depth_cap_m"],
                )

        # ── Compute water surface elevation ───────────────
        # Use DEM values at the water body perimeter (shore pixels)
        # to estimate the water surface level.
        from scipy.ndimage import binary_dilation
        dilated = binary_dilation(body_mask, iterations=2)
        shore_mask = dilated & (~body_mask)

        shore_elevations = dem_at_surface[shore_mask]
        shore_elevations = shore_elevations[~np.isnan(shore_elevations)]

        if len(shore_elevations) > 0:
            # Water surface = median of shoreline elevations
            # (median is robust to outliers from bridges, dams, etc.)
            water_surface = np.median(shore_elevations)
        else:
            # Fallback: use mean of DEM values inside the water body
            water_vals = dem_at_surface[body_mask]
            water_vals = water_vals[~np.isnan(water_vals)]
            water_surface = np.mean(water_vals) if len(water_vals) > 0 else 0.0

        # ── Apply depth profile ───────────────────────────
        # Normalized distance: 0 at shore → 1 at deepest point
        norm_dist = np.clip(body_dist / max(max_internal_dist, 0.01), 0, 1)

        # Parabolic profile: deeper toward center
        depth_profile = body_max_depth * (norm_dist ** depth_power)

        # Elevation = surface - depth
        bathymetry[body_mask] = water_surface - depth_profile[body_mask]

    return bathymetry


# ─── Surveyed Bathymetry Interpolation ────────────────────

def interpolate_bathymetry_points(
    points_path: str,
    target_bounds: dict,
    target_size: int,
    water_mask: np.ndarray,
    dem_at_surface: np.ndarray,
    pixel_spacing_m: float,
    depth_column: str = "depth",
    lat_column: str = "lat",
    lon_column: str = "lon",
    method: str = "cubic",
    progress_callback: Callable = None,
) -> np.ndarray:
    """
    Interpolate surveyed bathymetry point data into a continuous surface.

    Accepts CSV or GeoJSON with at minimum:
      - Latitude, Longitude (or geometry for GeoJSON)
      - Depth value (positive = depth below surface, or negative = bed elevation)

    Steps:
      1. Read point data
      2. Convert to pixel coordinates
      3. Interpolate with scipy.interpolate.griddata (linear/cubic/nearest)
      4. Clip to water mask
      5. Fill gaps with synthetic bathymetry

    Returns float64 array: absolute elevation (meters) at each pixel.
    Non-water pixels are NaN.
    """
    from scipy.interpolate import griddata

    if progress_callback:
        progress_callback(0.40, "Reading bathymetry point data...")

    # ── Read point data ───────────────────────────────────
    ext = Path(points_path).suffix.lower()

    if ext in (".geojson", ".json"):
        import geopandas as gpd
        gdf = gpd.read_file(points_path)
        lats = gdf.geometry.y.values
        lons = gdf.geometry.x.values

        # Try to find depth column
        depth_col = None
        for candidate in [depth_column, "depth", "Depth", "DEPTH",
                          "elevation", "Elevation", "z", "Z",
                          "bed_elevation", "bed_elev"]:
            if candidate in gdf.columns:
                depth_col = candidate
                break

        if depth_col is None:
            raise ValueError(
                f"No depth column found in GeoJSON. "
                f"Available columns: {list(gdf.columns)}"
            )
        depths = gdf[depth_col].values.astype(np.float64)

    elif ext == ".csv":
        import pandas as pd
        df = pd.read_csv(points_path)

        # Find columns flexibly
        lat_col = _find_column(df, [lat_column, "lat", "Lat", "LAT",
                                     "latitude", "Latitude", "LATITUDE", "y", "Y"])
        lon_col = _find_column(df, [lon_column, "lon", "Lon", "LON",
                                     "longitude", "Longitude", "LONGITUDE", "x", "X"])
        dep_col = _find_column(df, [depth_column, "depth", "Depth", "DEPTH",
                                     "elevation", "Elevation", "z", "Z",
                                     "bed_elevation", "bed_elev"])

        if not all([lat_col, lon_col, dep_col]):
            raise ValueError(
                f"Could not find required columns. "
                f"Available: {list(df.columns)}. "
                f"Need: lat ({lat_col}), lon ({lon_col}), depth ({dep_col})"
            )

        lats = df[lat_col].values.astype(np.float64)
        lons = df[lon_col].values.astype(np.float64)
        depths = df[dep_col].values.astype(np.float64)
    else:
        raise ValueError(f"Unsupported file format: {ext}. Use .csv or .geojson")

    # Drop NaN points
    valid = ~(np.isnan(lats) | np.isnan(lons) | np.isnan(depths))
    lats, lons, depths = lats[valid], lons[valid], depths[valid]

    if len(lats) == 0:
        raise ValueError("No valid bathymetry points after filtering NaN values.")

    if progress_callback:
        progress_callback(0.50, f"Interpolating {len(lats)} bathymetry points ({method})...")

    # ── Determine if depths are positive-down or absolute elevation ──
    # Heuristic: if most values are positive AND greater than typical elevations,
    # assume they're depth-below-surface. Otherwise, assume absolute elevation.
    median_depth = np.median(depths)
    shore_elev = np.median(dem_at_surface[dem_at_surface > -9999])

    if median_depth > 0 and median_depth < shore_elev:
        # Depths are positive-down (e.g., sonar readings: 3.5m = 3.5m below surface)
        # Convert to absolute elevation: bed_elev = surface - depth
        is_depth_below_surface = True
    else:
        # Already absolute elevation (e.g., -5.2m = 5.2m below sea level)
        is_depth_below_surface = False

    # ── Convert lat/lon to pixel coordinates ──────────────
    tgt_n = target_bounds["north"]
    tgt_s = target_bounds["south"]
    tgt_w = target_bounds["west"]
    tgt_e = target_bounds["east"]

    # Pixel coords (fractional)
    px_rows = (tgt_n - lats) / (tgt_n - tgt_s) * (target_size - 1)
    px_cols = (lons - tgt_w) / (tgt_e - tgt_w) * (target_size - 1)

    # Filter points outside the grid
    inside = ((px_rows >= 0) & (px_rows < target_size) &
              (px_cols >= 0) & (px_cols < target_size))
    px_rows = px_rows[inside]
    px_cols = px_cols[inside]
    depths = depths[inside]

    if len(depths) == 0:
        raise ValueError("No bathymetry points fall within the target bounding box.")

    # ── Interpolate to grid ───────────────────────────────
    grid_rows = np.arange(target_size)
    grid_cols = np.arange(target_size)
    grid_r, grid_c = np.meshgrid(grid_rows, grid_cols, indexing='ij')

    points = np.column_stack([px_rows, px_cols])

    interpolated = griddata(
        points, depths,
        (grid_r, grid_c),
        method=method,
        fill_value=np.nan,
    )

    # ── Convert depth-below-surface to absolute elevation ─
    if is_depth_below_surface:
        # Estimate surface elevation at each water pixel from shore
        from scipy.ndimage import binary_dilation
        dilated = binary_dilation(water_mask > 0, iterations=3)
        shore_mask = dilated & (water_mask == 0)
        shore_vals = dem_at_surface[shore_mask]
        shore_vals = shore_vals[~np.isnan(shore_vals)]
        surface_elev = np.median(shore_vals) if len(shore_vals) > 0 else shore_elev

        # bed_elevation = surface - depth
        valid_interp = ~np.isnan(interpolated)
        interpolated[valid_interp] = surface_elev - interpolated[valid_interp]

    # ── Clip to water mask ────────────────────────────────
    interpolated[water_mask == 0] = np.nan

    return interpolated


def _find_column(df, candidates: list) -> Optional[str]:
    """Find first matching column name from candidates list."""
    for c in candidates:
        if c in df.columns:
            return c
    return None


# ─── Smooth Burning (DEM + Bathymetry Merge) ─────────────

def smooth_burn_bathymetry(
    dem: np.ndarray,
    bathymetry: np.ndarray,
    water_mask: np.ndarray,
    signed_distance: np.ndarray,
    blend_width_m: float = DEFAULT_BLEND_WIDTH_M,
) -> np.ndarray:
    """
    Merge bathymetry into DEM with smooth bank transitions.

    The blend zone prevents vertical cliff artifacts in UE5's landscape
    mesh. Within the blend zone, elevation is smoothly interpolated
    between the DEM surface and the bathymetric bed using a
    smoothstep function.

    Zones:
      1. Pure land (outside blend):   use DEM as-is
      2. Blend zone (bank transition): smoothstep between DEM and bath
      3. Pure water (inside blend):    use bathymetry

    The smoothstep function (3t² - 2t³) ensures C¹ continuity at both
    edges of the transition, preventing visible seams in the landscape.

    Args:
        dem: Original elevation array (float64).
        bathymetry: Bathymetric elevation array (float64, NaN = no data).
        water_mask: Binary mask (1 = water).
        signed_distance: Signed distance from shore (+ inside, - outside).
        blend_width_m: Width of the smooth transition zone at banks.

    Returns:
        Merged elevation array (float64).
    """
    merged = dem.copy()

    # ── Compute blend weight ──────────────────────────────
    # signed_distance:
    #   < 0             : outside water (land)
    #   0               : water edge
    #   > 0             : inside water
    #   > blend_width   : fully inside water
    #
    # We want blending in the zone [-blend_width/2, +blend_width/2]
    # around the shoreline. This carves slightly into the land side
    # for a natural bank slope.

    half_blend = blend_width_m / 2.0

    # Normalize to 0–1 within the blend zone
    # -half_blend → 0.0 (pure DEM)
    # +half_blend → 1.0 (pure bathymetry)
    t = np.clip((signed_distance + half_blend) / blend_width_m, 0.0, 1.0)

    # Smoothstep: 3t² - 2t³ (Hermite interpolation, C¹ continuous)
    weight = t * t * (3.0 - 2.0 * t)

    # ── Apply blend ───────────────────────────────────────
    # Only blend where we have bathymetry data
    has_bath = ~np.isnan(bathymetry)

    # In the blend/water zone with bathymetry data:
    blend_mask = has_bath & (weight > 0)
    merged[blend_mask] = (
        dem[blend_mask] * (1.0 - weight[blend_mask]) +
        bathymetry[blend_mask] * weight[blend_mask]
    )

    return merged


# ─── Full Pipeline ─────────────────────────────────────────

def process_bathymetry_pipeline(
    dem_path: str,
    south: float, north: float, west: float, east: float,
    output_dir: str,
    target_size: int = 2017,
    bathymetry_points_path: str = None,
    depth_column: str = "depth",
    lat_column: str = "lat",
    lon_column: str = "lon",
    interpolation_method: str = "cubic",
    max_depth_m: float = None,
    depth_power: float = DEFAULT_DEPTH_POWER,
    blend_width_m: float = DEFAULT_BLEND_WIDTH_M,
    normalize_mode: str = "regular",
    smooth_sigma: float = 0.0,
    progress_callback: Callable = None,
) -> dict:
    """
    Full bathymetry merge pipeline.

    1. Load base DEM (output from DEM pipeline or raw GeoTIFF)
    2. Fetch OSM water polygons
    3. Rasterize water mask
    4. Generate bathymetry surface:
       - From uploaded points (if bathymetry_points_path provided)
       - Synthetic from distance-based estimation (fallback)
    5. Smooth-burn bathymetry into DEM
    6. Normalize and export merged 16-bit heightmap

    Args:
        dem_path: Path to base DEM GeoTIFF (processed or raw).
        south/north/west/east: WGS84 bounding box.
        output_dir: Where to save outputs.
        target_size: Output resolution (default 2017 for UE5).
        bathymetry_points_path: Optional CSV/GeoJSON with survey data.
        depth_column/lat_column/lon_column: Column names in point data.
        interpolation_method: 'linear', 'cubic', or 'nearest'.
        max_depth_m: Override max depth (None = auto-estimate).
        depth_power: Controls depth profile steepness (1.0=linear, 2.0=steep).
        blend_width_m: Bank transition zone width in meters.
        normalize_mode: 'regular', 'smart', or 'none'.
        smooth_sigma: Gaussian smoothing sigma (0 = no smoothing).
        progress_callback: fn(progress, message).

    Returns:
        dict with output file paths and statistics.
    """
    os.makedirs(output_dir, exist_ok=True)

    target_bounds = {"south": south, "north": north, "west": west, "east": east}
    ns_m, ew_m, _, _ = calc_geo_distances(south, north, west, east)
    pixel_spacing_m = (ns_m + ew_m) / 2.0 / target_size

    # ── Step 1: Load base DEM ─────────────────────────────
    if progress_callback:
        progress_callback(0.02, "Loading base DEM...")

    from app.services.dem_service import (
        load_dem, resample_dem_to_geographic_grid,
        normalize_elevation, smooth_dem,
    )

    elev_raw, dem_info = load_dem(dem_path)
    src_bounds = dem_info["bounds"]
    src_crs = dem_info["crs"]

    if progress_callback:
        progress_callback(0.08, f"Resampling DEM to {target_size}×{target_size}...")

    dem_resampled = resample_dem_to_geographic_grid(
        elev_raw, src_bounds, target_bounds, target_size, src_crs=src_crs,
    )

    original_min = float(np.nanmin(dem_resampled))
    original_max = float(np.nanmax(dem_resampled))

    # ── Step 2: Fetch OSM water polygons ──────────────────
    if progress_callback:
        progress_callback(0.12, "Fetching water polygons from OpenStreetMap...")

    water_result = fetch_osm_water_polygons(
        south, north, west, east, progress_callback,
    )

    if water_result["gdf_utm"] is None or water_result["feature_count"] == 0:
        # No water found — return the DEM unchanged
        if progress_callback:
            progress_callback(0.90, "No water features found. Exporting DEM as-is...")

        return _export_merged_dem(
            dem_resampled, target_bounds, target_size, output_dir,
            normalize_mode, smooth_sigma,
            ns_m, ew_m, original_min, original_max,
            water_feature_count=0,
            bathymetry_source="none",
            progress_callback=progress_callback,
        )

    water_gdf_utm = water_result["gdf_utm"]
    utm_crs = water_result["utm_crs"]

    # ── Step 3: Rasterize water mask ──────────────────────
    if progress_callback:
        progress_callback(0.32, "Rasterizing water mask...")

    water_mask = rasterize_water_mask(
        water_gdf_utm, target_bounds, target_size, utm_crs,
    )

    water_pixel_count = int(water_mask.sum())
    water_coverage_pct = round(water_pixel_count / water_mask.size * 100, 2)

    if water_pixel_count == 0:
        if progress_callback:
            progress_callback(0.90, "Water mask is empty. Exporting DEM as-is...")
        return _export_merged_dem(
            dem_resampled, target_bounds, target_size, output_dir,
            normalize_mode, smooth_sigma,
            ns_m, ew_m, original_min, original_max,
            water_feature_count=water_result["feature_count"],
            water_pixel_count=0,
            bathymetry_source="none",
            progress_callback=progress_callback,
        )

    if progress_callback:
        progress_callback(0.35, f"Water mask: {water_pixel_count} pixels ({water_coverage_pct}% coverage)")

    # ── Step 4: Compute distance from shore ───────────────
    if progress_callback:
        progress_callback(0.38, "Computing distance from shore...")

    signed_distance = compute_distance_from_shore(water_mask, pixel_spacing_m)

    # ── Step 5: Generate bathymetry surface ───────────────
    bathymetry_source = "synthetic"

    if bathymetry_points_path and os.path.isfile(bathymetry_points_path):
        # Use uploaded survey data
        if progress_callback:
            progress_callback(0.40, "Interpolating uploaded bathymetry points...")

        try:
            bath_interpolated = interpolate_bathymetry_points(
                bathymetry_points_path,
                target_bounds, target_size,
                water_mask, dem_resampled,
                pixel_spacing_m,
                depth_column, lat_column, lon_column,
                interpolation_method,
                progress_callback,
            )
            bathymetry_source = "survey"

            # Fill gaps in interpolation with synthetic
            gaps = np.isnan(bath_interpolated) & (water_mask > 0)
            if gaps.sum() > 0:
                if progress_callback:
                    gap_pct = gaps.sum() / water_pixel_count * 100
                    progress_callback(
                        0.55,
                        f"Filling {gaps.sum()} interpolation gaps ({gap_pct:.0f}%) with synthetic..."
                    )

                bath_synthetic = generate_synthetic_bathymetry(
                    water_mask, signed_distance, dem_resampled,
                    pixel_spacing_m, water_gdf_utm,
                    max_depth_m, depth_power,
                )
                bath_interpolated[gaps] = bath_synthetic[gaps]
                bathymetry_source = "hybrid"

            bathymetry = bath_interpolated

        except Exception as e:
            # Fall back to synthetic if point interpolation fails
            if progress_callback:
                progress_callback(
                    0.45, f"Point interpolation failed ({e}). Using synthetic..."
                )
            bathymetry = generate_synthetic_bathymetry(
                water_mask, signed_distance, dem_resampled,
                pixel_spacing_m, water_gdf_utm,
                max_depth_m, depth_power,
                progress_callback,
            )
            bathymetry_source = "synthetic (fallback)"
    else:
        # Pure synthetic
        bathymetry = generate_synthetic_bathymetry(
            water_mask, signed_distance, dem_resampled,
            pixel_spacing_m, water_gdf_utm,
            max_depth_m, depth_power,
            progress_callback,
        )

    # ── Bathymetry stats ──────────────────────────────────
    bath_valid = bathymetry[~np.isnan(bathymetry)]
    dem_at_water = dem_resampled[water_mask > 0]
    depth_values = dem_at_water - bath_valid[:len(dem_at_water)] if len(bath_valid) > 0 else np.array([])

    bath_stats = {
        "source": bathymetry_source,
        "min_bed_elev_m": round(float(np.nanmin(bath_valid)), 2) if len(bath_valid) > 0 else None,
        "max_bed_elev_m": round(float(np.nanmax(bath_valid)), 2) if len(bath_valid) > 0 else None,
        "max_depth_m": round(float(np.nanmax(depth_values)), 2) if len(depth_values) > 0 else None,
        "mean_depth_m": round(float(np.nanmean(depth_values)), 2) if len(depth_values) > 0 else None,
    }

    # ── Step 6: Smooth burn into DEM ──────────────────────
    if progress_callback:
        progress_callback(0.65, f"Smooth-burning bathymetry (blend={blend_width_m}m)...")

    merged = smooth_burn_bathymetry(
        dem_resampled, bathymetry, water_mask,
        signed_distance, blend_width_m,
    )

    # ── Step 7: Export ────────────────────────────────────
    return _export_merged_dem(
        merged, target_bounds, target_size, output_dir,
        normalize_mode, smooth_sigma,
        ns_m, ew_m, original_min, original_max,
        water_mask=water_mask,
        water_feature_count=water_result["feature_count"],
        water_type_counts=water_result.get("type_counts", {}),
        water_pixel_count=water_pixel_count,
        water_coverage_pct=water_coverage_pct,
        bathymetry_stats=bath_stats,
        blend_width_m=blend_width_m,
        progress_callback=progress_callback,
    )


# ─── Export Helper ─────────────────────────────────────────

def _export_merged_dem(
    elev: np.ndarray,
    target_bounds: dict,
    target_size: int,
    output_dir: str,
    normalize_mode: str,
    smooth_sigma: float,
    ns_m: float, ew_m: float,
    original_min: float, original_max: float,
    water_mask: np.ndarray = None,
    water_feature_count: int = 0,
    water_type_counts: dict = None,
    water_pixel_count: int = 0,
    water_coverage_pct: float = 0.0,
    bathymetry_source: str = "none",
    bathymetry_stats: dict = None,
    blend_width_m: float = 0.0,
    progress_callback: Callable = None,
) -> dict:
    """Export merged DEM as 16-bit heightmap with full metadata."""
    from app.services.dem_service import (
        normalize_elevation, smooth_dem, save_processed_geotiff,
    )
    from app.core.png_writer import write_png_16bit
    from app.services.ue5_service import calc_ue5_scales

    # Optional smoothing
    if smooth_sigma > 0:
        if progress_callback:
            progress_callback(0.75, f"Smoothing merged DEM (σ={smooth_sigma})...")
        elev = smooth_dem(elev, sigma=smooth_sigma)

    # Normalize to 16-bit
    if progress_callback:
        progress_callback(0.80, "Normalizing to 16-bit...")

    elev_16bit, norm_min, norm_max = normalize_elevation(elev, mode=normalize_mode)

    # Save heightmap PNG
    if progress_callback:
        progress_callback(0.85, "Writing merged heightmap PNG...")

    heightmap_path = str(Path(output_dir) / f"heightmap_bathymetry_{target_size}x{target_size}.png")
    png_info = write_png_16bit(heightmap_path, elev_16bit)

    # Save processed GeoTIFF
    geotiff_path = str(Path(output_dir) / "elevation_bathymetry_merged.tif")
    save_processed_geotiff(elev, target_bounds, geotiff_path)

    # Save water mask PNG (useful for UE5 material masking)
    water_mask_path = None
    if water_mask is not None and water_mask.sum() > 0:
        from PIL import Image
        water_mask_path = str(
            Path(output_dir) / f"water_mask_{target_size}x{target_size}.png"
        )
        Image.fromarray(water_mask * 255, mode='L').save(water_mask_path, "PNG")

    # World file (.pgw)
    lon_range = target_bounds["east"] - target_bounds["west"]
    lat_range = target_bounds["north"] - target_bounds["south"]
    pixel_lon = lon_range / target_size
    pixel_lat = -lat_range / target_size
    pgw_path = Path(heightmap_path).with_suffix(".pgw")
    with open(pgw_path, "w") as f:
        f.write(f"{pixel_lon:.12f}\n0.000000000000\n0.000000000000\n")
        f.write(f"{pixel_lat:.12f}\n")
        f.write(f"{target_bounds['west'] + pixel_lon * 0.5:.12f}\n")
        f.write(f"{target_bounds['north'] + pixel_lat * 0.5:.12f}\n")

    # UE5 scales
    elev_range = norm_max - norm_min
    ue5_scales = calc_ue5_scales(ns_m, ew_m, elev_range, norm_min, norm_max, target_size)

    # Metadata
    if progress_callback:
        progress_callback(0.92, "Writing metadata...")

    meta = {
        "tool": "Kelani Terrain Tool - Bathymetry Merge",
        "base_dem": {
            "original_min_m": round(original_min, 2),
            "original_max_m": round(original_max, 2),
        },
        "merged_dem": {
            "min_m": round(norm_min, 2),
            "max_m": round(norm_max, 2),
            "range_m": round(elev_range, 2),
        },
        "water": {
            "osm_features": water_feature_count,
            "type_counts": water_type_counts or {},
            "mask_pixels": water_pixel_count,
            "coverage_pct": water_coverage_pct,
        },
        "bathymetry": bathymetry_stats or {"source": bathymetry_source},
        "processing": {
            "blend_width_m": blend_width_m,
            "normalize_mode": normalize_mode,
            "smooth_sigma": smooth_sigma,
            "target_size": target_size,
        },
        "outputs": {
            "heightmap": heightmap_path,
            "geotiff": geotiff_path,
            "water_mask": water_mask_path,
        },
        "ue5_scales": ue5_scales,
        "ue5_import": {
            "heightmap": "Import as Landscape heightmap (replaces base heightmap)",
            "water_mask": "Import as Texture → Landscape material water/land mask",
            "alignment": "Pixel-aligned with satellite, NDVI, and all other layers",
        },
    }

    meta_path = str(Path(output_dir) / "bathymetry_metadata.json")
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    if progress_callback:
        progress_callback(1.0, "Bathymetry merge complete!")

    return {
        "heightmap_path": heightmap_path,
        "geotiff_path": geotiff_path,
        "water_mask_path": water_mask_path,
        "metadata_path": meta_path,
        "norm_min": norm_min,
        "norm_max": norm_max,
        "ue5_scales": ue5_scales,
        "water_features": water_feature_count,
        "water_pixels": water_pixel_count,
        "water_coverage_pct": water_coverage_pct,
        "bathymetry_source": bathymetry_stats.get("source", bathymetry_source) if bathymetry_stats else bathymetry_source,
        "max_depth_m": bathymetry_stats.get("max_depth_m") if bathymetry_stats else None,
        "mean_depth_m": bathymetry_stats.get("mean_depth_m") if bathymetry_stats else None,
    }
