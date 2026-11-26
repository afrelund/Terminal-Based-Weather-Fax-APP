from __future__ import annotations

import argparse
import signal
import sys
from datetime import UTC, datetime
from pathlib import Path

from ftdxscan.config import Config, load_config
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QCloseEvent, QColor, QIcon, QImage, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .decoder import DecoderSettings
from .engine import Engine
from .image import Raster, save_png
from .stations import REFERENCE_DATE, STATIONS, WORLDWIDE

ICON = Path(__file__).resolve().parents[2] / "assets/wx.svg"


class Window(QMainWindow):
    def __init__(self, engine: Engine):
        super().__init__()
        self.engine = engine
        self._saved: tuple | None = None
        self._painted: tuple | None = None
        self._pixmap = QPixmap()
        self._close_pending = False
        self._last_directory = Path.home() / "Pictures"
        self.setWindowTitle(
            "WXFAX — DEMO • NOT WEATHER DATA" if engine.demo else "WXFAX — FTdx-10 weather fax"
        )
        self.setWindowIcon(QIcon(str(ICON)))
        self.resize(1180, 860)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        heading = QHBoxLayout()
        title = QLabel("WXFAX")
        title.setStyleSheet("font-size: 28px; font-weight: 800; color: #62a4ff")
        heading.addWidget(title)
        tagline = QLabel("Live HF weather fax  /  receive only")
        tagline.setStyleSheet("color: #b5bac5")
        heading.addWidget(tagline)
        heading.addStretch()
        self.badge = QLabel("DEMO • NO RADIO • 8×" if engine.demo else "RADIO DISCONNECTED")
        self.badge.setStyleSheet("color: #9bc9ff; font-weight: bold")
        heading.addWidget(self.badge)
        layout.addLayout(heading)

        self.receiver = QGroupBox(
            "Station and decoder — settings apply on Receive, never while browsing"
        )
        controls = QGridLayout(self.receiver)
        self.preset = QComboBox()
        for station in STATIONS:
            self.preset.addItem(station.label)
        self.preset.addItem("Custom frequency")
        controls.addWidget(QLabel("Station"), 0, 0)
        controls.addWidget(self.preset, 0, 1, 1, 5)
        self.frequency = QDoubleSpinBox()
        self.frequency.setRange(32, 30000)
        self.frequency.setDecimals(3)
        self.frequency.setSuffix(" kHz")
        self.frequency.setSingleStep(0.1)
        self.dial_entry = QCheckBox("Entry is already the USB dial")
        self.dial_entry.setToolTip(
            "For sources that list a USB dial value: do not subtract 1.9 kHz twice."
        )
        self.dial = QLabel()
        self.dial.setStyleSheet("font-weight: bold; color: #9fddc5")
        controls.addWidget(QLabel("Published"), 1, 0)
        controls.addWidget(self.frequency, 1, 1)
        controls.addWidget(self.dial_entry, 1, 2, 1, 2)
        controls.addWidget(self.dial, 1, 4, 1, 2)
        self.lpm = QComboBox()
        for rate in (120, 90, 60):
            self.lpm.addItem(str(rate), rate)
        self.ioc = QComboBox()
        for ioc in (576, 288):
            self.ioc.addItem(str(ioc), ioc)
        self.shift = QComboBox()
        for shift in (800, 850):
            self.shift.addItem(f"{shift} Hz", shift)
        self.automatic = QCheckBox("Auto start / phasing / stop")
        self.automatic.setChecked(True)
        self.automatic.setToolTip(
            "Wait for a fax header. Use Decode now if joining a chart already in progress."
        )
        controls.addWidget(QLabel("LPM"), 2, 0)
        controls.addWidget(self.lpm, 2, 1)
        controls.addWidget(QLabel("IOC"), 2, 2)
        controls.addWidget(self.ioc, 2, 3)
        controls.addWidget(QLabel("Full shift"), 2, 4)
        controls.addWidget(self.shift, 2, 5)
        controls.addWidget(self.automatic, 3, 0, 1, 6)
        self.source = QLabel()
        self.source.setOpenExternalLinks(True)
        self.source.setWordWrap(True)
        controls.addWidget(self.source, 4, 0, 1, 6)
        layout.addWidget(self.receiver)

        actions = QHBoxLayout()
        self.receive_button = QPushButton("Receive demo" if engine.demo else "Receive / tune")
        self.receive_button.setStyleSheet("background: #245ea7; font-weight: bold")
        self.stop_button = QPushButton("Stop / release")
        self.stop_button.setToolTip(
            "Stop capture, keep the chart and safely restore the original frequency/mode."
        )
        self.manual_button = QPushButton("Decode now")
        self.manual_button.setToolTip(
            "Skip waiting/phasing and start a new line at the current audio position; does not retune."
        )
        self.save_button = QPushButton("Save PNG…")
        self.clear_button = QPushButton("Clear")
        for button in (
            self.receive_button,
            self.stop_button,
            self.manual_button,
            self.save_button,
            self.clear_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.receive_button.clicked.connect(self.receive)
        self.stop_button.clicked.connect(engine.stop)
        self.manual_button.clicked.connect(engine.force_start)
        self.save_button.clicked.connect(self.save)
        self.clear_button.clicked.connect(self.clear)

        corrections = QHBoxLayout()
        self.phase = QSpinBox()
        self.phase.setRange(-1809, 1809)
        self.phase.setSuffix(" px")
        self.phase.setToolTip("Shift the chart sideways; changes the saved PNG too.")
        self.slant = QDoubleSpinBox()
        self.slant.setRange(-2000, 2000)
        self.slant.setDecimals(1)
        self.slant.setSingleStep(1)
        self.slant.setToolTip(
            "Visual shift per 1000 rows. Negative corrects a chart leaning right."
        )
        self.invert = QCheckBox("Invert")
        self.follow = QCheckBox("Follow scan")
        self.follow.setChecked(True)
        self.zoom = QComboBox()
        for label, value in (("Fit width", 0), ("50%", 0.5), ("100%", 1), ("150%", 1.5)):
            self.zoom.addItem(label, value)
        for widget in (
            QLabel("Align"),
            self.phase,
            QLabel("Slant px/1000 rows"),
            self.slant,
            self.invert,
            self.follow,
            self.zoom,
        ):
            corrections.addWidget(widget)
        corrections.addStretch()
        layout.addLayout(corrections)
        self.image_scroll = QScrollArea()
        self.image_scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.canvas = QLabel(
            "No chart yet\n\nReceive waits for a fax header.\n"
            "Use Decode now to join a transmission already in progress."
        )
        self.canvas.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas.setStyleSheet("background: #f7f5ef; color: #41434a; padding: 0px")
        self.canvas.setMinimumSize(600, 280)
        self.image_scroll.setWidget(self.canvas)
        layout.addWidget(self.image_scroll, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.notice = QLabel(
            "Images stay in memory until Save PNG. Typical charts take 5–15 minutes at 120 LPM."
        )
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #b5bac5")
        layout.addWidget(self.notice)
        self.zoom.currentIndexChanged.connect(self._rescale)
        scroll_bar = self.image_scroll.verticalScrollBar()
        assert scroll_bar is not None
        scroll_bar.sliderPressed.connect(lambda: self.follow.setChecked(False))
        self.preset.currentIndexChanged.connect(self._preset_selected)
        self.frequency.valueChanged.connect(self._update_dial)
        self.dial_entry.toggled.connect(self._update_dial)
        self.preset.setCurrentIndex(2)
        self._preset_selected()
        quit_action = QAction("Quit", self)
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)
        self.addAction(quit_action)
        save_action = QAction("Save PNG", self)
        save_action.setShortcut("Ctrl+S")
        save_action.triggered.connect(self.save)
        self.addAction(save_action)
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def _preset_selected(self, *_args) -> None:
        index = self.preset.currentIndex()
        if index < len(STATIONS):
            station = STATIONS[index]
            self.frequency.setValue(station.published_hz / 1000)
            self.dial_entry.setChecked(False)
            self.shift.setCurrentIndex(1 if station.shift_hz == 850 else 0)
            url = station.source
        else:
            url = WORLDWIDE
        self.source.setText(
            f'<a href="{url}">Published UTC schedule / source</a>'
            f" · references checked {REFERENCE_DATE}; older schedules may change."
        )
        self._update_dial()

    def dial_hz(self) -> int:
        return round(self.frequency.value() * 1000) - (0 if self.dial_entry.isChecked() else 1900)

    def _update_dial(self, *_args) -> None:
        self.dial.setText(f"USB dial: {self.dial_hz() / 1000:.3f} kHz")

    def _corrections(self) -> tuple[int, float, bool]:
        return self.phase.value(), self.slant.value(), self.invert.isChecked()

    def _token(self) -> tuple:
        raster = self.engine.raster
        return id(raster), raster.revision, *self._corrections()

    def _allow_discard(self) -> bool:
        if not self.engine.raster.height or self._saved == self._token():
            return True
        answer = QMessageBox.question(
            self,
            "Unsaved fax image",
            "Save the current chart before discarding it?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self.save() and self._saved == self._token()
        return answer == QMessageBox.StandardButton.Discard

    def receive(self) -> None:
        if self.engine.active or not self._allow_discard():
            return
        settings = DecoderSettings(
            lpm=self.lpm.currentData(),
            ioc=self.ioc.currentData(),
            shift_hz=self.shift.currentData(),
            auto_sync=self.automatic.isChecked(),
        )
        try:
            self.engine.start(self.dial_hz(), settings, self.preset.currentText())
        except (ValueError, RuntimeError) as error:
            QMessageBox.warning(self, "Cannot start", str(error))
            return
        self.phase.setValue(0)
        self.slant.setValue(0)
        self.invert.setChecked(False)
        self._saved = self._painted = None
        self._pixmap = QPixmap()
        self.canvas.clear()
        self.canvas.setText("Waiting for the fax header…\nDecode now joins mid-chart.")
        self.canvas.resize(800, 300)
        self.refresh()

    def clear(self) -> None:
        if self.engine.active or not self._allow_discard():
            return
        self.engine.raster = Raster(self.engine.raster.width)
        self._saved = self._painted = None
        self._pixmap = QPixmap()
        self.canvas.clear()
        self.canvas.setText("Chart cleared. Receive starts a new chart.")
        self.canvas.resize(800, 300)
        self.refresh()

    def save(self) -> bool:
        if not self.engine.raster.height:
            return False
        prefix = "DEMO-NOT-WEATHER" if self.engine.demo else "WXFAX"
        name = f"{prefix}-{datetime.now(UTC):%Y%m%d-%H%M%SZ}.png"
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save decoded fax image", str(self._last_directory / name), "PNG images (*.png)"
        )
        if not filename:
            return False
        path = Path(filename)
        if path.suffix.lower() != ".png":
            path = Path(str(path) + ".png")
            if (
                path.exists()
                and QMessageBox.question(
                    self,
                    "Replace image?",
                    f"Replace {path.name}?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return False
        try:
            raster = self.engine.raster
            corrections = self._corrections()
            pixels, revision = raster.render(*corrections)
            state = self.engine.snapshot
            save_png(
                path,
                pixels,
                {
                    "Application": "WXFAX receive-only",
                    "Source": "SYNTHETIC DEMO — NOT WEATHER DATA"
                    if self.engine.demo
                    else self.engine.label,
                    "USB dial Hz": str(state.frequency_hz),
                    "Decoder": str(self.engine.settings),
                    "Corrections": str(corrections),
                    "Saved UTC": datetime.now(UTC).isoformat(),
                    "State at export": state.state,
                },
            )
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Save failed", str(error))
            return False
        self._saved = (id(raster), revision, *corrections)
        self._last_directory = path.parent
        self.notice.setText(f"Saved {pixels.shape[1]} × {pixels.shape[0]} PNG: {path}")
        return True

    def refresh(self) -> None:
        state, active = self.engine.snapshot, self.engine.active
        self.receiver.setEnabled(not active)
        self.receive_button.setEnabled(not active)
        self.clear_button.setEnabled(not active)
        self.stop_button.setEnabled(active)
        self.manual_button.setEnabled(active and state.state not in ("STARTING", "finished"))
        lines = self.engine.raster.height
        self.save_button.setEnabled(bool(lines))
        self.badge.setText(
            "DEMO • NO RADIO • 8×"
            if self.engine.demo
            else (
                f"RX {state.frequency_hz / 1000:.3f} kHz USB"
                if state.confirmed
                else "RADIO DISCONNECTED"
            )
        )
        dirty = " • unsaved changes" if lines and self._saved != self._token() else ""
        self.status.setText(
            f"{state.state.upper()}  •  {lines} lines  •  audio {state.dbfs:.1f} dBFS"
            f"{dirty}\n{state.message}" + (f"\n{state.restoration}" if state.restoration else "")
        )
        stamp = self._token()
        if lines and stamp != self._painted:
            pixels, revision = self.engine.raster.render(*self._corrections())
            height, width = pixels.shape
            image = QImage(
                pixels.tobytes(), width, height, width, QImage.Format.Format_Grayscale8
            ).copy()
            self._pixmap = QPixmap.fromImage(image)
            self._painted = (id(self.engine.raster), revision, *self._corrections())
            self._rescale()
        if self._close_pending and not active:
            self._close_pending = False
            self.close()

    def _rescale(self, *_args) -> None:
        if self._pixmap.isNull():
            return
        zoom = self.zoom.currentData()
        viewport = self.image_scroll.viewport()
        assert viewport is not None
        width = max(200, viewport.width() - 4) if zoom == 0 else round(self._pixmap.width() * zoom)
        scaled = self._pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
        self.canvas.setMinimumSize(1, 1)
        self.canvas.setPixmap(scaled)
        self.canvas.resize(scaled.size())
        if self.follow.isChecked():
            QTimer.singleShot(0, self._scroll_bottom)

    def _scroll_bottom(self) -> None:
        if self.follow.isChecked():
            bar = self.image_scroll.verticalScrollBar()
            assert bar is not None
            bar.setValue(bar.maximum())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "zoom"):
            self._rescale()

    def closeEvent(self, event: QCloseEvent | None) -> None:
        if event is None:
            return
        if self.engine.active:
            self.engine.stop()
            self._close_pending = True
            event.ignore()
        elif self._allow_discard():
            self.timer.stop()
            event.accept()
        else:
            event.ignore()


def dark_palette(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, "#162133"),
        (QPalette.ColorRole.WindowText, "#e5e7ed"),
        (QPalette.ColorRole.Base, "#101a29"),
        (QPalette.ColorRole.AlternateBase, "#203149"),
        (QPalette.ColorRole.Text, "#e5e7ed"),
        (QPalette.ColorRole.Button, "#284263"),
        (QPalette.ColorRole.ButtonText, "#e5e7ed"),
        (QPalette.ColorRole.Highlight, "#236ac3"),
        (QPalette.ColorRole.HighlightedText, "#ffffff"),
        (QPalette.ColorRole.Link, "#91c9fa"),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)


def main() -> int:
    parser = argparse.ArgumentParser(description="WXFAX receive-only live weather fax")
    parser.add_argument(
        "--demo", action="store_true", help="Synthetic audio only; never connects hardware"
    )
    parser.add_argument(
        "--config", type=Path, help="Optional explicit FTdx receive configuration TOML"
    )
    args = parser.parse_args()
    config = load_config(args.config)
    return run_gui(config, args.demo)


def run_gui(config: Config, demo: bool = False) -> int:
    app = QApplication([sys.argv[0]])
    app.setApplicationName("WXFAX")
    app.setDesktopFileName("wxfax")
    dark_palette(app)
    window = Window(Engine(config, demo=demo))
    window.show()
    signal.signal(signal.SIGINT, lambda *_: window.close())
    signal.signal(signal.SIGTERM, lambda *_: window.close())
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
