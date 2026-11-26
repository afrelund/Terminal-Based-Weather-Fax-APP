"""Synthetic image-only tests: these do not exercise a receiver or live app."""

from dataclasses import FrozenInstanceError

import numpy as np
import pytest
from numpy.typing import NDArray

from wxfax.slant import estimate_slant


def frame(
    indices: NDArray[np.int64],
    width: int = 904,
    drift: float = 120,
    start: int = 150,
    *,
    inverted: bool = False,
    noise: float = 0,
    shifts: NDArray[np.float64] | None = None,
    stripe_count: int = 1,
    gutter: bool = False,
) -> NDArray[np.uint8]:
    rng = np.random.default_rng(104)
    result = np.empty((len(indices), width), dtype=np.uint8)
    if shifts is None:
        shifts = (indices - (indices[0] if len(indices) else 0)).astype(float) * drift / 1000
    for number, shift in enumerate(shifts):
        row = rng.normal(165, 3, width)
        for stripe in range(stripe_count):
            first = (start + stripe * (width // 2) + round(float(shift))) % width
            length = round(width * (0.12 if gutter else 0.05))
            row[(first + np.arange(length)) % width] = 255 if gutter else 0
        if noise:
            row += rng.normal(0, noise, width)
        quantized = np.clip(row, 0, 255).astype(np.uint8)
        result[number] = 255 - quantized if inverted else quantized
    return result


@pytest.mark.parametrize("width", [904, 1809])
@pytest.mark.parametrize("drift", [-180.0, 0.0, 135.0])
@pytest.mark.parametrize("stride", [1, 2, 4])
def test_signed_absolute_drift(width, drift, stride):
    indices = np.arange(256, dtype=np.int64) * stride + 87001
    pixels = frame(indices, width, drift)
    original = pixels.copy()
    result = estimate_slant(pixels, indices)
    assert result.correction == pytest.approx(-drift, abs=5 / stride)
    assert result.rows == 256
    assert result.span == 255 * stride + 1
    assert result.method == "sync-like band"
    assert result.correction == round(result.correction, 1)
    assert estimate_slant(pixels, indices) == result
    np.testing.assert_array_equal(pixels, original)
    with pytest.raises(FrozenInstanceError):
        result.correction = 0


@pytest.mark.parametrize("width", [904, 1809])
@pytest.mark.parametrize("drift", [-160, 160])
def test_wrap_across_seam(width, drift):
    indices = np.arange(256, dtype=np.int64) * 4 + 9000
    start = width - 80 if drift > 0 else 20
    result = estimate_slant(frame(indices, width, drift, start), indices)
    assert result.correction == pytest.approx(-drift, abs=2)


@pytest.mark.parametrize("inverted", [False, True])
def test_noise_and_inversion(inverted):
    indices = np.arange(256, dtype=np.int64) * 3
    assert estimate_slant(
        frame(indices, drift=110, inverted=inverted, noise=12), indices
    ).correction == pytest.approx(-110, abs=2)


def test_unique_blank_margin():
    indices = np.arange(256, dtype=np.int64) * 3
    result = estimate_slant(frame(indices, drift=-90, gutter=True), indices)
    assert result.correction == pytest.approx(90, abs=2)
    assert result.method == "blank margin"


def test_minimum_sample_count():
    indices = np.arange(128, dtype=np.int64) + 35
    result = estimate_slant(frame(indices, drift=90), indices)
    assert result.rows == result.span == 128
    assert result.correction == pytest.approx(-90, abs=5)


@pytest.mark.parametrize("kind", ["white", "black", "gray", "noise", "coastline"])
def test_unanchored_frames_rejected(kind):
    indices = np.arange(256, dtype=np.int64)
    if kind == "noise":
        pixels = np.random.default_rng(3).integers(0, 256, size=(256, 904), dtype=np.uint8)
    elif kind == "coastline":
        pixels = np.zeros((256, 904), dtype=np.uint8)
        for number in range(256):
            pixels[number, 400 + number // 4 :] = 255
    else:
        pixels = np.full((256, 904), {"white": 255, "black": 0, "gray": 160}[kind], np.uint8)
    with pytest.raises(ValueError, match="settings are unchanged"):
        estimate_slant(pixels, indices)


@pytest.mark.parametrize("gutter", [False, True])
def test_ambiguous_anchors_rejected(gutter):
    indices = np.arange(256, dtype=np.int64) * 3
    with pytest.raises(ValueError, match="reliable unique"):
        estimate_slant(frame(indices, gutter=gutter, stripe_count=2), indices)


@pytest.mark.parametrize("kind", ["curve", "jump", "alternating", "limited"])
def test_inconsistent_tracks_rejected(kind):
    indices = np.arange(256, dtype=np.int64) * 4
    t = (indices - indices[0]).astype(float)
    shifts = t * 0.1
    if kind == "curve":
        shifts += 100 * (t / t[-1] - 0.5) ** 2
    elif kind == "jump":
        shifts[128:] += 30
    elif kind == "alternating":
        shifts += (np.arange(256) // 16 % 2) * 20
    pixels = frame(indices, shifts=shifts)
    if kind == "limited":
        pixels[64:192] = 165
    with pytest.raises(ValueError):
        estimate_slant(pixels, indices)


def test_high_drift_can_conservatively_reject_blurred_anchors():
    indices = np.arange(256, dtype=np.int64) * 4
    with pytest.raises(ValueError):
        estimate_slant(frame(indices, drift=1900), indices)


@pytest.mark.parametrize("drift", [-2500, 2500, 14000])
def test_excessive_or_aliased_drift_rejected(drift):
    indices = np.arange(256, dtype=np.int64) * 3
    with pytest.raises(ValueError):
        estimate_slant(frame(indices, drift=drift), indices)


def test_missing_anchor_gap_with_ambiguous_unwrap_rejected():
    indices = np.concatenate((np.arange(64), np.arange(700, 764))).astype(np.int64)
    with pytest.raises(ValueError, match="ambiguous"):
        estimate_slant(frame(indices, drift=0), indices)


@pytest.mark.parametrize("count", [0, 16, 127, 257])
def test_bad_sample_count(count):
    indices = np.arange(count, dtype=np.int64)
    with pytest.raises(ValueError, match="sampled rows"):
        estimate_slant(frame(indices), indices)


def test_invalid_indices_and_shapes():
    indices = np.arange(128, dtype=np.int64)
    pixels = frame(indices)
    for bad in (indices[::-1], np.zeros(128, dtype=np.int64), indices * 10):
        with pytest.raises(ValueError):
            estimate_slant(pixels, bad)
    with pytest.raises(ValueError, match="integer row indices"):
        estimate_slant(pixels, indices.astype(float))
    with pytest.raises(ValueError):
        estimate_slant(pixels[:, :900], indices)
    with pytest.raises(ValueError):
        estimate_slant(pixels, indices[:-1])
