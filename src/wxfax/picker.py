"""Station-first frequency picker, shared by keyboard and mouse selection."""

from textual import on
from textual.app import ComposeResult
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Select, Static

from .stations import STATIONS, station_groups
from .worldmap import StationMap


class FrequencyChoices(ModalScreen[int | None]):
    DEFAULT_CSS = """
    FrequencyChoices { align: center middle; background: $background 80%; }
    FrequencyChoices > Vertical { width: 76; max-width: 96%; height: 90%;
        max-height: 94%; border: thick #298cff; padding: 1 2; }
    FrequencyChoices Static { height: auto; margin-bottom: 1; }
    FrequencyChoices VerticalScroll { height: 1fr; min-height: 3; }
    FrequencyChoices Button { width: 1fr; height: 3; }
    """
    BINDINGS = [("escape", "cancel", "Back")]

    def __init__(self, name: str, indices: list[int]):
        super().__init__()
        self.name_label, self.indices = name, indices

    def on_mount(self) -> None:
        self.query_one(f"#frequency-{self.indices[0]}", Button).focus()

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.name_label, markup=False)
            yield Static("Published frequency   →   USB dial · click to tune")
            with VerticalScroll():
                for index in self.indices:
                    station = STATIONS[index]
                    yield Button(
                        f"{station.published_hz / 1000:g} kHz"
                        f"  →  {station.dial_hz / 1000:.3f} USB · {station.shift_hz:g} Hz",
                        id=f"frequency-{index}",
                    )
            yield Button("Back", id="back")

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        event.stop()
        name = event.button.id or ""
        self.dismiss(int(name.removeprefix("frequency-")) if name.startswith("frequency-") else None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class StationPicker(ModalScreen[int | None]):
    DEFAULT_CSS = """
    StationPicker { align: center middle; background: $background 80%; }
    StationPicker > Vertical { width: 108; max-width: 98%; height: 94%; max-height: 96%;
        border: thick #298cff; padding: 0 1; }
    StationPicker Static { height: auto; margin-bottom: 0; }
    StationPicker #map-caption { height: 2; color: #b9d6ef; }
    StationPicker VerticalScroll { height: 1fr; min-height: 3; }
    StationPicker Grid { grid-size: 2; grid-gutter: 1; height: auto; grid-rows: 5; }
    StationPicker .station-tile { width: 1fr; height: 5; }
    StationPicker #picker-actions { height: 3; }
    StationPicker #picker-actions Button { width: 1fr; min-width: 12; }
    StationPicker.narrow Grid { grid-size: 1; }
    StationPicker.short #picker-hint { display: none; }
    """
    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("w,W", "map", "World map"),
        ("f,F", "tiles", "Station tiles"),
        *[(str(number), f"number({number})", "") for number in range(1, 9)],
    ]

    def __init__(self, map_view: bool = False):
        super().__init__()
        self.map_view = map_view

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Weatherfax stations", id="picker-title")
            yield Static(id="picker-hint")
            yield StationMap(id="station-map")
            yield Static(id="map-caption", markup=False)
            with VerticalScroll(id="station-tiles"):
                with Grid():
                    for group, (name, indices) in enumerate(station_groups()):
                        frequencies = " · ".join(
                            f"{STATIONS[index].published_hz / 1000:g}" for index in indices
                        )
                        yield Button(
                            f"{name}\n{frequencies} kHz",
                            id=f"station-{group}",
                            classes="station-tile",
                        )
            with Horizontal(id="picker-actions"):
                yield Button("World map W", id="picker-map")
                yield Button("Custom frequency…", id="custom-frequency")
                yield Button("Cancel", id="picker-cancel")

    def on_resize(self) -> None:
        self.set_class(self.size.width < 85, "narrow")
        self.set_class(self.size.height < 22, "short")

    def on_mount(self) -> None:
        self._show_view()

    def _show_view(self) -> None:
        self.query_one("#station-map", StationMap).display = self.map_view
        self.query_one("#map-caption", Static).display = self.map_view
        self.query_one("#station-tiles", VerticalScroll).display = not self.map_view
        self.query_one("#picker-map", Button).label = (
            "Station tiles F" if self.map_view else "World map W"
        )
        self.query_one("#picker-title", Static).update(
            "World map · weatherfax stations" if self.map_view else "Weatherfax stations"
        )
        self.query_one("#picker-hint", Static).update(
            "Click marker/label · arrows + Enter · 1–8 select · Esc closes"
            if self.map_view
            else "Choose a station, then its frequency. Tab / Shift+Tab to browse; Esc to close."
        )
        if self.map_view:
            world = self.query_one("#station-map", StationMap)
            self._describe_site(world.selected)
            world.focus()
        else:
            self.query_one("#station-0", Button).focus()

    def action_map(self) -> None:
        self.map_view = True
        self._show_view()

    def action_tiles(self) -> None:
        self.map_view = False
        self._show_view()

    def action_number(self, number: int) -> None:
        if self.map_view:
            self.query_one("#station-map", StationMap).choose_number(number)

    def _describe_site(self, group: int) -> None:
        name, indices = station_groups()[group]
        self.query_one("#map-caption", Static).update(
            f"{group + 1}: {name} · {len(indices)} frequencies\n"
            f"{self.query_one(StationMap).source.credit} · approximate station areas"
        )

    @on(StationMap.Highlighted)
    def highlighted_site(self, event: StationMap.Highlighted) -> None:
        event.stop()
        self._describe_site(event.group)

    @on(StationMap.Chosen)
    def chosen_site(self, event: StationMap.Chosen) -> None:
        event.stop()
        self._open_frequencies(event.group)

    def _open_frequencies(self, group: int) -> None:
        label, indices = station_groups()[group]
        self.app.push_screen(FrequencyChoices(label, indices), self._chosen_frequency)

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        event.stop()
        name = event.button.id or ""
        if name.startswith("station-"):
            self._open_frequencies(int(name.removeprefix("station-")))
        elif name == "picker-map":
            self.map_view = not self.map_view
            self._show_view()
        else:
            self.dismiss(-1 if name == "custom-frequency" else None)

    def _chosen_frequency(self, index: int | None) -> None:
        if index is not None:
            self.dismiss(index)

    def action_cancel(self) -> None:
        self.dismiss(None)


class StationSelect(Select):
    """Keep Select's value API, but replace its dropdown with station tiles."""

    def _watch_expanded(self, expanded: bool) -> None:
        if expanded:
            self.expanded = False
            self.action_show_overlay()
        else:
            super()._watch_expanded(False)

    def action_show_overlay(self) -> None:
        self.open_picker()

    def open_picker(self, map_view: bool = False) -> None:
        if not self.disabled and not isinstance(self.app.screen, StationPicker):
            self.app.push_screen(StationPicker(map_view=map_view), self._picked)

    def _picked(self, index: int | None) -> None:
        if index is not None:
            self.value = index
