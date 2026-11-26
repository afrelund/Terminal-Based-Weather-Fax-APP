from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ftdxscan.audio import AudioError, PipeWireCapture
from ftdxscan.cat import CatRadio
from ftdxscan.config import MAX_HZ, MIN_HZ, Config

from .decoder import DecoderSettings, FaxDecoder
from .image import ChartFull, Raster
from .synthetic import demo_image, synthetic_audio


def radio_lock_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    return base / "ftdx10-scanner" / "locks"


@dataclass(frozen=True)
class Snapshot:
    state: str = "DISCONNECTED"
    message: str = "Choose a station, then Receive. No radio connection is open."
    frequency_hz: int = 0
    confirmed: bool = False
    dbfs: float = -120
    restoration: str = ""


class Engine:
    """One cancellable worker owns all CAT, capture and decoder calls."""

    def __init__(
        self,
        config: Config | None = None,
        demo: bool = False,
        radio_factory: Callable[[], Any] | None = None,
        audio_factory: Callable[[], Any] | None = None,
    ):
        self.config = config or Config()
        self.config.validate()
        self.demo = demo
        self.radio_factory = radio_factory or (lambda: CatRadio(self.config, radio_lock_dir()))
        self.audio_factory = audio_factory or (lambda: PipeWireCapture(self.config))
        self.raster = Raster()
        self.settings = DecoderSettings()
        self.label = ""
        self._lock = threading.RLock()
        self._state = Snapshot()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._force = threading.Event()

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._state

    def _publish(self, **values: Any) -> None:
        with self._lock:
            self._state = replace(self._state, **values)

    def start(self, frequency_hz: int, settings: DecoderSettings, label: str) -> None:
        if self.active:
            raise RuntimeError("Stop the current receive session first")
        if not MIN_HZ <= frequency_hz <= MAX_HZ:
            raise ValueError("Dial frequency outside the receive range")
        # Construct before replacing the old image, so invalid settings cannot discard it.
        decoder = FaxDecoder(settings, sample_rate=self.config.sample_rate)
        self.settings, self.label = settings, label
        self.raster = Raster(settings.width)
        self._stop.clear()
        self._force.clear()
        self._publish(
            state="STARTING",
            message="Opening synthetic demo"
            if self.demo
            else "Checking exclusive CAT ownership and the radio USB audio source",
            frequency_hz=frequency_hz,
            confirmed=False,
            restoration="",
        )
        self._thread = threading.Thread(
            target=self._run, args=(frequency_hz, decoder), name="wxfax-receiver", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def force_start(self) -> None:
        if self.active:
            self._force.set()

    def _decode(self, decoder: FaxDecoder, samples: Any) -> None:
        if self._force.is_set():
            self._force.clear()
            decoder.force_start()
        rows = decoder.feed(samples)
        if rows:
            self.raster.append(rows)
        self._publish(
            state=decoder.state,
            dbfs=decoder.rms_dbfs,
            message=(
                "DEMO • synthetic test pattern • NOT WEATHER DATA • 8× speed"
                if self.demo
                else "Receiving continuously; Save PNG is available."
            ),
        )

    def _run(self, frequency_hz: int, decoder: FaxDecoder) -> None:
        radio = audio = None
        outcome, message, restoration = "STOPPED", "Stopped. Image retained.", ""
        try:
            if self.demo:
                frames = synthetic_audio(
                    demo_image(self.settings.width, 640),
                    self.settings,
                    sample_rate=self.config.sample_rate,
                    headers=True,
                )
                for samples in frames:
                    if self._stop.is_set():
                        break
                    self._decode(decoder, samples)
                    if decoder.finished:
                        break
                    self._stop.wait(len(samples) / self.config.sample_rate / 8)
                if not self._stop.is_set():
                    outcome, message = (
                        "COMPLETE",
                        "Demo complete — NOT WEATHER DATA. Save if wanted.",
                    )
            else:
                if self._stop.is_set():
                    return
                radio = self.radio_factory()
                radio.open()
                if self._stop.is_set():
                    return
                radio.tune(frequency_hz, "USB")
                if self._stop.is_set():
                    return
                audio = self.audio_factory()
                audio.start()
                epoch = audio.reset_epoch()
                settled = time.monotonic() + self.config.settle_seconds
                self._publish(confirmed=True)
                previous_end: float | None = None
                baseline_drops = audio.dropped
                next_check = 0.0
                while not self._stop.is_set():
                    if time.monotonic() >= next_check:
                        radio.assert_ownership()
                        next_check = time.monotonic() + 1
                    if self._stop.is_set():
                        break
                    frame = audio.read_frame(epoch, settled, timeout=2)
                    if self._stop.is_set():
                        break
                    if audio.dropped != baseline_drops:
                        raise AudioError(
                            "Audio frames were dropped; chart frozen, not silently stitched"
                        )
                    if previous_end is not None and frame.ended_at - previous_end > 0.6:
                        raise AudioError("Audio discontinuity; chart frozen")
                    previous_end = frame.ended_at
                    self._decode(decoder, frame.samples)
                    if decoder.finished:
                        outcome, message = (
                            "COMPLETE",
                            "Fax stop detected. Image retained; Save PNG if wanted.",
                        )
                        break
        except ChartFull as error:
            outcome, message = "IMAGE LIMIT", str(error)
        except Exception as error:
            outcome, message = "FAULT", f"{type(error).__name__}: {error}"
        finally:
            if audio is not None:
                try:
                    audio.stop()
                except Exception as error:
                    outcome, message = "FAULT", f"{message} Audio cleanup: {error}"
            if radio is not None:
                try:
                    restoration = (
                        radio.restore() if self.config.restore_on_exit else "Restoration disabled"
                    )
                except Exception as error:
                    restoration = f"Restoration failed safely: {error}"
                finally:
                    try:
                        radio.close()
                    except Exception as error:
                        restoration += f"; close error: {error}"
            self._publish(state=outcome, message=message, confirmed=False, restoration=restoration)
