import numpy as np
import pytest

from wxfax.decoder import DecoderSettings, FaxDecoder
from wxfax.synthetic import synthetic_audio


def decode(audio, settings, chunk=4800):
    decoder = FaxDecoder(settings)
    lines = []
    for pos in range(0, len(audio), chunk):
        lines.extend(decoder.feed(audio[pos : pos + chunk]))
    return decoder, np.asarray(lines)


@pytest.mark.parametrize("lpm", [60, 90, 120])
@pytest.mark.parametrize("ioc,shift", [(288, 800), (576, 850)])
def test_manual_grayscale(lpm, ioc, shift):
    settings = DecoderSettings(lpm=lpm, ioc=ioc, shift_hz=shift, auto_sync=False)
    image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (4, 1))
    audio = np.concatenate(list(synthetic_audio(image, settings, headers=False)))
    decoder, lines = decode(audio, settings)
    assert len(lines) == len(image)
    assert np.mean(abs(lines[1:].astype(float) - image[1:])) < 1.5
    assert decoder.state == "receiving"
    assert decoder.line_count == len(image)
    assert -8 < decoder.rms_dbfs < -3


def test_chunk_boundaries_are_exactly_independent():
    settings = DecoderSettings(auto_sync=False, ioc=288)
    image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (3, 1))
    audio = np.concatenate(list(synthetic_audio(image, settings, headers=False)))
    _, expected = decode(audio, settings)
    for chunk in (1, 127, 4811, len(audio)):
        _, actual = decode(audio, settings, chunk)
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("lpm", [60, 90, 120])
def test_automatic_headers_preserve_image_and_stop(lpm):
    settings = DecoderSettings(lpm=lpm, ioc=288)
    image = np.full((5, settings.width), 127, dtype=np.uint8)
    audio = np.concatenate(list(synthetic_audio(image, settings)))
    decoder, lines = decode(audio, settings, 1973)
    assert decoder.finished
    assert decoder.state == "finished"
    # All real image rows remain, although trailing stop and phasing rows exist.
    gray_rows = np.mean(abs(lines.astype(float) - 127), axis=1) < 2
    assert np.count_nonzero(gray_rows) >= 5
    count = decoder.line_count
    decoder.force_start()
    assert decoder.feed(audio) == []
    assert decoder.line_count == count


@pytest.mark.parametrize("source", ["silence", "noise", "tone300", "tone450"])
def test_no_false_lock(source):
    rate = 48000
    if source == "silence":
        audio = np.zeros(rate * 5)
    elif source == "noise":
        audio = np.random.default_rng(12).normal(0, 0.2, rate * 5)
    else:
        hz = int(source[4:])
        audio = 0.7 * np.cos(2 * np.pi * hz * np.arange(rate * 5) / rate)
    decoder, lines = decode(audio, DecoderSettings())
    assert decoder.state == "waiting"
    assert len(lines) == 0
    assert not decoder.finished
    assert len(decoder._history) <= 3 * decoder._period
    assert len(decoder._input) < 4800


def apt_audio(frequency, seconds=2, offset=0, inverted=False):
    t = np.arange(round(48000 * seconds))
    level = ((t * (2 * frequency) // 48000) % 2 == 0).astype(float)
    if inverted:
        level = 1 - level
    phase = np.cumsum(2 * np.pi * (1500 + offset + 800 * level) / 48000)
    return 0.7 * np.cos(phase)


@pytest.mark.parametrize("frequency", [440, 450, 460])
@pytest.mark.parametrize("offset", [-200, 0, 200])
def test_stop_tolerates_carrier_and_keying_offsets(frequency, offset):
    audio = apt_audio(frequency, offset=offset)
    audio += np.random.default_rng(15).normal(0, 0.05, len(audio))
    decoder, _ = decode(audio, DecoderSettings(auto_sync=False))
    assert decoder.finished


def test_stop_tolerates_brief_dropouts():
    audio = apt_audio(450, seconds=3)
    # One lost 100 ms tick each second also disrupts the next spectral window.
    for second in range(3):
        audio[second * 48000 + 24000 : second * 48000 + 28800] = 0
    decoder, _ = decode(audio, DecoderSettings(auto_sync=False))
    assert decoder.finished


def test_manual_start_during_initial_header_does_not_finish_page():
    decoder = FaxDecoder(DecoderSettings(auto_sync=False))
    decoder.feed(apt_audio(300, seconds=3))
    assert not decoder.finished


@pytest.mark.parametrize("frequency", [300, 675])
def test_new_start_finishes_existing_page_if_stop_was_missed(frequency):
    settings = DecoderSettings(auto_sync=False, ioc=288)
    decoder = FaxDecoder(settings)
    image = np.full((4, settings.width), 127, np.uint8)
    for frame in synthetic_audio(image, settings, headers=False):
        decoder.feed(frame)
    assert decoder.line_count >= 4
    decoder.feed(apt_audio(frequency))
    assert decoder.finished
    assert decoder.completion_reason == "New fax header detected"


def test_sustained_silence_finishes_page_but_brief_fade_does_not():
    settings = DecoderSettings(auto_sync=False, ioc=288)
    decoder = FaxDecoder(settings)
    for frame in synthetic_audio(np.full((4, settings.width), 127, np.uint8), settings, headers=False):
        decoder.feed(frame)
    decoder.feed(np.zeros(48000 * 2))
    assert not decoder.finished
    for frame in synthetic_audio(np.full((2, settings.width), 127, np.uint8), settings, headers=False):
        decoder.feed(frame)
    decoder.feed(np.zeros(48000 * 6))
    assert decoder.finished
    assert decoder.completion_reason == "Audio silent for 5 seconds"


def test_silence_while_waiting_does_not_complete_empty_page():
    decoder, lines = decode(np.zeros(48000 * 7), DecoderSettings())
    assert not decoder.finished
    assert len(lines) == 0


def test_steady_carrier_does_not_finish_page():
    audio = 0.7 * np.cos(2 * np.pi * 1900 * np.arange(48000 * 7) / 48000)
    decoder, _ = decode(audio, DecoderSettings(auto_sync=False))
    assert not decoder.finished


@pytest.mark.parametrize("lpm", [60, 90, 120])
def test_skewed_tick_boundary_with_stronger_noise(lpm):
    settings = DecoderSettings(lpm=lpm, ioc=288)
    image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (4, 1))
    transmitted = np.concatenate(list(synthetic_audio(image, settings)))
    audio = np.concatenate((np.zeros(6571), transmitted))
    # About 14 dB signal/noise, and acquisition does not begin on a DSP tick.
    audio += np.random.default_rng(41).normal(0, 0.1, len(audio))
    decoder, lines = decode(audio, settings, 337)
    assert decoder.finished
    error = np.mean(abs(lines.astype(float) - image[0]), axis=1)
    assert np.count_nonzero(error < 5) >= 4


def test_force_start_retains_partial_tick_with_continuous_dsp():
    settings = DecoderSettings(ioc=288, auto_sync=False)
    image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (2, 1))
    audio = np.concatenate(list(synthetic_audio(image, settings, headers=False)))
    _, expected = decode(audio, settings)
    manual = FaxDecoder(DecoderSettings(ioc=288))
    assert manual.feed(audio[:1234]) == []
    manual.force_start()
    actual = manual.feed(audio[1234:])
    np.testing.assert_array_equal(actual, expected)


def test_force_start_and_validation():
    decoder = FaxDecoder(DecoderSettings())
    decoder.force_start()
    assert decoder.state == "receiving"
    assert len(decoder.feed(np.zeros(24000))) == 1
    with pytest.raises(ValueError):
        decoder.feed(np.zeros((20, 2)))
    with pytest.raises(ValueError):
        DecoderSettings(lpm=100)
    with pytest.raises(ValueError):
        FaxDecoder(DecoderSettings(), sample_rate=44100)
    assert DecoderSettings().width == 1809


@pytest.mark.parametrize("frequency", [300, 675])
def test_start_is_fm_keying(frequency):
    settings = DecoderSettings()
    t = np.arange(48000 * 2)
    level = ((t * (2 * frequency) // 48000) % 2 == 0).astype(float)
    phase = np.cumsum(2 * np.pi * (1500 + 800 * level) / 48000)
    decoder, _ = decode(0.7 * np.cos(phase), settings)
    assert decoder.state == "phasing"


@pytest.mark.parametrize("inverted", [False, True])
def test_phasing_only_acquisition_both_polarities(inverted):
    settings = DecoderSettings(ioc=288)
    row = np.zeros(24000)
    row[22800:] = 1
    if inverted:
        row = 1 - row
    level = np.concatenate([np.tile(row, 6), np.full(48000, 0.5)])
    phase = np.cumsum(2 * np.pi * (1500 + 800 * level) / 48000)
    decoder, lines = decode(0.7 * np.cos(phase), settings)
    assert decoder.state == "receiving"
    assert np.any(np.mean(abs(lines.astype(float) - 127.5), axis=1) < 2)


def test_noisy_automatic_ramp_and_chunk_independence():
    settings = DecoderSettings(ioc=288, shift_hz=850)
    image = np.tile(np.linspace(0, 255, settings.width, dtype=np.uint8), (4, 1))
    audio = np.concatenate(list(synthetic_audio(image, settings)))
    audio = audio + np.random.default_rng(31).normal(0, 0.025, len(audio))
    first, lines = decode(audio, settings)
    second, split_lines = decode(audio, settings, 719)
    np.testing.assert_array_equal(lines, split_lines)
    assert first.finished and second.finished
    error = np.mean(abs(lines.astype(float) - image[0]), axis=1)
    assert np.count_nonzero(error < 3) >= 4
    assert len(first._line) < first._period
    assert len(first._history) <= 3 * first._period
    assert len(first._apt_history) <= first._rate // 5


def test_unstable_phasing_does_not_lock():
    # Similar duty cycle is insufficient: synchronization pulses must recur
    # at the same phase over multiple complete line periods.
    settings = DecoderSettings()
    rows = []
    for offset in (0, 4000, 11000, 7000, 15000, 2000):
        row = np.zeros(24000)
        row[offset : offset + 1200] = 1
        rows.append(row)
    level = np.concatenate(rows)
    phase = np.cumsum(2 * np.pi * (1500 + 800 * level) / 48000)
    decoder, lines = decode(0.7 * np.cos(phase), settings)
    assert decoder.state == "waiting"
    assert len(lines) == 0
