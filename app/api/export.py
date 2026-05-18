"""
Export, download, and configuration API endpoints.
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from app.config import Settings, get_settings
from app.models.schemas import JobStatus
from app.services.job_manager import job_manager
from app.services.ue5_service import get_native_size_table, get_scale_advice
from app.core.constants import UE5_SIZES, UE5_TEXTURE_SIZES, OT_SOURCES, OSM_TILE_SOURCES, UE5_LANDSCAPE_CONFIGS

router = APIRouter(tags=["Export & Config"])


# ─── Job status ────────────────────────────────────────────

@router.get("/job/{job_id}", response_model=JobStatus)
async def get_job_status(job_id: str):
    """Poll job status (alternative to WebSocket)."""
    status = job_manager.get_status(job_id)
    if not status:
        raise HTTPException(404, f"Job {job_id} not found.")
    return status


# ─── File downloads ────────────────────────────────────────

@router.get("/download/{filename}")
async def download_file(filename: str, settings: Settings = Depends(get_settings)):
    """Download an output file by name."""
    filepath = Path(settings.output_dir) / filename
    if not filepath.exists():
        raise HTTPException(404, f"File not found: {filename}")
    return FileResponse(
        path=str(filepath),
        filename=filename,
        media_type="application/octet-stream",
    )


# ─── Config ───────────────────────────────────────────────

@router.get("/config")
async def get_config():
    """Return UI configuration: sizes, sources, etc."""
    return {
        "ue5_sizes": UE5_SIZES,
        "texture_sizes": UE5_TEXTURE_SIZES,
        "ue5_landscape_configs": {
            str(k): {
                "native_m": v["native_m"],
                "native_km": v["native_km"],
                "recommended_config": v["recommended_config"],
            }
            for k, v in UE5_LANDSCAPE_CONFIGS.items()
        },
        "dem_sources": {
            k: {"name": v["name"], "res": v["res"], "note": v["note"]}
            for k, v in OT_SOURCES.items()
        },
        "satellite_sources": ["esri", "mapbox"],
        "osm_tile_sources": {
            k: {"name": v["name"], "has_labels": v.get("has_labels", False)}
            for k, v in OSM_TILE_SOURCES.items()
        },
    }


# ─── Scale Advisor ─────────────────────────────────────────

@router.get("/ue5/size-table")
async def get_size_table():
    """Return the full UE5 resolution → native size lookup table."""
    return get_native_size_table()


@router.get("/ue5/scale-advice")
async def get_scale_advisor(side_m: float, ue_size: int = 2017):
    """Get scale advisor data for a given real-world side and UE5 resolution."""
    if ue_size not in UE5_SIZES:
        raise HTTPException(400, f"Invalid UE5 size: {ue_size}. Valid: {UE5_SIZES}")
    return get_scale_advice(side_m, ue_size)
