"""Raster historical fire-density overlay for fast map rendering."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from PIL import Image


def render_fire_density(
    fires: pd.DataFrame,
    bounds: tuple[float, float, float, float],
    destination: Path,
    *,
    width: int = 384,
) -> dict[str, Any]:
    """Render a green baseline with smoothed yellow/orange/red fire hotspots.

    Bounds order is ``(south, west, north, east)``. A compact raster is much
    cheaper to transfer and paint than thousands of vector grid polygons.
    """
    south, west, north, east = bounds
    width = max(128, min(768, int(width)))
    height = max(128, min(768, round(width * (north - south) / max(east - west, 1e-9))))
    counts = np.zeros((height, width), dtype=np.float32)
    if not fires.empty:
        lons = fires["lon"].to_numpy(dtype=np.float64)
        lats = fires["lat"].to_numpy(dtype=np.float64)
        xs = np.clip(((lons - west) / (east - west) * width).astype(int), 0, width - 1)
        ys = np.clip(((north - lats) / (north - south) * height).astype(int), 0, height - 1)
        np.add.at(counts, (ys, xs), 1)

    import cv2

    sigma = max(3.0, width * 0.022)
    density = cv2.GaussianBlur(counts, (0, 0), sigmaX=sigma, sigmaY=sigma)
    positive = density[density > 0]
    scale = float(np.percentile(positive, 99)) if positive.size else 1.0
    normalized = np.clip(np.log1p(density) / max(np.log1p(scale), 1e-6), 0, 1)

    # Green is the full-area baseline. Non-zero density progresses through the
    # same low-to-high ordering used by the ISDM seasonal reference maps.
    stops = [
        (0.0, np.array([39, 174, 96], dtype=np.float32)),      # green
        (0.18, np.array([255, 235, 59], dtype=np.float32)),    # yellow
        (0.52, np.array([243, 145, 38], dtype=np.float32)),    # orange
        (1.0, np.array([215, 25, 28], dtype=np.float32)),      # red
    ]
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    for channel in range(3):
        rgb[..., channel] = np.interp(
            normalized,
            [stop[0] for stop in stops],
            [stop[1][channel] for stop in stops],
        ).astype(np.uint8)
    alpha = np.where(density > 0, 205, 145).astype(np.uint8)
    rgba = np.dstack((rgb, alpha))
    destination.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(destination, optimize=True)
    return {
        "width": width,
        "height": height,
        "fire_count": int(counts.sum()),
        "peak_density": float(density.max()) if density.size else 0.0,
    }
