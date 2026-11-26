"""Offline, terminal-native world map with labeled, clickable station areas."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rich.style import Style
from rich.text import Text
from textual import events
from textual.message import Message
from textual.widget import Widget

from .mapassets import MapSource, map_source, project_site, ultimaps_image
from .pixels import PixelPreview
from .stations import STATION_SITES, station_groups

LAND_MASK = Path(__file__).with_name("data") / "world-land.png"
PALETTE = ("#0c2034", "#375b70", "#7fa5ad", "#1d3a50")
NATURAL_EARTH = MapSource()


def project(latitude: float, longitude: float, width: int, height: int) -> tuple[int, int]:
    """Equirectangular coordinates, clamped to the visible map edges."""
    x = round((max(-180, min(180, longitude)) + 180) / 360 * max(0, width - 1))
    y = round((90 - max(-90, min(90, latitude))) / 180 * max(0, height - 1))
    return x, y


@dataclass(frozen=True)
class MapMarker:
    group: int
    x: int
    y: int
    label_x: int
    label_y: int
    label: str


@dataclass(frozen=True)
class MapLayout:
    width: int
    height: int
    left: int
    top: int
    markers: tuple[MapMarker, ...]

    def hit(self, x: int, y: int) -> int | None:
        x, y = x - self.left, y - self.top
        if not (0 <= x < self.width and 0 <= y < self.height):
            return None
        # Labels are explicit, disjoint targets, even for nearby European sites.
        for marker in self.markers:
            if y == marker.label_y and marker.label_x <= x < marker.label_x + len(marker.label):
                return marker.group
        nearest = min(
            self.markers,
            key=lambda marker: (marker.x - x) ** 2 + 4 * (marker.y - y) ** 2,
            default=None,
        )
        if nearest is not None and abs(nearest.x - x) <= 1 and nearest.y == y:
            return nearest.group
        return None


@lru_cache(maxsize=16)
def map_layout(
    width: int, height: int, source: MapSource = NATURAL_EARTH, cell_ratio: float = 2.0
) -> MapLayout:
    # A terminal cell is approximately twice as tall as it is wide. Half-block
    # pixels preserve the world map's 2:1 geographic aspect without graphics APIs.
    aspect = source.aspect * cell_ratio
    columns = max(1, min(width, 256, round(aspect * max(1, height))))
    rows = max(1, min(height, round(columns / aspect)))
    points = [
        project_site(
            STATION_SITES[name].latitude, STATION_SITES[name].longitude, columns, rows, source
        )
        for name, _ in station_groups()
    ]
    occupied = set(points)
    markers = []
    for group, ((name, _), (mx, my)) in enumerate(zip(station_groups(), points, strict=True)):
        label = f"{group + 1} {STATION_SITES[name].label}"
        # Search near the marker first, but allow labels to move when clustered.
        positions = (
            (x, y)
            for y in range(rows)
            for x in range(max(0, columns - len(label) + 1))
            if all((cell, y) not in occupied for cell in range(x, x + len(label)))
        )
        position = min(
            positions,
            key=lambda pos: (
                4 * (pos[1] - my) ** 2
                + min(abs(pos[0] - mx), abs(pos[0] + len(label) - 1 - mx)) ** 2,
                pos[1],
                pos[0],
            ),
            default=None,
        )
        if position is None:
            continue  # Tiny terminals use the station-tile fallback.
        lx, ly = position
        occupied.update((x, ly) for x in range(max(0, lx - 1), min(columns, lx + len(label) + 1)))
        markers.append(MapMarker(group, mx, my, lx, ly, label))
    return MapLayout(
        columns, rows, max(0, (width - columns) // 2),
        max(0, (height - rows) // 2), tuple(markers),
    )


@lru_cache(maxsize=16)
def land_pixels(width: int, height: int) -> np.ndarray:
    with Image.open(LAND_MASK) as image:
        land = np.asarray(image.resize((width, 2 * height), Image.Resampling.NEAREST)) > 0
    pixels = land.astype(np.uint8)
    # Highlight the landward coastline, without wrapping edges at the dateline.
    water = np.pad(~land, 1, constant_values=False)
    coast = land & (
        water[:-2, 1:-1] | water[2:, 1:-1] | water[1:-1, :-2] | water[1:-1, 2:]
    )
    pixels[coast] = 2
    for longitude in (-120, -60, 0, 60, 120):
        x, _ = project(0, longitude, width, 2 * height)
        pixels[~land[:, x], x] = 3
    for latitude in (-60, -30, 0, 30, 60):
        _, y = project(latitude, 0, width, 2 * height)
        pixels[y, ~land[y]] = 3
    return pixels


def map_background(width: int, height: int, source: MapSource) -> Image.Image:
    if source.path is not None:
        return ultimaps_image(source.path).resize((width, height), Image.Resampling.LANCZOS)
    pixels = land_pixels(width, (height + 1) // 2)[:height]
    palette = np.array([tuple(bytes.fromhex(color[1:])) for color in PALETTE], dtype=np.uint8)
    return Image.fromarray(palette[pixels])


def native_map_image(
    layout: MapLayout, source: MapSource, selected: int, cell_width: int, cell_height: int
) -> Image.Image:
    scale = min(1.0, 2048 / (layout.width * cell_width), 1536 / (layout.height * cell_height))
    width = max(1, round(layout.width * cell_width * scale))
    height = max(1, round(layout.height * cell_height * scale))
    cw, ch = width / layout.width, height / layout.height
    image = map_background(width, height, source)
    draw = ImageDraw.Draw(image)
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    try:
        font = ImageFont.truetype("DejaVuSansMono.ttf", size=max(6, round(min(cw / 0.602, ch * 0.8))))
    except OSError:
        font = ImageFont.load_default(size=max(6, round(ch * 0.7)))
    for marker in layout.markers:
        name, _ = station_groups()[marker.group]
        site = STATION_SITES[name]
        mx, my = project_site(site.latitude, site.longitude, width, height, source)
        lx, ly = marker.label_x * cw, marker.label_y * ch
        end_x = max(lx, min(mx, lx + len(marker.label) * cw))
        color = "#ffffff" if marker.group == selected else "#ffd18a"
        draw.line((mx, my, end_x, ly + ch / 2), fill=color, width=max(1, round(scale)))
    # Labels overlay leader lines, so every label stays readable.
    for marker in layout.markers:
        lx, ly = marker.label_x * cw, marker.label_y * ch
        active = marker.group == selected
        color, background = ("#ffffff", "#235888") if active else ("#ffd18a", PALETTE[0])
        draw.rectangle((lx, ly, lx + len(marker.label) * cw, ly + ch), fill=background)
        for offset, char in enumerate(marker.label):
            draw.text((lx + offset * cw, ly + ch * 0.1), char, font=font, fill=color, anchor="lt")
    for marker in layout.markers:
        name, _ = station_groups()[marker.group]
        site = STATION_SITES[name]
        mx, my = project_site(site.latitude, site.longitude, width, height, source)
        radius = max(2, min(cw, ch) * 0.4)
        draw.ellipse((mx - radius, my - radius, mx + radius, my + radius), fill="#ffba52", outline="#ffffff")
    return image


def native_map_widget() -> Any:
    from textual_image.widget import TGPImage

    return TGPImage(id="map-native")


class StationMap(Widget, can_focus=True):
    DEFAULT_CSS = """
    StationMap { width: 1fr; height: 1fr; min-height: 5; background: #0c2034; }
    """
    BINDINGS = [
        ("left,up", "previous", "Previous station"),
        ("right,down", "next", "Next station"),
        ("enter,space", "choose", "Frequencies"),
    ]

    class Chosen(Message):
        def __init__(self, group: int):
            super().__init__()
            self.group = group

    class Highlighted(Message):
        def __init__(self, group: int):
            super().__init__()
            self.group = group

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.selected = 0
        self._render_key: tuple | None = None
        self._rendered = Text()
        self.source = map_source()
        self._map_drawn = False
        self._native: Any = None
        self._native_key: tuple | None = None
        self.cell_width, self.cell_height = 8, 16

    async def on_mount(self) -> None:
        # Reuse the pre-run capability probe; never query the terminal while
        # Textual owns its input reader.
        preview = getattr(self.app, "preview", None)
        if isinstance(preview, PixelPreview):
            self.cell_width, self.cell_height = preview.cell_width, preview.cell_height
            try:
                self._native = native_map_widget()
                await self.mount(self._native)
            except (ImportError, OSError, RuntimeError, ValueError):
                self._native = None
            self._sync_native()

    def on_resize(self) -> None:
        self._sync_native()

    def on_show(self) -> None:
        self.call_after_refresh(self._sync_native)

    def on_hide(self) -> None:
        if self._native is not None:
            self._native.image = None
            self._native_key = None

    def on_unmount(self) -> None:
        if self._native is not None:
            self._native.image = None

    def _sync_native(self) -> None:
        if self._native is None:
            return
        layout = self.layout_map
        key = (layout, self.selected, self.cell_width, self.cell_height)
        if key == self._native_key:
            return
        if not self.display or layout.width < 40 or layout.height < 9:
            self._native.display = False
            self._native.image = None
            self._map_drawn = False
            return
        try:
            image = native_map_image(
                layout, self.source, self.selected, self.cell_width, self.cell_height
            )
        except (OSError, ValueError):
            self._native.display = False
            self._native_key = None
            return
        self._native.styles.width = layout.width
        self._native.styles.height = layout.height
        self._native.styles.offset = (layout.left, layout.top)
        self._native.image = image
        self._native.display = True
        self._native_key = key
        self._map_drawn = True
        self.refresh()

    @property
    def layout_map(self) -> MapLayout:
        return map_layout(
            self.content_size.width, self.content_size.height,
            self.source, self.cell_height / self.cell_width,
        )

    def highlight(self, group: int) -> None:
        self.selected = group % len(station_groups())
        self._render_key = None
        self._sync_native()
        self.refresh()
        self.post_message(self.Highlighted(self.selected))

    def action_previous(self) -> None:
        self.highlight(self.selected - 1)

    def action_next(self) -> None:
        self.highlight(self.selected + 1)

    def action_choose(self) -> None:
        self.post_message(self.Chosen(self.selected))

    def choose_number(self, number: int) -> None:
        if 1 <= number <= len(station_groups()):
            self.highlight(number - 1)
            self.action_choose()

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if not self._map_drawn:
            return
        group = self.layout_map.hit(
            event.screen_x - self.content_region.x, event.screen_y - self.content_region.y
        )
        if group is not None:
            self.focus()
            self.highlight(group)
            self.action_choose()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if not self._map_drawn:
            return
        group = self.layout_map.hit(
            event.screen_x - self.content_region.x, event.screen_y - self.content_region.y
        )
        if group is not None and group != self.selected:
            self.highlight(group)

    def render(self) -> Text:
        if self._native is not None and self._native_key is not None and self._native.display:
            return Text()
        layout = self.layout_map
        key = (layout, self.selected)
        if key == self._render_key:
            return self._rendered
        self._render_key = None
        self._map_drawn = False
        if layout.width < 40 or layout.height < 9:
            return Text("Map needs more space.\nUse the Station tiles button below.", style="#b9d6ef")
        try:
            pixels = np.asarray(map_background(layout.width, 2 * layout.height, self.source))
        except (OSError, ValueError):
            return Text("Offline map asset unavailable.\nUse Station tiles below.", style="#e9c48c")
        overlay: dict[tuple[int, int], tuple[str, Style]] = {}
        label_cells = {
            (x, marker.label_y)
            for marker in layout.markers
            for x in range(marker.label_x, marker.label_x + len(marker.label))
        }
        for marker in layout.markers:
            end_x = max(marker.label_x, min(marker.x, marker.label_x + len(marker.label) - 1))
            distance = max(abs(end_x - marker.x), abs(marker.label_y - marker.y), 1)
            for step in range(1, distance):
                x = round(marker.x + (end_x - marker.x) * step / distance)
                y = round(marker.y + (marker.label_y - marker.y) * step / distance)
                if (x, y) not in label_cells:
                    overlay[x, y] = ("·", Style(color="#80a8c4", bgcolor=PALETTE[0]))
        for marker in layout.markers:
            selected = marker.group == self.selected
            style = Style(
                color="#ffffff" if selected else "#ffd18a",
                bgcolor="#235888" if selected else PALETTE[0], bold=True,
            )
            for offset, char in enumerate(marker.label):
                overlay[marker.label_x + offset, marker.label_y] = (char, style)
            overlay[marker.x, marker.y] = ("◆" if selected else "●", style)
        result = Text()
        result.append("\n" * layout.top)
        for row in range(layout.height):
            result.append(" " * layout.left, style=f"on {PALETTE[0]}")
            for column in range(layout.width):
                if (column, row) in overlay:
                    char, cell_style = overlay[column, row]
                else:
                    upper, lower = pixels[2 * row : 2 * row + 2, column]
                    char = "▀"
                    cell_style = Style(
                        color="#" + bytes(upper).hex(), bgcolor="#" + bytes(lower).hex()
                    )
                result.append(char, style=cell_style)
            if row < layout.height - 1:
                result.append("\n")
        self._render_key, self._rendered = key, result
        self._map_drawn = True
        return result
