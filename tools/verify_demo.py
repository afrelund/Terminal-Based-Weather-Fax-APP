"""Show the real GUI and verify live decoding/export, without constructing hardware."""

import sys
import tempfile
import time
import traceback
from pathlib import Path

import numpy as np
from PIL import Image
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from wxfax.app import Window, dark_palette
from wxfax.engine import Engine


def forbidden():
    raise AssertionError("Verification must not construct a radio or USB capture")


app = QApplication([])
app.setQuitOnLastWindowClosed(False)
dark_palette(app)
output = Path(tempfile.mkdtemp(prefix="wxfax-verified-"))
startup = Window(Engine(radio_factory=forbidden, audio_factory=forbidden))
startup.show()
app.processEvents()
assert not startup.engine.active
assert startup.engine.snapshot.state == "DISCONNECTED"
startup.grab().save(str(output / "disconnected.png"))
startup.close()
window = Window(Engine(demo=True, radio_factory=forbidden, audio_factory=forbidden))
window.show()
app.processEvents()
stage = 0
started = time.monotonic()
live_height = 0
destination = output / "live-export.png"
QFileDialog.getSaveFileName = lambda *args: (str(destination), "")
QTest.mouseClick(window.receive_button, Qt.MouseButton.LeftButton)
timer = QTimer()


def tick():
    global stage, live_height, destination
    try:
        assert time.monotonic() - started < 90, "Demo took too long"
        state = window.engine.snapshot
        assert state.state != "FAULT", state.message
        if stage == 0 and window.engine.raster.height >= 200:
            assert window.engine.active
            window.phase.setValue(7)
            window.slant.setValue(-2)
            window.refresh()
            window.grab().save(str(output / "live-chart.png"))
            QTest.mouseClick(window.save_button, Qt.MouseButton.LeftButton)
            with Image.open(destination) as image:
                live_height = image.height
                assert image.width == 1809
                assert "NOT WEATHER DATA" in image.info["Source"]
            stage = 1
            print(f"Live chart displayed and saved at {live_height} rows.", flush=True)
        elif stage == 1 and not window.engine.active:
            assert state.state == "COMPLETE", state
            assert window.engine.raster.height >= 640
            assert window.engine.raster.height > live_height
            assert window._saved != window._token(), "New rows must remain unsaved"
            QMessageBox.question = lambda *args: QMessageBox.StandardButton.Cancel
            window.close()
            assert window.isVisible(), "Cancel must protect the unsaved chart"
            destination = output / "complete-export.png"
            QTest.mouseClick(window.save_button, Qt.MouseButton.LeftButton)
            expected, _ = window.engine.raster.render(7, -2, False)
            with Image.open(destination) as image:
                np.testing.assert_array_equal(np.asarray(image), expected)
                assert image.height >= 640
            assert window._saved == window._token()
            window.refresh()
            window.grab().save(str(output / "complete-chart.png"))
            window.close()
            assert not window.isVisible()
            print(
                f"Complete chart/export verified: {expected.shape[1]} × {expected.shape[0]}",
                flush=True,
            )
            print(f"Verification images: {output}", flush=True)
            timer.stop()
            app.exit(0)
    except Exception:
        traceback.print_exc()
        window.engine.stop()
        if window.engine._thread:
            window.engine._thread.join(4)
        timer.stop()
        app.exit(1)


timer.timeout.connect(tick)
timer.start(100)
sys.exit(app.exec())
