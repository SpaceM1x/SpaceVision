"""App configuration (env-overridable)."""
from __future__ import annotations

import os
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _resolve_shp_path(raw: str) -> Path:
    path = Path(raw)
    if path.is_absolute():
        return path
    return (_PROJECT_ROOT / path).resolve()


ROADS_SHP_PATH = _resolve_shp_path(os.environ.get("ROADS_SHP_PATH", "gis/roads/roads.shp"))

# Optional settlements layer for the distance-decay model.  When the file is
# absent, the API falls back to OSM settlements.
SETTLEMENTS_SHP_PATH = _resolve_shp_path(
    os.environ.get("SETTLEMENTS_SHP_PATH", "gis/settlements/settlements.shp")
)

# Optional thematic layers. They are never inferred from missing files.
RIVERS_SHP_PATH = _resolve_shp_path(os.environ.get("RIVERS_SHP_PATH", "gis/water/rivers.shp"))
WATER_SHP_PATH = _resolve_shp_path(os.environ.get("WATER_SHP_PATH", "gis/water/water.shp"))
REFERENCE_ROADS_SHP_PATH = _resolve_shp_path(
    os.environ.get(
        "REFERENCE_ROADS_SHP_PATH",
        "Информация от заказчика/БНЦ/Дороги с NexGIS/Дороги с NexGIS.shp",
    )
)

# SHP road influence: characteristic distance (m). The weight is part of the
# logistic model coefficients in ``fire_risk``.
R0_METERS = float(os.environ.get("R0_METERS", "500.0"))

# Metric CRS for distance calculations; empty -> derive UTM zone automatically.
METRIC_CRS = os.environ.get("METRIC_CRS", "").strip() or None

# Fallback map centre (Zaigraevsky district).
DEFAULT_MAP_CENTER = (51.85, 108.27)
DEFAULT_MAP_ZOOM = 9
