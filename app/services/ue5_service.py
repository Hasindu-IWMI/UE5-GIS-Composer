"""
Unreal Engine 5 scale calculations, scale advisor, and metadata generation.
"""

import json
from pathlib import Path

from app.core.geo import calc_geo_distances
from app.core.constants import (
    UE5_SIZES,
    UE5_LANDSCAPE_CONFIGS,
    UE5_SCALE_TOLERANCE_IDEAL,
    UE5_SCALE_TOLERANCE_PLAYABLE,
)


def calc_ue5_scales(
    ns_meters: float, ew_meters: float,
    elev_range_m: float, elev_min_m: float, elev_max_m: float,
    ue_size: int,
) -> dict:
    """
    Calculate UE5 Landscape import scale values.
    Returns dict with scale_x, scale_y, scale_z, location_z, etc.

    UE5 conventions:
      - Scale X/Y = cm per vertex (quad spacing). At 100, each quad = 1 m.
      - Scale Z: WorldHeight = (HeightValue - 32768) * ScaleZ / 128.
        Full 16-bit range (0–65535) spans 65535/128 * ScaleZ cm.
      - Location Z: cm offset so heightmap value 0 maps to world Z = 0.

    Always uses independent X/Y scales (no near-square averaging) to
    prevent geographic drift at landscape edges. Even a 0.5% EW/NS
    ratio difference compounds to ~20 m error over an 8 km landscape.
    """
    quads = ue_size - 1

    # ── X / Y scale (always independent — no averaging) ──────────
    scale_x = (ew_meters / quads) * 100.0
    scale_y = (ns_meters / quads) * 100.0

    # ── Z scale ──────────────────────────────────────────────────
    # UE5 maps uint16 0-65535 through the LANDSCAPE_ZSCALE factor:
    #   WorldZ_cm = (HeightValue - 32768) * ScaleZ / 128
    # Full range = 65535 / 128 * ScaleZ = 511.9921875 * ScaleZ cm
    # Solve for ScaleZ: elev_range_m * 100 cm/m = 511.9921875 * ScaleZ
    UE5_Z_RANGE_FACTOR = 65535.0 / 128.0   # = 511.9921875
    scale_z = elev_range_m * 100.0 / UE5_Z_RANGE_FACTOR

    # Location Z: offset the actor so heightmap value 0 (our emin) sits
    # at world Z = 0.  Value 0 produces WorldZ = -(32768/128)*ScaleZ.
    # Setting LocationZ = (32768/128)*ScaleZ cancels it to zero.
    location_z = (32768.0 / 128.0) * scale_z   # = 256 * scale_z

    pixel_spacing = (ew_meters + ns_meters) / 2 / quads

    return {
        "scale_x": round(scale_x, 4),
        "scale_y": round(scale_y, 4),
        "scale_z": round(scale_z, 4),
        "location_z": round(location_z, 4),
        "pixel_spacing_m": round(pixel_spacing, 4),
        "real_world_ns_km": round(ns_meters / 1000, 3),
        "real_world_ew_km": round(ew_meters / 1000, 3),
        "elevation_range_m": round(elev_range_m, 2),
    }


# ─── Scale Advisor ─────────────────────────────────────────

def get_scale_advice(side_m: float, ue_size: int) -> dict:
    """
    Compute scale advisor data for a given real-world side length and UE5 resolution.
    Returns scale value, deviation from 100, rating, and snap-to recommendations.
    """
    quads = ue_size - 1
    native_m = quads  # At Scale=100, native size = quads meters
    scale_xy = (side_m / quads) * 100.0
    deviation = abs(scale_xy - 100.0)

    # Rating
    if deviation <= UE5_SCALE_TOLERANCE_IDEAL:
        rating = "perfect"
        message = "Scale ≈ 100 — actors will be correctly sized"
    elif deviation <= UE5_SCALE_TOLERANCE_PLAYABLE:
        rating = "acceptable"
        message = f"Scale {scale_xy:.1f} — minor deviation, acceptable for most use cases"
    else:
        rating = "mismatch"
        message = f"Scale {scale_xy:.1f} — significant mismatch, actors will appear incorrectly sized"

    # Find best resolution for this AOI at Scale=100
    best_res = None
    best_diff = float("inf")
    for res in UE5_SIZES:
        q = res - 1
        diff = abs(side_m - q)
        if diff < best_diff:
            best_diff = diff
            best_res = res

    # Snap-to size for current resolution at Scale=100
    snap_to_m = native_m
    snap_to_km = round(native_m / 1000, 3)

    # Get component config
    config = UE5_LANDSCAPE_CONFIGS.get(ue_size, {})
    recommended_config = config.get("recommended_config", {})

    return {
        "scale_xy": round(scale_xy, 4),
        "deviation_pct": round(deviation, 2),
        "rating": rating,
        "message": message,
        "native_m": native_m,
        "native_km": round(native_m / 1000, 3),
        "snap_to_m": snap_to_m,
        "snap_to_km": snap_to_km,
        "best_resolution": best_res,
        "best_resolution_native_km": round((best_res - 1) / 1000, 3) if best_res else None,
        "recommended_config": recommended_config,
    }


def get_all_size_recommendations(side_m: float) -> list:
    """
    For a given real-world side length, return scale advice for every UE5 resolution.
    """
    results = []
    for res in UE5_SIZES:
        advice = get_scale_advice(side_m, res)
        advice["resolution"] = res
        results.append(advice)
    return results


def get_native_size_table() -> list:
    """
    Return the complete lookup table of UE5 resolutions → native sizes at Scale=100.
    Used for the frontend reference table.
    """
    table = []
    for res in UE5_SIZES:
        config = UE5_LANDSCAPE_CONFIGS.get(res, {})
        table.append({
            "resolution": res,
            "quads": res - 1,
            "native_m": config.get("native_m", res - 1),
            "native_km": config.get("native_km", round((res - 1) / 1000, 3)),
            "recommended_config": config.get("recommended_config", {}),
            "all_configs": config.get("configs", []),
        })
    return table


def find_best_ue_size(dem_shape: tuple[int, int]) -> int:
    """Find closest UE5 size that avoids excessive upsampling."""
    max_dim = max(dem_shape)
    best = UE5_SIZES[0]
    for s in UE5_SIZES:
        if s <= max_dim * 2:
            best = s
    return best


def generate_full_metadata(
    output_dir: str,
    dem_result: dict,
    satellite_result: dict = None,
) -> str:
    """
    Generate combined metadata JSON for the entire export job.
    Returns path to metadata file.
    """
    bounds = dem_result["dem_info"]["bounds"]
    ns_m, ew_m, _, _ = calc_geo_distances(
        bounds["south"], bounds["north"],
        bounds["west"], bounds["east"],
    )

    norm_min = dem_result["norm_min"]
    norm_max = dem_result["norm_max"]
    elev_range = norm_max - norm_min
    ue_size = dem_result["ue_size"]

    scales = calc_ue5_scales(ns_m, ew_m, elev_range, norm_min, norm_max, ue_size)

    # Include scale advisor info in metadata
    avg_side = (ns_m + ew_m) / 2.0
    advice = get_scale_advice(avg_side, ue_size)
    config = UE5_LANDSCAPE_CONFIGS.get(ue_size, {})
    rec_config = config.get("recommended_config", {})

    meta = {
        "tool": "Kelani Terrain Tool v2.1",
        "dem": {
            "source": dem_result.get("dem_info", {}),
            "normalization": dem_result["norm_mode"],
            "elevation_min_m": norm_min,
            "elevation_max_m": norm_max,
            "elevation_range_m": elev_range,
            "heightmap_path": dem_result["heightmap_path"],
        },
        "real_world": {
            "ns_km": scales["real_world_ns_km"],
            "ew_km": scales["real_world_ew_km"],
            "bounds": bounds,
        },
        "ue5": {
            "heightmap_size": f"{ue_size}x{ue_size}",
            "scales": scales,
            "scale_advisor": {
                "scale_xy": advice["scale_xy"],
                "rating": advice["rating"],
                "message": advice["message"],
                "native_km_at_scale100": advice["native_km"],
            },
            "import_settings": {
                "section_size": rec_config.get("section_size", "63x63"),
                "sections_per_component": rec_config.get("sections_per_component", "2x2"),
                "num_components": rec_config.get("num_components", ""),
                "overall_resolution": f"{ue_size}x{ue_size}",
                "scale_x": scales["scale_x"],
                "scale_y": scales["scale_y"],
                "scale_z": scales["scale_z"],
                "location_z": scales["location_z"],
            },
            "import_steps": [
                "1. Landscape Mode → Import from File",
                f"2. Select heightmap PNG ({ue_size}×{ue_size})",
                f"3. Section Size: {rec_config.get('section_size', '63x63')} Quads",
                f"4. Sections Per Component: {rec_config.get('sections_per_component', '2x2')}",
                f"5. Number of Components: {rec_config.get('num_components', 'auto')}",
                f"6. Scale X = {scales['scale_x']}",
                f"7. Scale Y = {scales['scale_y']}",
                f"8. Scale Z = {scales['scale_z']}",
                f"9. Location Z = {scales['location_z']} cm",
            ],
        },
    }

    if satellite_result:
        meta["satellite"] = {
            "source": satellite_result.get("source"),
            "zoom": satellite_result.get("zoom"),
            "native_res_m": satellite_result.get("native_res_m"),
            "output_size": satellite_result.get("output_size"),
            "png_path": satellite_result.get("png_path"),
            "attribution": satellite_result.get("attribution"),
        }

    meta_path = Path(output_dir) / "export_metadata.json"
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)

    return str(meta_path)
