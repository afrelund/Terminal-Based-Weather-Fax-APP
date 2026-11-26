import asyncio

import numpy as np
import pytest
from PIL import Image
from test_terminal import ready
from textual.widget import Widget
from textual.widgets import Checkbox, Input, Select

from wxfax.pixels import (
    MAX_GRAPHICS_CELLS,
    PixelPreview,
    kitty_pixels_supported,
    make_preview,
    pixel_geometry,
)
from wxfax.preview import FaxPreview
from wxfax.receiver import Receiver
from wxfax.terminal import SavePath, WXApp


class FakeImage(Widget):
    """No terminal escape output from unit tests."""

    def __init__(self):
        super().__init__(id="native-fax")
        self.image = None


def test_backend_requires_a_real_kitty_tty():
    environment = {"TERM": "xterm-kitty", "KITTY_WINDOW_ID": "1", "TERM_PROGRAM": "kitty"}
    assert kitty_pixels_supported(environment, True)
    assert not kitty_pixels_supported(environment, False)
    assert not kitty_pixels_supported({**environment, "TERM_PROGRAM": "WarpTerminal"}, True)
    assert not kitty_pixels_supported({**environment, "TERM": "xterm-256color"}, True)
    assert not kitty_pixels_supported({**environment, "TMUX": "socket"}, True)
    assert not kitty_pixels_supported({"TERM_PROGRAM": "ptyxis"}, True)


def test_unsupported_terminal_uses_portable_preview(monkeypatch):
    monkeypatch.setenv("TERM_PROGRAM", "WarpTerminal")
    assert isinstance(make_preview(), FaxPreview)


@pytest.mark.parametrize("zoom", [0, 0.25, 0.5, 1])
@pytest.mark.parametrize("size", [(1809, 1), (904, 640), (1809, 4000)])
def test_pixel_geometry_is_bounded_and_preserves_aspect(size, zoom):
    width, height = size
    geometry = pixel_geometry(width, height, 120, 8, 16, zoom)
    assert 1 <= geometry.columns <= MAX_GRAPHICS_CELLS
    assert 1 <= geometry.rows <= MAX_GRAPHICS_CELLS
    assert geometry.width <= geometry.canvas_width
    assert geometry.height <= geometry.canvas_height
    assert geometry.canvas_width - geometry.width < 8
    assert geometry.canvas_height - geometry.height < 16
    if zoom == 1:
        assert (geometry.width, geometry.height) == size


def test_extreme_geometry_is_limited_and_invalid_data_rejected():
    geometry = pixel_geometry(1809, 4000, 2000, 2, 4, 1)
    assert geometry.columns <= MAX_GRAPHICS_CELLS
    assert geometry.rows <= MAX_GRAPHICS_CELLS
    with pytest.raises(ValueError):
        pixel_geometry(576, 400, 100, 8, 16, 0)
    with pytest.raises(ValueError):
        pixel_geometry(1809, 400, 100, 0, 16, 0)
    with pytest.raises(ValueError):
        pixel_geometry(1809, 400, 100, 8, 16, float("nan"))


def test_fit_picture_uses_both_viewport_dimensions():
    geometry = pixel_geometry(1809, 4000, 80, 8, 16, -1, viewport_rows=30)
    assert geometry.columns <= 80
    assert geometry.rows <= 30
    assert geometry.height == 480


def test_native_preview_geometry_zoom_follow_and_cleanup():
    async def scenario():
        image = FakeImage()
        preview = PixelPreview(image, 8, 16, id="fax")
        rx = Receiver(demo=True)
        app = WXApp(rx, preview=preview)
        async with app.run_test(size=(120, 40)) as pilot:
            rx.raster.append([np.full(1809, 170, np.uint8) for _ in range(2000)])
            app.refresh_receiver()
            await pilot.pause()
            assert preview.geometry is not None
            assert preview.region.x >= app.query_one("#tools").region.right
            assert preview.size.height >= 36
            assert preview.geometry.rows <= preview.scrollable_content_region.height
            assert preview.geometry.width > preview.size.width * 4
            assert image.image is not None
            assert preview.pixels.shape == (2000, 1809)
            app.query_one("#zoom", Select).value = 1.0
            app.refresh_receiver()
            await pilot.pause()
            assert preview.geometry.width == 1809
            assert preview.geometry.height == 2000
            assert preview.virtual_size.width > preview.size.width
            assert preview.scroll_y > 0
            app.query_one("#follow", Checkbox).value = False
            app.refresh_receiver()
            await pilot.pause()
            preview.scroll_home(animate=False)
            await pilot.pause()
            assert preview.scroll_y == 0
            rx.raster.append([np.zeros(1809, np.uint8)])
            app.refresh_receiver()
            await pilot.pause()
            assert preview.scroll_y == 0
            app._saved = app._token()
        assert image.image is None

    asyncio.run(scenario())


def test_native_save_keeps_original_pixels_not_preview(tmp_path):
    async def scenario():
        image = FakeImage()
        preview = PixelPreview(image, 8, 16, id="fax")
        rx = Receiver(demo=True)
        app = WXApp(rx, preview=preview)
        async with app.run_test(size=(100, 34)) as pilot:
            rows = np.tile(np.arange(1809, dtype=np.uint8), (40, 1))
            rx.raster.append(list(rows))
            app.refresh_receiver()
            await pilot.pause()
            assert preview.geometry.width < 1809
            app.action_save_image()
            await ready(pilot, lambda: isinstance(app.screen, SavePath))
            path = tmp_path / "native.png"
            app.screen.query_one("#save-path", Input).value = str(path)
            await pilot.click("#save-confirm")
            await ready(pilot, lambda: path.exists() and not app._busy)
            with Image.open(path) as saved:
                assert saved.size == (1809, 40)
                np.testing.assert_array_equal(np.asarray(saved), rows)

    asyncio.run(scenario())
