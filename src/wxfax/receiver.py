from __future__ import annotations

import time
from dataclasses import dataclass, replace
from threading import Event, Thread
from typing import Any

import numpy as np
from ftdxscan.audio import AudioError
from ftdxscan.config import MAX_HZ, MIN_HZ

from .decoder import DecoderSettings, FaxDecoder
from .engine import Engine
from .image import ChartFull, Raster
from .scanning import MAX_SAMPLES, ScanCandidate, ScanResult, best_candidate, score_fax
from .stations import STATIONS, Station
from .synthetic import demo_image, synthetic_audio


@dataclass(frozen=True)
class Selection:
    hz: int
    settings: DecoderSettings
    label: str
    auto: bool
    version: int


@dataclass(frozen=True)
class CompletedPage:
    version: int
    raster: Raster


@dataclass(frozen=True)
class ScanRequest:
    settings: DecoderSettings
    stations: tuple[Station, ...]
    origin: Selection | None


class Receiver(Engine):
    """Persistent CAT ownership; decoding OFF never restores or retunes."""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._selection: Selection | None = None
        self._version = 0
        self._decoding = False
        self._completed: CompletedPage | None = None
        self._scan_request: ScanRequest | None = None
        self._scan_cancel = Event()
        self._scan_result: ScanResult | None = None

    @property
    def scanning(self) -> bool:
        with self._lock:
            return self._scan_request is not None

    @property
    def scan_result(self) -> ScanResult | None:
        with self._lock:
            return self._scan_result

    def start_scan(
        self, settings: DecoderSettings, stations: tuple[Station, ...] | None = None
    ) -> None:
        choices = tuple(STATIONS) if stations is None else tuple(stations)
        if not choices or len(choices) > 100:
            raise ValueError("Scan requires 1–100 presets")
        for station in choices:
            if not MIN_HZ <= station.dial_hz <= MAX_HZ:
                raise ValueError("Preset USB frequency outside receive range")
            FaxDecoder(replace(settings, shift_hz=station.shift_hz, auto_sync=True))
        with self._lock:
            if self.scanning:
                raise RuntimeError("A preset scan is already running")
            if self.active and self._stop.is_set():
                raise RuntimeError("Wait for radio release to finish")
            if self.decoding or (self.active and self.auto_decode):
                raise RuntimeError("Turn Auto decode OFF before scanning; chart reception is protected.")
            origin = self._selection if self.active else None
            self._scan_result = None
            self._scan_cancel.clear()
            self._completed = None
            self._force.clear()
            self._scan_request = ScanRequest(settings, choices, origin)
            if not self.active:
                self._version += 1
                first = choices[0]
                self._selection = Selection(first.dial_hz, settings, first.name, False, self._version)
                self._stop.clear()
                self._thread = Thread(target=self._session, name="wx-terminal-radio", daemon=True)
                self._thread.start()

    def cancel_scan(self) -> None:
        with self._lock:
            self._scan_cancel.set()

    @property
    def completed_page(self) -> CompletedPage | None:
        with self._lock:
            return self._completed

    def stop(self) -> None:
        with self._lock:
            self._scan_cancel.set()
            self._completed = None
            super().stop()

    def resume_after_save(self, page: CompletedPage) -> bool:
        """Accept a save acknowledgement only for this exact completed page."""
        with self._lock:
            if self.scanning:
                return False
            previous = self._selection
            if (
                self._completed is not page
                or previous is None
                or previous.version != page.version
                or self.raster is not page.raster
                or not self.active
                or self._stop.is_set()
                or self._decoding
                or self._state.state != "COMPLETE"
            ):
                return False
            self._completed = None
            self._version += 1
            self._force.clear()
            self._selection = Selection(
                previous.hz,
                replace(previous.settings, auto_sync=True),
                previous.label,
                True,
                self._version,
            )
            self._publish(state="REARMING", message="Chart saved; waiting for the next fax header.")
            return True

    @property
    def auto_decode(self) -> bool:
        with self._lock:
            return bool(self._selection and self._selection.auto)

    @property
    def decoding(self) -> bool:
        with self._lock:
            return self._decoding

    def select_frequency(
        self, hz: int, settings: DecoderSettings, label: str, auto_decode: bool = False
    ) -> None:
        if not MIN_HZ <= hz <= MAX_HZ:
            raise ValueError("USB dial frequency outside the receive range")
        FaxDecoder(settings)  # Validate before changing any pending request.
        with self._lock:
            if self.scanning:
                raise RuntimeError("Cancel the preset scan before changing frequency")
            if self.active and self._stop.is_set():
                raise RuntimeError("Wait for radio release to finish")
            self._version += 1
            self._completed = None
            self._force.clear()
            self._selection = Selection(hz, settings, label, auto_decode, self._version)
            if not self.active:
                self._stop.clear()
                self._thread = Thread(target=self._session, name="wx-terminal-radio", daemon=True)
                self._thread.start()

    def set_auto_decode(self, enabled: bool, settings: DecoderSettings | None = None) -> None:
        if settings is not None:
            FaxDecoder(settings)
        with self._lock:
            if self.scanning:
                raise RuntimeError("Cancel the preset scan before starting decoding")
            previous = self._selection
            if previous is None or not self.active or self._stop.is_set():
                raise ValueError("Choose a frequency first")
            self._completed = None
            if previous.auto == enabled and settings in (None, previous.settings):
                return
            self._version += 1
            self._force.clear()
            self._selection = Selection(
                previous.hz, settings or previous.settings, previous.label, enabled, self._version
            )

    def manual_start(self, settings: DecoderSettings | None = None) -> None:
        """Request worker-side header bypass on the selected frequency without retuning."""
        with self._lock:
            if self.scanning:
                raise RuntimeError("Cancel the preset scan before starting decoding")
            if self._selection is None or not self.active or self._stop.is_set():
                raise ValueError("Choose a frequency first")
            if not self._selection.auto:
                self.set_auto_decode(True, settings)
            self._force.set()
            self._publish(
                state="MANUAL START",
                message="Skipping fax header; use Align for a mid-chart start.",
            )

    def _desired(self) -> Selection:
        with self._lock:
            assert self._selection is not None
            return self._selection

    def _current(self, version: int) -> bool:
        return not self._stop.is_set() and self._desired().version == version

    def _finish_decode(self, version: int, message: str) -> None:
        with self._lock:
            if self._selection and self._selection.version == version:
                old = self._selection
                self._selection = Selection(old.hz, old.settings, old.label, False, old.version)
                self._completed = CompletedPage(old.version, self.raster)
                self._publish(state="COMPLETE", message=message)

    def _scan_cancelled(self) -> bool:
        return self._scan_cancel.is_set() or self._stop.is_set()

    def _measure_candidate(
        self, radio: Any, station: Station, settings: DecoderSettings, number: int
    ) -> ScanCandidate | None:
        settings = replace(settings, shift_hz=station.shift_hz, auto_sync=True)
        if self.demo:
            if self._scan_cancel.wait(0.05) or self._stop.is_set():
                return None
            if number % 3 == 0:
                samples = np.random.default_rng(number).normal(0, 0.2, MAX_SAMPLES)
                meter = 230.0
            else:
                image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (6, 1))
                stream = synthetic_audio(image, settings, headers=False)
                samples = np.concatenate([next(stream) for _ in range(30)])
                meter = float(70 + number % 100)
            return ScanCandidate(station, meter, score_fax(samples, settings))
        if self._scan_cancel.wait(self.config.settle_seconds) or self._stop.is_set():
            return None
        audio = self.audio_factory()
        try:
            audio.start()
            epoch = audio.reset_epoch()
            not_before = time.monotonic()
            drops = audio.dropped
            previous_end = None
            blocks = []
            meters = []
            for tick in range(30):
                if self._scan_cancelled():
                    return None
                if tick % 10 == 0:
                    radio.assert_ownership()
                    meters.append(radio.meter())
                frame = audio.read_frame(epoch, not_before, timeout=2)
                if self._scan_cancelled():
                    return None
                if audio.dropped != drops:
                    raise AudioError("Dropped USB audio during preset scan")
                if previous_end is not None and frame.ended_at - previous_end > 0.6:
                    raise AudioError("Audio discontinuity during preset scan")
                previous_end = frame.ended_at
                values = np.asarray(frame.samples)
                if values.ndim != 1 or len(values) != 4800:
                    raise AudioError("Unexpected scan audio frame size")
                blocks.append(values.copy())
            radio.assert_ownership()
            return ScanCandidate(
                station, float(np.median(meters)), score_fax(np.concatenate(blocks), settings)
            )
        finally:
            audio.stop()

    def _perform_scan(self, radio: Any, request: ScanRequest, tuned_hz: int) -> int:
        candidates: list[ScanCandidate] = []
        for number, station in enumerate(request.stations):
            if self._scan_cancelled():
                break
            self._publish(
                state="SCANNING",
                confirmed=False,
                message=f"Scanning {number + 1}/{len(request.stations)}: {station.label}",
            )
            if radio is not None:
                radio.tune(station.dial_hz, "USB")
            tuned_hz = station.dial_hz
            if self._scan_cancelled():
                break
            self._publish(frequency_hz=tuned_hz, confirmed=not self.demo)
            candidate = self._measure_candidate(radio, station, request.settings, number)
            if candidate is not None:
                candidates.append(candidate)
        cancelled = self._scan_cancelled()
        winner = None if cancelled else best_candidate(candidates)
        if self._stop.is_set():
            return tuned_hz
        with self._lock:
            if self._scan_cancelled():
                winner, cancelled = None, True
            if winner is not None:
                station = winner.station
                if radio is not None:
                    radio.tune(station.dial_hz, "USB")
                tuned_hz = station.dial_hz
                self._version += 1
                self._selection = Selection(
                    tuned_hz,
                    replace(request.settings, shift_hz=station.shift_hz, auto_sync=True),
                    f"{station.name} / USB {tuned_hz / 1000:.3f} kHz",
                    False,
                    self._version,
                )
            elif request.origin is not None:
                if radio is not None:
                    radio.tune(request.origin.hz, "USB")
                tuned_hz = request.origin.hz
                self._publish(
                    state="TUNED",
                    frequency_hz=tuned_hz,
                    confirmed=not self.demo,
                    message="Scan cancelled; original frequency retained."
                    if cancelled
                    else "No usable fax signal found; original frequency retained.",
                )
            else:
                self._stop.set()
            self._scan_result = ScanResult(tuple(candidates), winner, cancelled)
            self._scan_request = None
        return tuned_hz

    def _session(self) -> None:
        radio = audio = None
        applied: Selection | None = None
        decoder: FaxDecoder | None = None
        frames = None
        epoch, drops, settled, previous_end = 0, 0, 0.0, None
        next_check = 0.0
        tuned_hz = 0
        outcome, message, restoration = "DISCONNECTED", "Radio released; image retained.", ""
        try:
            self._publish(state="CONNECTING", confirmed=False, restoration="")
            if self._stop.is_set():
                return
            if not self.demo:
                radio = self.radio_factory()
                radio.open()
            while not self._stop.is_set():
                with self._lock:
                    scan = self._scan_request
                if scan is not None:
                    tuned_hz = self._perform_scan(radio, scan, tuned_hz)
                    continue
                desired = self._desired()
                changed = applied is None or desired.version != applied.version
                if changed:
                    if audio is not None:
                        audio.stop()
                        audio = None
                    with self._lock:
                        self._decoding = False
                    if not self._current(desired.version):
                        continue
                    new_station = applied is None or (
                        desired.hz,
                        desired.settings,
                        desired.label,
                    ) != (applied.hz, applied.settings, applied.label)
                    if desired.hz != tuned_hz:
                        self._publish(
                            state="TUNING",
                            confirmed=False,
                            message="Applying selected USB frequency",
                        )
                        if radio is not None:
                            radio.tune(desired.hz, "USB")
                        tuned_hz = desired.hz
                        if not self._current(desired.version):
                            continue
                    if new_station or desired.auto:
                        self.raster = Raster(desired.settings.width)
                        self.settings, self.label = desired.settings, desired.label
                    applied = desired
                    decoder = None
                    if desired.auto:
                        decoder = FaxDecoder(desired.settings)
                        if self.demo:
                            frames = iter(
                                synthetic_audio(
                                    demo_image(desired.settings.width, 640), desired.settings
                                )
                            )
                        else:
                            audio = self.audio_factory()
                            audio.start()
                            epoch = audio.reset_epoch()
                            drops = audio.dropped
                            settled = time.monotonic() + self.config.settle_seconds
                            previous_end = None
                        with self._lock:
                            self._decoding = True
                    self._publish(
                        state="WAITING" if desired.auto else "TUNED",
                        frequency_hz=desired.hz,
                        confirmed=not self.demo,
                        message="Waiting for fax start/phasing"
                        if desired.auto
                        else "Auto decode OFF — frequency held; image retained.",
                    )
                if radio is not None and time.monotonic() >= next_check:
                    radio.assert_ownership()
                    next_check = time.monotonic() + 1
                if not self._current(desired.version):
                    continue
                if not desired.auto or decoder is None:
                    self._stop.wait(0.05)
                    continue
                if self.demo:
                    assert frames is not None
                    samples = next(frames, None)
                    if samples is None:
                        self._finish_decode(
                            desired.version, "Demo complete. Chart retained for saving."
                        )
                        with self._lock:
                            self._decoding = False
                        decoder = None
                        continue
                    self._stop.wait(len(samples) / self.config.sample_rate / 8)
                else:
                    assert audio is not None
                    frame = audio.read_frame(epoch, settled, timeout=2)
                    if audio.dropped != drops:
                        raise AudioError("Dropped USB audio; chart frozen")
                    if previous_end is not None and frame.ended_at - previous_end > 0.6:
                        raise AudioError("Audio discontinuity; chart frozen")
                    previous_end = frame.ended_at
                    samples = frame.samples
                with self._lock:
                    if not self._current(desired.version):
                        continue
                    self._decode(decoder, samples)
                if decoder.finished:
                    if audio is not None:
                        audio.stop()
                        audio = None
                    with self._lock:
                        self._decoding = False
                    self._finish_decode(
                        desired.version,
                        f"{decoder.completion_reason}. Chart retained for saving.",
                    )
        except ChartFull as error:
            outcome, message = "IMAGE LIMIT", str(error)
        except Exception as error:
            outcome, message = "FAULT", f"{type(error).__name__}: {error}"
        finally:
            try:
                if audio is not None:
                    audio.stop()
            except Exception as error:
                outcome, message = "FAULT", f"Audio cleanup: {error}"
            finally:
                if radio is not None:
                    try:
                        restoration = (
                            radio.restore()
                            if self.config.restore_on_exit
                            else "Restoration disabled"
                        )
                    except Exception as error:
                        restoration = f"Restoration skipped/failed safely: {error}"
                    finally:
                        try:
                            radio.close()
                        except Exception as error:
                            restoration += f"; close error: {error}"
                with self._lock:
                    self._scan_request = None
                    self._decoding = False
                    if self._selection:
                        old = self._selection
                        self._selection = Selection(
                            old.hz, old.settings, old.label, False, old.version
                        )
                    self._completed = None
                    self._publish(
                        state=outcome, message=message, confirmed=False, restoration=restoration
                    )
