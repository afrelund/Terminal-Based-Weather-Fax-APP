"""Best-effort image-edge alignment, independent of audio and radio control."""

from dataclasses import dataclass

import numpy as np

MIN_ROWS = 16


@dataclass(frozen=True)
class Alignment:
    phase: int
    method: str
    rows: int


def circular_runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Return (start, length) for runs, including a band across the right/left seam."""
    if not mask.any() or mask.all():
        return []
    starts = np.flatnonzero(mask & ~np.roll(mask, 1))
    ends = np.flatnonzero(mask & ~np.roll(mask, -1))
    return [(int(start), int(np.min((ends - start) % len(mask))) + 1) for start in starts]


def phase_for_edge(edge: int, width: int) -> int:
    phase = (-edge) % width
    return phase - width if phase > width // 2 else phase


def estimate_alignment(pixels: np.ndarray) -> Alignment:
    """Find a sync-like narrow band, otherwise a uniquely clear blank gutter.

    No universal chart-edge detector exists: weak, blank or ambiguous images
    deliberately raise ValueError instead of changing the user's alignment.
    """
    if pixels.ndim != 2 or pixels.dtype != np.uint8 or pixels.shape[1] not in (904, 1809):
        raise ValueError("Auto align needs decoded grayscale fax rows")
    count, width = pixels.shape
    if count < MIN_ROWS:
        raise ValueError("Auto align needs at least 16 scan lines; receive a little more first.")
    if count > 256:
        pixels = pixels[np.linspace(0, count - 1, 256, dtype=int)]
    count = len(pixels)
    white = np.mean(pixels >= 200, axis=0)
    black = np.mean(pixels <= 55, axis=0)
    radius = max(4, round(width * 0.02))
    sync_candidates = []
    for consistency, bright in ((white, True), (black, False)):
        for start, length in circular_runs(consistency >= 0.9):
            if not 0.025 <= length / width <= 0.08:
                continue
            inside = (start + np.arange(length)) % width
            before = (start - np.arange(1, radius + 1)) % width
            after = (start + length + np.arange(radius)) % width
            level = float(np.median(pixels[:, inside]))
            left, right = float(np.median(pixels[:, before])), float(np.median(pixels[:, after]))
            contrast = (
                min(level - left, level - right) if bright else min(left - level, right - level)
            )
            if contrast >= 140:
                sync_candidates.append((start, length))
    if len(sync_candidates) == 1:
        start, length = sync_candidates[0]
        return Alignment(phase_for_edge(start + length, width), "sync-like band", count)
    if len(sync_candidates) > 1:
        raise ValueError(
            "Auto align found competing edges; keep manual Align or receive more rows."
        )

    ink = 1 - white
    if np.mean(ink >= 0.08) < 0.2:
        raise ValueError("Auto align needs more chart detail; no clear edge found.")
    gutters = []
    reach = max(8, round(width * 0.08))
    for start, length in circular_runs(white >= 0.95):
        if not 0.015 <= length / width <= 0.25:
            continue
        before = (start - np.arange(1, reach + 1)) % width
        after = (start + length + np.arange(reach)) % width
        if min(float(np.mean(ink[before])), float(np.mean(ink[after]))) < 0.06:
            continue
        gutters.append((length, start))
    gutters.sort(reverse=True)
    if not gutters or (len(gutters) > 1 and gutters[0][0] < 1.5 * gutters[1][0]):
        raise ValueError("Auto align is uncertain; no unique margin. Manual Align is unchanged.")
    length, start = gutters[0]
    return Alignment(phase_for_edge(start + length // 2, width), "blank margin", count)
