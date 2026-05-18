"""
Satellite imagery download API endpoints.
"""

import asyncio

from fastapi import APIRouter, Depends, HTTPException

from app.config import Settings, get_settings
from app.models.schemas import SatelliteFetchRequest, JobResponse
from app.services.job_manager import job_manager
from app.services.satellite_service import fetch_satellite_imagery

router = APIRouter(prefix="/satellite", tags=["Satellite"])


@router.post("/fetch", response_model=JobResponse)
async def fetch_satellite(req: SatelliteFetchRequest, settings: Settings = Depends(get_settings)):
    """
    Start satellite imagery download as a background job.
    Returns job_id for progress tracking.
    """
    mapbox_token = req.mapbox_token or settings.mapbox_token
    if req.source == "mapbox" and not mapbox_token:
        raise HTTPException(400, "Mapbox token required. Set MAPBOX_TOKEN or pass mapbox_token.")

    job_id = job_manager.create_job(f"Fetching {req.source} satellite imagery")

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
            mapbox_token=mapbox_token,
            zoom_override=req.zoom_override,
            workers=req.workers,
            save_geotiff=save_geotiff,
        )

    asyncio.create_task(run())

    return JobResponse(job_id=job_id, status="queued", message=f"Fetching {req.source} satellite...")
