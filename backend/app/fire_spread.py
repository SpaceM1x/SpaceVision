"""An explainable first-order fire spread envelope.

This is an operational screening model, not an incident-command perimeter.
It uses an elliptical envelope with wind anisotropy and explicitly reports all
assumptions so a Rothermel/FARSITE adapter can replace it later.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _destination(lat: float, lon: float, distance_m: float, bearing_deg: float) -> list[float]:
    earth = 6_371_000.0
    bearing = math.radians(bearing_deg)
    lat_rad = math.radians(lat)
    north = distance_m * math.cos(bearing)
    east = distance_m * math.sin(bearing)
    return [
        lon + math.degrees(east / (earth * max(0.1, math.cos(lat_rad)))),
        lat + math.degrees(north / earth),
    ]


def forecast_spread(
    *,
    lat: float,
    lon: float,
    horizons_hours: list[float],
    wind_speed_mps: float,
    wind_direction_deg: float,
    temperature_c: float | None = None,
    humidity_pct: float | None = None,
    fuel_factor: float = 1.0,
) -> dict[str, Any]:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("Некорректные координаты очага.")
    if wind_speed_mps < 0 or not 0 <= wind_direction_deg <= 360:
        raise ValueError("Некорректные параметры ветра.")
    if not horizons_hours or any(hour <= 0 or hour > 168 for hour in horizons_hours):
        raise ValueError("Горизонт прогноза должен быть от 0 до 168 часов.")
    if not 0.1 <= fuel_factor <= 3:
        raise ValueError("fuel_factor должен быть от 0.1 до 3.")

    temperature_factor = 1.0 + _clamp(((temperature_c or 20) - 20) / 40, -0.3, 0.8)
    humidity_factor = 1.0 - _clamp(((humidity_pct or 45) - 45) / 100, -0.3, 0.4)
    base_rate_mph = 18.0 * fuel_factor * temperature_factor * humidity_factor
    # Wind direction is the direction the fire front is pushed toward.
    wind_factor = 1.0 + min(2.5, wind_speed_mps / 4.0)
    features = []
    for hours in sorted(set(horizons_hours)):
        calm_radius = base_rate_mph * hours
        downwind_radius = calm_radius * wind_factor
        crosswind_radius = calm_radius * (1.0 + min(0.6, wind_speed_mps / 20.0))
        coordinates = [
            _destination(
                lat,
                lon,
                downwind_radius * crosswind_radius / math.sqrt(
                    (downwind_radius * math.sin(math.radians(angle))) ** 2
                    + (crosswind_radius * math.cos(math.radians(angle))) ** 2
                ),
                wind_direction_deg + angle,
            )
            for angle in range(0, 360, 10)
        ]
        coordinates.append(coordinates[0])
        area_ha = math.pi * downwind_radius * crosswind_radius / 10_000
        features.append({
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [coordinates]},
            "properties": {
                "horizon_hours": hours,
                "area_ha": round(area_ha, 2),
                "forecast": True,
            },
        })
    return {
        "type": "FeatureCollection",
        "features": features,
        "generated_at": datetime.utcnow().isoformat(),
        "source": "elliptical_screening_model",
        "confidence": "screening",
        "limitations": [
            "Не заменяет Rothermel/FARSITE и оперативную границу пожара.",
            "Рельеф, фактическая влажность топлива и преграды не подключены.",
        ],
        "parameters": {
            "origin": {"lat": lat, "lon": lon},
            "wind_speed_mps": wind_speed_mps,
            "wind_direction_deg": wind_direction_deg,
            "temperature_c": temperature_c,
            "humidity_pct": humidity_pct,
            "fuel_factor": fuel_factor,
            "base_rate_mph": round(base_rate_mph, 3),
        },
    }
