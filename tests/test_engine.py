import threading
import time

import numpy as np
import pytest
from ftdxscan.audio import AudioError, AudioFrame
from ftdxscan.cat import OperatorChange

from wxfax.decoder import DecoderSettings
from wxfax.engine import Engine, radio_lock_dir
from wxfax.synthetic import synthetic_audio


def wait_until(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    assert predicate(), "Timed out waiting for receiver worker"


class Radio:
    def __init__(self):
        self.events = []
        self.open_gate = None
        self.ownership_error = False

    def open(self):
        self.events.append("open")
        if self.open_gate:
            self.open_gate.wait(2)

    def tune(self, hz, mode):
        self.events.append(("tune", hz, mode))

    def assert_ownership(self):
        self.events.append("check")
        if self.ownership_error:
            raise OperatorChange("operator changed dial")

    def restore(self):
        self.events.append("restore")
        return "Guarded restoration"

    def close(self):
        self.events.append("close")


class Audio:
    def __init__(self, settings=None):
        self.events = []
        self.dropped = 0
        self.drop = False
        self.gap = False
        self.settings = settings or DecoderSettings(auto_sync=False, ioc=288)
        self.frames = iter(
            synthetic_audio(
                np.full((20, self.settings.width), 127, np.uint8), self.settings, headers=False
            )
        )
        self.count = 0
        self.fail_start = False

    def start(self):
        self.events.append("start")
        if self.fail_start:
            raise AudioError("missing configured USB input")

    def reset_epoch(self):
        return 1

    def read_frame(self, epoch, not_before, timeout=2):
        self.count += 1
        if self.drop and self.count == 9:
            self.dropped += 1
        end = time.monotonic() + (2 if self.gap and self.count == 9 else 0)
        time.sleep(0.002)
        try:
            samples = next(self.frames)
        except StopIteration:
            raise AudioError("fake input ended") from None
        return AudioFrame(samples, end - 0.1, end, epoch)

    def stop(self):
        self.events.append("stop")


def test_no_connection_until_explicit_start():
    def forbidden():
        pytest.fail("Constructing the engine must not open any hardware")

    engine = Engine(radio_factory=forbidden, audio_factory=forbidden)
    assert not engine.active
    assert engine.snapshot.state == "DISCONNECTED"
    engine.stop()


def test_capture_failure_releases_and_restores():
    radio, audio = Radio(), Audio()
    audio.fail_start = True
    engine = Engine(radio_factory=lambda: radio, audio_factory=lambda: audio)
    engine.start(8038100, DecoderSettings(auto_sync=False), "fake")
    wait_until(lambda: not engine.active)
    assert engine.snapshot.state == "FAULT"
    assert "missing configured USB" in engine.snapshot.message
    assert radio.events[-2:] == ["restore", "close"]
    assert audio.events == ["start", "stop"]
    assert not engine.snapshot.confirmed


def test_stop_during_open_never_tunes_or_captures():
    radio = Radio()
    radio.open_gate = threading.Event()
    engine = Engine(radio_factory=lambda: radio, audio_factory=lambda: pytest.fail("no capture"))
    engine.start(8038100, DecoderSettings(), "fake")
    wait_until(lambda: radio.events == ["open"])
    engine.stop()
    radio.open_gate.set()
    wait_until(lambda: not engine.active)
    assert radio.events == ["open", "restore", "close"]


@pytest.mark.parametrize("fault", ["drop", "gap", "operator"])
def test_discontinuities_and_operator_changes_freeze_image(fault):
    radio, audio = Radio(), Audio()
    if fault == "operator":
        radio.ownership_error = True
    else:
        setattr(audio, fault, True)
    engine = Engine(radio_factory=lambda: radio, audio_factory=lambda: audio)
    engine.start(8038100, audio.settings, "fake")
    wait_until(lambda: not engine.active)
    assert engine.snapshot.state == "FAULT"
    assert radio.events[-2:] == ["restore", "close"]
    assert audio.events[-1] == "stop"
    if fault != "operator":
        assert engine.raster.height >= 1
        assert "Audio" in engine.snapshot.message


def test_stop_retains_image_and_prevents_reentry():
    radio, audio = Radio(), Audio()
    engine = Engine(radio_factory=lambda: radio, audio_factory=lambda: audio)
    engine.start(8038100, audio.settings, "fake")
    with pytest.raises(RuntimeError):
        engine.start(8038100, audio.settings, "fake")
    wait_until(lambda: engine.raster.height > 0)
    engine.stop()
    wait_until(lambda: not engine.active)
    height = engine.raster.height
    assert height > 0
    assert engine.snapshot.state == "STOPPED"
    time.sleep(0.02)
    assert engine.raster.height == height


def test_lock_path_is_shared_with_existing_scanners(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert radio_lock_dir() == tmp_path / "ftdx10-scanner/locks"


def test_invalid_start_preserves_image():
    engine = Engine(demo=True)
    engine.raster.append([np.zeros(1809, np.uint8)])
    with pytest.raises(ValueError):
        engine.start(1, DecoderSettings(), "invalid")
    assert engine.raster.height == 1


def test_full_synthetic_session_never_constructs_hardware(monkeypatch):
    import wxfax.engine as module

    original = module.synthetic_audio

    def tiny(image, settings, **kwargs):
        return original(np.full((3, settings.width), 127, np.uint8), settings, **kwargs)

    def forbidden():
        pytest.fail("Demo must not construct a radio or capture")

    monkeypatch.setattr(module, "synthetic_audio", tiny)
    engine = Engine(demo=True, radio_factory=forbidden, audio_factory=forbidden)
    engine.start(8038100, DecoderSettings(ioc=288), "demo")
    wait_until(lambda: not engine.active)
    assert engine.snapshot.state == "COMPLETE"
    assert engine.raster.height >= 3
    assert "NOT WEATHER DATA" in engine.snapshot.message
    assert not engine.snapshot.confirmed
