"""
Kelani Terrain Tool — FastAPI Application

Run with:
    uvicorn app.main:app --reload --port 8000
"""

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.api.router import api_router, websocket_router

# ─── App setup ─────────────────────────────────────────────

settings = get_settings()
settings.ensure_dirs()

app = FastAPI(
    title="Kelani Terrain Tool",
    description="DEM → UE5 Heightmap + Satellite Texture web tool",
    version="2.0.0",
)

# CORS (allow local dev frontends)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Routes ────────────────────────────────────────────────

# API routes (/api/...)
app.include_router(api_router)

# WebSocket routes (/ws/...)
app.include_router(websocket_router)

# Static files (CSS, JS, images)
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# Output files (downloadable exports)
output_dir = Path(settings.output_dir)
output_dir.mkdir(parents=True, exist_ok=True)
app.mount("/outputs", StaticFiles(directory=str(output_dir)), name="outputs")

# Templates
templates_dir = Path(__file__).parent / "templates"
templates_dir.mkdir(parents=True, exist_ok=True)
templates = Jinja2Templates(directory=str(templates_dir))


# ─── Pages ─────────────────────────────────────────────────

@app.get("/")
async def index(request: Request):
    """Serve the main web UI."""
    return templates.TemplateResponse(
        request,
        "index.html",
        {"title": "Kelani Terrain Tool"},
    )


@app.get("/health")
async def health():
    return {"status": "ok", "version": "2.0.0"}
