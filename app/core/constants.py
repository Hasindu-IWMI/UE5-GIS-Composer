"""
All static configuration: UE5 sizes, DEM/satellite/OSM tile source definitions.
"""

# ─── Unreal Engine 5 ───────────────────────────────────────

UE5_SIZES = [127, 253, 505, 1009, 2017, 4033, 8129]
UE5_TEXTURE_SIZES = [505, 1009, 2017, 4033, 8129]
NORMALIZE_MODES = ["none", "regular", "smart"]

# UE5 Landscape configuration lookup.
# At Scale=100, each quad = 1 meter. Native size = (resolution - 1) meters.
# This table maps each recommended resolution to its valid component configs
# and the native real-world size where Scale=100.

UE5_LANDSCAPE_CONFIGS = {
    127: {
        "quads": 126,
        "native_m": 126,
        "native_km": 0.126,
        "configs": [
            {"section_size": "7x7",   "sections_per_component": "1x1", "num_components": "18x18"},
            {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "2x2"},
        ],
        "recommended_config": {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "2x2"},
    },
    253: {
        "quads": 252,
        "native_m": 252,
        "native_km": 0.252,
        "configs": [
            {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "4x4"},
        ],
        "recommended_config": {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "4x4"},
    },
    505: {
        "quads": 504,
        "native_m": 504,
        "native_km": 0.504,
        "configs": [
            {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "8x8"},
            {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "4x4"},
        ],
        "recommended_config": {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "8x8"},
    },
    1009: {
        "quads": 1008,
        "native_m": 1008,
        "native_km": 1.008,
        "configs": [
            {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "16x16"},
            {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "8x8"},
        ],
        "recommended_config": {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "8x8"},
    },
    2017: {
        "quads": 2016,
        "native_m": 2016,
        "native_km": 2.016,
        "configs": [
            {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "16x16"},
            {"section_size": "63x63", "sections_per_component": "1x1", "num_components": "32x32"},
        ],
        "recommended_config": {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "16x16"},
    },
    4033: {
        "quads": 4032,
        "native_m": 4032,
        "native_km": 4.032,
        "configs": [
            {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "32x32"},
            {"section_size": "127x127", "sections_per_component": "1x1", "num_components": "32x32"},
        ],
        "recommended_config": {"section_size": "63x63", "sections_per_component": "2x2", "num_components": "32x32"},
    },
    8129: {
        "quads": 8128,
        "native_m": 8128,
        "native_km": 8.128,
        "configs": [
            {"section_size": "127x127", "sections_per_component": "1x1", "num_components": "64x64"},
            {"section_size": "127x127", "sections_per_component": "2x2", "num_components": "32x32"},
            {"section_size": "255x255", "sections_per_component": "1x1", "num_components": "32x32"},
        ],
        "recommended_config": {"section_size": "127x127", "sections_per_component": "2x2", "num_components": "32x32"},
    },
}

# Scale tolerance: how far from 100.0 is acceptable
UE5_SCALE_TOLERANCE_IDEAL = 2.0     # ±2% from 100 = acceptable
UE5_SCALE_TOLERANCE_PLAYABLE = 15.0  # ±15% from 100 = playable but not ideal

# ─── OpenTopography DEM Sources ────────────────────────────

OT_API_URL = "https://portal.opentopography.org/API/globaldem"

OT_SOURCES = {
    "COP30": {
        "name": "Copernicus GLO-30 DSM",
        "id": "COP30",
        "res": "~30m",
        "note": "Best API source. DSM (includes buildings/trees)",
    },
    "COP90": {
        "name": "Copernicus GLO-90 DSM",
        "id": "COP90",
        "res": "~90m",
        "note": "Lower resolution Copernicus",
    },
    "NASADEM": {
        "name": "NASADEM (reprocessed SRTM)",
        "id": "NASADEM",
        "res": "~30m",
        "note": "Improved SRTM with void-filling",
    },
    "SRTMGL1": {
        "name": "SRTM GL1 (Global 30m)",
        "id": "SRTMGL1",
        "res": "~30m",
        "note": "Original SRTM 30m",
    },
    "SRTMGL3": {
        "name": "SRTM GL3 (Global 90m)",
        "id": "SRTMGL3",
        "res": "~90m",
        "note": "SRTM 90m — coarser",
    },
}

# ─── Satellite Tile Sources ────────────────────────────────

SATELLITE_SOURCES = {
    "esri": {
        "name": "ESRI World Imagery",
        "url": "https://server.arcgisonline.com/ArcGIS/rest/services/"
               "World_Imagery/MapServer/tile/{z}/{y}/{x}",
        "max_zoom": 19,
        "tile_size": 256,
        "subdomains": "",
        "headers": {
            "User-Agent": "Mozilla/5.0 (compatible; UE5TerrainTool/2.0)",
            "Referer": "https://www.arcgis.com/",
        },
        "attribution": "Tiles © Esri — Esri, DigitalGlobe, Earthstar Geographics, CNES/Airbus DS",
    },
    "mapbox": {
        "name": "Mapbox Satellite",
        "url": "https://api.mapbox.com/styles/v1/mapbox/satellite-v9/"
               "tiles/512/{z}/{x}/{y}@2x?access_token={token}",
        "max_zoom": 22,
        "tile_size": 512,
        "subdomains": "",
        "headers": {"User-Agent": "Mozilla/5.0"},
        "attribution": "Imagery © Mapbox, © OpenStreetMap contributors",
    },
}

# ─── OSM Tile Sources (for HOT / no-label export) ─────────

OSM_TILE_SOURCES = {
    "hot": {
        "name": "OSM Humanitarian (HOT)",
        "url": "https://tile-{s}.openstreetmap.fr/hot/{z}/{x}/{y}.png",
        "subdomains": "abc",
        "max_zoom": 19,
        "tile_size": 256,
        "headers": {"User-Agent": "Mozilla/5.0 (compatible; UE5TerrainTool/2.0)"},
        "attribution": "Tiles © HOT — OpenStreetMap contributors",
        "has_labels": True,
    },
    "voyager_nolabels": {
        "name": "CartoDB Voyager (No Labels)",
        "url": "https://{s}.basemaps.cartocdn.com/rastertiles/voyager_nolabels/{z}/{x}/{y}.png",
        "subdomains": "abcd",
        "max_zoom": 19,
        "tile_size": 256,
        "headers": {"User-Agent": "Mozilla/5.0"},
        "attribution": "© OpenStreetMap contributors, © CARTO",
        "has_labels": False,
    },
    "positron_nolabels": {
        "name": "CartoDB Positron (No Labels)",
        "url": "https://{s}.basemaps.cartocdn.com/light_nolabels/{z}/{x}/{y}.png",
        "subdomains": "abcd",
        "max_zoom": 19,
        "tile_size": 256,
        "headers": {"User-Agent": "Mozilla/5.0"},
        "attribution": "© OpenStreetMap contributors, © CARTO",
        "has_labels": False,
    },
    "dark_nolabels": {
        "name": "CartoDB Dark Matter (No Labels)",
        "url": "https://{s}.basemaps.cartocdn.com/dark_nolabels/{z}/{x}/{y}.png",
        "subdomains": "abcd",
        "max_zoom": 19,
        "tile_size": 256,
        "headers": {"User-Agent": "Mozilla/5.0"},
        "attribution": "© OpenStreetMap contributors, © CARTO",
        "has_labels": False,
    },
}

# Combined lookup for tile stitching (satellite + OSM)
ALL_TILE_SOURCES = {**SATELLITE_SOURCES, **OSM_TILE_SOURCES}

# Maximum tiles to download in a single tile request
MAX_SATELLITE_TILES = 600
