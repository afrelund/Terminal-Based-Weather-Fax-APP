from __future__ import annotations

import asyncio
import logging
import time
import webbrowser
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    Footer,
    Header,
    Input,
    Select,
    Static,
)

from .alignment import estimate_alignment
from .autosave import CHECKPOINT_SECONDS, AutoSaver, load_enabled, save_enabled
from .decoder import DecoderSettings
from .image import Raster, save_png
from .picker import StationSelect
from .pixels import PixelPreview
from .preview import FaxPreview
from .receiver import CompletedPage, Receiver
from .scanning import ScanResult
from .slant import estimate_slant
from .stations import STATIONS

SCHEDULE_PDF = Path(__file__).with_name("data") / "rfax.pdf"


class Question(ModalScreen[str | None]):
    DEFAULT_CSS = """
    Question { align: center middle; background: $background 70%; }
    Question > Vertical { width: 70; max-width: 95%; height: auto; border: thick #298cff; padding: 1 2; }
    Question Static { height: auto; margin-bottom: 1; }
    Question Horizontal { height: 3; }
    Question Button { width: 1fr; min-width: 10; }
    """

    def __init__(self, message: str, choices: list[tuple[str, str]]):
        super().__init__()
        self.message, self.choices = message, choices

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self.message, markup=False)
            with Horizontal():
                for label, value in self.choices:
                    yield Button(label, id=value)

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)

    def key_escape(self) -> None:
        self.dismiss(None)


class SavePath(ModalScreen[str | None]):
    DEFAULT_CSS = """
    SavePath { align: center middle; background: $background 70%; }
    SavePath > Vertical { width: 78; max-width: 95%; height: auto; border: thick #298cff; padding: 1 2; }
    SavePath Horizontal { height: 3; }
    SavePath Button { width: 1fr; }
    """

    def __init__(self, path: Path):
        super().__init__()
        self.path = path

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("Save full-resolution PNG — enter a file path")
            yield Input(str(self.path), id="save-path")
            with Horizontal():
                yield Button("Save", id="save-confirm", variant="primary")
                yield Button("Cancel", id="save-cancel")

    @on(Input.Submitted)
    @on(Button.Pressed, "#save-confirm")
    def accept(self) -> None:
        self.dismiss(self.query_one("#save-path", Input).value.strip() or None)

    @on(Button.Pressed, "#save-cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)


class WXApp(App):
    TITLE = "WX • Weather fax"
    CSS = """
    Screen { background: #0d1728; color: #e1e7ef; }
    Header, Footer { background: #18365d; }
    #workspace { height: 1fr; }
    #tools { width: 48; min-width: 28; max-width: 52; height: 1fr;
             padding: 0 1; border-right: solid #298cff; overflow-x: hidden; }
    Screen.narrow #tools { width: 34; max-width: 34; }
    #fax { width: 1fr; height: 1fr; }
    #banner { height: auto; color: #80b8ff; }
    #station-name { height: auto; color: #a9b6ca; }
    #status { height: 4; background: #14263e; }
    #radio-message, #notice, #source, #dial, #help, #autosave-status { height: auto; }
    #autosave-status { color: #a9cfff; }
    #autosave { height: 3; width: 1fr; }
    #radio-message { color: #a9b6ca; }
    #notice { color: #e9c48c; }
    #preset, #zoom, #shift, #auto, #manual, #auto-align, #auto-slant { width: 1fr; height: 3; }
    .tool-row { height: 3; }
    .tool-row > * { width: 1fr; min-width: 10; }
    .tool-row Input { border: solid #435066; border-title-color: #ccd5e3;
                      background: #172131; color: #e1e7ef; }
    Collapsible { padding: 0; margin: 0; }
    Collapsible > Contents { padding: 0; }
    """
    BINDINGS = [
        Binding("f,F", "frequency_list", "Frequencies", key_display="F"),
        Binding("a,A", "auto_decode", "Auto decode", key_display="A"),
        Binding("m,M", "manual_start", "Start now", key_display="M"),
        Binding("l,L", "align_image", "Auto align", key_display="L"),
        Binding("s,S", "slant_image", "Auto slant", key_display="S"),
        Binding("ctrl+s", "save_image", "Save PNG"),
        Binding("x,X", "release", "Release", key_display="X"),
        Binding("p,P", "settings", "Frequency", key_display="P"),
        Binding("t,T", "schedule", "Schedule PDF", key_display="T"),
        Binding("b,B", "scan", "Best signal", key_display="B"),
        Binding("w,W", "world_map", "World map", key_display="W"),
        Binding("q,Q", "quit_safe", "Quit", key_display="Q"),
        Binding("ctrl+c", "quit_safe", "Quit", priority=True, show=False),
    ]

    def __init__(
        self,
        receiver: Receiver,
        preview: FaxPreview | PixelPreview | None = None,
        autosave: bool | None = None,
        autosave_directory: Path | None = None,
    ):
        super().__init__()
        self.register_theme(
            Theme(
                name="wx-blue",
                primary="#298cff",
                secondary="#80b8ff",
                accent="#62c2ff",
                background="#0d1728",
                surface="#14243b",
                panel="#18365d",
                dark=True,
            )
        )
        self.theme = "wx-blue"
        self.receiver = receiver
        self.preview = preview if preview is not None else FaxPreview(id="fax")
        enabled, preference_error = load_enabled()
        self.autosave_enabled = enabled if autosave is None else autosave
        self.autosaver = AutoSaver(autosave_directory, demo=receiver.demo)
        self._autosave_running = False
        self._last_auto_attempt = time.monotonic()
        self._last_auto_error = ""
        self._auto_saved: tuple | None = None
        self._last_auto_path: Path | None = None
        self._continuous_armed = False
        self._intent_epoch = 0
        self._final_saved_page: CompletedPage | None = None
        self._final_save_epoch = -1
        self._last_corrections: tuple[int, float, bool] = (0, 0, False)
        self._autosave_status = (
            preference_error
            if autosave is None and preference_error
            else f"Auto save {'ON' if self.autosave_enabled else 'OFF'} → "
            f"{self.autosaver.directory}"
        )
        self._saved: tuple | None = None
        self._painted: tuple | None = None
        self._auto_alignment: tuple[Raster, int] | None = None
        self._auto_slant: tuple[Raster, float] | None = None
        self._busy = False
        self._scan_seen: ScanResult | None = None
        self._scan_chart: tuple[Raster, dict[str, str]] | None = None
        self._selection_seen: Any = Select.NULL
        self._last_preset: Any = Select.NULL
        self._last_path = Path.home() / ("Pictures" if (Path.home() / "Pictures").is_dir() else "")

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="workspace"):
            with VerticalScroll(id="tools"):
                yield Static(
                    "DEMO • NOT WEATHER DATA" if self.receiver.demo else "WX • RECEIVE ONLY",
                    id="banner",
                )
                yield StationSelect(
                    [
                        (f"{s.published_hz / 1000:g} kHz · {s.name}", i)
                        for i, s in enumerate(STATIONS)
                    ]
                    + [("Custom frequency…", -1)],
                    prompt="Frequency (F) — tunes radio",
                    id="preset",
                )
                yield Static("Choose a station to tune.", id="station-name", markup=False)
                yield Static(id="status", markup=False)
                yield Button("Scan / Best Signal B", id="scan")
                yield Button("Auto decode OFF", id="auto", variant="primary")
                yield Button("Start now M", id="manual")
                with Horizontal(classes="tool-row"):
                    yield Button("Save PNG", id="save")
                    yield Button("Release X", id="release")
                yield Checkbox("Auto save PNG", self.autosave_enabled, id="autosave")
                yield Static(self._autosave_status, id="autosave-status", markup=False)
                with Horizontal(classes="tool-row"):
                    yield Button("Schedule PDF T", id="schedule")
                    yield Button("World map W", id="world-map")
                yield Select(
                    [
                        ("Fit picture", -1.0),
                        ("Fit width", 0.0),
                        ("25%", 0.25),
                        ("50%", 0.5),
                        ("1:1 pixels", 1.0),
                    ],
                    value=-1.0,
                    allow_blank=False,
                    id="zoom",
                )
                with Horizontal(classes="tool-row"):
                    yield Checkbox("Follow", True, id="follow")
                    yield Checkbox("Invert", False, id="invert")
                with Horizontal(classes="tool-row"):
                    yield Input("0", placeholder="Align px", id="align")
                    yield Input("0", placeholder="Slant", id="slant")
                with Horizontal(classes="tool-row"):
                    yield Button("Auto align L", id="auto-align")
                    yield Button("Auto slant S", id="auto-slant")
                with Collapsible(title="Frequency / settings", collapsed=True, id="settings"):
                    yield Static("Custom kHz: Enter tunes.\nTyping alone never retunes.")
                    yield Input("8040.000", placeholder="Published kHz", id="frequency")
                    yield Checkbox("Already USB dial", False, id="dial-entry")
                    yield Static(id="dial", markup=False)
                    with Horizontal(classes="tool-row"):
                        yield Select(
                            [(f"{i} LPM", i) for i in (120, 90, 60)],
                            value=120,
                            allow_blank=False,
                            id="lpm",
                        )
                        yield Select(
                            [(f"IOC {i}", i) for i in (576, 288)],
                            value=576,
                            allow_blank=False,
                            id="ioc",
                        )
                    yield Select(
                        [(f"{i} Hz shift", i) for i in (800, 850)],
                        value=800,
                        allow_blank=False,
                        id="shift",
                    )
                    yield Static("Settings apply on selection or the next decode start.")
                    yield Static(id="source", markup=False)
                    yield Button("Clear image", id="clear")
                yield Static(id="radio-message", markup=False)
                yield Static("PNG saves all decoded pixels.", id="notice", markup=False)
                with Collapsible(title="Help", collapsed=True):
                    yield Static(
                        "Choose a frequency to tune the FTdx-10. Nothing connects at startup.\n"
                        "Auto decode ON listens for a fax header and draws the chart live.\n"
                        "Start now / M skips the header and decodes the current audio immediately.\n"
                        "Use it from OFF or while waiting; Align corrects a mid-chart horizontal offset.\n"
                        "OFF freezes the image but keeps the selected frequency and CAT ownership.\n"
                        "With Auto save ON, completed faxes are saved and the next header is awaited.\n"
                        "Auto decode OFF cancels continuous reception. Save errors pause it safely.\n\n"
                        "B / Best Signal scans presets for fax-like audio, then selects the strongest.\n"
                        "Turn Auto decode OFF first. B again cancels; X releases the radio.\n"
                        "A full live scan takes roughly 2–3 minutes. Decode stays OFF afterward.\n\n"
                        "Save PNG / Ctrl+S saves all decoded pixels, not the reduced terminal preview.\n"
                        "Auto save defaults ON: checkpoints every 30s, and saves on end/stop/quit.\n"
                        "One file per chart is updated; synthetic images use a demo subfolder.\n"
                        "Align is pixels; Slant is pixels per 1000 rows. Both affect saved PNGs.\n"
                        "Auto align / L finds a clear image edge after at least 16 rows.\n"
                        "It leaves manual alignment unchanged when the edge is uncertain.\n"
                        "Auto slant / S measures gradual drift after at least 128 rows.\n"
                        "It preserves Align, uses raw rows, and leaves uncertain images unchanged.\n"
                        "Focus the image to scroll/pan with arrow keys. Turn Follow off to browse.\n"
                        "Fit picture shows the whole chart; 1:1 pixels allows detailed inspection.\n\n"
                        "X / Release stops capture and safely restores/releases the radio.\n"
                        "T / Schedule PDF opens the downloaded NOAA schedule locally, even offline.\n"
                        "W opens the offline world map; click a station, then its frequency.\n"
                        "Release SW/MIL ownership before selecting a frequency here.\n"
                        "Q quits after cleanup and protects unsaved work.\n"
                        "No transmit commands or audio playback. Not certified navigation equipment.",
                        id="help",
                        markup=False,
                    )
            yield self.preview
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#align", Input).border_title = "Align px"
        self.query_one("#slant", Input).border_title = "Slant /1000"
        self.preview.border_title = self.preview.renderer_label
        self.set_interval(0.25, self.refresh_receiver)
        self._update_dial()
        self.refresh_receiver()
        self.query_one("#preset", Select).focus()

    def on_resize(self) -> None:
        self.screen.set_class(self.size.height <= 28, "compact")
        self.screen.set_class(self.size.width < 100, "narrow")

    def _message(self, text: str) -> None:
        self.query_one("#notice", Static).update(text)
        self.query_one("#notice", Static).scroll_visible(animate=False)

    def _corrections(self) -> tuple[int, float, bool]:
        try:
            phase = int(self.query_one("#align", Input).value)
            slant = float(self.query_one("#slant", Input).value)
        except ValueError:
            raise ValueError("Align must be an integer; Slant must be a number") from None
        if not -1809 <= phase <= 1809 or not -2000 <= slant <= 2000:
            raise ValueError("Align ±1809 px; Slant ±2000 px per 1000 rows")
        self._last_corrections = (phase, slant, self.query_one("#invert", Checkbox).value)
        return self._last_corrections

    @on(Checkbox.Changed, "#autosave")
    async def changed_autosave(self, event: Checkbox.Changed) -> None:
        if event.value == self.autosave_enabled:
            return
        self.autosave_enabled = event.value
        self._intent_epoch += 1
        if not event.value:
            self._continuous_armed = False
        elif self.receiver.auto_decode:
            self._continuous_armed = True
        self._last_auto_error = ""
        self._last_auto_attempt = 0.0
        self._set_autosave_status(
            f"Auto save {'ON' if event.value else 'OFF'} → {self.autosaver.directory}"
        )
        try:
            await asyncio.to_thread(save_enabled, event.value)
        except OSError as error:
            self._set_autosave_status(f"Auto save setting could not be saved: {error}")

    def _set_autosave_status(self, message: str) -> None:
        self._autosave_status = message
        try:
            self.query_one("#autosave-status", Static).update(message)
        except NoMatches:
            pass

    def _image_metadata(self, reason: str) -> dict[str, str]:
        state = self.receiver.snapshot
        metadata = {
            "Application": "WX terminal receive-only",
            "Source": (
                "SYNTHETIC DEMO — NOT WEATHER DATA" if self.receiver.demo else self.receiver.label
            ),
            "USB dial Hz": str(state.frequency_hz),
            "Decoder": str(self.receiver.settings),
            "Saved UTC": datetime.now(UTC).isoformat(),
            "State at export": state.state,
            "Save reason": reason,
        }
        if self._scan_chart and self._scan_chart[0] is self.receiver.raster:
            for key in ("Source", "USB dial Hz", "Decoder"):
                metadata[key] = self._scan_chart[1][key]
        return metadata

    async def _autosave_now(
        self, reason: str, cached: bool = False, quiet: bool = False, force: bool = False
    ) -> bool:
        if not self.autosave_enabled or not self.receiver.raster.height:
            return False
        raster = self.receiver.raster
        self._last_auto_attempt = time.monotonic()
        try:
            corrections = self._last_corrections if cached else self._corrections()
            if not force and self._auto_saved == (raster, raster.revision, *corrections):
                return True
            metadata = self._image_metadata(reason)
            metadata["Corrections"] = str(corrections)
            saved = await self.autosaver.save(raster, corrections, metadata)
            if saved is None:
                return False
            self._saved = (id(raster), saved.revision, *corrections)
            self._auto_saved = (raster, saved.revision, *corrections)
            self._last_auto_path = saved.path
            self._last_auto_error = ""
            if not quiet:
                self._set_autosave_status(
                    f"Auto-saved {saved.width} × {saved.height} PNG:\n{saved.path}"
                )
            return True
        except Exception as error:
            self._last_auto_error = f"Auto save failed; image remains unsaved: {error}"
            if not quiet:
                self._set_autosave_status(self._last_auto_error)
            else:
                logging.getLogger(__name__).error("%s", self._last_auto_error)
            return False

    def _maybe_autosave(self, stamp: tuple) -> None:
        if self.receiver.scanning:
            return
        completed = self.receiver.completed_page
        final_pending = completed is not None and completed is not self._final_saved_page
        if (
            not self.autosave_enabled
            or not self.receiver.raster.height
            or self._autosave_running
            or ((self.receiver.raster, *stamp[1:]) == self._auto_saved and not final_pending)
        ):
            return
        elapsed = time.monotonic() - self._last_auto_attempt
        terminal_state = self.receiver.snapshot.state in {
            "COMPLETE",
            "FAULT",
            "IMAGE LIMIT",
            "STOPPED",
            "DISCONNECTED",
        }
        if self._last_auto_error and elapsed < CHECKPOINT_SECONDS:
            return
        if not terminal_state and elapsed < CHECKPOINT_SECONDS:
            return
        self._autosave_running = True
        self.run_worker(
            self._background_autosave(completed, self._intent_epoch),
            group="autosave",
            exit_on_error=False,
        )

    async def _background_autosave(
        self, completed: CompletedPage | None = None, intent_epoch: int = -1
    ) -> None:
        try:
            current_completion = completed is not None and self.receiver.completed_page is completed
            saved = await self._autosave_now(
                "fax complete/fault"
                if self.receiver.snapshot.state in {"COMPLETE", "FAULT", "IMAGE LIMIT"}
                else "30-second progress checkpoint",
                force=current_completion,
            )
            if current_completion and self.receiver.completed_page is completed:
                if saved:
                    self._final_saved_page = completed
                    self._final_save_epoch = intent_epoch
                elif intent_epoch == self._intent_epoch:
                    self._continuous_armed = False
                    self._intent_epoch += 1
                    self._set_autosave_status(
                        f"{self._last_auto_error}\nContinuous decoding paused; chart retained."
                    )
        finally:
            self._autosave_running = False

    def _maybe_continue(self, stamp: tuple) -> None:
        if not self._continuous_armed or self._busy or self._autosave_running:
            return
        completed = self.receiver.completed_page
        if completed is None or self.receiver.snapshot.state != "COMPLETE":
            return
        if not self.autosave_enabled or not self.receiver.raster.height:
            self._continuous_armed = False
            self._set_autosave_status("Continuous decoding paused: no saved image. Chart retained.")
            return
        if (
            completed is not self._final_saved_page
            or self._final_save_epoch != self._intent_epoch
            or (self.receiver.raster, *stamp[1:]) != self._auto_saved
        ):
            return
        if self._last_auto_path is None or not self._last_auto_path.is_file():
            self._continuous_armed = False
            self._set_autosave_status("Saved PNG is missing; continuous decoding paused.")
            return
        if self.receiver.resume_after_save(completed):
            self._set_autosave_status(
                f"Saved {self._last_auto_path.name}\n"
                "Waiting for the next fax header on this frequency."
            )

    def _token(self) -> tuple:
        raster = self.receiver.raster
        return id(raster), raster.revision, *self._corrections()

    def _dial_hz(self) -> int:
        try:
            khz = Decimal(self.query_one("#frequency", Input).value.strip())
            hz = khz * 1000
            if not hz.is_finite() or hz != hz.to_integral_value():
                raise ValueError("Frequency must be finite, to at most 0.001 kHz")
            result = int(hz) - (0 if self.query_one("#dial-entry", Checkbox).value else 1900)
        except InvalidOperation:
            raise ValueError("Enter a valid frequency in kHz") from None
        if not 30000 <= result <= 30000000:
            raise ValueError("USB dial must be between 30 and 30000 kHz")
        return result

    def _update_dial(self) -> None:
        try:
            text = f"USB dial: {self._dial_hz() / 1000:.3f} kHz (published −1.9 kHz unless already dial)"
        except ValueError as error:
            text = str(error)
        self.query_one("#dial", Static).update(text)

    @on(Input.Changed, "#frequency")
    @on(Checkbox.Changed, "#dial-entry")
    def changed_frequency_field(self) -> None:
        self._update_dial()

    @on(Select.Changed, "#preset")
    def selected(self, event: Select.Changed) -> None:
        if event.value == self._selection_seen:
            return
        self._selection_seen = event.value
        if isinstance(event.value, int) and event.value >= 0:
            if self._busy or self.receiver.scanning:
                self._reset_preset()
                return
            station = STATIONS[event.value]
            self.query_one("#station-name", Static).update(station.name)
            self.query_one("#frequency", Input).value = f"{station.published_hz / 1000:.3f}"
            self.query_one("#dial-entry", Checkbox).value = False
            self.query_one("#shift", Select).value = int(station.shift_hz)
            self.query_one("#source", Static).update(
                f"Reference schedule (may change): {station.source}"
            )
            self._request("tune")
        elif event.value == -1:
            self.action_settings()
            self.query_one("#frequency", Input).focus()

    @on(Input.Submitted, "#frequency")
    def custom_frequency(self) -> None:
        self._selection_seen = -1
        self.query_one("#preset", Select).value = -1
        self._request("tune")

    def _reset_preset(self) -> None:
        self._selection_seen = self._last_preset
        self.query_one("#preset", Select).value = self._last_preset

    @on(Button.Pressed)
    def button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "schedule":
            self.action_schedule()
            return
        if event.button.id == "world-map":
            self.action_world_map()
            return
        self._request(event.button.id or "")

    def action_schedule(self) -> None:
        self.run_worker(self._open_schedule(), group="schedule", exclusive=True)

    async def _open_schedule(self) -> None:
        if not SCHEDULE_PDF.is_file():
            self._message(f"Local schedule PDF is missing: {SCHEDULE_PDF}")
            return
        try:
            opened = await asyncio.to_thread(webbrowser.open, SCHEDULE_PDF.as_uri())
        except (OSError, webbrowser.Error) as error:
            self._message(f"Could not open schedule: {error}. File: {SCHEDULE_PDF}")
            return
        self._message(
            f"Opened local NOAA schedule: {SCHEDULE_PDF}"
            if opened
            else f"Could not launch a PDF browser. Open this file: {SCHEDULE_PDF}"
        )

    def action_auto_decode(self) -> None:
        self._request("auto")

    def action_scan(self) -> None:
        if self.receiver.scanning:
            self.receiver.cancel_scan()
            self._message("Cancelling scan; returning to the starting frequency.")
        else:
            self._request("scan")

    def action_manual_start(self) -> None:
        self._request("manual")

    def action_align_image(self) -> None:
        self._request("auto-align")

    def action_slant_image(self) -> None:
        self._request("auto-slant")

    def action_save_image(self) -> None:
        self._request("save")

    def action_release(self) -> None:
        self._request("release")

    def action_quit_safe(self) -> None:
        self._request("quit")

    def action_settings(self) -> None:
        self.query_one("#settings", Collapsible).collapsed = False
        self.query_one("#frequency", Input).focus()

    def action_frequency_list(self) -> None:
        if self.receiver.scanning:
            self._message("Cancel the preset scan before selecting a frequency.")
            return
        selector = self.query_one("#preset", Select)
        selector.focus()
        selector.action_show_overlay()

    def action_world_map(self) -> None:
        if self.receiver.scanning:
            self._message("Cancel the preset scan before selecting a station on the map.")
            return
        self.query_one("#preset", StationSelect).open_picker(map_view=True)

    def _request(self, operation: str) -> None:
        if operation == "scan" and self.receiver.scanning:
            self.action_scan()
            return
        if self.receiver.scanning and operation not in {"release", "quit", "save"}:
            self._message("Cancel the preset scan before changing frequency or decoding.")
            return
        if operation == "scan" and (
            self.receiver.auto_decode or self.receiver.decoding or self._continuous_armed
        ):
            self._message("Turn Auto decode OFF before scanning; chart reception is protected.")
            return
        if self._busy or operation not in {
            "scan",
            "tune",
            "auto",
            "manual",
            "auto-align",
            "auto-slant",
            "save",
            "release",
            "clear",
            "quit",
        }:
            return
        resume_decoding = False
        if operation == "auto":
            enabled = not (self._continuous_armed or self.receiver.auto_decode)
            operation = "auto-on" if enabled else "auto-off"
            if not enabled:
                self._continuous_armed = False
        elif operation == "tune":
            resume_decoding = self._continuous_armed or self.receiver.auto_decode
            self._continuous_armed = False
        elif operation in {"release", "quit", "clear", "manual", "scan"}:
            self._continuous_armed = False
        if operation in {"auto-on", "auto-off", "tune", "release", "quit", "clear", "manual", "scan"}:
            self._intent_epoch += 1
        self._busy = True
        self.run_worker(self._control(operation, resume_decoding), group="controls")

    async def _idle_decode(self) -> None:
        if self.receiver.active:
            self.receiver.set_auto_decode(False)
        while self.receiver.decoding:
            await asyncio.sleep(0.02)
        await self._autosave_now("decoding stopped")

    async def _allow_discard(self) -> bool:
        if not self.receiver.raster.height:
            return True
        if await self._autosave_now("before replacing image or quitting"):
            if self._saved == self._token():
                return True
        if self._saved == self._token():
            return True
        answer = await self.push_screen_wait(
            Question(
                "Save the unsaved chart before replacing it?",
                [("Save", "save"), ("Discard", "discard"), ("Cancel", "cancel")],
            )
        )
        if answer == "save":
            return await self._save() and self._saved == self._token()
        return answer == "discard"

    async def _save(self) -> bool:
        if not self.receiver.raster.height:
            self._message("No decoded scan lines to save yet.")
            return False
        prefix = "DEMO-NOT-WEATHER" if self.receiver.demo else "WX"
        name = f"{prefix}-{datetime.now(UTC):%Y%m%d-%H%M%SZ}.png"
        raw_path = await self.push_screen_wait(SavePath(self._last_path / name))
        if not raw_path:
            return False
        path = Path(raw_path).expanduser()
        if path.suffix.lower() != ".png":
            path = Path(str(path) + ".png")
        if path.exists():
            answer = await self.push_screen_wait(
                Question(f"Replace {path}?", [("Replace", "replace"), ("Cancel", "cancel")])
            )
            if answer != "replace":
                return False
        raster, corrections = self.receiver.raster, self._corrections()
        pixels, revision = raster.render(*corrections)
        await asyncio.to_thread(
            save_png,
            path,
            pixels,
            {
                **self._image_metadata("manual export"),
                "Corrections": str(corrections),
            },
        )
        self._saved = (id(raster), revision, *corrections)
        self._last_path = path.parent
        self._message(f"Saved {pixels.shape[1]} × {pixels.shape[0]} PNG: {path}")
        return True

    def _decoder_settings(self) -> DecoderSettings:
        return DecoderSettings(
            lpm=int(str(self.query_one("#lpm", Select).value)),
            ioc=int(str(self.query_one("#ioc", Select).value)),
            shift_hz=float(str(self.query_one("#shift", Select).value)),
        )

    async def _control(self, operation: str, resume_decoding: bool = False) -> None:
        try:
            if operation == "scan":
                if await self._allow_discard():
                    self._scan_chart = (
                        self.receiver.raster,
                        self._image_metadata("before preset scan"),
                    )
                    self.receiver.start_scan(self._decoder_settings())
                    self._message("Scanning presets. B cancels. Decoding stays OFF.")
            elif operation == "tune":
                hz = self._dial_hz()
                settings = self._decoder_settings()
                await self._idle_decode()
                if not await self._allow_discard():
                    self._reset_preset()
                    return
                index = self.query_one("#preset", Select).value
                label = STATIONS[index].name if isinstance(index, int) and index >= 0 else "Custom"
                self.receiver.select_frequency(
                    hz,
                    settings,
                    f"{label} / USB {hz / 1000:.3f} kHz",
                    auto_decode=resume_decoding,
                )
                self._continuous_armed = resume_decoding
                self._last_preset = index
            elif operation == "auto-off":
                await self._idle_decode()
            elif operation == "auto-on":
                if await self._allow_discard():
                    self.receiver.set_auto_decode(True, self._decoder_settings())
                    self._continuous_armed = True
            elif operation == "manual":
                if not self.receiver.active:
                    raise ValueError("Choose a frequency first")
                if self.receiver.auto_decode:
                    self.receiver.manual_start()
                    self._continuous_armed = True
                elif await self._allow_discard():
                    self.receiver.manual_start(self._decoder_settings())
                    self._continuous_armed = True
            elif operation == "save":
                await self._save()
            elif operation == "auto-align":
                raster, corrections = self.receiver.raster, self._corrections()
                _, slant, invert = corrections
                self._message("Finding the chart edge…")
                sample = await asyncio.to_thread(raster.alignment_sample, slant, invert)
                alignment = await asyncio.to_thread(estimate_alignment, sample)
                if raster is not self.receiver.raster or corrections != self._corrections():
                    raise ValueError("Image or corrections changed; press Auto align again.")
                self.query_one("#align", Input).value = str(alignment.phase)
                self._auto_alignment = (raster, alignment.phase)
                self._message(
                    f"Auto aligned {alignment.phase:+d} px: "
                    f"{alignment.method}, {alignment.rows} sampled rows."
                )
            elif operation == "auto-slant":
                raster, corrections = self.receiver.raster, self._corrections()
                self._message("Measuring chart drift…")
                sample, indices = await asyncio.to_thread(raster.slant_sample, corrections[2])
                slant_estimate = await asyncio.to_thread(estimate_slant, sample, indices)
                if raster is not self.receiver.raster or corrections != self._corrections():
                    raise ValueError("Image or corrections changed; press Auto slant again.")
                self.query_one("#slant", Input).value = f"{slant_estimate.correction:.1f}"
                self._auto_slant = (raster, slant_estimate.correction)
                self._message(
                    f"Auto slant {slant_estimate.correction:+.1f} px/1000 rows: "
                    f"{slant_estimate.method}, {slant_estimate.span} original lines."
                )
            elif operation in {"release", "quit"}:
                self.receiver.stop()
                while self.receiver.active:
                    await asyncio.sleep(0.02)
                await self._autosave_now("quit" if operation == "quit" else "radio released")
                if operation == "quit" and await self._allow_discard():
                    self.exit()
            elif operation == "clear":
                await self._idle_decode()
                if await self._allow_discard():
                    self.receiver.raster = Raster(self.receiver.raster.width)
            self.refresh_receiver()
        except (ValueError, RuntimeError, OSError) as error:
            self._message(str(error))
        finally:
            self._busy = False

    def refresh_receiver(self) -> None:
        try:
            self._refresh_receiver()
        except NoMatches:
            # A timer/control worker may finish while run_test or Quit unmounts the screen.
            return

    def _refresh_receiver(self) -> None:
        # Modal screens have their own query tree; keep updating the underlying app screen.
        if self._auto_alignment and self._auto_alignment[0] is not self.receiver.raster:
            field = self.query_one("#align", Input)
            if field.value == str(self._auto_alignment[1]):
                field.value = "0"
            self._auto_alignment = None
        if self._auto_slant and self._auto_slant[0] is not self.receiver.raster:
            field = self.query_one("#slant", Input)
            if field.value == f"{self._auto_slant[1]:.1f}":
                field.value = "0"
            self._auto_slant = None
        state = self.receiver.snapshot
        scanning = self.receiver.scanning
        self.query_one("#scan", Button).label = (
            "Cancel scan B" if scanning else "Scan / Best Signal B"
        )
        self.query_one("#preset", Select).disabled = scanning
        self.query_one("#auto", Button).disabled = scanning
        self.query_one("#manual", Button).disabled = scanning
        self.query_one("#radio-message", Static).update(state.message)
        result = self.receiver.scan_result
        if not scanning and result is not None and result is not self._scan_seen:
            winner = result.winner
            if winner is None:
                self._scan_seen = result
                self._message(
                    "Scan cancelled; previous chart retained."
                    if result.cancelled
                    else "No usable fax signal found. Previous chart retained."
                )
            elif state.state == "TUNED" and state.frequency_hz == winner.station.dial_hz:
                self._scan_seen = result
                index = STATIONS.index(winner.station)
                self._selection_seen = self._last_preset = index
                self.query_one("#preset", Select).value = index
                self.query_one("#frequency", Input).value = f"{winner.station.published_hz / 1000:.3f}"
                self.query_one("#dial-entry", Checkbox).value = False
                self.query_one("#shift", Select).value = int(winner.station.shift_hz)
                self.query_one("#station-name", Static).update(winner.station.name)
                self.query_one("#source", Static).update(
                    f"Reference schedule (may change): {winner.station.source}"
                )
                prefix = "DEMO — synthetic result. " if self.receiver.demo else ""
                self._message(
                    f"{prefix}Best fax-like signal: {winner.station.label}\n"
                    f"USB {winner.station.dial_hz / 1000:.3f} kHz · "
                    f"meter {winner.meter:g}/255 · quality {winner.quality.score:.0%}\n"
                    "Auto decode is OFF. A waits for a header; M starts mid-chart."
                )
        if not self.receiver.auto_decode and state.state in {
            "FAULT",
            "IMAGE LIMIT",
            "STOPPED",
            "DISCONNECTED",
        }:
            self._continuous_armed = False
        self.query_one("#auto", Button).label = (
            "Auto decode ON"
            if (self.receiver.auto_decode or self._continuous_armed)
            else "Auto decode OFF"
        )
        self.query_one("#save", Button).disabled = not self.receiver.raster.height
        try:
            stamp = self._token()
        except ValueError:
            return
        dirty = " • UNSAVED" if self.receiver.raster.height and self._saved != stamp else ""
        frequency = (
            f"{state.frequency_hz / 1000:.3f} kHz USB" if state.frequency_hz else "no frequency"
        )
        confirmation = (
            "RX" if state.confirmed else ("DEMO" if self.receiver.demo else "LAST / disconnected")
        )
        self.query_one("#status", Static).update(
            f"{state.state.upper()} • {confirmation}\n{frequency}\n"
            f"{self.receiver.raster.height} lines • {state.dbfs:.1f} dBFS\n"
            f"{'UNSAVED' if dirty else 'Image saved / empty'}"
        )
        preview = self.preview
        zoom = float(str(self.query_one("#zoom", Select).value))
        follow = self.query_one("#follow", Checkbox).value
        if stamp != self._painted or preview.zoom != zoom or preview.follow != follow:
            preview.zoom, preview.follow = zoom, follow
            pixels, revision = self.receiver.raster.render(*self._corrections())
            preview.set_image(pixels)
            self._painted = (id(self.receiver.raster), revision, *self._corrections())
        self._maybe_autosave(stamp)
        self._maybe_continue(stamp)

    async def on_unmount(self) -> None:
        self._continuous_armed = False
        self._intent_epoch += 1
        self.receiver.stop()
        if self.receiver._thread:
            await asyncio.to_thread(self.receiver._thread.join, 12)
        await self._autosave_now("application closing", cached=True, quiet=True)
