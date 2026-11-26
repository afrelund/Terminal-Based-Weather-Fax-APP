import threading
import time

import numpy as np
import pytest
from test_engine import Audio, Radio, wait_until

from wxfax.decoder import DecoderSettings
from wxfax.receiver import Receiver


@pytest.fixture
def receiver():
    radio = Radio()
    captures = []

    def capture():
        audio = Audio()
        captures.append(audio)
        return audio

    receiver = Receiver(radio_factory=lambda: radio, audio_factory=capture)
    yield receiver, radio, captures
    receiver.stop()
    if receiver._thread:
        receiver._thread.join(4)


def test_selection_tunes_with_decoding_off_and_release_restores(receiver):
    rx, radio, captures = receiver
    assert not rx.active
    rx.select_frequency(8038100, DecoderSettings(), "first")
    wait_until(lambda: rx.snapshot.state == "TUNED")
    assert rx.snapshot.confirmed
    assert ("tune", 8038100, "USB") in radio.events
    assert not captures
    assert not rx.auto_decode
    rx.select_frequency(4608100, DecoderSettings(), "second")
    wait_until(lambda: rx.snapshot.frequency_hz == 4608100)
    assert "restore" not in radio.events
    rx.stop()
    wait_until(lambda: not rx.active)
    assert radio.events[-2:] == ["restore", "close"]


@pytest.mark.parametrize("waiting", [False, True])
def test_manual_start_decodes_headerless_audio_without_retuning(receiver, waiting):
    rx, radio, captures = receiver
    settings = DecoderSettings(ioc=288)
    rx.select_frequency(8038100, settings, "headerless", auto_decode=waiting)
    wait_until(lambda: rx.snapshot.confirmed)
    if waiting:
        wait_until(lambda: captures and captures[-1].count >= 5)
        assert rx.raster.height == 0
    rx.manual_start(settings)
    wait_until(lambda: rx.raster.height > 0)
    rx.set_auto_decode(False)
    wait_until(lambda: not rx.decoding)
    assert rx.active and rx.snapshot.frequency_hz == 8038100
    assert [e for e in radio.events if isinstance(e, tuple)] == [("tune", 8038100, "USB")]
    assert "restore" not in radio.events
    pixels, _ = rx.raster.render()
    assert np.mean(abs(pixels.astype(float) - 127)) < 3


def test_manual_start_requires_selection():
    with pytest.raises(ValueError, match="Choose a frequency"):
        Receiver(demo=True).manual_start()


def test_pending_manual_start_is_canceled_on_new_selection(receiver):
    rx, _, _ = receiver
    rx.select_frequency(8038100, DecoderSettings(), "first")
    wait_until(lambda: rx.snapshot.confirmed)
    with rx._lock:
        rx.manual_start()
        assert rx._force.is_set()
        rx.select_frequency(4608100, DecoderSettings(), "second")
        assert not rx._force.is_set()
    wait_until(lambda: rx.snapshot.frequency_hz == 4608100)
    assert not rx.auto_decode


def test_auto_off_stops_capture_but_does_not_restore_or_retune(receiver):
    rx, radio, captures = receiver
    rx.select_frequency(8038100, DecoderSettings(auto_sync=False, ioc=288), "fake")
    wait_until(lambda: rx.snapshot.confirmed)
    rx.set_auto_decode(True)
    wait_until(lambda: rx.raster.height > 0)
    rx.set_auto_decode(False)
    wait_until(lambda: not rx.decoding)
    height = rx.raster.height
    assert height > 0
    assert rx.active and rx.snapshot.confirmed
    assert rx.snapshot.frequency_hz == 8038100
    assert "restore" not in radio.events
    assert len([e for e in radio.events if isinstance(e, tuple)]) == 1
    assert captures[-1].events[-1] == "stop"
    time.sleep(0.1)
    assert rx.raster.height == height


def test_superseded_round_trip_selection_returns_to_actual_frequency(receiver):
    rx, radio, _ = receiver
    gate, entered = threading.Event(), threading.Event()
    original = radio.tune

    def tune(hz, mode):
        original(hz, mode)
        if hz == 4608100:
            entered.set()
            gate.wait(2)

    radio.tune = tune
    rx.select_frequency(8038100, DecoderSettings(), "A")
    wait_until(lambda: rx.snapshot.confirmed)
    rx.select_frequency(4608100, DecoderSettings(), "B")
    assert entered.wait(2)
    rx.select_frequency(8038100, DecoderSettings(), "A")
    gate.set()
    wait_until(lambda: rx.snapshot.confirmed and rx.snapshot.frequency_hz == 8038100)
    tunes = [event for event in radio.events if isinstance(event, tuple)]
    assert tunes[-3:] == [
        ("tune", 8038100, "USB"),
        ("tune", 4608100, "USB"),
        ("tune", 8038100, "USB"),
    ]


def test_decode_audio_drop_freezes_and_releases():
    radio, audio = Radio(), Audio()
    audio.drop = True
    rx = Receiver(radio_factory=lambda: radio, audio_factory=lambda: audio)
    rx.select_frequency(8038100, audio.settings, "fake", auto_decode=True)
    wait_until(lambda: not rx.active)
    assert rx.snapshot.state == "FAULT"
    assert rx.raster.height > 0
    assert not rx.auto_decode
    assert radio.events[-2:] == ["restore", "close"]


def test_ownership_is_checked_even_with_decoding_off(receiver):
    rx, radio, _ = receiver
    radio.ownership_error = True
    rx.select_frequency(8038100, DecoderSettings(), "fake")
    wait_until(lambda: not rx.active)
    assert rx.snapshot.state == "FAULT"
    assert not rx.snapshot.confirmed


def test_demo_completes_without_replacing_image_or_opening_hardware(monkeypatch):
    import wxfax.receiver as module

    original = module.synthetic_audio
    monkeypatch.setattr(
        module,
        "synthetic_audio",
        lambda image, settings: original(np.full((3, settings.width), 127, np.uint8), settings),
    )

    def forbidden():
        pytest.fail("No hardware in demo")

    rx = Receiver(demo=True, radio_factory=forbidden, audio_factory=forbidden)
    try:
        rx.select_frequency(8038100, DecoderSettings(ioc=288), "demo", auto_decode=True)
        wait_until(lambda: rx.snapshot.state == "COMPLETE")
        assert not rx.auto_decode
        height = rx.raster.height
        assert height >= 3
        time.sleep(0.1)
        assert rx.raster.height == height
    finally:
        rx.stop()
        rx._thread.join(4)
