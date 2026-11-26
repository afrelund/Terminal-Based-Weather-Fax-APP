"""Synthetic receive-only fixtures: no audio devices or radio access."""

from collections.abc import Iterator

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .decoder import DecoderSettings


def demo_image(width: int = 1809, height: int = 320) -> np.ndarray:
    """Return a conspicuously labelled grayscale test chart."""
    if width < 64 or height < 32:
        raise ValueError("demo image must be at least 64 by 32 pixels")
    image = Image.new("L", (width, height), 240)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=max(10, min(width // 26, height // 7)))
    draw.text((width // 40, height // 30), "DEMO NOT WEATHER DATA", fill=0, font=font)
    top = max(height // 3, 20)
    ramp = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height - top, 1))
    image.paste(Image.fromarray(ramp), (0, top))
    draw = ImageDraw.Draw(image)
    for x in range(0, width, max(1, width // 12)):
        draw.line((x, top, width - x - 1, height - 1), fill=96, width=1)
    draw.rectangle((width * 9 // 10, height // 4, width * 19 // 20, top - 1), fill=255)
    draw.rectangle((0, 0, width - 1, height - 1), outline=0, width=2)
    return np.asarray(image).copy()


def synthetic_audio(
    image: np.ndarray,
    settings: DecoderSettings,
    sample_rate: int = 48000,
    headers: bool = True,
) -> Iterator[np.ndarray]:
    """Yield 4800-sample float32 FM frames with continuous carrier phase.

    Headers contain 1.5 s of 300 Hz APT, eight 95%-black phasing
    lines, and 1.5 s of 450 Hz stop keying. The carrier is 1900 Hz;
    black/white deviations are half the configured total shift.
    """
    image = np.asarray(image)
    if image.ndim != 2 or not image.size:
        raise ValueError("image must be a nonempty two-dimensional grayscale array")
    if sample_rate != 48000:
        raise ValueError("synthetic audio requires 48000 Hz")
    period = round(sample_rate * 60 / settings.lpm)
    phase = 0.0
    pending = np.empty(0, dtype=np.float32)

    def levels():
        if headers:
            t = np.arange(round(1.5 * sample_rate))
            yield ((t * 600 // sample_rate) % 2 == 0).astype(float)
        for _ in range(8 if headers else 0):
            row = np.zeros(period)
            row[round(0.95 * period) :] = 1
            yield row
        positions = np.arange(period) * image.shape[1] // period
        for row in image:
            yield np.clip(row[positions], 0, 255).astype(float) / 255
        if headers:
            t = np.arange(round(1.5 * sample_rate))
            yield ((t * 900 // sample_rate) % 2 == 0).astype(float)
        # Flush the decoder's final complete DSP tick, without another image row.
        yield np.full(sample_rate // 10, 0.5)

    for level in levels():
        frequencies = 1900 + (level - 0.5) * settings.shift_hz
        angles = phase + np.cumsum(2 * np.pi * frequencies / sample_rate)
        phase = float(angles[-1] % (2 * np.pi))
        audio = (0.7 * np.cos(angles)).astype(np.float32)
        pending = np.concatenate((pending, audio))
        while len(pending) >= 4800:
            yield pending[:4800].copy()
            pending = pending[4800:]
    if len(pending):
        yield np.pad(pending, (0, 4800 - len(pending)))
