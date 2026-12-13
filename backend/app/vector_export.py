"""Export reviewed vector features to interoperable GIS formats."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.sax.saxutils import escape


def _features(payload: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "geometry": json.loads(item.geometry_json),
            "properties": {
                "id": item.id,
                "upload_id": item.upload_id,
                "object_type": item.object_type,
                "source": item.source,
                "confidence": item.confidence,
                "review": item.review_status,
            },
        }
        for item in payload
    ]


def export_shapefile(features: list[Any], destination: Path, layer_name: str) -> Path:
    """Write a WGS84 shapefile and package all sidecars as a ZIP."""
    import geopandas as gpd
    from shapely.geometry import shape

    values = _features(features)
    if not values:
        raise ValueError("Нет объектов для выгрузки.")
    gdf = gpd.GeoDataFrame(
        [item["properties"] for item in values],
        geometry=[shape(item["geometry"]) for item in values],
        crs="EPSG:4326",
    )
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        stem = folder / layer_name
        gdf.to_file(stem.with_suffix(".shp"), driver="ESRI Shapefile", encoding="UTF-8")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
            for sidecar in folder.glob(f"{layer_name}.*"):
                archive.write(sidecar, sidecar.name)
    return destination


def export_osm_xml(features: list[Any], destination: Path) -> Path:
    """Create an OSM-compatible review file; this never uploads to OSM."""
    from shapely.geometry import shape

    values = _features(features)
    if not values:
        raise ValueError("Нет объектов для выгрузки.")
    nodes: list[str] = []
    ways: list[str] = []
    node_id = -1
    way_id = -1
    for item in values:
        geometry = shape(item["geometry"])
        lines = list(geometry.geoms) if geometry.geom_type.startswith("Multi") else [geometry]
        for line in lines:
            coordinates = list(line.exterior.coords) if geometry.geom_type.endswith("Polygon") else list(line.coords)
            refs = []
            for lon, lat in coordinates:
                nodes.append(f'<node id="{node_id}" lat="{lat:.8f}" lon="{lon:.8f}" />')
                refs.append(f'<nd ref="{node_id}" />')
                node_id -= 1
            tags = item["properties"]
            tag = "highway" if tags["object_type"] == "road" else (
                "natural" if tags["object_type"] == "water" else "place"
            )
            value = "unclassified" if tag == "highway" else (
                "water" if tag == "natural" else "hamlet"
            )
            ways.append(
                f'<way id="{way_id}">{"".join(refs)}'
                f'<tag k="{tag}" v="{value}" />'
                '<tag k="source" v="SpaceVision neural segmentation" />'
                '<tag k="fixme" v="Review before importing" /></way>'
            )
            way_id -= 1
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<osm version="0.6" generator="SpaceVision">\n'
        + "\n".join(nodes + ways)
        + "\n</osm>\n",
        encoding="utf-8",
    )
    return destination


def build_colored_overlay(
    image_path: Path,
    features: list[Any],
    bounds: list[float],
    destination: Path,
) -> Path:
    """Render reviewed classes on a transparent image in snapshot coordinates."""
    from PIL import Image, ImageDraw
    from shapely.geometry import shape

    image = Image.open(image_path).convert("RGBA")
    overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    south, west, north, east = bounds
    colors = {
        "road": (220, 38, 38, 190),
        "water": (37, 99, 235, 170),
        "settlement": (234, 88, 12, 180),
    }

    def pixel(lon: float, lat: float) -> tuple[int, int]:
        return (
            round((lon - west) / (east - west) * (image.width - 1)),
            round((north - lat) / (north - south) * (image.height - 1)),
        )

    for item in features:
        geometry = shape(json.loads(item.geometry_json))
        color = colors.get(item.object_type, (124, 58, 237, 170))
        parts = list(geometry.geoms) if geometry.geom_type.startswith("Multi") else [geometry]
        for part in parts:
            if geometry.geom_type.endswith("Polygon"):
                points = [pixel(lon, lat) for lon, lat in part.exterior.coords]
                draw.polygon(points, fill=color)
            elif geometry.geom_type.endswith("LineString"):
                points = [pixel(lon, lat) for lon, lat in part.coords]
                draw.line(points, fill=color, width=max(2, image.width // 800))
    destination.parent.mkdir(parents=True, exist_ok=True)
    overlay.save(destination)
    return destination
