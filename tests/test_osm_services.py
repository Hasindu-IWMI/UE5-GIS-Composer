"""Tests for OSM extraction services — UTM detection + service contracts."""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.geo import auto_utm_epsg, auto_utm_for_bbox


# ─── UTM Auto-Detection ───────────────────────────────────

def test_utm_sri_lanka():
    """Sri Lanka (Colombo ~80°E, 7°N) → UTM Zone 44N."""
    epsg = auto_utm_epsg(7.0, 80.0)
    assert epsg == "EPSG:32644", f"Expected EPSG:32644, got {epsg}"


def test_utm_ethiopia():
    """Dolo Ado, Ethiopia (~42°E, 4°N) → UTM Zone 38N."""
    epsg = auto_utm_epsg(4.18, 42.08)
    assert epsg == "EPSG:32638", f"Expected EPSG:32638, got {epsg}"


def test_utm_georgia_usa():
    """Georgia, USA (~84°W, 34°N) → UTM Zone 16N."""
    epsg = auto_utm_epsg(33.9, -84.9)
    assert epsg == "EPSG:32616", f"Expected EPSG:32616, got {epsg}"


def test_utm_southern_hemisphere():
    """Sydney (~151°E, 34°S) → UTM Zone 56S."""
    epsg = auto_utm_epsg(-34.0, 151.0)
    assert epsg == "EPSG:32756", f"Expected EPSG:32756, got {epsg}"


def test_utm_from_bbox():
    """Full Kelani Basin bbox → UTM Zone 44N."""
    epsg = auto_utm_for_bbox(6.75, 7.25, 79.85, 80.65)
    assert epsg == "EPSG:32644", f"Expected EPSG:32644, got {epsg}"


def test_utm_dolo_ado_bbox():
    """Dolo Ado bbox from building script → UTM Zone 38N."""
    epsg = auto_utm_for_bbox(4.155, 4.199, 42.055, 42.099)
    assert epsg == "EPSG:32638", f"Expected EPSG:32638, got {epsg}"


# ─── Service module imports ────────────────────────────────

def test_buildings_service_importable():
    """Verify buildings service module can be imported."""
    try:
        from app.services.buildings_service import extract_buildings
        assert callable(extract_buildings)
        print("  ✓ buildings_service imports OK")
    except ImportError as e:
        # osmnx may not be installed in test env — that's OK
        if "osmnx" in str(e) or "geopandas" in str(e):
            print(f"  ⚠ Skipped (missing dep): {e}")
        else:
            raise


def test_roads_service_importable():
    """Verify roads service module can be imported."""
    try:
        from app.services.roads_service import extract_roads, ROAD_CATEGORIES
        assert callable(extract_roads)
        assert "major" in ROAD_CATEGORIES
        assert "minor" in ROAD_CATEGORIES
        print("  ✓ roads_service imports OK")
    except ImportError as e:
        if "osmnx" in str(e) or "geopandas" in str(e):
            print(f"  ⚠ Skipped (missing dep): {e}")
        else:
            raise


def test_schemas_importable():
    """Verify new Pydantic schemas exist."""
    from app.models.schemas import (
        BuildingExtractRequest,
        RoadExtractRequest,
        BuildingExtractResult,
        RoadExtractResult,
    )
    # Validate default construction
    req = BuildingExtractRequest(
        bbox={"south": 6.88, "north": 7.05, "west": 79.85, "east": 80.10}
    )
    assert req.default_height == 5.0
    assert req.include_geojson is True

    req2 = RoadExtractRequest(
        bbox={"south": 6.88, "north": 7.05, "west": 79.85, "east": 80.10}
    )
    assert req2.network_type == "all"
    assert req2.road_filter is None
    assert req2.simplify is True
    print("  ✓ Pydantic schemas OK")


# ─── Run ───────────────────────────────────────────────────

if __name__ == "__main__":
    test_utm_sri_lanka()
    test_utm_ethiopia()
    test_utm_georgia_usa()
    test_utm_southern_hemisphere()
    test_utm_from_bbox()
    test_utm_dolo_ado_bbox()
    test_buildings_service_importable()
    test_roads_service_importable()
    test_schemas_importable()
    print("\n✓ All OSM extraction tests passed!")
