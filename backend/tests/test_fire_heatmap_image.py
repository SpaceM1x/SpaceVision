import pandas as pd
from PIL import Image

from app.fire_heatmap import render_fire_density


def test_heatmap_has_green_baseline_and_hotspot(tmp_path):
    fires = pd.DataFrame([
        {"lat": 51.5, "lon": 108.5},
        {"lat": 51.5, "lon": 108.5},
        {"lat": 51.5, "lon": 108.5},
        {"lat": 51.5, "lon": 108.5},
    ])
    target = tmp_path / "heat.png"
    info = render_fire_density(fires, (51, 108, 52, 109), target, width=256)
    image = Image.open(target).convert("RGBA")
    center = image.getpixel((128, 128))
    empty = image.getpixel((20, 20))

    assert info["fire_count"] == 4
    assert center[0] > center[1]  # concentrated hotspot is red/orange
    assert empty[1] > empty[0]  # no-fire baseline is green
    assert center[3] > 0 and empty[3] > 0


def test_empty_heatmap_is_green(tmp_path):
    target = tmp_path / "empty.png"
    info = render_fire_density(
        pd.DataFrame(columns=["lat", "lon"]),
        (51, 108, 52, 109),
        target,
        width=256,
    )
    pixel = Image.open(target).convert("RGBA").getpixel((128, 128))
    assert info["fire_count"] == 0
    assert pixel[1] > pixel[0]
