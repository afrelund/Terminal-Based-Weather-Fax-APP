import os

import numpy as np
import pytest
from PIL import Image

from wxfax.image import ChartFull, Raster, save_png


def test_bounded_owned_rows_and_revision():
    raster = Raster(904, max_lines=2)
    row = np.arange(904, dtype=np.uint8)
    original = row.copy()
    raster.append([row])
    row[:] = 0
    pixels, revision = raster.render()
    np.testing.assert_array_equal(pixels[0], original)
    assert revision == 1
    raster.append([row])
    with pytest.raises(ChartFull):
        raster.append([row])
    assert raster.height == 2
    assert raster.revision == 2


def test_corrections_are_lossless_and_used_in_export(tmp_path):
    raster = Raster(904)
    row = np.arange(904, dtype=np.uint8)
    raster.append([row, row])
    pixels, _ = raster.render(phase=2, slant=1000, invert=True)
    np.testing.assert_array_equal(pixels[0], 255 - np.roll(row, 2))
    np.testing.assert_array_equal(pixels[1], 255 - np.roll(row, 3))
    np.testing.assert_array_equal(raster.render()[0][0], row)
    path = tmp_path / "chart.png"
    save_png(path, pixels, {"Source": "synthetic", "Lines": "2"})
    with Image.open(path) as image:
        assert image.size == (904, 2)
        assert image.info["Source"] == "synthetic"
        np.testing.assert_array_equal(np.asarray(image), pixels)
    assert list(tmp_path.iterdir()) == [path]
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_failed_export_preserves_existing_file(monkeypatch, tmp_path):
    path = tmp_path / "existing.png"
    path.write_bytes(b"previous contents")

    def fail(*args):
        raise OSError("disk failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        save_png(path, np.zeros((1, 904), dtype=np.uint8), {})
    assert path.read_bytes() == b"previous contents"
    assert list(tmp_path.iterdir()) == [path]


def test_validation_and_empty():
    raster = Raster()
    assert raster.render()[0].shape == (0, 1809)
    with pytest.raises(ValueError):
        Raster(576)
    with pytest.raises(ValueError):
        raster.append([np.zeros(1809)])
    with pytest.raises(ValueError):
        raster.render(slant=float("nan"))
    with pytest.raises(ValueError):
        save_png(None, np.empty((0, 1809), dtype=np.uint8), {})
