from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image, PngImagePlugin

MAX_LINES = 4000


class ChartFull(RuntimeError):
    pass


class Raster:
    """Bounded raw image; transforms never destroy the received scan lines."""

    def __init__(self, width: int = 1809, max_lines: int = MAX_LINES):
        if width not in (904, 1809) or not 1 <= max_lines <= MAX_LINES:
            raise ValueError("Unsupported image dimensions")
        self.width, self.max_lines = width, max_lines
        self._lock = threading.RLock()
        self._rows: list[NDArray[np.uint8]] = []
        self.revision = 0

    @property
    def height(self) -> int:
        with self._lock:
            return len(self._rows)

    def append(self, rows: list[NDArray[np.uint8]]) -> None:
        with self._lock:
            for row in rows:
                if len(self._rows) >= self.max_lines:
                    raise ChartFull(
                        "4000-line image limit reached. Save this chart before continuing."
                    )
                row = np.asarray(row)
                if row.shape != (self.width,) or row.dtype != np.uint8:
                    raise ValueError("Decoder produced an invalid scan line")
                self._rows.append(row.copy())
                self.revision += 1

    def render(
        self, phase: int = 0, slant: float = 0, invert: bool = False
    ) -> tuple[NDArray[np.uint8], int]:
        """Slant is a display correction in pixels per 1000 rows."""
        if not -1809 <= phase <= 1809 or not np.isfinite(slant) or abs(slant) > 2000:
            raise ValueError("Invalid image correction")
        with self._lock:
            raw = np.stack(self._rows) if self._rows else np.empty((0, self.width), np.uint8)
            revision = self.revision
        if len(raw):
            shifts = np.rint(phase + np.arange(len(raw)) * slant / 1000).astype(int)
            columns = (np.arange(self.width)[None, :] - shifts[:, None]) % self.width
            raw = np.take_along_axis(raw, columns, axis=1)
            if invert:
                raw = 255 - raw
        return raw, revision

    def alignment_sample(self, slant: float = 0, invert: bool = False) -> NDArray[np.uint8]:
        """Sample at most 256 recent rows with absolute-row slant, before horizontal phase."""
        if not np.isfinite(slant) or abs(slant) > 2000:
            raise ValueError("Invalid slant correction")
        with self._lock:
            count = len(self._rows)
            if not count:
                return np.empty((0, self.width), np.uint8)
            indices = np.linspace(max(0, count - 512), count - 1, min(count, 256), dtype=int)
            raw = np.stack([self._rows[int(index)] for index in indices])
        shifts = np.rint(indices * slant / 1000).astype(int)
        columns = (np.arange(self.width)[None, :] - shifts[:, None]) % self.width
        raw = np.take_along_axis(raw, columns, axis=1)
        return 255 - raw if invert else raw

    def slant_sample(self, invert: bool = False) -> tuple[NDArray[np.uint8], NDArray[np.int64]]:
        """Return raw rows and their absolute indices so drift retains original units."""
        with self._lock:
            count = len(self._rows)
            if not count:
                return np.empty((0, self.width), np.uint8), np.empty(0, np.int64)
            indices = np.linspace(max(0, count - 1024), count - 1, min(count, 256), dtype=np.int64)
            raw = np.stack([self._rows[int(index)] for index in indices])
        return (255 - raw if invert else raw), indices


def save_png(path: Path, pixels: NDArray[np.uint8], metadata: dict[str, str]) -> None:
    """Atomic explicit export. Never writes an automatic image or partial destination."""
    if pixels.ndim != 2 or not pixels.size or pixels.dtype != np.uint8:
        raise ValueError("There are no decoded image lines to save")
    info = PngImagePlugin.PngInfo()
    for key, value in metadata.items():
        info.add_text(key, value)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".wxfax-", suffix=".png", delete=False
        ) as stream:
            temporary = stream.name
            Image.fromarray(pixels).save(stream, format="PNG", pnginfo=info)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
