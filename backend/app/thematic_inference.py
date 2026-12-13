"""Optional multi-class thematic segmentation for satellite snapshots.

Models are downloaded lazily. Building footprints are a measurable proxy for
built-up/settled areas, not administrative settlement boundaries.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

BUILDING_MODEL_ID = os.environ.get(
    "BUILDING_SEGMENTATION_MODEL_ID",
    "mipedro1/segformer-buildings-segmentation",
)
WATER_MODEL_ID = os.environ.get(
    "WATER_SEGMENTATION_MODEL_ID",
    "M-Montasser/Satellite_Water_Segmentation",
)
THEMATIC_DEVICE = os.environ.get("THEMATIC_MODEL_DEVICE", "").strip()
_building: tuple[Any, Any, Any] | None = None
_water: Any = None
_lock = threading.Lock()


class ThematicInferenceError(RuntimeError):
    pass


def model_status() -> dict[str, Any]:
    return {
        "building": {
            "model_id": BUILDING_MODEL_ID,
            "available": True,
            "loaded": _building is not None,
            "semantic": "built_up_proxy",
            "license": "MIT",
        },
        "water": {
            "model_id": WATER_MODEL_ID,
            "available": _water is not None or _tensorflow_available(),
            "loaded": _water is not None,
            "license": "MIT",
        },
    }


def _tensorflow_available() -> bool:
    try:
        import tensorflow  # noqa: F401
        return True
    except ImportError:
        return False


def _load_building() -> tuple[Any, Any, Any]:
    global _building
    if _building is not None:
        return _building
    with _lock:
        if _building is not None:
            return _building
        try:
            import torch
            from transformers import AutoImageProcessor, SegformerForSemanticSegmentation

            device = torch.device(
                THEMATIC_DEVICE or ("cuda" if torch.cuda.is_available() else "cpu")
            )
            processor = AutoImageProcessor.from_pretrained(BUILDING_MODEL_ID)
            model = SegformerForSemanticSegmentation.from_pretrained(BUILDING_MODEL_ID)
            model.to(device)
            model.eval()
            _building = (processor, model, device)
            return _building
        except Exception as error:
            raise ThematicInferenceError(
                f"Не удалось загрузить модель застройки {BUILDING_MODEL_ID}: {error}"
            ) from error


def _load_water() -> Any:
    global _water
    if _water is not None:
        return _water
    with _lock:
        if _water is not None:
            return _water
        try:
            import tensorflow as tf
            from huggingface_hub import hf_hub_download

            path = hf_hub_download(WATER_MODEL_ID, "water_segmentation_model.h5")
            _water = tf.keras.models.load_model(path, compile=False)
            return _water
        except Exception as error:
            raise ThematicInferenceError(
                "Не удалось загрузить водную модель. Установите tensorflow-cpu: "
                f"{error}"
            ) from error


def _building_mask(image: Image.Image) -> np.ndarray:
    import torch
    import torch.nn.functional as functional

    processor, model, device = _load_building()
    inputs = processor(images=image, return_tensors="pt")
    inputs = {key: value.to(device) for key, value in inputs.items()}
    with torch.inference_mode():
        logits = model(**inputs).logits
        logits = functional.interpolate(
            logits, size=(image.height, image.width), mode="bilinear", align_corners=False
        )
        # Binary building models generally expose foreground as class 1.
        index = 1 if logits.shape[1] > 1 else 0
        mask = logits.softmax(dim=1)[0, index].cpu().numpy()
    return mask >= float(os.environ.get("BUILDING_SEGMENTATION_THRESHOLD", "0.5"))


def _water_mask(image: Image.Image) -> np.ndarray:
    model = _load_water()
    size = int(os.environ.get("WATER_MODEL_INPUT_SIZE", "256"))
    resized = np.asarray(image.resize((size, size))).astype("float32") / 255.0
    output = np.asarray(model.predict(resized[None, ...], verbose=0))
    values = output[0]
    if values.ndim == 3 and values.shape[-1] > 1:
        values = values[..., -1]
    elif values.ndim == 3:
        values = values[..., 0]
    mask = Image.fromarray((values >= 0.5).astype("uint8") * 255).resize(
        (image.width, image.height), Image.Resampling.NEAREST
    )
    return np.asarray(mask) > 0


def run_thematic_segmentation(
    image_path: Path,
    prediction_dir: Path,
    *,
    include_water: bool = True,
    include_built_up: bool = True,
) -> dict[str, Path]:
    image = Image.open(image_path).convert("RGB")
    image_rgb = np.asarray(image)
    masks: dict[str, np.ndarray] = {}
    if include_built_up:
        masks["settlement"] = _building_mask(image)
    if include_water:
        masks["water"] = _water_mask(image)
    if not masks:
        raise ThematicInferenceError("Не выбран ни один тематический класс.")

    prediction_dir.mkdir(parents=True, exist_ok=True)
    stem = image_path.stem
    outputs: dict[str, Path] = {}
    overlay = image_rgb.copy()
    colors = {"water": np.array([30, 120, 255]), "settlement": np.array([255, 130, 20])}
    for label, mask in masks.items():
        mask_path = prediction_dir / f"{stem}_{label}_mask.png"
        Image.fromarray(mask.astype("uint8") * 255, mode="L").save(mask_path)
        outputs[f"{label}_mask"] = mask_path
        overlay[mask] = (0.55 * overlay[mask] + 0.45 * colors[label]).astype("uint8")
    overlay_path = prediction_dir / f"{stem}_thematic_overlay.png"
    Image.fromarray(overlay, mode="RGB").save(overlay_path)
    outputs["overlay"] = overlay_path
    return outputs
