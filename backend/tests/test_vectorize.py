import numpy as np
from PIL import Image
from shapely.geometry import shape

from app.vectorize import vectorize_mask


def test_road_mask_vectors_as_filled_polygons(tmp_path):
    mask = np.zeros((100, 120), dtype=np.uint8)
    mask[40:58, 8:112] = 255
    path = tmp_path / "roads.png"
    Image.fromarray(mask).save(path)

    result = vectorize_mask(
        path,
        [51.0, 108.0, 51.1, 108.12],
        object_type="road",
    )

    assert result["features"]
    geometry = shape(result["features"][0]["geometry"])
    assert geometry.geom_type == "Polygon"
    assert geometry.area > 0
    assert result["features"][0]["properties"]["review_status"] == "review"
