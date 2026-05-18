"""Tests for app.core.geo — geographic calculations."""

import math
import sys
import os

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.geo import (
    geo_constants, calc_geo_distances, square_bounds,
    deg2tile, tile2latlon_nw, auto_zoom_for_size,
    estimate_tiles, native_resolution_m,
)


def test_geo_constants_equator():
    m_lat, m_lon = geo_constants(0.0)
    # At equator, both should be ~111km per degree
    assert 110_000 < m_lat < 112_000
    assert 110_000 < m_lon < 112_000


def test_geo_constants_sri_lanka():
    m_lat, m_lon = geo_constants(7.0)
    # At 7°N, lat should be ~110km, lon slightly less
    assert 110_000 < m_lat < 112_000
    assert 109_000 < m_lon < 112_000


def test_square_bounds():
    b = square_bounds(7.0, 80.0, 10000)  # 10km square
    assert b["south"] < 7.0 < b["north"]
    assert b["west"] < 80.0 < b["east"]
    # Check symmetry
    assert abs((b["north"] - 7.0) - (7.0 - b["south"])) < 1e-6


def test_calc_geo_distances():
    ns, ew, _, _ = calc_geo_distances(6.75, 7.25, 79.85, 80.65)
    # Full basin: ~55km N-S, ~88km E-W
    assert 50_000 < ns < 60_000
    assert 80_000 < ew < 95_000


def test_deg2tile():
    x, y = deg2tile(7.0, 80.0, 10)
    assert isinstance(x, int)
    assert isinstance(y, int)
    assert 0 <= x < 1024
    assert 0 <= y < 1024


def test_auto_zoom():
    z = auto_zoom_for_size(6.75, 7.25, 79.85, 80.65, 8192, 256, 18)
    assert 10 <= z <= 18


def test_estimate_tiles():
    info = estimate_tiles(6.75, 7.25, 79.85, 80.65, 12)
    assert info["nx"] > 0
    assert info["ny"] > 0
    assert info["total"] == info["nx"] * info["ny"]


def test_native_resolution():
    res = native_resolution_m(7.0, 14)
    # At z14, ~9.5m/px at equator, similar at 7°N
    assert 5 < res < 15


if __name__ == "__main__":
    test_geo_constants_equator()
    test_geo_constants_sri_lanka()
    test_square_bounds()
    test_calc_geo_distances()
    test_deg2tile()
    test_auto_zoom()
    test_estimate_tiles()
    test_native_resolution()
    print("✓ All geo tests passed!")
