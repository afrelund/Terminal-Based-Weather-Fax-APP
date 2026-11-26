from __future__ import annotations

import math
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image
from textual.app import ComposeResult
from textual.containers import ScrollableContainer
from textual.widgets import Static

from .image import MAX_LINES
from .preview import FaxPreview

MAX_GRAPHICS_CELLS = 256


def kitty_pixels_supported(environment: Mapping[str, str], tty: bool) -> bool:
    """Do not mistake inherited TERM markers or partial implementations for Kitty."""
    return bool(
        tty
        and environment.get("KITTY_WINDOW_ID")
        and environment.get("TERM") == "xterm-kitty"
        and environment.get("TERM_PROGRAM") != "WarpTerminal"
        and not environment.get("TMUX")
        and not environment.get("STY")
    )


@dataclass(frozen=True)
class PixelGeometry:
    width: int
    height: int
    columns: int
    rows: int
    canvas_width: int
    canvas_height: int


def pixel_geometry(
    width: int,
    height: int,
    columns: int,
    cell_width: int,
    cell_height: int,
    zoom: float,
    viewport_rows: int | None = None,
) -> PixelGeometry:
    if width not in (904, 1809) or not 1 <= height <= MAX_LINES:
        raise ValueError("Unsupported fax dimensions")
    if not 1 <= cell_width <= 128 or not 1 <= cell_height <= 256:
        raise ValueError("Invalid terminal cell dimensions")
    if not math.isfinite(zoom) or not (zoom == -1 or 0 <= zoom <= 1):
        raise ValueError("Invalid preview zoom")
    scale = zoom if zoom > 0 else max(1, columns) * cell_width / width
    if zoom == -1 and viewport_rows is not None:
        scale = min(scale, max(1, viewport_rows) * cell_height / height)
    scale = min(
        scale, MAX_GRAPHICS_CELLS * cell_width / width, MAX_GRAPHICS_CELLS * cell_height / height
    )
    pixel_width, pixel_height = max(1, round(width * scale)), max(1, round(height * scale))
    cols, rows = math.ceil(pixel_width / cell_width), math.ceil(pixel_height / cell_height)
    return PixelGeometry(
        pixel_width, pixel_height, cols, rows, cols * cell_width, rows * cell_height
    )


class PixelPreview(ScrollableContainer, can_focus=True):
    """A real PNG pixel surface; Textual clips Kitty's virtual placements on scroll."""

    DEFAULT_CSS = """
    PixelPreview { height: 1fr; border: round #298cff; background: #101d30;
                   overflow-x: auto; overflow-y: auto; }
    PixelPreview > Static { height: auto; }
    """
    renderer_label = "Kitty pixels / PNG"

    def __init__(self, image_widget: Any, cell_width: int, cell_height: int, **kwargs):
        super().__init__(**kwargs)
        self._image_widget = image_widget
        self.cell_width, self.cell_height = cell_width, cell_height
        self.pixels = np.empty((0, 1809), np.uint8)
        self.scaled = self.pixels
        self.zoom = -1.0
        self.follow = True
        self.geometry: PixelGeometry | None = None
        self._image_key: tuple | None = None

    def compose(self) -> ComposeResult:
        yield Static("Choose a frequency, then Auto decode ON or Start now / M.", id="pixel-empty")
        yield self._image_widget

    def on_mount(self) -> None:
        self.rebuild()

    def on_resize(self) -> None:
        self.rebuild()

    def set_image(self, pixels: np.ndarray) -> None:
        self.pixels = pixels
        self.rebuild()

    def rebuild(self) -> None:
        if not self.is_mounted:
            return
        empty = not self.pixels.size
        self._image_widget.display = not empty
        self.query_one("#pixel-empty", Static).display = empty
        if empty:
            self._image_widget.image = None
            self.scaled = self.pixels
            self.geometry = self._image_key = None
        else:
            if self.pixels.ndim != 2 or self.pixels.dtype != np.uint8:
                raise ValueError("Expected grayscale fax pixels")
            height, width = self.pixels.shape
            geometry = pixel_geometry(
                width,
                height,
                self.scrollable_content_region.width,
                self.cell_width,
                self.cell_height,
                self.zoom,
                self.scrollable_content_region.height,
            )
            key = (id(self.pixels), geometry)
            if key != self._image_key:
                # Pad to whole cells rather than stretch the last image row/column.
                canvas = Image.new("L", (geometry.canvas_width, geometry.canvas_height), 255)
                chart = Image.fromarray(self.pixels).resize(
                    (geometry.width, geometry.height), Image.Resampling.LANCZOS
                )
                canvas.paste(chart, (0, 0))
                self._image_widget.styles.width = geometry.columns
                self._image_widget.styles.height = geometry.rows
                self._image_widget.image = canvas
                self.scaled = np.asarray(canvas)
                self.geometry, self._image_key = geometry, key
                self.refresh(layout=True)
        if self.follow:
            self.scroll_end(animate=False, x_axis=False)

    def on_unmount(self) -> None:
        self._image_widget.image = None  # Release the native renderer on exit.


def make_preview() -> FaxPreview | PixelPreview:
    """Call before App.run(): capability probes must not race Textual's input reader."""
    if kitty_pixels_supported(os.environ, sys.stdout.isatty()):
        try:
            from textual_image._terminal import get_cell_size
            from textual_image.renderable.tgp import query_terminal_support
            from textual_image.widget import TGPImage

            if query_terminal_support():
                cell = get_cell_size()
                if 1 <= cell.width <= 128 and 1 <= cell.height <= 256:
                    return PixelPreview(
                        TGPImage(id="native-fax"), cell.width, cell.height, id="fax"
                    )
        except (ImportError, OSError, RuntimeError, ValueError):
            pass
    return FaxPreview(id="fax")
