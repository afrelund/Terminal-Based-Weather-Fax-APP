import numpy as np
import pytest
from test_decoder import apt_audio

from wxfax.decoder import DecoderSettings
from wxfax.scanning import (
    MAX_SAMPLES,
    ScanCandidate,
    SignalQuality,
    best_candidate,
    score_fax,
)
from wxfax.stations import STATIONS
from wxfax.synthetic import synthetic_audio


@pytest.mark.parametrize("kind", ["silence", "noise", "tone", "audio450", "nan"])
def test_rejects_nonfax_audio(kind):
    t = np.arange(48000 * 3) / 48000
    audio = {
        "silence": np.zeros(len(t)),
        "noise": np.random.default_rng(3).normal(0, 0.2, len(t)),
        "tone": 0.7 * np.cos(2 * np.pi * 1900 * t),
        "audio450": 0.7 * np.cos(2 * np.pi * 450 * t),
        "nan": np.full(len(t), np.nan),
    }[kind]
    assert not score_fax(audio, DecoderSettings()).usable


@pytest.mark.parametrize("shift", [800, 850])
@pytest.mark.parametrize("headers", [False, True])
def test_recognizes_fax_image_and_header(shift, headers):
    settings = DecoderSettings(shift_hz=shift, ioc=288)
    image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (6, 1))
    frames = synthetic_audio(image, settings, headers=headers)
    audio = np.concatenate([next(frames) for _ in range(30)])
    audio += np.random.default_rng(4).normal(0, 0.025, len(audio))
    assert score_fax(audio, settings).usable


def test_recognizes_detuned_start_but_skips_ending_transmission():
    for frequency in (300, 675):
        quality = score_fax(apt_audio(frequency, seconds=3, offset=150), DecoderSettings())
        assert quality.usable
    assert not score_fax(apt_audio(450, seconds=3, offset=150), DecoderSettings()).usable


def test_strength_ranks_only_usable_signals_and_quality_breaks_ties():
    candidates = [
        ScanCandidate(STATIONS[0], 255, SignalQuality(0, "Noise")),
        ScanCandidate(STATIONS[1], 80, SignalQuality(0.9, "Fax")),
        ScanCandidate(STATIONS[2], 100, SignalQuality(0.7, "Fax")),
        ScanCandidate(STATIONS[3], 100, SignalQuality(0.8, "Fax")),
    ]
    assert best_candidate(candidates) is candidates[3]
    assert best_candidate(candidates[:1]) is None
    assert best_candidate([]) is None


def test_audio_sample_is_bounded():
    for samples in (np.zeros(10), np.zeros(MAX_SAMPLES + 1), np.zeros((48000, 2))):
        with pytest.raises(ValueError):
            score_fax(samples, DecoderSettings())
