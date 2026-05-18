"""
Road network extraction service.

Downloads road network from OpenStreetMap via osmnx, extracts spline points
from each road segment, transforms to UE5 coordinates, and exports
a CSV ready for UE5 Spline PCG or DataTable import.

Supports:
  - All OSM highway types (motorway, trunk, primary, secondary, tertiary,
    residential, service, footway, cycleway, etc.)
  - Auto UTM projection for metric accuracy
  - Road type filtering
  - Configurable road width estimation from OSM tags

Output CSV columns (UE5 DataTable-ready):
  Name, SplineID, PointIndex, X, Y, Z, RoadType, RoadName, Lanes, Width_CM,
  OneWay, SpeedLimit, SegmentLength_M
"""

import os
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from app.core.geo import auto_utm_for_bbox


# Default road widths by type (meters) when OSM has no width tag
ROAD_WIDTH_DEFAULTS = {
    "motorway": 12.0,
    "trunk": 10.0,
    "primary": 8.0,
    "secondary": 7.0,
    "tertiary": 6.0,
    "unclassified": 5.0,
    "residential": 5.0,
    "service": 4.0,
    "living_street": 4.0,
    "pedestrian": 3.0,
    "footway": 2.0,
    "cycleway": 2.0,
    "path": 1.5,
    "track": 3.0,
    "motorway_link": 6.0,
    "trunk_link": 5.0,
    "primary_link": 5.0,
    "secondary_link": 5.0,
    "tertiary_link": 4.5,
}

# OSM road types grouped by category for filtering
ROAD_CATEGORIES = {
    "major": ["motorway", "trunk", "primary", "secondary",
              "motorway_link", "trunk_link", "primary_link", "secondary_link"],
    "minor": ["tertiary", "unclassified", "residential", "living_street",
              "tertiary_link"],
    "service": ["service"],
    "paths": ["footway", "cycleway", "path", "pedestrian", "track"],
}


def _get_first(val):
    """If val is a list (OSM can return lists for some tags), take first item."""
    if isinstance(val, list):
        return val[0] if val else ""
    return val


def _estimate_road_width(row) -> float:
    """Estimate road width in meters from OSM tags."""
    # Direct width tag
    width = row.get("width")
    if width is not None:
        try:
            return float(str(width).replace("m", "").strip())
        except (ValueError, TypeError):
            pass

    # Lane-based estimation
    lanes = row.get("lanes")
    if lanes is not None:
        try:
            return float(_get_first(lanes)) * 3.5
        except (ValueError, TypeError):
            pass

    # Type-based default
    highway = _get_first(row.get("highway", "unclassified"))
    return ROAD_WIDTH_DEFAULTS.get(str(highway), 5.0)


def extract_roads(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    network_type: str = "all",
    road_filter: Optional[list[str]] = None,
    simplify: bool = True,
    progress_callback: Callable = None,
) -> dict:
    """
    Full road extraction pipeline.

    1. Download road network graph from OSM
    2. Project to UTM for metric accuracy
    3. Extract spline points per road segment
    4. Transform to UE5 coordinate system
    5. Export CSV (UE5 DataTable / Spline PCG-ready)

    Args:
        south/north/west/east: WGS84 bounding box
        output_dir: Where to save output files
        network_type: osmnx network type ('all', 'drive', 'walk', 'bike')
        road_filter: Optional list of road categories to include
                     (from: 'major', 'minor', 'service', 'paths')
                     None = include all
        simplify: Simplify graph topology (recommended)
        progress_callback: fn(progress_0_to_1, message)

    Returns:
        dict with file paths, counts, and summary stats.
    """
    import osmnx as ox
    from pyproj import Transformer
    from shapely.geometry import box, LineString, MultiLineString

    os.makedirs(output_dir, exist_ok=True)

    if progress_callback:
        progress_callback(0.05, "Configuring road network download...")

    # ── Configure osmnx ──
    ox.settings.log_console = False
    ox.settings.use_cache = True
    ox.settings.max_query_area_size = 50_000_000_000
    ox.settings.requests_timeout = 600

    # ── Download road network ──
    if progress_callback:
        progress_callback(0.08, f"Downloading {network_type} road network from OSM...")

    try:
        study_area = box(west, south, east, north)
        G = ox.graph_from_polygon(study_area, network_type=network_type, simplify=simplify)
    except Exception as e:
        raise RuntimeError(f"Road network download failed: {e}")

    if G.number_of_edges() == 0:
        return {
            "csv_path": None,
            "road_count": 0,
            "point_count": 0,
            "message": "No roads found in this area.",
        }

    if progress_callback:
        progress_callback(0.35, f"Downloaded {G.number_of_edges()} edges. Projecting to UTM...")

    # ── Project to UTM ──
    G_proj = ox.project_graph(G)
    crs_proj = G_proj.graph["crs"]

    # Convert to GeoDataFrame (edges only)
    gdf_edges = ox.graph_to_gdfs(G_proj, nodes=False, edges=True)

    # ── Setup UE5 coordinate transformer ──
    # Use ORIGINAL bbox center as origin (matches landscape from heightmap tool)
    transformer = Transformer.from_crs("EPSG:4326", crs_proj, always_xy=True)
    center_lon = (west + east) / 2
    center_lat = (south + north) / 2
    origin_x, origin_y = transformer.transform(center_lon, center_lat)

    utm_crs = auto_utm_for_bbox(south, north, west, east)

    if progress_callback:
        progress_callback(0.40, f"Processing {len(gdf_edges)} road segments...")

    # ── Build allowed types filter ──
    allowed_types = None
    if road_filter:
        allowed_types = set()
        for cat in road_filter:
            if cat in ROAD_CATEGORIES:
                allowed_types.update(ROAD_CATEGORIES[cat])
            else:
                # Allow direct type names too
                allowed_types.add(cat)

    # ── Process each road segment ──
    csv_rows = []
    road_counter = 0
    skipped = 0
    total = len(gdf_edges)
    road_type_counts = {}

    for edge_idx, row in gdf_edges.iterrows():
        geometry = row.geometry
        highway_type = _get_first(row.get("highway", "unclassified"))

        # Apply filter
        if allowed_types and str(highway_type) not in allowed_types:
            skipped += 1
            continue

        road_counter += 1

        # Progress
        if progress_callback and road_counter % 500 == 0:
            pct = 0.40 + 0.50 * (road_counter / total)
            progress_callback(pct, f"Processing roads... {road_counter}/{total}")

        # Road metadata
        road_name = _get_first(row.get("name", ""))
        if road_name is None or (isinstance(road_name, float) and pd.isna(road_name)):
            road_name = ""

        oneway = row.get("oneway", False)
        if isinstance(oneway, str):
            oneway = oneway.lower() in ("true", "yes", "1")

        maxspeed = row.get("maxspeed")
        if maxspeed is not None:
            try:
                maxspeed = int(str(_get_first(maxspeed)).replace("mph", "").replace("km/h", "").strip())
            except (ValueError, TypeError):
                maxspeed = 0
        else:
            maxspeed = 0

        lanes = row.get("lanes")
        try:
            lanes_int = int(float(_get_first(lanes))) if lanes is not None else 0
        except (ValueError, TypeError):
            lanes_int = 0

        width_m = _estimate_road_width(row)

        # Count types
        rt = str(highway_type)
        road_type_counts[rt] = road_type_counts.get(rt, 0) + 1

        # ── Extract spline points ──
        def process_linestring(ls: LineString, spline_id: int):
            coords = list(ls.coords)
            for pt_idx, (x_m, y_m) in enumerate(coords):
                # Transform to UE5 coordinates:
                # 1. Offset from bbox center (matches heightmap origin)
                # 2. Scale meters → centimeters
                # 3. Invert Y axis for UE5 left-handed coordinate system
                ue_x = (x_m - origin_x) * 100
                ue_y = -((y_m - origin_y) * 100)
                ue_z = 0.0  # ground level; adjust with heightmap Z sampling

                csv_rows.append({
                    "Name": f"rd{spline_id}_{pt_idx}",
                    "SplineID": spline_id,
                    "PointIndex": pt_idx,
                    "X": round(ue_x, 2),
                    "Y": round(ue_y, 2),
                    "Z": ue_z,
                    "RoadType": rt,
                    "RoadName": str(road_name),
                    "Lanes": lanes_int,
                    "Width_CM": round(width_m * 100, 1),
                    "OneWay": oneway,
                    "SpeedLimit": maxspeed,
                })

        if isinstance(geometry, LineString):
            process_linestring(geometry, road_counter)
        elif isinstance(geometry, MultiLineString):
            for part in geometry.geoms:
                process_linestring(part, road_counter)

    if progress_callback:
        progress_callback(0.92, f"Exporting {len(csv_rows)} spline points...")

    # ── Export CSV ──
    df = pd.DataFrame(csv_rows)

    # Ensure column order (Name first for UE5 DataTable)
    col_order = [
        "Name", "SplineID", "PointIndex",
        "X", "Y", "Z",
        "RoadType", "RoadName", "Lanes", "Width_CM",
        "OneWay", "SpeedLimit",
    ]
    df = df[[c for c in col_order if c in df.columns]]

    csv_path = str(Path(output_dir) / "road_splines.csv")
    df.to_csv(csv_path, index=False)

    # ── Summary stats ──
    unique_splines = df["SplineID"].nunique() if len(df) > 0 else 0

    # Compute total road length in km
    total_length_km = 0
    if len(df) > 0:
        for sid, grp in df.groupby("SplineID"):
            pts = grp.sort_values("PointIndex")
            xs = pts["X"].values / 100  # back to meters for length calc
            ys = pts["Y"].values / 100
            for i in range(1, len(xs)):
                dx = xs[i] - xs[i - 1]
                dy = ys[i] - ys[i - 1]
                total_length_km += (dx ** 2 + dy ** 2) ** 0.5
        total_length_km /= 1000

    if progress_callback:
        progress_callback(0.98, "Road extraction complete!")

    return {
        "csv_path": csv_path,
        "road_count": unique_splines,
        "point_count": len(df),
        "skipped_by_filter": skipped,
        "total_length_km": round(total_length_km, 2),
        "network_type": network_type,
        "utm_crs": utm_crs,
        "origin_utm": {"x": round(origin_x, 2), "y": round(origin_y, 2)},
        "origin_wgs84": {"lat": center_lat, "lon": center_lon},
        "road_types": road_type_counts,
        "stats": {
            "unique_roads": unique_splines,
            "total_points": len(df),
            "total_length_km": round(total_length_km, 2),
            "avg_points_per_road": round(len(df) / unique_splines, 1) if unique_splines > 0 else 0,
        },
    }
