"""
OpenStreetMap data extraction API endpoints.
Handles building footprints, road network, power infrastructure,
and HOT/no-label tile export for UE5 PCG.
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.models.schemas import (
    BuildingExtractRequest, RoadExtractRequest, RiverExtractRequest,
    PowerExtractRequest, OSMTileExportRequest, JobResponse,
)
from app.services.job_manager import job_manager
from app.services.buildings_service import extract_buildings
from app.services.roads_service import extract_roads
from app.services.rivers_service import extract_rivers
from app.services.power_service import extract_power
from app.services.satellite_service import fetch_satellite_imagery

router = APIRouter(prefix="/osm", tags=["OSM Extraction"])


# ─── Buildings ─────────────────────────────────────────────

@router.post("/buildings", response_model=JobResponse)
async def extract_buildings_endpoint(
    req: BuildingExtractRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Extract building footprints from OpenStreetMap.

    Downloads buildings for the given bounding box, computes geometry properties
    (rotation, width, length via minimum rotated rectangle), transforms to UE5
    coordinates, and exports CSV + optional GeoJSON.

    Output CSV is ready for UE5 DataTable import / PCG spawning:
      Name, OSM_ID, Lat, Lon, UE_X, UE_Y, UE_Z, Rotation,
      Width_M, Length_M, Height_M, Width_CM, Length_CM, Height_CM,
      Area_M2, Building_Type

    Returns job_id for progress tracking.
    """
    job_id = job_manager.create_job("Extracting building footprints from OSM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            extract_buildings,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            default_height=req.default_height,
            include_geojson=req.include_geojson,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message="Extracting buildings from OSM...",
    )


# ─── Roads ─────────────────────────────────────────────────

@router.post("/roads", response_model=JobResponse)
async def extract_roads_endpoint(
    req: RoadExtractRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Extract road network as spline points from OpenStreetMap.

    Downloads road graph for the given bounding box, extracts spline vertices
    from each road segment, transforms to UE5 coordinates, and exports CSV
    ready for UE5 Spline PCG or DataTable import.

    Output CSV columns:
      Name, SplineID, PointIndex, X, Y, Z, RoadType, RoadName,
      Lanes, Width_CM, OneWay, SpeedLimit

    Returns job_id for progress tracking.
    """
    job_id = job_manager.create_job(f"Extracting {req.network_type} road network from OSM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            extract_roads,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            network_type=req.network_type,
            road_filter=req.road_filter,
            simplify=req.simplify,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message=f"Extracting {req.network_type} roads from OSM...",
    )


# ─── Rivers / Waterways ───────────────────────────────────

@router.post("/rivers", response_model=JobResponse)
async def extract_rivers_endpoint(
    req: RiverExtractRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Extract river/waterway network as spline points from OpenStreetMap
    with DEM-derived hydraulic attributes for Manning's equation.

    Downloads waterway features, extracts spline vertices, samples
    SRTM 30m DEM for bank/bed elevation, and computes per-segment:
      - Width (from OSM tags or type-based estimation)
      - Depth (DEM cross-section: bank − bed elevation)
      - Slope (bed elevation drop / horizontal distance)
      - Cross-section area & hydraulic radius
      - Manning's roughness coefficient

    Output CSVs:
      1. river_splines.csv — Full spline data (UE5 DataTable-ready):
         Name, SplineID, PointIndex, X, Y, Z, WaterwayType, WaterwayName,
         Width_CM, Width_M, Depth_M, Slope, BankElevation_M, BedElevation_M,
         CrossSectionArea_M2, HydraulicRadius_M, ManningN,
         SegmentLength_M, CumulativeLength_M

      2. river_manning_summary.csv — Per-river Manning's equation results:
         SplineID, WaterwayType, WaterwayName, TotalLength_M,
         AvgWidth_M, AvgDepth_M, AvgSlope, AvgCrossSectionArea_M2,
         AvgHydraulicRadius_M, ManningN, ManningQ_M3S, ManningV_MS

    Returns job_id for progress tracking.
    """
    filter_label = ", ".join(req.waterway_filter) if req.waterway_filter else "all"
    job_id = job_manager.create_job(f"Extracting {filter_label} waterways from OSM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            extract_rivers,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            waterway_filter=req.waterway_filter,
            include_dem_analysis=req.include_dem_analysis,
            min_segment_length_m=req.min_segment_length_m,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message=f"Extracting {filter_label} waterways from OSM...",
    )


# ─── Power Infrastructure ─────────────────────────────────

@router.post("/power", response_model=JobResponse)
async def extract_power_endpoint(
    req: PowerExtractRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Extract power infrastructure from OpenStreetMap.

    Downloads electricity poles, transmission towers, and substations
    for the given bounding box, transforms to UE5 coordinates, and
    exports CSV ready for UE5 DataTable / PCG spawning.

    Output CSV columns:
      Name, OSM_ID, InfraType, Lat, Lon, UE_X, UE_Y, UE_Z,
      Height_M, Height_CM, Material, Voltage, Operator,
      SubstationType, Structure, Ref, DisplayName

    Returns job_id for progress tracking.
    """
    filter_label = ", ".join(req.infra_filter) if req.infra_filter else "all"
    job_id = job_manager.create_job(f"Extracting {filter_label} power infrastructure from OSM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            extract_power,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            infra_filter=req.infra_filter,
            include_geojson=req.include_geojson,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message=f"Extracting {filter_label} power infrastructure from OSM...",
    )


# ─── OSM Tile Export (HOT / No-Label) ─────────────────────

@router.post("/tiles", response_model=JobResponse)
async def export_osm_tiles(
    req: OSMTileExportRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Export stitched OSM tiles (HOT or no-label) as a high-res PNG.

    Sources:
      - hot: OSM Humanitarian style (has labels)
      - voyager_nolabels: CartoDB Voyager without labels (recommended for PCG masks)
      - positron_nolabels: CartoDB Positron without labels (light/clean)
      - dark_nolabels: CartoDB Dark Matter without labels (high contrast)

    For UE5 PCG: use as road/building mask texture for procedural spawning.
    Output is pixel-perfect aligned to the bounding box (same as satellite).

    Returns job_id for progress tracking.
    """
    source_label = req.source.replace("_", " ").title()
    job_id = job_manager.create_job(f"Exporting {source_label} OSM tiles")

    async def run():
        try:
            import rasterio
            save_geotiff = True
        except ImportError:
            save_geotiff = False

        await job_manager.run_in_background(
            job_id,
            fetch_satellite_imagery,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            target_size=req.target_size,
            source=req.source,
            workers=req.workers,
            zoom_override=req.zoom_override,
            save_geotiff=save_geotiff,
            output_prefix=f"osm_{req.source}",
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message=f"Exporting {source_label} tiles...",
    )
