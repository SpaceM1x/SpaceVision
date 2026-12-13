"""Convert georeferenced segmentation masks into reviewable GeoJSON features."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, mapping, shape
from shapely.ops import unary_union


class VectorizationError(ValueError):
    pass


def vectorize_mask(
    mask_path: Path,
    bounds: list[float],
    *,
    object_type: str = "road",
    threshold: int = 1,
    min_area_pixels: int = 8,
) -> dict[str, Any]:
    """Polygonize a PNG mask and attach its WGS84 extent.

    Roads are represented by center-approximating boundary lines because the
    segmentation model produces a road footprint, not a centerline. The
    original mask is retained and the generated result is marked ``review``.
    """
    if object_type not in {"road", "water", "settlement"}:
        raise VectorizationError("Поддерживаются типы road, water и settlement.")
    if len(bounds) != 4 or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
        raise VectorizationError("Некорректная геопривязка снимка.")
    if not mask_path.exists():
        raise VectorizationError("Маска сегментации не найдена.")

    import numpy as np
    import rasterio
    from rasterio.features import shapes
    from rasterio.transform import from_bounds
    from PIL import Image

    mask = np.array(Image.open(mask_path).convert("L"))
    if mask.ndim != 2 or mask.size == 0:
        raise VectorizationError("Маска должна быть непустым одноканальным изображением.")
    south, west, north, east = bounds
    transform = from_bounds(west, south, east, north, mask.shape[1], mask.shape[0])
    polygons = []
    for geometry, value in shapes(mask, mask=mask >= threshold, transform=transform):
        if not value:
            continue
        candidate = shape(geometry)
        if candidate.area >= min_area_pixels * abs(transform.a * transform.e):
            fixed = candidate.buffer(0)
            if not fixed.is_empty and fixed.is_valid:
                polygons.append(fixed)
    if not polygons:
        return {
            "type": "FeatureCollection",
            "features": [],
            "source": "neural_segmentation",
            "object_type": object_type,
            "status": "review",
            "crs": "EPSG:4326",
        }

    merged = unary_union(polygons)
    if object_type == "road":
        if isinstance(merged, Polygon):
            geometries = [merged.boundary]
        elif isinstance(merged, MultiPolygon):
            geometries = [polygon.boundary for polygon in merged.geoms]
        else:
            geometries = [merged]
    else:
        geometries = list(merged.geoms) if isinstance(merged, MultiPolygon) else [merged]

    features = []
    for index, geometry in enumerate(geometries):
        if geometry.is_empty or not geometry.is_valid:
            continue
        features.append({
            "type": "Feature",
            "geometry": mapping(geometry),
            "properties": {
                "id": index,
                "object_type": object_type,
                "source": "neural_segmentation",
                "confidence": None,
                "review_status": "review",
            },
        })
    return {
        "type": "FeatureCollection",
        "features": features,
        "source": "neural_segmentation",
        "object_type": object_type,
        "status": "review",
        "crs": "EPSG:4326",
    }
