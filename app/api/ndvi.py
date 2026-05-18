"""
NDVI Vegetation Map API endpoints.
Handles Sentinel-2 fetch, upload, and NDVI processing for UE5 PCG masks.
"""

import asyncio
import os
from pathlib import Path

from fastapi import APIRouter, UploadFile, File, HTTPException, Depends

from app.config import Settings, get_settings
from app.models.schemas import NDVIFetchRequest, NDVIProcessRequest, JobResponse
from app.services.job_manager import job_manager
from app.services.ndvi_service import process_ndvi_pipeline, NDVI_CLASSES

router = APIRouter(prefix="/ndvi", tags=["NDVI Vegetation"])


@router.post("/process", response_model=JobResponse)
async def process_ndvi(req: NDVIFetchRequest, settings: Settings = Depends(get_settings)):
    """
    Fetch Sentinel-2 data via OpenEO and generate NDVI vegetation maps.

    Requires OpenEO package and Copernicus Data Space account.
    Authentication uses OIDC device code flow (check server console).

    Outputs:
      - Colored discrete NDVI map (RGBA PNG)
      - Grayscale NDVI weight map (8-bit PNG)
      - Class ID map (categorical, 0-9)
      - Metadata JSON with legend

    All outputs are pixel-aligned with heightmap and satellite textures.
    """
    job_id = job_manager.create_job("Generating NDVI vegetation map")

    async def run():
        await job_manager.run_in_background(
            job_id,
            process_ndvi_pipeline,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            output_dir=settings.output_dir,
            target_size=req.target_size,
            temporal_start=req.temporal_start,
            temporal_end=req.temporal_end,
            cloud_mask_mode=req.cloud_mask_mode,
            input_path=None,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message="Fetching Sentinel-2 and computing NDVI...",
    )


@router.post("/from-upload", response_model=JobResponse)
async def process_ndvi_from_upload(req: NDVIProcessRequest, settings: Settings = Depends(get_settings)):
    """
    Generate NDVI maps from a previously uploaded Sentinel-2 GeoTIFF.

    The GeoTIFF must have at least 2 bands:
      Band 1 = B04 (Red, ~665nm)
      Band 2 = B08 (NIR, ~842nm)

    Upload the file first via /api/ndvi/upload, then pass the path here.
    """
    input_path = None

    if req.input_path:
        input_path = req.input_path
    elif req.job_id:
        prev = job_manager.get_status(req.job_id)
        if not prev or prev.status != "completed" or not prev.result:
            raise HTTPException(400, f"Job {req.job_id} not found or not completed.")
        input_path = prev.result.get("path")

    if not input_path or not os.path.isfile(input_path):
        raise HTTPException(400, "No valid Sentinel-2 GeoTIFF found. Upload first.")

    clip_bbox = None
    if req.bbox:
        clip_bbox = {
            "south": req.bbox.south, "north": req.bbox.north,
            "west": req.bbox.west, "east": req.bbox.east,
        }
    else:
        raise HTTPException(400, "Bounding box is required for NDVI processing.")

    job_id = job_manager.create_job("Processing uploaded Sentinel-2 → NDVI")

    async def run():
        await job_manager.run_in_background(
            job_id,
            process_ndvi_pipeline,
            south=clip_bbox["south"],
            north=clip_bbox["north"],
            west=clip_bbox["west"],
            east=clip_bbox["east"],
            output_dir=settings.output_dir,
            target_size=req.target_size,
            input_path=input_path,
        )

    asyncio.create_task(run())

    return JobResponse(
        job_id=job_id,
        status="queued",
        message="Processing NDVI from uploaded file...",
    )


@router.post("/upload")
async def upload_sentinel2(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
):
    """
    Upload a Sentinel-2 GeoTIFF with B04 + B08 bands for NDVI computation.
    """
    if not file.filename.endswith((".tif", ".tiff")):
        raise HTTPException(400, "Only GeoTIFF (.tif/.tiff) files accepted.")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    dest = upload_dir / f"sentinel2_{file.filename}"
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
    }


@router.get("/classes")
async def get_ndvi_classes():
    """Return the NDVI classification legend."""
    return {
        "classes": NDVI_CLASSES,
        "description": "Discrete NDVI vegetation classification bins",
    }
