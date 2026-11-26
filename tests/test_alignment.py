import asyncio

import numpy as np
import pytest
from PIL import Image
from test_terminal import ready
from textual.widgets import Input, Static

from wxfax.alignment import Alignment, circular_runs, estimate_alignment
from wxfax.image import Raster
from wxfax.receiver import Receiver
from wxfax.terminal import SavePath, WXApp


def chart(width=1809, rows=96):
    rng = np.random.default_rng(414)
    pixels = np.where(rng.random((rows, width)) < 0.22, 0, 255).astype(np.uint8)
    margin = round(width * 0.04)
    pixels[:, :margin] = pixels[:, -margin:] = 255
    return pixels


@pytest.mark.parametrize("width", [904, 1809])
@pytest.mark.parametrize("offset", [0, 217, -301])
@pytest.mark.parametrize("inverted", [False, True])
def test_shifted_noisy_sync_band(width, offset, inverted):
    pixels = np.zeros((64, width), np.uint8)
    pixels[:, -round(width * 0.05) :] = 255
    if inverted:
        pixels = 255 - pixels
    pixels = np.roll(pixels, offset, axis=1)
    noisy = np.clip(
        pixels.astype(float) + np.random.default_rng(9).normal(0, 15, pixels.shape), 0, 255
    ).astype(np.uint8)
    result = estimate_alignment(noisy)
    assert result.phase == -offset
    assert result.method == "sync-like band"


@pytest.mark.parametrize("width", [904, 1809])
@pytest.mark.parametrize("offset", [0, 271, -311])
def test_white_margin_alignment(width, offset):
    pixels = chart(width)
    result = estimate_alignment(np.roll(pixels, offset, axis=1))
    assert result.phase == -offset
    assert result.method == "blank margin"
    np.testing.assert_array_equal(
        np.roll(np.roll(pixels, offset, axis=1), result.phase, axis=1), pixels
    )


@pytest.mark.parametrize("kind", ["white", "black", "gray", "noise", "ambiguous", "few"])
def test_no_guess_on_unreliable_images(kind):
    if kind == "noise":
        pixels = np.random.default_rng(4).integers(0, 256, (96, 1809), dtype=np.uint8)
    elif kind == "ambiguous":
        pixels = chart()
        pixels[:, 832:976] = 255  # A second equally wide, plausible gutter.
    else:
        pixels = np.full(
            (15 if kind == "few" else 96, 1809),
            {"white": 255, "black": 0, "gray": 127, "few": 255}[kind],
            np.uint8,
        )
    with pytest.raises(ValueError):
        estimate_alignment(pixels)


def test_wraparound_runs():
    assert circular_runs(np.array([True, True, False, False, True])) == [(4, 3)]
    assert not circular_runs(np.ones(5, dtype=bool))
    assert not circular_runs(np.zeros(5, dtype=bool))


def test_sample_is_bounded_and_uses_absolute_slant_and_inversion():
    raster = Raster()
    base = chart(rows=1)[0]
    for row in range(800):
        raster.append([255 - np.roll(base, 217 - round(row * 100 / 1000))])
    sample = raster.alignment_sample(slant=100, invert=True)
    assert sample.shape == (256, 1809)
    for row in sample:
        np.testing.assert_array_equal(row, np.roll(base, 217))
    # Repeated identical chart rows may not distinguish chart content from a pulse;
    # sampling itself must preserve the absolute row correction exactly.
    assert raster.revision == 800
    assert Raster().alignment_sample().shape == (0, 1809)
    with pytest.raises(ValueError):
        raster.alignment_sample(slant=float("nan"))


@pytest.mark.parametrize("control", ["button", "key"])
def test_terminal_auto_align_and_png_export(control, tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            original = np.roll(chart(), 217, axis=1)
            rx.raster.append(list(original))
            revision = rx.raster.revision
            app._saved = app._token()
            if control == "button":
                app.query_one("#auto-align").scroll_visible(animate=False)
                await pilot.pause()
                await pilot.click("#auto-align")
            else:
                await pilot.press("l")
            await ready(
                pilot, lambda: not app._busy and app.query_one("#align", Input).value == "-217"
            )
            assert not rx.active
            assert rx.raster.revision == revision
            assert app._saved != app._token()
            np.testing.assert_array_equal(rx.raster.render()[0], original)
            np.testing.assert_array_equal(app.preview.pixels, chart())
            app.action_save_image()
            await ready(pilot, lambda: isinstance(app.screen, SavePath))
            path = tmp_path / "aligned.png"
            app.screen.query_one("#save-path", Input).value = str(path)
            app.screen.query_one("#save-confirm").press()
            await ready(pilot, lambda: path.exists() and not app._busy)
            with Image.open(path) as image:
                np.testing.assert_array_equal(np.asarray(image), chart())

    asyncio.run(scenario())


@pytest.mark.parametrize("manual_override", [False, True])
def test_auto_alignment_is_scoped_to_current_chart(manual_override):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            rx.raster.append(list(np.roll(chart(), 217, axis=1)))
            app.action_align_image()
            await ready(pilot, lambda: not app._busy)
            assert app.query_one("#align", Input).value == "-217"
            if manual_override:
                app.query_one("#align", Input).value = "17"
            rx.raster = Raster()
            app.refresh_receiver()
            assert app.query_one("#align", Input).value == ("17" if manual_override else "0")

    asyncio.run(scenario())


def test_terminal_uncertain_keeps_manual_align():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append([np.full(1809, 255, np.uint8) for _ in range(32)])
            app.query_one("#align", Input).value = "17"
            app.action_align_image()
            await ready(pilot, lambda: not app._busy)
            assert app.query_one("#align", Input).value == "17"
            assert "detail" in str(app.query_one("#notice", Static).render())
            app._saved = app._token()

    asyncio.run(scenario())


def test_stale_alignment_cannot_change_a_replaced_image(monkeypatch):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append(list(chart()))

            def replace_image(pixels):
                rx.raster = Raster()
                return Alignment(-217, "test", len(pixels))

            monkeypatch.setattr("wxfax.terminal.estimate_alignment", replace_image)
            app.action_align_image()
            await ready(pilot, lambda: not app._busy)
            assert app.query_one("#align", Input).value == "0"
            assert rx.raster.height == 0

    asyncio.run(scenario())
