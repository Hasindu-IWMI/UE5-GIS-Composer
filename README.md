# Kelani Terrain Tool

**Modular web tool for DEM → UE5 heightmap conversion, satellite imagery export, and OSM city data extraction (buildings, roads, power infrastructure) for Unreal Engine 5 PCG.**

Built for the IWMI Flood Simulation Project — Kelani River Basin, Sri Lanka.

## Architecture

```
FastAPI (backend)  ←→  REST API  ←→  Leaflet + Vanilla JS (frontend)
     │                                        │
     ├── DEM Processing Service               ├── AOI Map Selector
     ├── Satellite Imagery Service             ├── Real-time Progress (WebSocket)
     ├── Building Extraction Service (OSM)     ├── Config Panels
     ├── Road Network Service (OSM → Splines)  ├── Download Manager
     ├── Power Infrastructure Service (OSM)    └── Layer Switching
     ├── UE5 Export Service
     └── Job Queue (background tasks)
```

## Project Structure

```
kelani-terrain-tool/
├── app/
│   ├── __init__.py
│   ├── main.py                  # FastAPI app entry point
│   ├── config.py                # Centralized configuration
│   ├── api/
│   │   ├── __init__.py
│   │   ├── router.py            # API route aggregator
│   │   ├── dem.py               # DEM fetch & process endpoints
│   │   ├── satellite.py         # Satellite imagery endpoints
│   │   ├── osm.py               # Building + road extraction endpoints
│   │   ├── export.py            # UE5 export / download endpoints
│   │   └── websocket.py         # WebSocket for progress updates
│   ├── core/
│   │   ├── __init__.py
│   │   ├── geo.py               # Geo math (WGS84, tile calcs, UTM auto-detect)
│   │   ├── png_writer.py        # 16-bit PNG writer
│   │   └── constants.py         # UE5 sizes, presets, DEM sources
│   ├── services/
│   │   ├── __init__.py
│   │   ├── dem_service.py       # DEM download + processing pipeline
│   │   ├── satellite_service.py # Satellite tile stitching
│   │   ├── buildings_service.py # OSM buildings → UE5 CSV (PCG-ready)
│   │   ├── roads_service.py     # OSM roads → UE5 spline CSV
│   │   ├── power_service.py     # OSM power infra → UE5 CSV (poles/towers/substations)
│   │   ├── ue5_service.py       # Normalization, resampling, scale calc
│   │   └── job_manager.py       # Background job tracking
│   ├── models/
│   │   ├── __init__.py
│   │   └── schemas.py           # Pydantic request/response models
│   ├── static/                  # Frontend assets
│   │   ├── css/
│   │   │   └── app.css
│   │   ├── js/
│   │   │   ├── app.js           # Main app controller
│   │   │   ├── map.js           # Leaflet map + AOI drawing
│   │   │   ├── sidebar.js       # Sidebar panel logic
│   │   │   ├── api.js           # API client + WebSocket
│   │   │   └── utils.js         # Geo math (client-side)
│   │   └── img/
│   └── templates/
│       └── index.html           # Main page (Jinja2 template)
├── tests/
│   ├── test_geo.py
│   ├── test_dem_service.py
│   └── test_ue5_service.py
├── scripts/
│   └── kelani_dem_to_ue.py      # Original CLI (still works standalone)
├── data/
│   ├── uploads/                 # User-uploaded DEMs
│   └── outputs/                 # Generated heightmaps & textures
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```

## Quick Start

```bash
# 1. Clone & install
pip install -r requirements.txt

# 2. Configure
cp .env.example .env
# Edit .env with your API keys

# 3. Run
uvicorn app.main:app --reload --port 8000

# 4. Open browser
# http://localhost:8000
```

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET`  | `/` | Web UI |
| `GET`  | `/api/presets` | Available region presets |
| `POST` | `/api/dem/fetch` | Start DEM download |
| `POST` | `/api/dem/process` | Process DEM → heightmap |
| `POST` | `/api/satellite/fetch` | Start satellite imagery download |
| `POST` | `/api/osm/buildings` | Extract building footprints → UE5 CSV |
| `POST` | `/api/osm/roads` | Extract road network → spline CSV |
| `POST` | `/api/osm/power` | Extract power infrastructure → UE5 CSV |
| `GET`  | `/api/job/{job_id}` | Check job status |
| `GET`  | `/api/download/{filename}` | Download output file |
| `WS`   | `/ws/progress/{job_id}` | Real-time progress stream |

### OSM Building Extraction

The `/api/osm/buildings` endpoint downloads building footprints from
OpenStreetMap, computes geometry properties (rotation, width, length
via minimum rotated rectangle), estimates heights from OSM tags, and
transforms everything to UE5 coordinates centered on the AOI.

**Output CSV** (UE5 DataTable-ready):
```
Name, OSM_ID, Latitude, Longitude, UE_X, UE_Y, UE_Z,
Rotation, Width_M, Length_M, Height_M, Width_CM, Length_CM, Height_CM,
Area_M2, Building_Type
```

### OSM Road Network Extraction

The `/api/osm/roads` endpoint downloads the road graph from OSM,
extracts spline vertices per road segment, and exports UE5-ready
spline data with metadata (type, lanes, width, speed limit).

**Output CSV** (UE5 Spline PCG-ready):
```
Name, SplineID, PointIndex, X, Y, Z,
RoadType, RoadName, Lanes, Width_CM, OneWay, SpeedLimit
```

### OSM Power Infrastructure Extraction

The `/api/osm/power` endpoint downloads electricity poles, transmission
towers, and substations from OpenStreetMap via the Overpass API. Each
feature is transformed to UE5 coordinates with height, material, and
voltage metadata from OSM tags.

**Filterable types:**
- `pole` — distribution poles (wood, concrete, steel)
- `tower` — high-voltage transmission towers / pylons
- `substation` — distribution & transmission substations

**Output CSV** (UE5 DataTable-ready):
```
Name, OSM_ID, InfraType, Latitude, Longitude, UE_X, UE_Y, UE_Z,
Height_M, Height_CM, Material, Voltage, Operator,
SubstationType, Structure, Ref, DisplayName
```

**UE5 workflow:** Import CSV as DataTable → PCG graph reads rows →
filter by `InfraType` → spawn different static meshes for poles,
towers, and substations.

### Coordinate System Alignment

All OSM extraction services share the same UE5 origin (bbox centroid)
and coordinate transform:

1. **Auto-detect UTM zone** from the AOI center
2. **Project to UTM** for metric accuracy
3. **Offset from bbox center** (same origin as heightmap)
4. **Scale meters → centimeters** (UE5 units)
5. **Invert Y axis** for UE5 left-handed coordinate system (roads)

This ensures buildings, roads, heightmap, and satellite texture all
align perfectly in UE5 without manual adjustment.

## Adding New Features

Each feature lives in its own service + API module:

1. Create `app/services/my_feature_service.py`
2. Create `app/api/my_feature.py` with FastAPI routes
3. Register in `app/api/router.py`
4. Add frontend panel in `static/js/sidebar.js`
