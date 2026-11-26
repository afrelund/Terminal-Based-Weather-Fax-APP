"""Conservative image-only slant measurement, independent of rendering state."""

from dataclasses import dataclass
from math import ceil

import numpy as np
from numpy.typing import NDArray


@dataclass(frozen=True)
class Slant:
    """Absolute rendering correction in pixels per 1000 original scan lines."""

    correction: float
    rows: int
    span: int
    method: str


def _reject(reason: str) -> ValueError:
    return ValueError(
        f"{reason}. Receive more lines or adjust Slant manually; settings are unchanged."
    )


def _runs(mask: NDArray[np.bool_]) -> list[tuple[int, int]]:
    """Return circular (start, length) runs, excluding constant masks."""
    starts = np.flatnonzero(mask & ~np.roll(mask, 1))
    ends = np.flatnonzero(mask & ~np.roll(mask, -1))
    width = len(mask)
    return [(int(start), int(np.min((ends - start) % width)) + 1) for start in starts]


def _anchor(band: NDArray[np.uint8]) -> tuple[float, str] | None:
    """Accept only an isolated sync-like stripe or a unique white gutter."""
    width = band.shape[1]
    white = np.mean(band >= 200, axis=0)
    black = np.mean(band <= 55, axis=0)
    neighborhood = max(1, round(width * 0.02))
    candidates: list[float] = []
    for consistency in (white, black):
        for start, length in _runs(consistency >= 0.9):
            if not 0.025 * width <= length <= 0.08 * width:
                continue
            middle = (start + np.arange(length)) % width
            before = (start - np.arange(1, neighborhood + 1)) % width
            after = (start + length + np.arange(neighborhood)) % width
            level = float(np.median(band[:, middle]))
            if all(abs(level - float(np.median(band[:, side]))) >= 140 for side in (before, after)):
                candidates.append(float((start + length) % width))
    if len(candidates) == 1:
        return candidates[0], "sync-like band"
    if candidates:
        return None
    ink = 1 - white
    if np.mean(ink >= 0.08) < 0.2:
        return None
    gutters: list[tuple[int, float]] = []
    neighborhood = max(1, round(width * 0.08))
    for start, length in _runs(white >= 0.95):
        if not 0.015 * width <= length <= 0.25 * width:
            continue
        before = (start - np.arange(1, neighborhood + 1)) % width
        after = (start + length + np.arange(neighborhood)) % width
        if min(float(np.mean(ink[before])), float(np.mean(ink[after]))) >= 0.06:
            gutters.append((length, (start + length / 2) % width))
    gutters.sort(reverse=True)
    if not gutters or (len(gutters) > 1 and gutters[0][0] < 1.5 * gutters[1][0]):
        return None
    return gutters[0][1], "blank margin"


def estimate_slant(pixels: NDArray[np.uint8], row_indices: NDArray[np.int64]) -> Slant:
    """Measure absolute slant from <=256 RAW rows spanning <=1024 lines.

    At least 128 samples and an inclusive original-line span of 128 are required.
    Positive correction shifts successive rendered lines right; consequently a
    raw right-leaning anchor produces a negative correction. Do not pre-apply
    phase or current slant. Weak, ambiguous, curved and undersampled tracks are
    refused. This is not a generic deskewer or radio-signal quality measurement.
    """
    if (
        pixels.ndim != 2
        or pixels.shape[1] not in (904, 1809)
        or pixels.dtype != np.uint8
        or row_indices.ndim != 1
        or not np.issubdtype(row_indices.dtype, np.integer)
        or len(row_indices) != len(pixels)
    ):
        raise _reject("Expected 904- or 1809-pixel grayscale rows and integer row indices")
    count, width = pixels.shape
    if count < 128:
        raise _reject("At least 128 sampled rows are needed")
    if count > 256:
        raise _reject("Use at most 256 sampled rows")
    indices = [int(value) for value in row_indices]
    if any(b <= a for a, b in zip(indices, indices[1:], strict=False)):
        raise _reject("Original row indices must be strictly increasing")
    span = indices[-1] - indices[0] + 1
    if span < 128:
        raise _reject("At least 128 original lines of receive history are needed")
    if span > 1024:
        raise _reject("Use only the most recent 1024 original lines")
    relative = np.array([index - indices[0] for index in indices], dtype=float)
    bands = count // 16
    x_values: list[float] = []
    positions: list[float] = []
    kinds: list[str] = []
    accepted: list[int] = []
    for number, selection in enumerate(np.array_split(np.arange(count), bands)):
        anchor = _anchor(pixels[selection])
        if anchor is not None:
            position, kind = anchor
            x_values.append(float(np.mean(relative[selection])))
            positions.append(position)
            kinds.append(kind)
            accepted.append(number)
    if len(positions) < max(7, ceil(bands * 0.8)) or len(set(kinds)) != 1:
        raise _reject("No reliable unique sync band or blank margin across enough rows")
    x = np.array(x_values)
    y = np.array(positions)
    if accepted[0] > 1 or accepted[-1] < bands - 2 or x[-1] - x[0] < 0.7 * (span - 1):
        raise _reject("Reliable anchors do not cover enough receive history")
    dx = np.diff(x)
    tolerance = max(2.5, width * 0.002)
    if np.any(2 * dx + 2 * tolerance >= width / 2):
        raise _reject("Anchor spacing makes circular drift ambiguous")
    delta = (np.diff(y) + width / 2) % width - width / 2
    if np.any(np.abs(delta) > 2 * dx + 2 * tolerance):
        raise _reject("Drift is inconsistent or exceeds 2000 pixels per 1000 lines")
    y = np.concatenate((y[:1], y[0] + np.cumsum(delta)))
    left, right = np.triu_indices(len(x), k=1)
    slope = float(np.median((y[right] - y[left]) / (x[right] - x[left])))
    intercept = float(np.median(y - slope * x))
    residual = y - (intercept + slope * x)
    inliers = np.abs(residual) <= tolerance
    if (
        np.count_nonzero(inliers) < len(x) - 1
        or float(np.max(np.abs(residual))) > 2 * tolerance
        or not inliers[0]
        or not inliers[-1]
    ):
        raise _reject("Anchor track is curved, noisy, or inconsistent")
    half = len(x) // 2
    early = float(np.median((y[1:half] - y[0]) / (x[1:half] - x[0])))
    late = float(np.median((y[-1] - y[half:-1]) / (x[-1] - x[half:-1])))
    if abs(early - late) * (x[-1] - x[0]) > 4 * tolerance:
        raise _reject("Early and late anchor drift disagree")
    correction = round(-slope * 1000, 1)
    if abs(correction) > 2000:
        raise _reject("Required correction exceeds 2000 pixels per 1000 lines")
    return Slant(0.0 if correction == 0 else correction, count, span, kinds[0])
