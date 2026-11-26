from __future__ import annotations

from functools import lru_cache

import numpy as np
from PIL import Image
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.geometry import Size
from textual.scroll_view import ScrollView
from textual.strip import Strip


@lru_cache(maxsize=4096)
def gray_style(top: int, bottom: int) -> Style:
    return Style(
        color=Color.from_rgb(top, top, top), bgcolor=Color.from_rgb(bottom, bottom, bottom)
    )


class FaxPreview(ScrollView, can_focus=True):
    """Portable half-block preview; only visible terminal cells are rendered."""

    renderer_label = "Block preview / use WX dock for pixels"
    DEFAULT_CSS = "FaxPreview { height: 1fr; border: round #298cff; background: #101d30; }"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.pixels = np.empty((0, 1809), np.uint8)
        self.scaled = self.pixels
        self.zoom = -1.0
        self.follow = True

    def set_image(self, pixels: np.ndarray) -> None:
        self.pixels = pixels
        self.rebuild()

    def on_resize(self) -> None:
        self.rebuild()

    def rebuild(self) -> None:
        if not self.pixels.size:
            self.scaled = self.pixels
            self.virtual_size = Size(0, 0)
        else:
            width = (
                max(1, self.scrollable_content_region.width)
                if self.zoom <= 0
                else max(1, round(self.pixels.shape[1] * self.zoom))
            )
            if self.zoom == -1:
                width = min(
                    width,
                    max(
                        1,
                        int(
                            self.scrollable_content_region.height
                            * 2
                            * self.pixels.shape[1]
                            / self.pixels.shape[0]
                        ),
                    ),
                )
            height = max(1, round(self.pixels.shape[0] * width / self.pixels.shape[1]))
            self.scaled = np.asarray(
                Image.fromarray(self.pixels).resize((width, height), Image.Resampling.LANCZOS)
            )
            self.virtual_size = Size(width, (height + 1) // 2)
        if self.follow:
            self.scroll_end(animate=False, x_axis=False)
        self.refresh()

    def render_line(self, y: int) -> Strip:
        width = self.scrollable_content_region.width
        row = (y + int(self.scroll_y)) * 2
        if not self.scaled.size or row >= self.scaled.shape[0]:
            if not self.scaled.size and y == 1:
                text = "Choose a frequency, then turn Auto decode ON."[:width]
                return Strip([Segment(text)], len(text)).extend_cell_length(width)
            return Strip.blank(width)
        x = int(self.scroll_x)
        top = self.scaled[row, x : x + width]
        bottom = (
            self.scaled[row + 1, x : x + width]
            if row + 1 < len(self.scaled)
            else np.full(len(top), 255, np.uint8)
        )
        return Strip(
            [Segment("▀", gray_style(int(a), int(b))) for a, b in zip(top, bottom, strict=True)],
            len(top),
        ).extend_cell_length(width)
