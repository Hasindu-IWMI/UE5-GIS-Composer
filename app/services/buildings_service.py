"""
Building footprint extraction service.

Downloads buildings from OpenStreetMap via osmnx, computes geometry properties
(rotation, width, length via minimum rotated rectangle), transforms centroids
to Unreal Engine 5 coordinates, and exports CSV + GeoJSON.

Supports:
  - OSM building tags (via Overpass API through osmnx)
  - Auto UTM projection for accurate metric calculations
  - UE5 coordinate system: meters → centimeters, origin at bbox centroid

Output CSV columns:
  OSM_ID, Latitude, Longitude, UE_X, UE_Y, UE_Z,
  Rotation, Width_M, Length_M, Width_CM, Length_CM,
  Height_M, Height_CM, Building_Type
"""

import math
import os
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd

from app.core.geo import auto_utm_for_bbox


def _calculate_geometry_properties(geom) -> tuple[float, float, float]:
    """
    Compute rotation angle, width, and length from minimum rotated rectangle.
    Returns (angle_degrees_0_360, width_meters, length_meters).
    """
    if geom.is_empty:
        return 0.0, 0.0, 0.0

    rect = geom.minimum_rotated_rectangle
    x, y = rect.exterior.coords.xy

    # Compute edge lengths with direction vectors
    edges = []
    for i in range(len(x) - 1):
        dx = x[i + 1] - x[i]
        dy = y[i + 1] - y[i]
        length = math.sqrt(dx ** 2 + dy ** 2)
        edges.append((length, dx, dy))

    # Sort descending by length
    edges.sort(key=lambda e: e[0], reverse=True)

    # Longest edge = length, shortest = width
    length = edges[0][0]
    width = edges[2][0] if len(edges) > 2 else edges[-1][0]

    # Orientation angle of longest edge
    angle = math.degrees(math.atan2(edges[0][2], edges[0][1])) % 360

    return angle, width, length


def _estimate_building_height(tags: dict) -> Optional[float]:
    """
    Estimate building height in meters from OSM tags.
    Priority: height → building:levels → building type defaults.
    """
    # Direct height tag
    if "height" in tags:
        try:
            h = str(tags["height"]).replace("m", "").strip()
            return float(h)
        except (ValueError, TypeError):
            pass

    # Level-based estimation (~3m per level)
    for key in ("building:levels", "levels"):
        if key in tags:
            try:
                return float(tags[key]) * 3.0
            except (ValueError, TypeError):
                pass

    # Type-based defaults
    building_type = tags.get("building", "yes")
    type_defaults = {
        "house": 6.0, "residential": 9.0, "apartments": 15.0,
        "commercial": 12.0, "industrial": 8.0, "retail": 6.0,
        "warehouse": 7.0, "garage": 3.0, "shed": 3.0,
        "hut": 3.0, "cabin": 4.0, "church": 15.0,
        "mosque": 12.0, "temple": 10.0, "school": 9.0,
        "hospital": 15.0, "hotel": 18.0, "office": 15.0,
    }
    return type_defaults.get(str(building_type), 5.0)


def extract_buildings(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    default_height: float = 5.0,
    include_geojson: bool = True,
    progress_callback: Callable = None,
) -> dict:
    """
    Full building extraction pipeline.

    1. Download buildings from OSM for the given bbox
    2. Project to UTM for metric geometry calculations
    3. Compute rotation / width / length per footprint
    4. Transform centroids to UE5 coordinate system
    5. Export CSV (UE5 DataTable-ready) + optional GeoJSON

    Args:
        south/north/west/east: WGS84 bounding box
        output_dir: Where to save output files
        default_height: Fallback height when OSM has no height data (meters)
        include_geojson: Also export raw GeoJSON
        progress_callback: fn(progress_0_to_1, message)

    Returns:
        dict with file paths, counts, and summary stats.
    """
    import osmnx as ox
    import geopandas as gpd
    import pyproj

    os.makedirs(output_dir, exist_ok=True)

    if progress_callback:
        progress_callback(0.05, "Configuring OSM download...")

    # ── Configure osmnx ──
    ox.settings.log_console = False
    ox.settings.use_cache = True
    ox.settings.max_query_area_size = 50_000_000_000
    ox.settings.requests_timeout = 600

    # ── Auto-detect UTM zone ──
    utm_crs = auto_utm_for_bbox(south, north, west, east)
    if progress_callback:
        progress_callback(0.08, f"UTM zone: {utm_crs}")

    # ── Set up coordinate transformer ──
    wgs84 = pyproj.CRS("EPSG:4326")
    utm_proj = pyproj.CRS(utm_crs)
    transformer = pyproj.Transformer.from_crs(wgs84, utm_proj, always_xy=True)

    # Origin = centroid of bounding box (all UE coords relative to this)
    centroid_lon = (west + east) / 2
    centroid_lat = (south + north) / 2
    origin_x, origin_y = transformer.transform(centroid_lon, centroid_lat)

    def to_unreal(lat: float, lon: float):
        tx, ty = transformer.transform(lon, lat)
        ue_x = (tx - origin_x) * 100   # meters → centimeters
        ue_y = -(ty - origin_y) * 100   # invert Y for UE5 left-handed
        return ue_x, ue_y

    # ── Download buildings from OSM ──
    if progress_callback:
        progress_callback(0.10, "Downloading buildings from OpenStreetMap...")

    try:
        buildings = ox.features.features_from_bbox(
            bbox=(west, south, east, north),
            tags={"building": True},
        )
    except Exception as e:
        raise RuntimeError(f"OSM download failed: {e}")

    if buildings.empty:
        return {
            "csv_path": None,
            "geojson_path": None,
            "building_count": 0,
            "message": "No buildings found in this area.",
        }

    total_raw = len(buildings)
    if progress_callback:
        progress_callback(0.35, f"Downloaded {total_raw} raw features. Projecting...")

    # ── Project to UTM for metric geometry ──
    buildings_utm = buildings.to_crs(utm_crs)

    # ── Export GeoJSON (optional) ──
    geojson_path = None
    if include_geojson:
        geojson_path = str(Path(output_dir) / "buildings.geojson")
        buildings_utm.to_file(geojson_path, driver="GeoJSON")
        if progress_callback:
            progress_callback(0.40, "GeoJSON saved. Processing footprints...")

    # ── Process each building polygon ──
    results = []
    count = 0
    total = len(buildings_utm)

    for idx, row in buildings_utm.iterrows():
        count += 1
        if progress_callback and count % 200 == 0:
            pct = 0.40 + 0.50 * (count / total)
            progress_callback(pct, f"Processing buildings... {count}/{total}")

        geom = row.geometry

        # Handle Polygon / MultiPolygon
        polys_utm = []
        if geom.geom_type == "Polygon":
            polys_utm = [geom]
        elif geom.geom_type == "MultiPolygon":
            polys_utm = list(geom.geoms)
        else:
            continue  # skip points, lines, etc.

        # WGS84 geometry (for lat/lon output)
        geom_wgs = buildings.loc[idx].geometry
        polys_wgs = []
        if geom_wgs.geom_type == "Polygon":
            polys_wgs = [geom_wgs]
        elif geom_wgs.geom_type == "MultiPolygon":
            polys_wgs = list(geom_wgs.geoms)

        # Extract tags for height estimation
        tags = {}
        for col in ("building", "height", "building:levels", "levels"):
            val = row.get(col)
            if val is not None and not (isinstance(val, float) and math.isnan(val)):
                tags[col] = val

        height_m = _estimate_building_height(tags)
        if height_m is None:
            height_m = default_height

        building_type = str(tags.get("building", "yes"))

        # Process each polygon part
        for i, poly in enumerate(polys_utm):
            angle, width, length = _calculate_geometry_properties(poly)

            # Centroid in WGS84
            centroid_wgs = polys_wgs[i].centroid if i < len(polys_wgs) else polys_wgs[0].centroid
            ue_x, ue_y = to_unreal(centroid_wgs.y, centroid_wgs.x)

            # Area in m²
            area_m2 = poly.area

            osm_id = idx[1] if isinstance(idx, tuple) else idx

            results.append({
                "Name": f"bldg_{osm_id}_{i}",  # UE5 DataTable row name
                "OSM_ID": osm_id,
                "Latitude": round(centroid_wgs.y, 8),
                "Longitude": round(centroid_wgs.x, 8),
                "UE_X": round(ue_x, 2),
                "UE_Y": round(ue_y, 2),
                "UE_Z": 0.0,  # ground level; adjust from heightmap
                "Rotation": round(angle, 2),
                "Width_M": round(width, 2),
                "Length_M": round(length, 2),
                "Height_M": round(height_m, 2),
                "Width_CM": round(width * 100, 1),
                "Length_CM": round(length * 100, 1),
                "Height_CM": round(height_m * 100, 1),
                "Area_M2": round(area_m2, 2),
                "Building_Type": building_type,
            })

    if progress_callback:
        progress_callback(0.92, f"Exporting {len(results)} buildings to CSV...")

    # ── Export CSV ──
    df = pd.DataFrame(results)

    # Reorder columns: Name first (UE5 DataTable requirement)
    col_order = [
        "Name", "OSM_ID", "Latitude", "Longitude",
        "UE_X", "UE_Y", "UE_Z", "Rotation",
        "Width_M", "Length_M", "Height_M",
        "Width_CM", "Length_CM", "Height_CM",
        "Area_M2", "Building_Type",
    ]
    df = df[[c for c in col_order if c in df.columns]]

    csv_path = str(Path(output_dir) / "building_footprints.csv")
    df.to_csv(csv_path, index=False)

    if progress_callback:
        progress_callback(0.98, "Building extraction complete!")

    return {
        "csv_path": csv_path,
        "geojson_path": geojson_path,
        "building_count": len(df),
        "raw_features": total_raw,
        "utm_crs": utm_crs,
        "origin_utm": {"x": round(origin_x, 2), "y": round(origin_y, 2)},
        "origin_wgs84": {"lat": centroid_lat, "lon": centroid_lon},
        "stats": {
            "avg_width_m": round(df["Width_M"].mean(), 1) if len(df) > 0 else 0,
            "avg_length_m": round(df["Length_M"].mean(), 1) if len(df) > 0 else 0,
            "avg_height_m": round(df["Height_M"].mean(), 1) if len(df) > 0 else 0,
            "total_area_m2": round(df["Area_M2"].sum(), 0) if len(df) > 0 else 0,
            "building_types": df["Building_Type"].value_counts().head(10).to_dict() if len(df) > 0 else {},
        },
    }
