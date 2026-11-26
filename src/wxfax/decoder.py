"""Device-independent streaming FM weatherfax demodulation.

Input is mono floating point audio, nominally in [-1, 1]. Acquisition is
deliberately conservative: APT is *FM keying*, not a 300/450 Hz audio tone.
All working buffers are bounded by three scan lines or one DSP tick.
"""

import math
from collections import deque
from dataclasses import dataclass

import numpy as np
from scipy import signal  # type: ignore[import-untyped]


@dataclass(frozen=True)
class DecoderSettings:
    lpm: int = 120
    ioc: int = 576
    shift_hz: float = 800.0
    auto_sync: bool = True

    def __post_init__(self):
        if self.lpm not in (60, 90, 120):
            raise ValueError("lpm must be 60, 90, or 120")
        if self.ioc not in (288, 576):
            raise ValueError("ioc must be 288 or 576")
        if not math.isfinite(self.shift_hz) or not 100 <= self.shift_hz <= 1200:
            raise ValueError("shift_hz must be between 100 and 1200")

    @property
    def width(self) -> int:
        return math.floor(math.pi * self.ioc)


class FaxDecoder:
    """A single-page decoder; a detected stop permanently finishes the page."""

    def __init__(self, settings: DecoderSettings, sample_rate: int = 48000):
        if sample_rate != 48000:
            raise ValueError("the streaming decoder requires 48000 Hz audio")
        self.settings = settings
        self.sample_rate = sample_rate
        self.state = "waiting" if settings.auto_sync else "receiving"
        self.finished = False
        self.completion_reason = ""
        self.rms_dbfs = -120.0
        self.line_count = 0
        self._rate = sample_rate // 4
        self._tick = sample_rate // 10
        self._period = round(self._rate * 60 / settings.lpm)
        self._sos = signal.butter(6, 1050, fs=sample_rate, output="sos")
        self._zi = np.zeros((len(self._sos), 2), dtype=np.complex128)
        self._previous = 0j
        self._input = np.empty(0, dtype=np.float64)
        self._history = np.empty(0, dtype=np.float64)
        self._line = np.empty(0, dtype=np.float64)
        self._total = 0
        self._locked = not settings.auto_sync
        self._apt_votes: deque[int | None] = deque(maxlen=10)
        self._silent_ticks = 0
        self._image_ticks = 0
        self._apt_history = np.empty(0, dtype=np.float64)
        self._oscillator = np.exp(-2j * np.pi * 1900 * np.arange(self._tick) / sample_rate)
        # 1900 Hz completes an integer number of cycles per 0.1 s tick.
        self._window = np.hanning(self._rate // 5)

    @property
    def apt_signal(self) -> int | None:
        """Nominal FM-keying rate backed by at least 0.8 s of recent evidence."""
        if self._apt_votes:
            latest = self._apt_votes[-1]
            if latest is not None and self._apt_votes.count(latest) >= 8:
                return latest
        return None

    def force_start(self) -> None:
        """Start at the next unprocessed sample; never reopen a finished page.

        The first row includes any partial DSP tick already buffered (less than
        100 ms of audio preceding this call). This preserves filter and carrier
        continuity; manual horizontal alignment is intentionally approximate.
        """
        if self.finished:
            return
        self._locked = True
        self._line = np.empty(0, dtype=np.float64)
        self.state = "receiving"

    def feed(self, samples) -> list[np.ndarray]:
        """Consume arbitrarily sized mono frames and return completed scan lines."""
        if self.finished:
            return []
        values = np.asarray(samples)
        if values.ndim != 1:
            raise ValueError("audio must be a one-dimensional mono array")
        lines = []
        # Slice before conversion: even a huge caller frame cannot create a huge
        # internal copy, and non-finite source samples cannot poison filter state.
        for offset in range(0, len(values), self._tick):
            block = np.asarray(values[offset : offset + self._tick], dtype=np.float64)
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
            self._input = np.concatenate((self._input, block))
            while len(self._input) >= self._tick:
                tick = self._input[: self._tick]
                self._input = self._input[self._tick :].copy()
                lines.extend(self._process(tick))
                if self.finished:
                    self._input = np.empty(0, dtype=np.float64)
                    return lines
        return lines

    def _process(self, audio):
        rms = np.sqrt(np.mean(audio * audio))
        self.rms_dbfs = float(20 * np.log10(max(rms, 1e-6)))
        iq, self._zi = signal.sosfilt(self._sos, audio * self._oscillator, zi=self._zi)
        iq = iq[::4]
        previous = np.concatenate(([self._previous], iq[:-1]))
        frequency = np.angle(iq * previous.conjugate()) * self._rate / (2 * np.pi)
        self._previous = iq[-1]
        gray = frequency / self.settings.shift_hz + 0.5
        # Do not clip before APT tests: out-of-band noise must not look like
        # plausible black/white keying merely because its excursions are clipped.
        self._total += len(gray)
        self._history = np.concatenate((self._history, gray))[-3 * self._period :]
        self._apt_history = np.concatenate((self._apt_history, gray))[-len(self._window) :]
        apt = self._apt_frequency()
        # Require 0.8 s of evidence within 1 s, rather than restarting the
        # entire detector after a single faded/corrupted analysis window.
        self._apt_votes.append(apt)
        start = apt in (300, 675) and sum(v in (300, 675) for v in self._apt_votes) >= 8
        stop = apt == 450 and self._apt_votes.count(450) >= 8
        self._silent_ticks = self._silent_ticks + 1 if self.rms_dbfs < -55 else 0
        if self.state == "receiving" and apt is None and self.rms_dbfs >= -45:
            self._image_ticks += 1
        reason = ""
        if stop and self.state != "waiting":
            reason = "Fax stop detected"
        elif self.state == "receiving" and self.line_count:
            # Manual start may occur during the initial APT sequence. Only
            # treat a start as a new page after at least two seconds of data.
            if start and self._image_ticks >= 20:
                reason = "New fax header detected"
            elif self._silent_ticks >= 50:
                reason = "Audio silent for 5 seconds"
        if reason:
            self.finished = True
            self.completion_reason = reason
            self.state = "finished"
            return []
        if start and self.state == "waiting":
            self.state = "phasing"
        if not self._locked:
            phase = self._find_phase()
            if phase is not None:
                self._locked = True
                self.state = "phasing"
                # phase is the latest end of the narrow synchronization pulse.
                remaining = (len(self._history) - phase) % self._period
                self._line = (
                    self._history[-remaining:].copy()
                    if remaining
                    else np.empty(0, dtype=np.float64)
                )
            return []
        self._line = np.concatenate((self._line, gray))
        result = []
        while len(self._line) >= self._period:
            row = self._line[: self._period]
            self._line = self._line[self._period :].copy()
            if self.state == "phasing" and not self._is_phase_row(row):
                self.state = "receiving"
            # Integrate over output pixel footprints, rather than point-sampling
            # narrow pixels or ringing at hard black/white transitions.
            source = np.arange(self._period + 1)
            integral = np.concatenate(([0.0], np.cumsum(np.clip(row, 0, 1))))
            edges = np.linspace(0, self._period, self.settings.width + 1)
            pixels = np.diff(np.interp(edges, source, integral))
            pixels *= self.settings.width / self._period
            result.append(np.rint(np.clip(pixels, 0, 1) * 255).astype(np.uint8))
            self.line_count += 1
        return result

    def _apt_frequency(self):
        if len(self._apt_history) != len(self._window) or self.rms_dbfs < -45:
            return None
        values = self._apt_history
        # Carrier detuning shifts the demodulated DC level, not the keying
        # frequency. Permit +/- 200 Hz while retaining amplitude/noise gates.
        if not (0.15 < np.mean(values) < 0.85):
            return None
        if not (0.15 < np.std(values) < 0.7):
            return None
        spectrum = abs(np.fft.rfft((values - np.mean(values)) * self._window)) ** 2
        total = spectrum[1:].sum()
        if total <= 1e-12:
            return None
        for frequency in (300, 675, 450):
            center = round(frequency * len(values) / self._rate)
            # APT rates are nominal; include +/- 3% plus Hann-window leakage.
            radius = math.ceil(0.03 * frequency * len(values) / self._rate) + 1
            if spectrum[center - radius : center + radius + 1].sum() / total > 0.65:
                return frequency
        return None

    @staticmethod
    def _is_phase_row(row):
        low = np.mean(row < 0.2)
        high = np.mean(row > 0.8)
        return max(low, high) > 0.89 and 0.025 < min(low, high) < 0.085

    def _find_phase(self):
        n = self._period
        if len(self._history) < 3 * n or self.rms_dbfs < -45:
            return None
        rows = self._history.reshape(3, n)
        if not all(self._is_phase_row(row) for row in rows):
            return None
        # Fold three periods and require that the short pulse is stable in all
        # three, not merely that each period happens to have a similar histogram.
        folded = rows.mean(axis=0)
        inverted = np.mean(folded) > 0.5
        pulse = folded < 0.25 if inverted else folded > 0.75
        duty = np.mean(pulse)
        if not 0.025 < duty < 0.085:
            return None
        ends = np.flatnonzero(pulse & ~np.roll(pulse, -1))
        if len(ends) != 1:
            return None
        agreement = np.mean(((rows < 0.25) if inverted else (rows > 0.75)) == pulse)
        return int(ends[0] + 1) if agreement > 0.985 else None
