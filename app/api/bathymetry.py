"""
Bathymetry merge API endpoints.
Handles water polygon fetching, bathymetry point upload, and DEM merging.
"""

import asyncio
import os
from pathlib import Path

from fastapi import APIRouter, UploadFile, File, HTTPException, Depends

from app.config import Settings, get_settings
from app.models.schemas import (
    BathymetryMergeRequest, BathymetryFromUploadRequest, JobResponse,
)
from app.services.job_manager import job_manager
from app.services.bathymetry_service import (
    process_bathymetry_pipeline,
    fetch_osm_water_polygons,
    WATER_TYPES,
    DEFAULT_BLEND_WIDTH_M,
    DEFAULT_DEPTH_POWER,
)

router = APIRouter(prefix="/bathymetry", tags=["Bathymetry"])


@router.post("/merge", response_model=JobResponse)
async def merge_bathymetry(
    req: BathymetryMergeRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Merge bathymetry into a DEM heightmap.

    Full pipeline:
      1. Load base DEM GeoTIFF
      2. Fetch OSM water polygons for the bounding box
      3. Rasterize water mask (pixel-aligned with heightmap)
      4. Generate bathymetry surface:
         - From uploaded survey points (if provided)
         - Synthetic estimation from water geometry (fallback)
      5. Smooth-burn bathymetry into DEM (no cliff artifacts)
      6. Export merged 16-bit heightmap + water mask PNG

    The smooth burning uses a Hermite smoothstep blend at river/lake
    banks to prevent vertical cliff artifacts in UE5 landscapes.

    Outputs:
      - Merged heightmap PNG (16-bit, drop-in replacement for base)
      - Water mask PNG (for UE5 material water/land switching)
      - Processed GeoTIFF (float32, for GIS verification)
      - Metadata JSON with UE5 scale values

    All outputs are pixel-aligned with satellite, NDVI, and OSM layers.
    """
    # Resolve DEM path
    dem_path = None
    if req.dem_path:
        dem_path = req.dem_path
    elif req.dem_job_id:
        prev = job_manager.get_status(req.dem_job_id)
        if not prev or prev.status != "completed" or not prev.result:
            raise HTTPException(400, f"DEM job {req.dem_job_id} not found or not completed.")
        dem_path = prev.result.get("geotiff_path") or prev.result.get("path")

    if not dem_path or not os.path.isfile(dem_path):
        raise HTTPException(400, "No valid DEM file found. Process a DEM first or provide dem_path.")

    # Resolve optional bathymetry points path
    bath_path = None
    if req.bathymetry_points_path:
        bath_path = req.bathymetry_points_path
    elif req.bathymetry_job_id:
        prev = job_manager.get_status(req.bathymetry_job_id)
        if prev and prev.status == "completed" and prev.result:
            bath_path = prev.result.get("path")

    job_id = job_manager.create_job("Merging bathymetry into DEM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            process_bathymetry_pipeline,
            dem_path=dem_path,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            target_size=req.target_size,
            bathymetry_points_path=bath_path,
            depth_column=req.depth_column,
            lat_column=req.lat_column,
            lon_column=req.lon_column,
            interpolation_method=req.interpolation_method,
            max_depth_m=req.max_depth_m,
            depth_power=req.depth_power,
            blend_width_m=req.blend_width_m,
            normalize_mode=req.normalize,
            smooth_sigma=req.smooth_sigma,
        )

    asyncio.create_task(run())

    source_label = "survey + synthetic" if bath_path else "synthetic"
    return JobResponse(
        job_id=job_id,
        status="queued",
        message=f"Merging bathymetry ({source_label}) into DEM...",
    )


@router.post("/from-upload", response_model=JobResponse)
async def merge_bathymetry_from_upload(
    req: BathymetryFromUploadRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Merge bathymetry using a previously uploaded CSV/GeoJSON point file
    and a previously processed DEM.

    Upload the bathymetry file first via /api/bathymetry/upload,
    then pass the returned path here along with a DEM job_id or path.
    """
    dem_path = None
    if req.dem_path:
        dem_path = req.dem_path
    elif req.dem_job_id:
        prev = job_manager.get_status(req.dem_job_id)
        if not prev or prev.status != "completed" or not prev.result:
            raise HTTPException(400, f"DEM job {req.dem_job_id} not found or not completed.")
        dem_path = prev.result.get("geotiff_path") or prev.result.get("path")

    if not dem_path or not os.path.isfile(dem_path):
        raise HTTPException(400, "No valid DEM file found.")

    bath_path = req.bathymetry_points_path
    if not bath_path or not os.path.isfile(bath_path):
        raise HTTPException(400, "No valid bathymetry points file. Upload first via /api/bathymetry/upload.")

    if not req.bbox:
        raise HTTPException(400, "Bounding box is required for bathymetry processing.")

    job_id = job_manager.create_job("Merging uploaded bathymetry into DEM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            process_bathymetry_pipeline,
            dem_path=dem_path,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            target_size=req.target_size,
            bathymetry_points_path=bath_path,
            depth_column=req.depth_column,
            lat_column=req.lat_column,
            lon_column=req.lon_column,
            interpolation_method=req.interpolation_method,
            max_depth_m=req.max_depth_m,
            depth_power=req.depth_power,
            blend_width_m=req.blend_width_m,
            normalize_mode=req.normalize,
            smooth_sigma=req.smooth_sigma,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message="Processing uploaded bathymetry...",
    )


@router.post("/upload")
async def upload_bathymetry_data(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
):
    """
    Upload bathymetry point data (CSV or GeoJSON).

    CSV format (minimum columns):
      lat, lon, depth
      33.912, -84.925, 2.5
      33.913, -84.924, 3.1
      ...

    Depth values can be:
      - Positive = depth below water surface (e.g., 3.5 = 3.5m deep)
      - Negative = absolute elevation (e.g., -5.2 = below sea level)

    The pipeline auto-detects the convention.

    GeoJSON format:
      Standard GeoJSON with Point geometries and a 'depth' property.

    Column names are flexible — the tool searches for common variants
    (depth/Depth/elevation/z, lat/latitude/y, lon/longitude/x).
    """
    allowed = (".csv", ".geojson", ".json")
    if not file.filename.endswith(allowed):
        raise HTTPException(
            400,
            f"Unsupported format. Accepted: {', '.join(allowed)}"
        )

    max_bytes = settings.max_upload_mb * 1024 * 1024
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    dest = upload_dir / f"bathymetry_{file.filename}"
    total = 0
    with open(dest, "wb") as f:
        while chunk := await file.read(8192):
            total += len(chunk)
            if total > max_bytes:
                os.remove(dest)
                raise HTTPException(413, f"File too large (max {settings.max_upload_mb} MB)")
            f.write(chunk)

    return {
        "path": str(dest),
        "filename": file.filename,
        "size_mb": round(total / 1024 / 1024, 2),
        "message": "Upload complete. Use /api/bathymetry/merge or /api/bathymetry/from-upload to process.",
    }


@router.post("/water-preview", response_model=JobResponse)
async def preview_water_mask(
    req: BathymetryMergeRequest,
    settings: Settings = Depends(get_settings),
):
    """
    Preview water features from OSM without merging into DEM.

    Useful for checking what water bodies will be detected before
    running the full bathymetry merge. Returns water mask PNG
    and feature statistics.
    """
    job_id = job_manager.create_job("Generating water mask preview")

    async def run():
        def _preview(progress_callback=None):
            from app.services.bathymetry_service import (
                fetch_osm_water_polygons, rasterize_water_mask,
            )
            from PIL import Image
            import numpy as np

            water = fetch_osm_water_polygons(
                req.bbox.south, req.bbox.north,
                req.bbox.west, req.bbox.east,
                progress_callback,
            )

            if water["gdf_utm"] is None:
                return {"water_features": 0, "message": "No water found."}

            if progress_callback:
                progress_callback(0.60, "Rasterizing water mask...")

            target_bounds = {
                "south": req.bbox.south, "north": req.bbox.north,
                "west": req.bbox.west, "east": req.bbox.east,
            }
            mask = rasterize_water_mask(
                water["gdf_utm"], target_bounds,
                req.target_size, water["utm_crs"],
            )

            mask_path = str(
                Path(settings.output_dir) /
                f"water_mask_preview_{req.target_size}x{req.target_size}.png"
            )
            os.makedirs(settings.output_dir, exist_ok=True)
            Image.fromarray(mask * 255, mode='L').save(mask_path, "PNG")

            return {
                "water_mask_path": mask_path,
                "water_features": water["feature_count"],
                "type_counts": water.get("type_counts", {}),
                "water_pixels": int(mask.sum()),
                "coverage_pct": round(float(mask.sum()) / mask.size * 100, 2),
            }

        await job_manager.run_in_background(job_id, _preview)

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message="Generating water mask preview...",
    )


@router.get("/config")
async def get_bathymetry_config():
    """Return bathymetry processing configuration and water type definitions."""
    return {
        "water_types": WATER_TYPES,
        "defaults": {
            "blend_width_m": DEFAULT_BLEND_WIDTH_M,
            "depth_power": DEFAULT_DEPTH_POWER,
            "interpolation_methods": ["linear", "cubic", "nearest"],
            "normalize_modes": ["regular", "smart", "none"],
        },
        "depth_column_search_order": [
            "depth", "Depth", "DEPTH",
            "elevation", "Elevation", "z", "Z",
            "bed_elevation", "bed_elev",
        ],
        "description": (
            "Bathymetry merge pipeline. Fetches OSM water polygons, "
            "generates synthetic or survey-based depth, and smooth-burns "
            "into the DEM heightmap for UE5 landscape import."
        ),
    }
