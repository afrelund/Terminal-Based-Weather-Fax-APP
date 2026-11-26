"""Local-only basemap loading; Ultimaps downloads are never redistributed."""

import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image

ULTIMAPS_NAME = "ultimaps-blank-map-of-world-dark-hq.png"
# Map rectangle in Ultimaps' 1200-square vector reference. The PNG is 3x.
ULTIMAPS_RECT = (10.0, 212.02063734886548, 1190.0, 987.9793626511345)
ULTIMAPS_WIDTH = 1180.0
ULTIMAPS_HEIGHT = 775.958725302269
# Equator offset verified against Singapore and Isle of Man in the vector map.
ULTIMAPS_EQUATOR = 549.1


@dataclass(frozen=True)
class MapSource:
    path: Path | None = None

    @property
    def ultimaps(self) -> bool:
        return self.path is not None

    @property
    def aspect(self) -> float:
        return ULTIMAPS_WIDTH / ULTIMAPS_HEIGHT if self.ultimaps else 2.0

    @property
    def credit(self) -> str:
        return "Map: Ultimaps.com" if self.ultimaps else "Made with Natural Earth"


def local_ultimaps_path() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    return base / "wxfax" / "maps" / ULTIMAPS_NAME


@lru_cache(maxsize=1)
def ultimaps_image(path: Path) -> Image.Image:
    with Image.open(path) as image:
        if image.format != "PNG" or image.size != (3600, 3600):
            raise ValueError("Expected the 3600×3600 Ultimaps PNG")
        # Section 1.4 permits cropping margins when credited next to the map.
        # Keep the original download unchanged in local app data.
        left, top, right, bottom = ULTIMAPS_RECT
        rectangle = (round(left * 3), round(top * 3), round(right * 3), round(bottom * 3))
        return image.crop(rectangle).convert("RGB")


def map_source() -> MapSource:
    path = local_ultimaps_path()
    try:
        ultimaps_image(path)
    except (OSError, ValueError, Image.DecompressionBombError):
        return MapSource()
    return MapSource(path)


def project_normalized(latitude: float, longitude: float, source: MapSource) -> tuple[float, float]:
    x = (max(-180, min(180, longitude)) + 180) / 360
    if source.ultimaps:
        latitude = max(-85, min(85, latitude))
        mercator = math.asinh(math.tan(math.radians(latitude)))
        y = (ULTIMAPS_EQUATOR - ULTIMAPS_WIDTH / (2 * math.pi) * mercator) / ULTIMAPS_HEIGHT
    else:
        y = (90 - max(-90, min(90, latitude))) / 180
    return x, max(0, min(1, y))


def project_site(
    latitude: float, longitude: float, width: int, height: int, source: MapSource
) -> tuple[int, int]:
    x, y = project_normalized(latitude, longitude, source)
    return min(max(0, width - 1), int(x * width)), min(max(0, height - 1), int(y * height))
