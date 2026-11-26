"""Bounded, device-independent heuristics for finding fax-like HF audio."""

from dataclasses import dataclass, replace

import numpy as np
from scipy import signal  # type: ignore[import-untyped]

from .decoder import DecoderSettings, FaxDecoder
from .stations import Station

SAMPLE_RATE = 48000
SAMPLE_SECONDS = 3.0
MAX_SAMPLES = round(SAMPLE_RATE * SAMPLE_SECONDS)


@dataclass(frozen=True)
class SignalQuality:
    score: float
    description: str

    @property
    def usable(self) -> bool:
        return self.score > 0


@dataclass(frozen=True)
class ScanCandidate:
    station: Station
    meter: float
    quality: SignalQuality


@dataclass(frozen=True)
class ScanResult:
    candidates: tuple[ScanCandidate, ...]
    winner: ScanCandidate | None
    cancelled: bool = False


def best_candidate(candidates: list[ScanCandidate]) -> ScanCandidate | None:
    usable = [candidate for candidate in candidates if candidate.quality.usable]
    return max(usable, key=lambda item: (item.meter, item.quality.score), default=None)


def score_fax(samples, settings: DecoderSettings) -> SignalQuality:
    """Recognize plausible FM fax audio, not station identity or chart accuracy.

    A blank chart/idle carrier may be missed. Other narrow-band FM/FSK signals
    can resemble fax; this is deliberately not presented as positive identification.
    """
    values = np.asarray(samples, dtype=np.float64)
    if values.ndim != 1 or not SAMPLE_RATE // 2 <= len(values) <= MAX_SAMPLES:
        raise ValueError("Scan audio must be 0.5–3 seconds of mono 48000 Hz samples")
    if not np.isfinite(values).all():
        return SignalQuality(0, "Invalid audio")
    rms = np.sqrt(np.mean(values * values))
    if rms < 10 ** (-55 / 20):
        return SignalQuality(0, "Silence / signal too weak")
    frequencies, power = signal.welch(values, fs=SAMPLE_RATE, nperseg=4096)
    total = power[(frequencies >= 300) & (frequencies <= 5000)].sum()
    band = power[(frequencies >= 1250) & (frequencies <= 2550)].sum()
    fraction = float(band / max(total, 1e-20))
    if fraction < 0.70:
        return SignalQuality(0, "Broadband noise / out-of-band audio")

    decoder = FaxDecoder(replace(settings, auto_sync=True))
    decoder.feed(values)
    if decoder.apt_signal == 450:
        return SignalQuality(0, "Fax stop / transmission ending")
    header = decoder.state in {"phasing", "receiving"}
    if header:
        return SignalQuality(min(1.0, 0.8 + 0.2 * fraction), "Fax header / phasing")

    # Recover instantaneous FM frequency without clipping noise into plausible
    # black/white levels. Discard filter/Hilbert edge transients.
    sos = signal.butter(4, (1100, 2700), btype="bandpass", fs=SAMPLE_RATE, output="sos")
    analytic = signal.hilbert(signal.sosfilt(sos, values))
    fm = np.angle(analytic[1:] * analytic[:-1].conjugate()) * SAMPLE_RATE / (2 * np.pi)
    fm = fm[2400:-2400]
    smooth = signal.savgol_filter(fm, 49, 2)
    in_range = float(np.mean((smooth >= 1300) & (smooth <= 2500)))
    jitter = float(np.median(abs(fm - smooth)))
    spread = float(np.percentile(smooth, 99) - np.percentile(smooth, 1))
    if in_range < 0.90 or jitter > 70:
        return SignalQuality(0, "Unstable / noise-like modulation")
    if spread < 100:
        return SignalQuality(0, "Steady tone / blank carrier")

    score = min(1.0, 0.55 * fraction + 0.25 * in_range)
    return SignalQuality(score, "Fax-like FM modulation")
