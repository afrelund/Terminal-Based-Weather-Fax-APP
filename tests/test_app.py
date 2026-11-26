import numpy as np
import pytest
from PIL import Image
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from wxfax.app import Window, dark_palette
from wxfax.engine import Engine
from wxfax.stations import STATIONS


@pytest.fixture
def window(qapp, monkeypatch):
    dark_palette(qapp)
    window = Window(Engine(demo=True))
    window.show()
    qapp.processEvents()
    yield window
    window.engine.stop()
    if window.engine._thread:
        window.engine._thread.join(4)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Discard)
    window.close()
    qapp.processEvents()


def add_line(window):
    window.engine.raster.append([np.arange(1809, dtype=np.uint8)])
    window.refresh()


def test_disconnected_and_browsing_does_not_start(window):
    assert not window.engine.active
    assert window.dial_hz() == 8038100
    assert not window.save_button.isEnabled()
    window.preset.setCurrentIndex(5)
    assert window.shift.currentData() == 850
    assert window.dial_hz() == 7878100
    window.dial_entry.setChecked(True)
    assert window.dial_hz() == 7880000
    assert not window.engine.active


def test_incremental_display_corrections_save_and_dirty(window, monkeypatch, tmp_path):
    add_line(window)
    assert not window._pixmap.isNull()
    assert window._pixmap.width() == 1809
    window.phase.setValue(5)
    window.invert.setChecked(True)
    path = tmp_path / "chart.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    assert window.save()
    with Image.open(path) as image:
        assert image.size == (1809, 1)
        assert "NOT WEATHER DATA" in image.info["Source"]
        np.testing.assert_array_equal(np.asarray(image), window.engine.raster.render(5, 0, True)[0])
    assert window._saved == window._token()
    add_line(window)
    assert window._saved != window._token()
    assert window._pixmap.height() == 2
    assert "unsaved" in window.status.text()


def test_cancel_save_and_discard_protection(window, monkeypatch):
    add_line(window)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("", ""))
    assert not window.save()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Cancel)
    window.clear()
    assert window.engine.raster.height == 1
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Save)
    assert not window._allow_discard()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Discard)
    window.clear()
    assert window.engine.raster.height == 0


def test_correcting_saved_image_makes_it_dirty(window, monkeypatch, tmp_path):
    add_line(window)
    path = tmp_path / "chart.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    assert window.save()
    window.slant.setValue(1)
    assert window._saved != window._token()


def test_save_error_is_reported_without_discard(window, monkeypatch, tmp_path):
    add_line(window)
    errors = []
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args: (str(tmp_path / "missing/chart.png"), "")
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    assert not window.save()
    assert errors
    assert window._saved is None
    assert window.engine.raster.height == 1


def test_all_presets_are_assigned_frequencies():
    assert len(STATIONS) == 30
    for station in STATIONS:
        assert station.dial_hz == station.published_hz - 1900
        assert station.source.startswith("https://")


def test_california_presets_are_easy_to_find():
    california = [station for station in STATIONS if "California" in station.label]
    assert [station.published_hz for station in california] == [
        4346000,
        8682000,
        12786000,
        17151200,
        22527000,
    ]
    assert all("Point Reyes" in station.label and "NMC" in station.label for station in california)
