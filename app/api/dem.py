"""
DEM fetch and processing API endpoints.
"""

import asyncio
import os
from pathlib import Path

from fastapi import APIRouter, UploadFile, File, HTTPException, Depends

from app.config import Settings, get_settings
from app.models.schemas import (
    DEMFetchRequest, DEMProcessRequest, JobResponse, DEMInfo,
)
from app.services.job_manager import job_manager
from app.services.dem_service import (
    fetch_dem_from_opentopography, process_dem_pipeline,
)
from app.services.ue5_service import generate_full_metadata

router = APIRouter(prefix="/dem", tags=["DEM"])


@router.post("/fetch", response_model=JobResponse)
async def fetch_dem(req: DEMFetchRequest, settings: Settings = Depends(get_settings)):
    """
    Start a background DEM download from OpenTopography.
    Returns a job_id to track progress via WebSocket or polling.
    """
    api_key = req.api_key or settings.opentopo_api_key
    if not api_key:
        raise HTTPException(400, "No API key provided. Set OPENTOPO_API_KEY in .env or pass api_key.")

    job_id = job_manager.create_job(f"Fetching {req.source} DEM")

    async def run():
        await job_manager.run_in_background(
            job_id,
            fetch_dem_from_opentopography,
            dem_type=req.source,
            south=req.bbox.south,
            north=req.bbox.north,
            west=req.bbox.west,
            east=req.bbox.east,
            api_key=api_key,
            output_dir=settings.output_dir,
        )

    asyncio.create_task(run())

    return JobResponse(job_id=job_id, status="queued", message=f"Fetching {req.source}...")


@router.post("/process", response_model=JobResponse)
async def process_dem(req: DEMProcessRequest, settings: Settings = Depends(get_settings)):
    """
    Process a DEM file (fetch result or upload) into a UE5 heightmap.
    Returns job_id for progress tracking.
    """
    # Resolve input path
    input_path = None

    if req.input_path:
        input_path = req.input_path
    elif req.job_id:
        # Look up previous fetch job result
        prev = job_manager.get_status(req.job_id)
        if not prev or prev.status != "completed" or not prev.result:
            raise HTTPException(400, f"Job {req.job_id} not found or not completed.")
        input_path = prev.result.get("path")

    if not input_path or not os.path.isfile(input_path):
        raise HTTPException(400, "No valid DEM file found. Fetch first or upload a GeoTIFF.")

    clip_bbox = None
    if req.bbox:
        clip_bbox = {
            "south": req.bbox.south, "north": req.bbox.north,
            "west": req.bbox.west, "east": req.bbox.east,
        }

    job_id = job_manager.create_job("Processing DEM → UE5 heightmap")

    async def run():
        await job_manager.run_in_background(
            job_id,
            process_dem_pipeline,
            input_path=input_path,
            output_dir=settings.output_dir,
            ue_size=req.ue_size,
            normalize_mode=req.normalize,
            smooth_sigma=req.smooth_sigma,
            clip_bbox=clip_bbox,
        )

    asyncio.create_task(run())

    return JobResponse(job_id=job_id, status="queued", message="Processing DEM...")


@router.post("/upload")
async def upload_dem(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
):
    """Upload a local GeoTIFF DEM file."""
    if not file.filename.endswith((".tif", ".tiff")):
        raise HTTPException(400, "Only GeoTIFF (.tif/.tiff) files accepted.")

    max_bytes = settings.max_upload_mb * 1024 * 1024
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    dest = upload_dir / file.filename
    total = 0
    with open(dest, "wb") as f:
        while chunk := await file.read(8192):
            total += len(chunk)
            if total > max_bytes:
                os.remove(dest)
                raise HTTPException(413, f"File too large (max {settings.max_upload_mb} MB)")
            f.write(chunk)

    return {"path": str(dest), "filename": file.filename, "size_mb": round(total / 1024 / 1024, 2)}
