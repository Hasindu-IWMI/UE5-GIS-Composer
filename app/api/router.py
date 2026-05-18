"""
Central API router — aggregates all endpoint modules.
Add new feature routers here.
"""

from fastapi import APIRouter

from app.api.dem import router as dem_router
from app.api.satellite import router as satellite_router
from app.api.export import router as export_router
from app.api.osm import router as osm_router
from app.api.ndvi import router as ndvi_router
from app.api.bathymetry import router as bathymetry_router
from app.api.websocket import router as ws_router

# Main API router (all REST endpoints under /api)
api_router = APIRouter(prefix="/api")
api_router.include_router(dem_router)
api_router.include_router(satellite_router)
api_router.include_router(osm_router)
api_router.include_router(ndvi_router)
api_router.include_router(bathymetry_router)
api_router.include_router(export_router)

# WebSocket router (at root level, not under /api)
websocket_router = ws_router
