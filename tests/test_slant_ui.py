import asyncio

import numpy as np
import pytest
from PIL import Image
from test_slant import frame
from test_terminal import ready
from textual.widgets import Checkbox, Input, Static

from wxfax.image import Raster
from wxfax.receiver import Receiver
from wxfax.slant import Slant
from wxfax.terminal import SavePath, WXApp


def test_raw_slant_sample_is_bounded_and_keeps_indices():
    raster = Raster(904)
    for i in range(1500):
        raster.append([np.full(904, i % 256, np.uint8)])
    pixels, indices = raster.slant_sample(invert=True)
    assert pixels.shape == (256, 904)
    assert indices[0] == 476 and indices[-1] == 1499
    np.testing.assert_array_equal(pixels[:, 0], 255 - indices % 256)
    empty, positions = Raster().slant_sample()
    assert empty.shape == (0, 1809) and positions.shape == (0,)


@pytest.mark.parametrize("control,invert", [("button", False), ("key", True)])
def test_auto_slant_controls_and_corrected_png(control, invert, tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            rows = frame(np.arange(512, dtype=np.int64), width=1809, drift=150, inverted=invert)
            rx.raster.append(list(rows))
            app.query_one("#align", Input).value = "17"
            app.query_one("#slant", Input).value = "42"
            app.query_one("#invert", Checkbox).value = invert
            app._saved = app._token()
            if control == "button":
                app.query_one("#auto-slant").scroll_visible(animate=False)
                await pilot.pause()
                await pilot.click("#auto-slant")
            else:
                await pilot.press("s")
            await ready(pilot, lambda: not app._busy and app._auto_slant is not None)
            correction = float(app.query_one("#slant", Input).value)
            assert correction == pytest.approx(-150, abs=2)
            assert app.query_one("#align", Input).value == "17"
            assert app.query_one("#invert", Checkbox).value == invert
            assert not rx.active
            assert rx.raster.revision == 512
            assert app._saved != app._token()
            np.testing.assert_array_equal(rx.raster.render()[0], rows)
            assert np.ptp(np.argmin(app.preview.pixels, axis=1)) <= 2
            app.action_slant_image()
            await ready(pilot, lambda: not app._busy)
            assert float(app.query_one("#slant", Input).value) == correction
            app.action_save_image()
            await ready(pilot, lambda: isinstance(app.screen, SavePath))
            path = tmp_path / "slant.png"
            app.screen.query_one("#save-path", Input).value = str(path)
            app.screen.query_one("#save-confirm").press()
            await ready(pilot, lambda: path.exists() and not app._busy)
            with Image.open(path) as image:
                np.testing.assert_array_equal(
                    np.asarray(image), rx.raster.render(17, correction, invert)[0]
                )

    asyncio.run(scenario())


@pytest.mark.parametrize("count", [32, 256])
def test_uncertain_slant_keeps_manual_setting(count):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append([np.full(1809, 255, np.uint8) for _ in range(count)])
            app.query_one("#slant", Input).value = "42"
            app.action_slant_image()
            await ready(pilot, lambda: not app._busy)
            assert app.query_one("#slant", Input).value == "42"
            assert "unchanged" in str(app.query_one("#notice", Static).render())
            app._saved = app._token()

    asyncio.run(scenario())


@pytest.mark.parametrize("manual_override", [False, True])
def test_auto_slant_is_scoped_to_current_chart(manual_override):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            rx.raster.append(list(frame(np.arange(512, dtype=np.int64), width=1809)))
            app.action_slant_image()
            await ready(pilot, lambda: not app._busy)
            assert app._auto_slant is not None
            if manual_override:
                app.query_one("#slant", Input).value = "17"
            rx.raster = Raster()
            app.refresh_receiver()
            assert app.query_one("#slant", Input).value == ("17" if manual_override else "0")

    asyncio.run(scenario())


def test_stale_slant_result_cannot_change_replaced_image(monkeypatch):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append(list(frame(np.arange(256, dtype=np.int64), width=1809)))

            def replace_image(pixels, indices):
                rx.raster = Raster()
                return Slant(-120, len(pixels), 256, "test")

            monkeypatch.setattr("wxfax.terminal.estimate_slant", replace_image)
            app.action_slant_image()
            await ready(pilot, lambda: not app._busy)
            assert app.query_one("#slant", Input).value == "0"

    asyncio.run(scenario())
