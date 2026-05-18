"""
River / waterway extraction service.

Downloads waterway features from OpenStreetMap, extracts spline points
from each segment, samples SRTM 30m DEM for elevation at each vertex,
and computes per-segment hydraulic attributes needed for Manning's
equation:

    Q = (1/n) × A × R^(2/3) × S^(1/2)

where:
    Q = discharge (m³/s)
    n = Manning's roughness coefficient
    A = cross-section area (m²)
    R = hydraulic radius (m)
    S = channel bed slope (m/m)

Attributes computed per spline point / segment:
  - Width (from OSM tags or type-based estimation)
  - Depth (from DEM cross-section analysis: bank elevation − bed elevation)
  - Slope (elevation drop / horizontal distance between consecutive points)
  - BankElevation, BedElevation (sampled from DEM)
  - CrossSectionArea (trapezoidal approximation)
  - HydraulicRadius (A / wetted perimeter)
  - ManningN (roughness coefficient by waterway type)

Output CSV columns (UE5 DataTable-ready):
  Name, SplineID, PointIndex, X, Y, Z,
  WaterwayType, WaterwayName,
  Width_CM, Width_M, Depth_M,
  Slope, BankElevation_M, BedElevation_M,
  CrossSectionArea_M2, HydraulicRadius_M, ManningN,
  SegmentLength_M, CumulativeLength_M
"""

import os
import math
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from app.core.geo import auto_utm_for_bbox


# ─── Default waterway widths by type (meters) ────────────

WATERWAY_WIDTH_DEFAULTS = {
    "river": 30.0,
    "canal": 10.0,
    "stream": 3.0,
    "drain": 2.0,
    "ditch": 1.5,
    "brook": 2.0,
    "creek": 4.0,
    "tidal_channel": 15.0,
    "rapids": 12.0,
    "waterfall": 8.0,
}

# ─── Manning's roughness coefficient by waterway type ─────

MANNING_N_DEFAULTS = {
    "river": 0.035,         # natural river, clean, straight
    "canal": 0.022,         # lined canal
    "stream": 0.040,        # natural stream, some weeds
    "drain": 0.020,         # concrete-lined drain
    "ditch": 0.025,         # earth ditch, clean
    "brook": 0.045,         # small brook, some stones
    "creek": 0.038,         # natural creek
    "tidal_channel": 0.030, # tidal
    "rapids": 0.060,        # rough rocky rapids
    "waterfall": 0.070,     # very rough
}

# ─── Waterway categories for filtering ────────────────────

WATERWAY_CATEGORIES = {
    "major": ["river", "canal", "tidal_channel"],
    "minor": ["stream", "creek", "brook"],
    "drainage": ["drain", "ditch"],
    "all_named": [],  # special: any waterway with a name tag
}


def _get_first(val):
    """If val is a list (OSM can return lists for some tags), take first item."""
    if isinstance(val, list):
        return val[0] if val else ""
    return val


def _estimate_waterway_width(row) -> float:
    """Estimate waterway width in meters from OSM tags."""
    # Direct width tag
    width = row.get("width")
    if width is not None:
        try:
            return float(str(width).replace("m", "").strip())
        except (ValueError, TypeError):
            pass

    # Type-based default
    wtype = _get_first(row.get("waterway", "stream"))
    return WATERWAY_WIDTH_DEFAULTS.get(str(wtype), 5.0)


def _sample_dem_elevation(dem_array: np.ndarray, dem_transform,
                          x_coords: np.ndarray, y_coords: np.ndarray) -> np.ndarray:
    """
    Sample DEM elevation at given projected coordinates.

    Args:
        dem_array: 2D numpy array of elevation values
        dem_transform: rasterio Affine transform of the DEM
        x_coords: array of x (easting) coordinates in DEM CRS
        y_coords: array of y (northing) coordinates in DEM CRS

    Returns:
        Array of elevation values at the given coordinates
    """
    from rasterio.transform import rowcol

    rows, cols = rowcol(dem_transform, x_coords, y_coords)
    rows = np.array(rows, dtype=int)
    cols = np.array(cols, dtype=int)

    h, w = dem_array.shape
    rows = np.clip(rows, 0, h - 1)
    cols = np.clip(cols, 0, w - 1)

    return dem_array[rows, cols]


def _sample_cross_section_depth(
    dem_array: np.ndarray, dem_transform,
    center_x: float, center_y: float,
    direction_x: float, direction_y: float,
    width_m: float,
    num_samples: int = 11,
) -> tuple[float, float, float]:
    """
    Sample a cross-section perpendicular to the river direction to estimate
    bank elevation and bed depth from DEM.

    The cross-section is sampled perpendicular to the flow direction,
    spanning the estimated width on each side. Bank elevation is taken
    as the max of the outer samples, bed elevation as the min of the
    center samples.

    Args:
        dem_array: 2D elevation array
        dem_transform: rasterio Affine transform
        center_x, center_y: river centerline point (in DEM CRS)
        direction_x, direction_y: flow direction vector (normalized)
        width_m: estimated river width
        num_samples: number of cross-section sample points

    Returns:
        (bank_elevation, bed_elevation, depth) in meters
    """
    # Perpendicular direction (rotate 90°)
    perp_x = -direction_y
    perp_y = direction_x

    # Sample points across the channel, extending slightly beyond width
    half_span = width_m * 0.75  # sample 1.5× width total
    offsets = np.linspace(-half_span, half_span, num_samples)

    xs = center_x + offsets * perp_x
    ys = center_y + offsets * perp_y

    elevations = _sample_dem_elevation(dem_array, dem_transform, xs, ys)
    valid = elevations[~np.isnan(elevations)]

    if len(valid) < 3:
        return 0.0, 0.0, 0.0

    # Bank elevation: average of outer 25% samples (both sides)
    quarter = max(1, len(valid) // 4)
    bank_samples = np.concatenate([valid[:quarter], valid[-quarter:]])
    bank_elev = float(np.mean(bank_samples))

    # Bed elevation: minimum of center 50% samples
    center_start = len(valid) // 4
    center_end = len(valid) - len(valid) // 4
    center_samples = valid[center_start:center_end]
    bed_elev = float(np.min(center_samples))

    depth = max(0.0, bank_elev - bed_elev)

    return bank_elev, bed_elev, depth


def _fetch_dem_for_bbox(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    progress_callback: Callable = None,
) -> tuple[np.ndarray, object, str]:
    """
    Fetch SRTM 30m DEM for the bounding box using OpenTopography or
    fall back to rasterio's SRTM virtual dataset.

    Returns (dem_array, dem_transform, dem_crs_string).
    """
    import rasterio
    from rasterio.merge import merge
    from rasterio.warp import calculate_default_transform, reproject, Resampling
    from rasterio.transform import from_bounds

    if progress_callback:
        progress_callback(0.10, "Fetching SRTM 30m DEM for river analysis...")

    # Try using elevation package (SRTM) - it tiles seamlessly
    dem_path = str(Path(output_dir) / "river_dem_srtm30.tif")

    try:
        import elevation
        # Add small buffer around bbox for cross-section sampling at edges
        buffer_deg = 0.005  # ~500m buffer
        elevation.clip(
            bounds=(west - buffer_deg, south - buffer_deg,
                    east + buffer_deg, north + buffer_deg),
            output=dem_path,
            product='SRTM1',  # 30m SRTM
        )
    except Exception:
        # Fallback: try fetching via OpenTopography-style direct SRTM
        try:
            import requests as req_lib
            srtm_url = "https://portal.opentopography.org/API/globaldem"
            buffer_deg = 0.005
            params = {
                "demtype": "SRTMGL1",
                "south": south - buffer_deg,
                "north": north + buffer_deg,
                "west": west - buffer_deg,
                "east": east + buffer_deg,
                "outputFormat": "GTiff",
            }
            # Try without API key first (SRTM is often free-tier)
            resp = req_lib.get(srtm_url, params=params, timeout=120)
            if resp.status_code == 200:
                ct = resp.headers.get("Content-Type", "")
                if "tiff" in ct.lower() or "octet" in ct.lower():
                    with open(dem_path, "wb") as f:
                        f.write(resp.content)
        except Exception:
            pass

    # If we got a DEM file, load it
    if os.path.exists(dem_path) and os.path.getsize(dem_path) > 100:
        with rasterio.open(dem_path) as src:
            dem_array = src.read(1).astype(np.float32)
            dem_transform = src.transform
            dem_crs = str(src.crs)

        # Clean nodata
        dem_array[dem_array < -500] = np.nan
        dem_array[dem_array > 9000] = np.nan

        if progress_callback:
            progress_callback(0.20, f"DEM loaded: {dem_array.shape[0]}×{dem_array.shape[1]} pixels")

        return dem_array, dem_transform, dem_crs

    # If no DEM available, return None (will skip depth/slope from DEM)
    if progress_callback:
        progress_callback(0.20, "No SRTM DEM available — using OSM-only estimation")

    return None, None, None


def _load_existing_dem(output_dir: str) -> tuple:
    """
    Try to load an already-processed DEM GeoTIFF from the output directory.
    This reuses the DEM that the user may have already fetched via the DEM tool.
    """
    import rasterio

    # Check for existing processed DEM files
    candidates = [
        "elevation_processed.tif",
        "dem_COP30_raw.tif",
        "dem_SRTMGL1_raw.tif",
        "dem_SRTMGL3_raw.tif",
        "dem_NASADEM_raw.tif",
        "dem_COP90_raw.tif",
    ]

    for fname in candidates:
        path = str(Path(output_dir) / fname)
        if os.path.exists(path) and os.path.getsize(path) > 100:
            try:
                with rasterio.open(path) as src:
                    dem_array = src.read(1).astype(np.float32)
                    dem_transform = src.transform
                    dem_crs = str(src.crs)

                dem_array[dem_array < -500] = np.nan
                dem_array[dem_array > 9000] = np.nan

                return dem_array, dem_transform, dem_crs
            except Exception:
                continue

    return None, None, None


def extract_rivers(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    waterway_filter: Optional[list[str]] = None,
    include_dem_analysis: bool = True,
    min_segment_length_m: float = 0.0,
    progress_callback: Callable = None,
) -> dict:
    """
    Full river extraction pipeline.

    1. Download waterway features from OSM
    2. Project to UTM for metric accuracy
    3. Load/fetch SRTM 30m DEM for elevation sampling
    4. Extract spline points per waterway segment
    5. Sample DEM at each vertex for bank/bed elevation
    6. Compute per-segment slope, depth, cross-section area,
       hydraulic radius, and Manning's N
    7. Transform to UE5 coordinate system
    8. Export CSV (UE5 DataTable / Spline PCG-ready)

    Args:
        south/north/west/east: WGS84 bounding box
        output_dir: Where to save output files
        waterway_filter: Optional list of categories to include
                        ('major', 'minor', 'drainage').
                        None = include all waterways.
        include_dem_analysis: Whether to sample DEM for depth/slope
        min_segment_length_m: Skip segments shorter than this
        progress_callback: fn(progress_0_to_1, message)

    Returns:
        dict with file paths, counts, and summary stats.
    """
    import osmnx as ox
    from pyproj import Transformer
    from shapely.geometry import box, LineString, MultiLineString

    os.makedirs(output_dir, exist_ok=True)

    if progress_callback:
        progress_callback(0.02, "Configuring waterway download...")

    # ── Configure osmnx ──
    ox.settings.log_console = False
    ox.settings.use_cache = True
    ox.settings.max_query_area_size = 50_000_000_000
    ox.settings.requests_timeout = 600

    # ── Download waterway features from OSM ──
    if progress_callback:
        progress_callback(0.05, "Downloading waterway features from OSM...")

    try:
        study_area = box(west, south, east, north)

        # Fetch waterway linestrings via osmnx geometry features
        tags = {"waterway": True}
        gdf_waterways = ox.features_from_polygon(study_area, tags=tags)
    except Exception as e:
        raise RuntimeError(f"Waterway download failed: {e}")

    # Filter to only LineString/MultiLineString geometries (skip points, polygons)
    geom_mask = gdf_waterways.geometry.geom_type.isin(["LineString", "MultiLineString"])
    gdf_lines = gdf_waterways[geom_mask].copy()

    if len(gdf_lines) == 0:
        return {
            "csv_path": None,
            "river_count": 0,
            "point_count": 0,
            "message": "No waterway lines found in this area.",
        }

    if progress_callback:
        progress_callback(0.25, f"Found {len(gdf_lines)} waterway segments. Projecting to UTM...")

    # ── Project to UTM ──
    utm_crs = auto_utm_for_bbox(south, north, west, east)
    gdf_proj = gdf_lines.to_crs(utm_crs)

    # ── Setup UE5 coordinate transformer ──
    transformer = Transformer.from_crs("EPSG:4326", utm_crs, always_xy=True)
    center_lon = (west + east) / 2
    center_lat = (south + north) / 2
    origin_x, origin_y = transformer.transform(center_lon, center_lat)

    # ── Load DEM for elevation analysis ──
    dem_array = None
    dem_transform = None
    dem_crs = None

    if include_dem_analysis:
        if progress_callback:
            progress_callback(0.28, "Loading DEM for depth/slope analysis...")

        # First try to reuse an existing DEM from the output directory
        dem_array, dem_transform, dem_crs = _load_existing_dem(output_dir)

        if dem_array is not None:
            if progress_callback:
                progress_callback(0.32, f"Reusing existing DEM ({dem_array.shape[0]}×{dem_array.shape[1]})")
        else:
            # Try fetching fresh SRTM
            dem_array, dem_transform, dem_crs = _fetch_dem_for_bbox(
                south, north, west, east, output_dir, progress_callback
            )

    has_dem = dem_array is not None

    # If DEM is in a different CRS than UTM, we need a transformer for sampling
    dem_transformer = None
    if has_dem and dem_crs and dem_crs != utm_crs:
        dem_transformer = Transformer.from_crs(utm_crs, dem_crs, always_xy=True)

    # ── Build allowed waterway types filter ──
    allowed_types = None
    if waterway_filter:
        allowed_types = set()
        for cat in waterway_filter:
            if cat in WATERWAY_CATEGORIES:
                allowed_types.update(WATERWAY_CATEGORIES[cat])
            else:
                # Allow direct type names too
                allowed_types.add(cat)

    if progress_callback:
        progress_callback(0.35, f"Processing {len(gdf_proj)} waterway segments...")

    # ── Process each waterway segment ──
    csv_rows = []
    river_counter = 0
    skipped = 0
    total = len(gdf_proj)
    waterway_type_counts = {}

    for idx, row in gdf_proj.iterrows():
        geometry = row.geometry
        waterway_type = _get_first(row.get("waterway", "stream"))

        # Apply filter
        if allowed_types and str(waterway_type) not in allowed_types:
            skipped += 1
            continue

        # Check minimum segment length
        if geometry.length < min_segment_length_m:
            skipped += 1
            continue

        river_counter += 1

        # Progress
        if progress_callback and river_counter % 200 == 0:
            pct = 0.35 + 0.50 * (river_counter / total)
            progress_callback(pct, f"Processing waterways... {river_counter}/{total}")

        # Waterway metadata
        ww_name = _get_first(row.get("name", ""))
        if ww_name is None or (isinstance(ww_name, float) and pd.isna(ww_name)):
            ww_name = ""

        width_m = _estimate_waterway_width(row)
        manning_n = MANNING_N_DEFAULTS.get(str(waterway_type), 0.035)

        # Count types
        wt = str(waterway_type)
        waterway_type_counts[wt] = waterway_type_counts.get(wt, 0) + 1

        # ── Extract spline points ──
        def process_linestring(ls: LineString, spline_id: int):
            coords = list(ls.coords)
            if len(coords) < 2:
                return

            # Pre-compute all elevations if DEM available
            bank_elevations = np.zeros(len(coords))
            bed_elevations = np.zeros(len(coords))
            depths = np.zeros(len(coords))

            if has_dem:
                # Convert UTM coords to DEM CRS for sampling
                xs_utm = np.array([c[0] for c in coords])
                ys_utm = np.array([c[1] for c in coords])

                if dem_transformer:
                    xs_dem, ys_dem = dem_transformer.transform(xs_utm, ys_utm)
                else:
                    xs_dem, ys_dem = xs_utm, ys_utm

                # Sample center-line elevation (bed proxy)
                centerline_elevs = _sample_dem_elevation(
                    dem_array, dem_transform, xs_dem, ys_dem
                )

                # For each point, compute cross-section depth
                for i in range(len(coords)):
                    # Compute flow direction vector at this point
                    if i < len(coords) - 1:
                        dx = coords[i + 1][0] - coords[i][0]
                        dy = coords[i + 1][1] - coords[i][1]
                    else:
                        dx = coords[i][0] - coords[i - 1][0]
                        dy = coords[i][1] - coords[i - 1][1]

                    dist = math.sqrt(dx * dx + dy * dy)
                    if dist > 0:
                        dir_x, dir_y = dx / dist, dy / dist
                    else:
                        dir_x, dir_y = 1.0, 0.0

                    if dem_transformer:
                        cx, cy = dem_transformer.transform(
                            np.array([coords[i][0]]),
                            np.array([coords[i][1]])
                        )
                        cx, cy = float(cx[0]), float(cy[0])
                        # Direction also needs rotation for DEM CRS
                        # Use a small offset to get direction in DEM CRS
                        p1x, p1y = dem_transformer.transform(
                            np.array([coords[i][0]]),
                            np.array([coords[i][1]])
                        )
                        p2x, p2y = dem_transformer.transform(
                            np.array([coords[i][0] + dir_x]),
                            np.array([coords[i][1] + dir_y])
                        )
                        d_dx = float(p2x[0] - p1x[0])
                        d_dy = float(p2y[0] - p1y[0])
                        d_dist = math.sqrt(d_dx * d_dx + d_dy * d_dy)
                        if d_dist > 0:
                            dir_x_dem, dir_y_dem = d_dx / d_dist, d_dy / d_dist
                        else:
                            dir_x_dem, dir_y_dem = dir_x, dir_y
                    else:
                        cx, cy = coords[i][0], coords[i][1]
                        dir_x_dem, dir_y_dem = dir_x, dir_y

                    bank_e, bed_e, depth = _sample_cross_section_depth(
                        dem_array, dem_transform,
                        cx, cy,
                        dir_x_dem, dir_y_dem,
                        width_m,
                        num_samples=11,
                    )

                    bank_elevations[i] = bank_e
                    bed_elevations[i] = bed_e
                    depths[i] = depth

                    # If cross-section didn't yield a meaningful depth,
                    # use a fraction of width as fallback
                    if depth < 0.1:
                        depths[i] = width_m * 0.08  # typical depth/width ratio
                        bed_e_fallback = centerline_elevs[i] if not np.isnan(centerline_elevs[i]) else 0
                        bed_elevations[i] = bed_e_fallback
                        bank_elevations[i] = bed_e_fallback + depths[i]

            # Build CSV rows for each point
            cumulative_length = 0.0

            for pt_idx in range(len(coords)):
                x_m, y_m = coords[pt_idx][0], coords[pt_idx][1]

                # Segment length and slope
                seg_length = 0.0
                slope = 0.0

                if pt_idx > 0:
                    dx = x_m - coords[pt_idx - 1][0]
                    dy = y_m - coords[pt_idx - 1][1]
                    seg_length = math.sqrt(dx * dx + dy * dy)
                    cumulative_length += seg_length

                    if has_dem and seg_length > 0:
                        elev_drop = bed_elevations[pt_idx - 1] - bed_elevations[pt_idx]
                        slope = elev_drop / seg_length
                        # Clamp to reasonable range (0 to 0.2 = 20% grade)
                        slope = max(0.0, min(0.2, slope))

                # Depth at this point
                depth_here = depths[pt_idx] if has_dem else width_m * 0.08

                # Cross-section area (trapezoidal approximation)
                # Assume trapezoidal with side slopes ~2:1
                bottom_width = max(0.1, width_m - 2 * depth_here)
                cross_area = (bottom_width + width_m) / 2 * depth_here

                # Wetted perimeter (trapezoidal)
                side_length = math.sqrt(depth_here ** 2 + ((width_m - bottom_width) / 2) ** 2)
                wetted_perimeter = bottom_width + 2 * side_length

                # Hydraulic radius
                hydraulic_radius = cross_area / wetted_perimeter if wetted_perimeter > 0 else 0

                # Transform to UE5 coordinates
                ue_x = (x_m - origin_x) * 100
                ue_y = -((y_m - origin_y) * 100)

                # Z from DEM bank elevation (for spline placement on terrain)
                if has_dem and bank_elevations[pt_idx] > 0:
                    # Z relative to some reference — keep as real elevation
                    # for now; UE5 adjustment happens at import time
                    ue_z = 0.0  # ground level; spline sits on terrain
                else:
                    ue_z = 0.0

                csv_rows.append({
                    "Name": f"rv{spline_id}_{pt_idx}",
                    "SplineID": spline_id,
                    "PointIndex": pt_idx,
                    "X": round(ue_x, 2),
                    "Y": round(ue_y, 2),
                    "Z": ue_z,
                    "WaterwayType": wt,
                    "WaterwayName": str(ww_name),
                    "Width_CM": round(width_m * 100, 1),
                    "Width_M": round(width_m, 2),
                    "Depth_M": round(depth_here, 3),
                    "Slope": round(slope, 6),
                    "BankElevation_M": round(float(bank_elevations[pt_idx]), 2) if has_dem else 0.0,
                    "BedElevation_M": round(float(bed_elevations[pt_idx]), 2) if has_dem else 0.0,
                    "CrossSectionArea_M2": round(cross_area, 3),
                    "HydraulicRadius_M": round(hydraulic_radius, 4),
                    "ManningN": manning_n,
                    "SegmentLength_M": round(seg_length, 2),
                    "CumulativeLength_M": round(cumulative_length, 2),
                })

        if isinstance(geometry, LineString):
            process_linestring(geometry, river_counter)
        elif isinstance(geometry, MultiLineString):
            for part in geometry.geoms:
                process_linestring(part, river_counter)

    if progress_callback:
        progress_callback(0.90, f"Exporting {len(csv_rows)} spline points...")

    # ── Export CSV ──
    if len(csv_rows) == 0:
        return {
            "csv_path": None,
            "river_count": 0,
            "point_count": 0,
            "message": "No waterway segments matched filters.",
        }

    df = pd.DataFrame(csv_rows)

    # Ensure column order (Name first for UE5 DataTable)
    col_order = [
        "Name", "SplineID", "PointIndex",
        "X", "Y", "Z",
        "WaterwayType", "WaterwayName",
        "Width_CM", "Width_M", "Depth_M",
        "Slope", "BankElevation_M", "BedElevation_M",
        "CrossSectionArea_M2", "HydraulicRadius_M", "ManningN",
        "SegmentLength_M", "CumulativeLength_M",
    ]
    df = df[[c for c in col_order if c in df.columns]]

    csv_path = str(Path(output_dir) / "river_splines.csv")
    df.to_csv(csv_path, index=False)

    # ── Also export a Manning's equation summary CSV ──
    manning_rows = []
    for sid, grp in df.groupby("SplineID"):
        grp_sorted = grp.sort_values("PointIndex")
        avg_slope = grp_sorted["Slope"].mean()
        avg_depth = grp_sorted["Depth_M"].mean()
        avg_width = grp_sorted["Width_M"].mean()
        avg_area = grp_sorted["CrossSectionArea_M2"].mean()
        avg_radius = grp_sorted["HydraulicRadius_M"].mean()
        n = grp_sorted["ManningN"].iloc[0]
        ww_type = grp_sorted["WaterwayType"].iloc[0]
        ww_name = grp_sorted["WaterwayName"].iloc[0]
        total_len = grp_sorted["CumulativeLength_M"].max()

        # Manning's equation: Q = (1/n) * A * R^(2/3) * S^(1/2)
        if avg_slope > 0 and avg_radius > 0 and n > 0:
            manning_q = (1.0 / n) * avg_area * (avg_radius ** (2.0 / 3.0)) * (avg_slope ** 0.5)
            manning_v = manning_q / avg_area if avg_area > 0 else 0
        else:
            manning_q = 0.0
            manning_v = 0.0

        manning_rows.append({
            "SplineID": sid,
            "WaterwayType": ww_type,
            "WaterwayName": ww_name,
            "TotalLength_M": round(total_len, 1),
            "AvgWidth_M": round(avg_width, 2),
            "AvgDepth_M": round(avg_depth, 3),
            "AvgSlope": round(avg_slope, 6),
            "AvgCrossSectionArea_M2": round(avg_area, 3),
            "AvgHydraulicRadius_M": round(avg_radius, 4),
            "ManningN": n,
            "ManningQ_M3S": round(manning_q, 3),
            "ManningV_MS": round(manning_v, 3),
        })

    df_manning = pd.DataFrame(manning_rows)
    manning_csv_path = str(Path(output_dir) / "river_manning_summary.csv")
    df_manning.to_csv(manning_csv_path, index=False)

    # ── Summary stats ──
    unique_splines = df["SplineID"].nunique()

    total_length_km = 0
    if len(df) > 0:
        for sid, grp in df.groupby("SplineID"):
            pts = grp.sort_values("PointIndex")
            xs = pts["X"].values / 100  # back to meters
            ys = pts["Y"].values / 100
            for i in range(1, len(xs)):
                dx = xs[i] - xs[i - 1]
                dy = ys[i] - ys[i - 1]
                total_length_km += (dx ** 2 + dy ** 2) ** 0.5
        total_length_km /= 1000

    avg_slope = float(df["Slope"].mean()) if len(df) > 0 else 0
    avg_depth = float(df["Depth_M"].mean()) if len(df) > 0 else 0
    avg_width = float(df["Width_M"].mean()) if len(df) > 0 else 0

    if progress_callback:
        progress_callback(0.98, "River extraction complete!")

    return {
        "csv_path": csv_path,
        "manning_csv_path": manning_csv_path,
        "river_count": unique_splines,
        "point_count": len(df),
        "skipped_by_filter": skipped,
        "total_length_km": round(total_length_km, 2),
        "has_dem_analysis": has_dem,
        "utm_crs": utm_crs,
        "origin_utm": {"x": round(origin_x, 2), "y": round(origin_y, 2)},
        "origin_wgs84": {"lat": center_lat, "lon": center_lon},
        "waterway_types": waterway_type_counts,
        "stats": {
            "unique_rivers": unique_splines,
            "total_points": len(df),
            "total_length_km": round(total_length_km, 2),
            "avg_points_per_river": round(len(df) / unique_splines, 1) if unique_splines > 0 else 0,
            "avg_width_m": round(avg_width, 2),
            "avg_depth_m": round(avg_depth, 3),
            "avg_slope": round(avg_slope, 6),
            "has_dem": has_dem,
        },
    }
