from datetime import datetime

import pytest

from app.risk_grid import build_grid


def test_historical_grid_is_transparent_and_bounded():
    result = build_grid(
        min_lat=51.0,
        min_lon=108.0,
        max_lat=51.2,
        max_lon=108.2,
        cell_degrees=0.1,
        fires=[
            {"lat": 51.05, "lon": 108.05, "date": datetime(2024, 6, 1), "area_ha": 10},
            {"lat": 51.05, "lon": 108.05, "date": datetime(2025, 6, 1), "area_ha": 12},
        ],
        mode="historical",
    )

    assert len(result["cells"]) >= 4
    assert result["weights"]["historical_frequency"] == 0.55
    assert max(cell["risk_index"] for cell in result["cells"]) == 1
    assert all(0 <= cell["risk_index"] <= 1 for cell in result["cells"])


def test_grid_rejects_excessive_resolution():
    with pytest.raises(ValueError, match="Слишком много"):
        build_grid(
            min_lat=0,
            min_lon=0,
            max_lat=1,
            max_lon=1,
            cell_degrees=0.002,
            fires=[],
        )


def test_grid_does_not_invent_missing_layers():
    result = build_grid(
        min_lat=51,
        min_lon=108,
        max_lat=51.1,
        max_lon=108.1,
        cell_degrees=0.1,
        fires=[],
    )
    assert "road layer unavailable" in result["data_quality"]
    assert result["cells"][0]["factors"]["distance_to_roads"] is None
