"""
Pydantic models for API request validation and response serialization.
"""

from typing import Optional, Literal
from pydantic import BaseModel, Field


# ─── Common ────────────────────────────────────────────────

class BoundingBox(BaseModel):
    south: float = Field(..., ge=-90, le=90)
    north: float = Field(..., ge=-90, le=90)
    west: float = Field(..., ge=-180, le=180)
    east: float = Field(..., ge=-180, le=180)


class JobResponse(BaseModel):
    job_id: str
    status: Literal["queued", "running", "completed", "failed"]
    message: str = ""
    progress: float = 0.0  # 0.0 to 1.0


class JobStatus(BaseModel):
    job_id: str
    status: Literal["queued", "running", "completed", "failed"]
    progress: float = 0.0
    message: str = ""
    result: Optional[dict] = None
    error: Optional[str] = None


# ─── DEM ───────────────────────────────────────────────────

class DEMFetchRequest(BaseModel):
    source: Literal["COP30", "COP90", "NASADEM", "SRTMGL1", "SRTMGL3"] = "COP30"
    bbox: BoundingBox
    api_key: Optional[str] = None  # Falls back to env var


class DEMProcessRequest(BaseModel):
    input_path: Optional[str] = None  # Path to uploaded/fetched GeoTIFF
    job_id: Optional[str] = None      # Or reference a previous fetch job
    bbox: Optional[BoundingBox] = None
    ue_size: int = 2017
    normalize: Literal["none", "regular", "smart"] = "regular"
    smooth_sigma: float = 0.0


class DEMInfo(BaseModel):
    shape: list[int]
    bounds: dict
    crs: str
    resolution_m: list[float]
    elevation_min: float
    elevation_max: float
    elevation_mean: float
    nan_pct: float


# ─── Satellite ─────────────────────────────────────────────

class SatelliteFetchRequest(BaseModel):
    bbox: BoundingBox
    target_size: int = Field(2017, description="Output resolution in pixels")
    source: Literal["esri", "mapbox"] = "esri"
    mapbox_token: Optional[str] = None
    zoom_override: Optional[int] = None
    workers: int = Field(12, ge=1, le=24)


class SatelliteInfo(BaseModel):
    zoom: int
    native_res_m: float
    tiles_total: int
    tiles_failed: int
    output_size: int
    source: str
    attribution: str


# ─── UE5 Export ────────────────────────────────────────────

class UE5ScaleInfo(BaseModel):
    scale_x: float
    scale_y: float
    scale_z: float
    location_z: float
    pixel_spacing_m: float
    real_world_ns_km: float
    real_world_ew_km: float
    elevation_range_m: float


class ExportResult(BaseModel):
    heightmap_path: Optional[str] = None
    satellite_path: Optional[str] = None
    metadata_path: Optional[str] = None
    preview_path: Optional[str] = None
    ue5_scales: Optional[UE5ScaleInfo] = None


# ─── Presets / Config endpoints ────────────────────────────

class PresetResponse(BaseModel):
    key: str
    name: str
    south: float
    north: float
    west: float
    east: float


# ─── OSM Building Extraction ──────────────────────────────

class BuildingExtractRequest(BaseModel):
    bbox: BoundingBox
    default_height: float = Field(5.0, description="Default building height in meters when OSM has no data")
    include_geojson: bool = Field(True, description="Also export GeoJSON alongside CSV")


class BuildingExtractResult(BaseModel):
    csv_path: Optional[str] = None
    geojson_path: Optional[str] = None
    building_count: int = 0
    raw_features: int = 0
    utm_crs: str = ""
    stats: Optional[dict] = None


# ─── OSM Road Network Extraction ──────────────────────────

class RoadExtractRequest(BaseModel):
    bbox: BoundingBox
    network_type: Literal["all", "drive", "walk", "bike"] = Field(
        "all", description="OSM network type to download"
    )
    road_filter: Optional[list[str]] = Field(
        None,
        description="Filter road categories: 'major', 'minor', 'service', 'paths'. "
                    "None = include all roads.",
    )
    simplify: bool = Field(True, description="Simplify graph topology (recommended)")


class RoadExtractResult(BaseModel):
    csv_path: Optional[str] = None
    road_count: int = 0
    point_count: int = 0
    total_length_km: float = 0.0
    network_type: str = ""
    stats: Optional[dict] = None


# ─── OSM River / Waterway Extraction ─────────────────────

class RiverExtractRequest(BaseModel):
    bbox: BoundingBox
    waterway_filter: Optional[list[str]] = Field(
        None,
        description="Filter waterway categories: 'major' (river, canal), "
                    "'minor' (stream, creek, brook), 'drainage' (drain, ditch). "
                    "None = include all waterways.",
    )
    include_dem_analysis: bool = Field(
        True,
        description="Sample SRTM 30m DEM for depth, slope, and elevation analysis. "
                    "Required for Manning's equation parameters.",
    )
    min_segment_length_m: float = Field(
        0.0, ge=0.0,
        description="Skip waterway segments shorter than this (meters). "
                    "Useful to filter tiny drainage ditches.",
    )


class RiverExtractResult(BaseModel):
    csv_path: Optional[str] = None
    manning_csv_path: Optional[str] = None
    river_count: int = 0
    point_count: int = 0
    total_length_km: float = 0.0
    has_dem_analysis: bool = False
    stats: Optional[dict] = None


# ─── OSM Power Infrastructure Extraction ─────────────────

class PowerExtractRequest(BaseModel):
    bbox: BoundingBox
    infra_filter: Optional[list[str]] = Field(
        None,
        description="Filter infrastructure types: 'pole' (distribution), "
                    "'tower' (transmission), 'substation'. "
                    "None = include all three.",
    )
    include_geojson: bool = Field(False, description="Also export GeoJSON alongside CSV")


class PowerExtractResult(BaseModel):
    csv_path: Optional[str] = None
    geojson_path: Optional[str] = None
    total_count: int = 0
    pole_count: int = 0
    tower_count: int = 0
    substation_count: int = 0
    raw_elements: int = 0
    stats: Optional[dict] = None


# ─── OSM Tile Export (HOT / No-Label maps) ────────────────

class OSMTileExportRequest(BaseModel):
    bbox: BoundingBox
    target_size: int = Field(4033, description="Output resolution in UE5 sizes")
    source: Literal[
        "hot", "voyager_nolabels", "positron_nolabels", "dark_nolabels"
    ] = Field("voyager_nolabels", description="OSM tile source")
    zoom_override: Optional[int] = None
    workers: int = Field(12, ge=1, le=24)


# ─── NDVI Vegetation Map ─────────────────────────────────

class NDVIFetchRequest(BaseModel):
    bbox: BoundingBox
    target_size: int = Field(2017, description="Output resolution (UE5 size)")
    temporal_start: str = Field("2024-06-01", description="Start date for Sentinel-2 imagery")
    temporal_end: str = Field("2024-09-01", description="End date for Sentinel-2 imagery")
    cloud_mask_mode: Literal["none", "scl", "strict"] = Field(
        "none", description="Cloud masking: none=simplest/most reliable, scl=recommended for cloudy areas, strict=aggressive"
    )


class NDVIProcessRequest(BaseModel):
    input_path: Optional[str] = None
    job_id: Optional[str] = None
    bbox: Optional[BoundingBox] = None
    target_size: int = Field(2017, description="Output resolution (UE5 size)")


# ─── Bathymetry Merge ────────────────────────────────────

class BathymetryMergeRequest(BaseModel):
    bbox: BoundingBox
    dem_path: Optional[str] = Field(None, description="Path to base DEM GeoTIFF")
    dem_job_id: Optional[str] = Field(None, description="Job ID of a completed DEM processing job")
    bathymetry_points_path: Optional[str] = Field(
        None, description="Path to uploaded CSV/GeoJSON bathymetry points (optional)"
    )
    bathymetry_job_id: Optional[str] = Field(
        None, description="Job ID of a bathymetry upload (optional)"
    )
    target_size: int = Field(2017, description="Output resolution (UE5 size)")
    depth_column: str = Field("depth", description="Column name for depth values in point data")
    lat_column: str = Field("lat", description="Column name for latitude in point data")
    lon_column: str = Field("lon", description="Column name for longitude in point data")
    interpolation_method: Literal["linear", "cubic", "nearest"] = Field(
        "cubic", description="Interpolation method for survey points"
    )
    max_depth_m: Optional[float] = Field(
        None, description="Override max depth in meters (None = auto-estimate from water body geometry)"
    )
    depth_power: float = Field(
        1.5, ge=0.5, le=4.0,
        description="Depth profile steepness: 1.0=linear, 1.5=natural, 2.0+=steep banks"
    )
    blend_width_m: float = Field(
        10.0, ge=1.0, le=100.0,
        description="Width of smooth transition zone at water banks (meters)"
    )
    normalize: Literal["none", "regular", "smart"] = "regular"
    smooth_sigma: float = Field(0.0, ge=0.0, description="Gaussian smoothing sigma")


class BathymetryFromUploadRequest(BaseModel):
    bbox: BoundingBox
    dem_path: Optional[str] = None
    dem_job_id: Optional[str] = None
    bathymetry_points_path: str = Field(..., description="Path to uploaded bathymetry CSV/GeoJSON")
    target_size: int = Field(2017, description="Output resolution (UE5 size)")
    depth_column: str = Field("depth", description="Column name for depth values")
    lat_column: str = Field("lat", description="Column name for latitude")
    lon_column: str = Field("lon", description="Column name for longitude")
    interpolation_method: Literal["linear", "cubic", "nearest"] = "cubic"
    max_depth_m: Optional[float] = None
    depth_power: float = Field(1.5, ge=0.5, le=4.0)
    blend_width_m: float = Field(10.0, ge=1.0, le=100.0)
    normalize: Literal["none", "regular", "smart"] = "regular"
    smooth_sigma: float = Field(0.0, ge=0.0)
