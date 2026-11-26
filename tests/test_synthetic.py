import numpy as np
import pytest

from wxfax.decoder import DecoderSettings
from wxfax.synthetic import demo_image, synthetic_audio


def test_demo_shape_and_content():
    image = demo_image()
    assert image.shape == (320, 1809)
    assert image.dtype == np.uint8
    assert np.std(image[:100]) > 20
    assert image.min() == 0
    assert image.max() == 255


def test_generator_frames_and_repeatability():
    settings = DecoderSettings(ioc=288)
    image = np.full((2, 128), 127, dtype=np.uint8)
    frames = list(synthetic_audio(image, settings))
    assert all(frame.shape == (4800,) for frame in frames)
    assert all(frame.dtype == np.float32 for frame in frames)
    assert all(np.isfinite(frame).all() for frame in frames)
    assert max(np.max(abs(frame)) for frame in frames) <= 0.701
    np.testing.assert_array_equal(
        np.concatenate(frames),
        np.concatenate(list(synthetic_audio(image, settings))),
    )


def test_synthetic_validation():
    with pytest.raises(ValueError):
        list(synthetic_audio(np.empty((0, 2)), DecoderSettings()))
    with pytest.raises(ValueError):
        demo_image(5, 5)
