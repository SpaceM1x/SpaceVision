import pytest

from app.fire_spread import forecast_spread


def test_spread_returns_ordered_forecast_polygons():
    result = forecast_spread(
        lat=51.8,
        lon=108.1,
        horizons_hours=[24, 6, 12],
        wind_speed_mps=5,
        wind_direction_deg=90,
    )
    assert [item["properties"]["horizon_hours"] for item in result["features"]] == [6, 12, 24]
    assert all(item["properties"]["forecast"] for item in result["features"])
    assert result["confidence"] == "screening"


def test_spread_validates_inputs():
    with pytest.raises(ValueError):
        forecast_spread(
            lat=51.8,
            lon=108.1,
            horizons_hours=[6],
            wind_speed_mps=-1,
            wind_direction_deg=90,
        )
