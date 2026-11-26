import threading
import time
from dataclasses import replace

import numpy as np
import pytest
from ftdxscan.audio import AudioError, AudioFrame
from ftdxscan.cat import UnsafeRadio
from ftdxscan.config import Config
from test_engine import Radio, wait_until

from wxfax.decoder import DecoderSettings
from wxfax.receiver import Receiver
from wxfax.stations import STATIONS
from wxfax.synthetic import synthetic_audio

CHOICES = (STATIONS[0], STATIONS[1], STATIONS[4])


class ScanRadio(Radio):
    def __init__(self):
        super().__init__()
        self.hz = 0
        self.meters = {CHOICES[0].dial_hz: 240, CHOICES[1].dial_hz: 70, CHOICES[2].dial_hz: 120}
        self.transmitting = False
        self.threads = set()

    def tune(self, hz, mode):
        self.threads.add(threading.get_ident())
        self.assert_ownership()
        super().tune(hz, mode)
        self.hz = hz

    def meter(self):
        self.threads.add(threading.get_ident())
        self.assert_ownership()
        return self.meters[self.hz]

    def assert_ownership(self):
        super().assert_ownership()
        if self.transmitting:
            raise UnsafeRadio("Radio transmitting")


class ScanAudio:
    def __init__(self, radio, kind="fax", fault=None, gate=None):
        self.radio = radio
        self.dropped = 0
        self.count = 0
        self.events = []
        self.fault, self.gate = fault, gate
        self.entered = threading.Event()
        self.threads = set()
        shift = 850 if radio.hz == CHOICES[2].dial_hz else 800
        settings = DecoderSettings(shift_hz=shift)
        image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (6, 1))
        self.frames = synthetic_audio(image, settings, headers=False)
        self.kind = kind

    def start(self):
        self.events.append("start")
        self.threads.add(threading.get_ident())
        if self.fault == "start":
            raise AudioError("Missing configured USB capture")

    def reset_epoch(self):
        self.events.append("epoch")
        return 7

    def read_frame(self, epoch, not_before, timeout=2):
        assert epoch == 7
        self.entered.set()
        if self.gate:
            assert self.gate.wait(3)
        time.sleep(0.002)
        self.count += 1
        if self.count == 5:
            if self.fault == "drop":
                self.dropped += 1
            elif self.fault == "operator":
                self.radio.ownership_error = True
            elif self.fault == "tx":
                self.radio.transmitting = True
            elif self.fault == "stall":
                raise AudioError("USB audio stalled")
        if self.kind == "noise":
            samples = np.random.default_rng(self.count).normal(0, 0.2, 4800)
        elif self.kind == "tone":
            samples = 0.7 * np.cos(2 * np.pi * 1900 * np.arange(4800) / 48000)
        else:
            samples = next(self.frames)
        end = time.monotonic()
        if self.fault == "gap" and self.count == 5:
            end += 2
        if self.fault == "size":
            samples = samples[:100]
        return AudioFrame(samples, end - 0.1, end, epoch)

    def stop(self):
        self.threads.add(threading.get_ident())
        self.events.append("stop")


def make_receiver(kind=None, fault=None, gate=None):
    radio, captures = ScanRadio(), []

    def capture():
        selected_kind = kind or ("noise" if radio.hz == CHOICES[0].dial_hz else "fax")
        audio = ScanAudio(radio, selected_kind, fault, gate)
        captures.append(audio)
        return audio

    rx = Receiver(
        config=replace(Config(), settle_seconds=0.3),
        radio_factory=lambda: radio,
        audio_factory=capture,
    )
    return rx, radio, captures


def cleanup(rx):
    rx.stop()
    if rx._thread:
        rx._thread.join(4)


def test_scan_chooses_strongest_fax_not_strongest_noise_and_applies_shift():
    rx, radio, captures = make_receiver()
    try:
        rx.start_scan(DecoderSettings(), CHOICES)
        wait_until(lambda: not rx.scanning and rx.snapshot.state == "TUNED")
        result = rx.scan_result
        assert result.winner.station == CHOICES[2]
        assert not result.candidates[0].quality.usable
        assert rx.snapshot.frequency_hz == CHOICES[2].dial_hz
        assert rx.settings.shift_hz == 850
        assert rx.settings.auto_sync and not rx.auto_decode and not rx.decoding
        assert rx.active and rx.raster.height == 0
        assert len(captures) == 3
        assert all(audio.events == ["start", "epoch", "stop"] for audio in captures)
        assert radio.threads == {rx._thread.ident}
        assert all(audio.threads == radio.threads for audio in captures)
        assert "restore" not in radio.events
    finally:
        cleanup(rx)
    assert radio.events[-2:] == ["restore", "close"]


@pytest.mark.parametrize("connected", [False, True])
def test_no_fax_keeps_old_image_and_returns_or_releases(connected):
    rx, radio, captures = make_receiver(kind="tone")
    try:
        if connected:
            rx.select_frequency(8038100, DecoderSettings(), "original")
            wait_until(lambda: rx.snapshot.state == "TUNED")
        rx.raster.append([np.full(rx.raster.width, 127, np.uint8)])
        raster = rx.raster
        rx.start_scan(DecoderSettings(), CHOICES[:1])
        wait_until(lambda: not rx.scanning)
        assert rx.scan_result.winner is None and not rx.scan_result.cancelled
        assert rx.raster is raster and raster.height == 1
        if connected:
            assert rx.active
            assert rx.snapshot.state == "TUNED"
            assert radio.hz == 8038100
        else:
            wait_until(lambda: not rx.active)
            assert radio.events[-2:] == ["restore", "close"]
    finally:
        cleanup(rx)


@pytest.mark.parametrize("operation", ["cancel", "release"])
def test_cancel_or_release_during_audio_never_selects_winner(operation):
    gate = threading.Event()
    rx, radio, captures = make_receiver(gate=gate)
    try:
        rx.select_frequency(8038100, DecoderSettings(), "original")
        wait_until(lambda: rx.snapshot.state == "TUNED")
        rx.raster.append([np.zeros(rx.raster.width, np.uint8)])
        raster = rx.raster
        rx.start_scan(DecoderSettings(), CHOICES)
        wait_until(lambda: captures and captures[0].entered.is_set())
        assert rx.raster is raster
        if operation == "cancel":
            rx.cancel_scan()
        else:
            rx.stop()
        gate.set()
        wait_until(lambda: not rx.scanning)
        assert rx.raster is raster and raster.height == 1
        assert len(captures) == 1 and captures[0].events[-1] == "stop"
        if operation == "cancel":
            assert rx.scan_result.cancelled and rx.scan_result.winner is None
            assert radio.hz == 8038100
        else:
            wait_until(lambda: not rx.active)
            assert len([event for event in radio.events if isinstance(event, tuple)]) == 2
    finally:
        gate.set()
        cleanup(rx)


@pytest.mark.parametrize("fault", ["start", "drop", "gap", "operator", "tx", "stall", "size"])
def test_scan_faults_cleanup_and_preserve_image(fault):
    rx, radio, captures = make_receiver(fault=fault)
    try:
        rx.raster.append([np.zeros(rx.raster.width, np.uint8)])
        raster = rx.raster
        rx.start_scan(DecoderSettings(), CHOICES)
        wait_until(lambda: not rx.active)
        assert rx.snapshot.state == "FAULT"
        assert not rx.scanning and not rx.auto_decode
        assert rx.raster is raster and raster.height == 1
        assert captures[0].events[-1] == "stop"
        assert len(captures) == 1
        assert radio.events[-2:] == ["restore", "close"]
    finally:
        cleanup(rx)


def test_scan_rejects_active_decode_and_invalid_presets():
    rx = Receiver(demo=True)
    try:
        for choices in ((), (replace(CHOICES[0], published_hz=0),)):
            with pytest.raises(ValueError):
                rx.start_scan(DecoderSettings(), choices)
        assert not rx.active
        rx.select_frequency(8038100, DecoderSettings(), "demo", auto_decode=True)
        wait_until(lambda: rx.decoding)
        with pytest.raises(RuntimeError, match="OFF"):
            rx.start_scan(DecoderSettings(), CHOICES)
        assert rx.auto_decode and not rx.scanning
    finally:
        cleanup(rx)


def test_other_controls_cannot_supersede_scan():
    gate = threading.Event()
    rx, _, captures = make_receiver(gate=gate)
    try:
        rx.start_scan(DecoderSettings(), CHOICES)
        wait_until(lambda: captures and captures[0].entered.is_set())
        for operation in (
            lambda: rx.select_frequency(8038100, DecoderSettings(), "other"),
            lambda: rx.set_auto_decode(True),
            lambda: rx.manual_start(),
            lambda: rx.start_scan(DecoderSettings()),
        ):
            with pytest.raises(RuntimeError):
                operation()
        rx.cancel_scan()
        gate.set()
        wait_until(lambda: not rx.active)
        assert rx.scan_result.cancelled
    finally:
        gate.set()
        cleanup(rx)


def test_demo_scan_never_opens_hardware():
    def forbidden():
        pytest.fail("Demo scan cannot access hardware")

    rx = Receiver(demo=True, radio_factory=forbidden, audio_factory=forbidden)
    try:
        rx.start_scan(DecoderSettings(), CHOICES)
        wait_until(lambda: not rx.scanning and rx.snapshot.state == "TUNED")
        assert rx.scan_result.winner.station == CHOICES[2]
        assert not rx.snapshot.confirmed
    finally:
        cleanup(rx)
