"""Transparent, data-backed grid risk calculation for the map.

This is deliberately not presented as a calibrated ignition probability.  The
historical layer is a normalized frequency index, while the mathematical layer
combines only measured distances and historical frequency. Missing layers are
reported in ``data_quality`` instead of being replaced with made-up values.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from shapely.geometry import Point


def _category(value: float) -> str:
    if value < 0.2:
        return "very_low"
    if value < 0.4:
        return "low"
    if value < 0.6:
        return "medium"
    if value < 0.8:
        return "high"
    return "critical"


def build_grid(
    *,
    min_lat: float,
    min_lon: float,
    max_lat: float,
    max_lon: float,
    cell_degrees: float,
    fires: list[dict[str, Any]],
    roads: Any = None,
    settlements: Any = None,
    mode: str = "mathematical",
) -> dict[str, Any]:
    if min_lat >= max_lat or min_lon >= max_lon:
        raise ValueError("Некорректные границы области.")
    if not 0.002 <= cell_degrees <= 2:
        raise ValueError("Размер ячейки должен быть от 0.002 до 2 градусов.")

    max_cells = 10_000
    # Subtract a tiny epsilon so exact decimal boundaries do not create an
    # accidental extra row/column due to binary floating point.
    columns = math.ceil((max_lon - min_lon) / cell_degrees - 1e-10)
    rows = math.ceil((max_lat - min_lat) / cell_degrees - 1e-10)
    if columns * rows > max_cells:
        raise ValueError(f"Слишком много ячеек ({columns * rows}). Увеличьте размер ячейки.")

    fire_years = {item["date"].year for item in fires if item.get("date")}
    years = max(1, (max(fire_years) - min(fire_years) + 1) if fire_years else 1)
    counts: list[int] = []
    cells: list[dict[str, Any]] = []

    for row in range(rows):
        south = min_lat + row * cell_degrees
        north = min(max_lat, south + cell_degrees)
        for column in range(columns):
            west = min_lon + column * cell_degrees
            east = min(max_lon, west + cell_degrees)
            center = Point((west + east) / 2, (south + north) / 2)
            in_cell = [
                fire for fire in fires
                if south <= fire["lat"] <= north and west <= fire["lon"] <= east
            ]
            counts.append(len(in_cell))
            cells.append({
                "row": row,
                "column": column,
                "bbox": [south, west, north, east],
                "center": {"lat": center.y, "lon": center.x},
                "fire_count": len(in_cell),
                "fire_area_ha": sum(float(fire.get("area_ha") or 0) for fire in in_cell),
            })

    peak = max(counts, default=0)
    quality = ["historical registry" if fires else "historical registry unavailable"]
    if roads is None:
        quality.append("road layer unavailable")
    if settlements is None:
        quality.append("settlement layer unavailable")

    for cell in cells:
        historical = cell["fire_count"] / peak if peak else 0.0
        distance_factors: dict[str, float] = {}
        if roads is not None:
            distance_factors["road"] = math.exp(-0.0025 * roads(center_from_cell(cell)))
        if settlements is not None:
            distance_factors["settlement"] = math.exp(
                -0.0012 * settlements(center_from_cell(cell))
            )
        anthropogenic = sum(distance_factors.values()) / len(distance_factors) if distance_factors else None
        if mode == "historical":
            index = historical
        else:
            # Weights are explicit and exposed in the response for auditability.
            index = 0.55 * historical + 0.45 * (anthropogenic or 0.0)
        cell["historical_index"] = round(historical, 6)
        cell["mathematical_index"] = round(index, 6)
        cell["risk_index"] = round(index, 6)
        cell["category"] = _category(index)
        cell["factors"] = {
            "historical_frequency": round(historical, 6),
            "distance_to_roads": distance_factors.get("road"),
            "distance_to_settlements": distance_factors.get("settlement"),
        }

    return {
        "mode": mode,
        "resolution_degrees": cell_degrees,
        "generated_at": datetime.utcnow().isoformat(),
        "historical_years": years,
        "data_quality": quality,
        "limitations": [
            "Индекс не является откалиброванной вероятностью возгорания.",
            "Метеорологические и спутниковые факторы не включены без актуальных данных.",
        ],
        "weights": {"historical_frequency": 0.55, "anthropogenic_distance": 0.45},
        "cells": cells,
    }


def center_from_cell(cell: dict[str, Any]) -> Point:
    lat, lon = cell["center"]["lat"], cell["center"]["lon"]
    return Point(lon, lat)
