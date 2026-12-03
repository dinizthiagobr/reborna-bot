"""Cached client radar atlas with the illustrated C1 map as a fallback."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    Image = None

from .radar_map import RADAR_MAP_BOUNDS, RADAR_MAP_SIZE, ensure_radar_map

FALLBACK_WORLD_MAP_PATH = Path(__file__).resolve().parents[1] / ".l2c1" / "downloads" / "c1-world-map.jpg"
FALLBACK_WORLD_MAP_SIZE = (1642, 1476)
# Approximate coverage checked against the C1 town and starter-area landmarks.
FALLBACK_WORLD_MAP_BOUNDS = (-131072, -32768, 196608, 262144)


@dataclass(slots=True)
class WorldMap:
    image: Image.Image
    bounds: tuple[int, int, int, int]


def load_world_map() -> WorldMap | None:
    if Image is None:
        return None

    try:
        radar_path = ensure_radar_map()
        with Image.open(radar_path) as source:
            if source.size == RADAR_MAP_SIZE:
                return WorldMap(source.convert("RGB"), RADAR_MAP_BOUNDS)
    except (OSError, ValueError, Image.DecompressionBombError):
        pass

    try:
        with Image.open(FALLBACK_WORLD_MAP_PATH) as source:
            if source.size == FALLBACK_WORLD_MAP_SIZE:
                return WorldMap(source.convert("RGB"), FALLBACK_WORLD_MAP_BOUNDS)
    except (OSError, Image.DecompressionBombError):
        pass

    return None


def render_world_map(world_map: WorldMap, left: float, top: float, spacing: float, width: int, height: int) -> bytes:
    image = world_map.image
    world_left, world_top, world_right, world_bottom = world_map.bounds
    x_scale = image.width / (world_right - world_left)
    y_scale = image.height / (world_bottom - world_top)
    x, y = (left - world_left) * x_scale, (top - world_top) * y_scale
    box = (x, y, x + width * spacing * x_scale, y + height * spacing * y_scale)
    viewport = image.transform((width, height), Image.Transform.EXTENT, box, Image.Resampling.BICUBIC,
                               fillcolor=(17, 24, 33))

    return f"P6\n{width} {height}\n255\n".encode("ascii") + viewport.tobytes()
