"""
Power infrastructure extraction service.

Downloads electricity poles, transmission towers, and substations from
OpenStreetMap via the Overpass API, transforms to Unreal Engine 5
coordinates, and exports CSV.

Supports:
  - power=pole    (distribution poles — wood, concrete, steel)
  - power=tower   (high-voltage transmission towers / pylons)
  - power=substation (distribution & transmission substations)
  - Auto UTM projection for accurate metric placement
  - UE5 coordinate system: meters → centimeters, origin at bbox centroid

Output CSV columns:
  Name, OSM_ID, InfraType, Latitude, Longitude,
  UE_X, UE_Y, UE_Z, Height_M, Height_CM,
  Material, Voltage, Operator, SubstationType, Ref
"""

import math
import os
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import pandas as pd
import requests

from app.core.geo import auto_utm_for_bbox

OVERPASS_URL = "https://overpass-api.de/api/interpreter"

# Default heights when OSM has no height tag
DEFAULT_HEIGHTS = {
    "pole": 10.0,     # typical distribution pole
    "tower": 30.0,    # typical transmission tower
    "substation": 0.0,
}


def _build_overpass_query(south: float, north: float, west: float, east: float,
                          infra_filter: list[str]) -> str:
    """
    Build Overpass QL query for selected power infrastructure types.
    infra_filter: list of 'pole', 'tower', 'substation'
    """
    b = f"{south},{west},{north},{east}"
    stmts = []

    if "pole" in infra_filter:
        stmts.append(f'node["power"="pole"]({b});')

    if "tower" in infra_filter:
        stmts.append(f'node["power"="tower"]({b});')

    if "substation" in infra_filter:
        # Substations can be nodes, ways, or relations
        stmts.append(f'nwr["power"="substation"]({b});')

    body = "\n      ".join(stmts)
    return f"""
    [out:json][timeout:120];
    (
      {body}
    );
    out body;
    >;
    out skel qt;
    """


def _parse_height(tags: dict, power_type: str) -> float:
    """Parse height from OSM tags, with sensible defaults per type."""
    raw = tags.get("height", "")
    if raw:
        try:
            return float(str(raw).replace("m", "").strip())
        except (ValueError, TypeError):
            pass
    return DEFAULT_HEIGHTS.get(power_type, 10.0)


def extract_power(
    south: float, north: float, west: float, east: float,
    output_dir: str,
    infra_filter: Optional[list[str]] = None,
    include_geojson: bool = False,
    progress_callback: Callable = None,
) -> dict:
    """
    Full power infrastructure extraction pipeline.

    1. Query Overpass API for poles, towers, substations
    2. Project to UTM for accurate UE5 coordinate transforms
    3. Parse OSM tags (height, material, voltage, operator)
    4. Transform to UE5 coordinate system (cm, origin at bbox centroid)
    5. Export CSV (UE5 DataTable-ready)

    Args:
        south/north/west/east: WGS84 bounding box
        output_dir: Where to save output files
        infra_filter: List of types to include: 'pole', 'tower', 'substation'.
                      None = include all three.
        include_geojson: Also export GeoJSON alongside CSV
        progress_callback: fn(progress_0_to_1, message)

    Returns:
        dict with file paths, counts, and summary stats.
    """
    import pyproj

    os.makedirs(output_dir, exist_ok=True)

    if infra_filter is None:
        infra_filter = ["pole", "tower", "substation"]

    if progress_callback:
        progress_callback(0.05, "Configuring power infrastructure query...")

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

    # ── Query Overpass API ──
    if progress_callback:
        filter_label = ", ".join(infra_filter)
        progress_callback(0.10, f"Downloading {filter_label} from OpenStreetMap...")

    query = _build_overpass_query(south, north, west, east, infra_filter)

    try:
        resp = requests.post(OVERPASS_URL, data={"data": query}, timeout=120)
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.Timeout:
        raise RuntimeError("Overpass API timed out. Try a smaller area or retry later.")
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Overpass API request failed: {e}")

    elements = data.get("elements", [])
    total_raw = len(elements)

    if progress_callback:
        progress_callback(0.35, f"Downloaded {total_raw} raw elements. Processing...")

    if total_raw == 0:
        return {
            "csv_path": None,
            "geojson_path": None,
            "total_count": 0,
            "pole_count": 0,
            "tower_count": 0,
            "substation_count": 0,
            "message": "No power infrastructure found in this area.",
        }

    # ── Build node lookup for substation ways ──
    node_lookup = {}
    for el in elements:
        if el["type"] == "node":
            node_lookup[el["id"]] = (el.get("lat"), el.get("lon"))

    # ── Process each element ──
    results = []
    count = 0

    for el in elements:
        tags = el.get("tags", {})
        power_type = tags.get("power", "")

        # Skip bare nodes (skeleton nodes for ways that have no power tag)
        if not power_type:
            continue

        count += 1
        if progress_callback and count % 200 == 0:
            pct = 0.35 + 0.50 * (count / max(total_raw, 1))
            progress_callback(pct, f"Processing power features... {count}")

        lat = None
        lon = None

        # ── Point features (poles, towers, node-substations) ──
        if el["type"] == "node" and power_type in ("pole", "tower", "substation"):
            lat = el.get("lat")
            lon = el.get("lon")

        # ── Way features (substation polygons) → use centroid ──
        elif el["type"] == "way" and power_type == "substation":
            node_ids = el.get("nodes", [])
            coords = [node_lookup[nid] for nid in node_ids
                      if nid in node_lookup and node_lookup[nid][0] is not None]
            if not coords:
                continue
            lat = sum(c[0] for c in coords) / len(coords)
            lon = sum(c[1] for c in coords) / len(coords)

        else:
            continue

        if lat is None or lon is None:
            continue

        ue_x, ue_y = to_unreal(lat, lon)
        height_m = _parse_height(tags, power_type)

        results.append({
            "Name": f"pwr_{el['id']}",
            "OSM_ID": el["id"],
            "InfraType": power_type,
            "Latitude": round(lat, 8),
            "Longitude": round(lon, 8),
            "UE_X": round(ue_x, 2),
            "UE_Y": round(ue_y, 2),
            "UE_Z": 0.0,  # ground level; adjust from heightmap
            "Height_M": round(height_m, 2),
            "Height_CM": round(height_m * 100, 1),
            "Material": str(tags.get("material", "")),
            "Voltage": str(tags.get("voltage", "")),
            "Operator": str(tags.get("operator", "")),
            "SubstationType": str(tags.get("substation", "")),
            "Ref": str(tags.get("ref", "")),
            "Structure": str(tags.get("structure", "")),
            "DisplayName": str(tags.get("name", "")),
        })

    if progress_callback:
        progress_callback(0.90, f"Exporting {len(results)} power features to CSV...")

    # ── Export CSV ──
    df = pd.DataFrame(results)

    col_order = [
        "Name", "OSM_ID", "InfraType", "Latitude", "Longitude",
        "UE_X", "UE_Y", "UE_Z",
        "Height_M", "Height_CM",
        "Material", "Voltage", "Operator",
        "SubstationType", "Structure", "Ref", "DisplayName",
    ]
    df = df[[c for c in col_order if c in df.columns]]

    csv_path = str(Path(output_dir) / "power_infrastructure.csv")
    df.to_csv(csv_path, index=False)

    # ── Optional GeoJSON export ──
    geojson_path = None
    if include_geojson and len(results) > 0:
        try:
            import json
            features = []
            for r in results:
                features.append({
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [r["Longitude"], r["Latitude"]],
                    },
                    "properties": {
                        k: v for k, v in r.items()
                        if k not in ("Latitude", "Longitude")
                    },
                })
            geojson = {"type": "FeatureCollection", "features": features}
            geojson_path = str(Path(output_dir) / "power_infrastructure.geojson")
            with open(geojson_path, "w") as f:
                json.dump(geojson, f, indent=2)
        except Exception:
            geojson_path = None

    if progress_callback:
        progress_callback(0.98, "Power infrastructure extraction complete!")

    # ── Counts by type ──
    type_counts = df["InfraType"].value_counts().to_dict() if len(df) > 0 else {}
    pole_count = type_counts.get("pole", 0)
    tower_count = type_counts.get("tower", 0)
    substation_count = type_counts.get("substation", 0)

    # ── Summary stats ──
    stats = {}
    if len(df) > 0:
        stats["type_breakdown"] = type_counts
        if "Voltage" in df.columns:
            voltage_counts = df[df["Voltage"] != ""]["Voltage"].value_counts().head(5).to_dict()
            stats["voltage_breakdown"] = voltage_counts
        if "Material" in df.columns:
            material_counts = df[df["Material"] != ""]["Material"].value_counts().head(5).to_dict()
            stats["material_breakdown"] = material_counts
        if "Operator" in df.columns:
            operator_counts = df[df["Operator"] != ""]["Operator"].value_counts().head(5).to_dict()
            stats["operator_breakdown"] = operator_counts

    return {
        "csv_path": csv_path,
        "geojson_path": geojson_path,
        "total_count": len(df),
        "pole_count": pole_count,
        "tower_count": tower_count,
        "substation_count": substation_count,
        "raw_elements": total_raw,
        "utm_crs": utm_crs,
        "origin_wgs84": {"lat": centroid_lat, "lon": centroid_lon},
        "stats": stats,
    }
