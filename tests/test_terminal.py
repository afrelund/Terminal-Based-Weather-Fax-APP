import asyncio

import numpy as np
import pytest
from PIL import Image
from textual.widgets import Button, Input, Select

from wxfax.picker import FrequencyChoices, StationPicker
from wxfax.preview import FaxPreview
from wxfax.receiver import Receiver
from wxfax.terminal import Question, SavePath, WXApp


async def ready(pilot, predicate, seconds=3):
    for _ in range(round(seconds / 0.05)):
        if predicate():
            await pilot.pause()
            return
        await pilot.pause(0.05)
    assert predicate()


def test_keyboard_frequency_list_and_auto_toggle():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f")
            await pilot.pause()
            assert isinstance(app.screen, StationPicker)
            await pilot.press("enter")
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            await pilot.press("enter")
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            assert not rx.auto_decode
            await pilot.press("a")
            await ready(pilot, lambda: rx.auto_decode)
            await pilot.press("a")
            await ready(pilot, lambda: not rx.auto_decode and not rx.decoding)
            assert rx.active
            await pilot.press("x")
            await ready(pilot, lambda: not rx.active)
            app._saved = app._token()

    asyncio.run(scenario())


@pytest.mark.parametrize("control", ["key", "button"])
def test_schedule_opens_local_pdf_without_changing_receiver(monkeypatch, control):
    import wxfax.terminal as module

    opened = []
    monkeypatch.setattr(module.webbrowser, "open", lambda uri: opened.append(uri) or True)
    assert module.SCHEDULE_PDF.read_bytes().startswith(b"%PDF-")

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            raster = rx.raster
            if control == "key":
                await pilot.press("t")
            else:
                await pilot.click("#schedule")
            await ready(pilot, lambda: bool(opened))
            assert opened == [module.SCHEDULE_PDF.as_uri()]
            assert rx.snapshot.state == "TUNED"
            assert rx.snapshot.frequency_hz == 8038100
            assert rx.raster is raster
            assert rx.active and not rx.decoding

    asyncio.run(scenario())


def test_missing_schedule_reports_error_without_browser(monkeypatch, tmp_path):
    import wxfax.terminal as module

    monkeypatch.setattr(module, "SCHEDULE_PDF", tmp_path / "missing.pdf")
    monkeypatch.setattr(module.webbrowser, "open", lambda uri: pytest.fail("No missing PDF"))

    async def scenario():
        app = WXApp(Receiver(demo=True))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("t")
            await ready(pilot, lambda: "missing" in str(app.query_one("#notice").render()))

    asyncio.run(scenario())


@pytest.mark.parametrize("control", ["button", "key"])
def test_manual_start_button_and_shortcut(control):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(80, 24)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            assert not rx.auto_decode
            if control == "button":
                await pilot.click("#manual")
            else:
                await pilot.press("m")
            await ready(pilot, lambda: rx.raster.height > 0)
            assert rx.auto_decode
            assert rx.snapshot.frequency_hz == 8038100
            await pilot.click("#auto")
            await ready(pilot, lambda: not rx.decoding and not app._busy)
            app._saved = app._token()

    asyncio.run(scenario())


def test_manual_restart_cancel_preserves_unsaved_image():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            rx.raster.append([np.zeros(1809, np.uint8)])
            app.action_manual_start()
            await ready(pilot, lambda: isinstance(app.screen, Question))
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert not rx.auto_decode
            assert rx.raster.height == 1
            app._saved = app._token()

    asyncio.run(scenario())


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_terminal_starts_disconnected_and_fits(size):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            assert not rx.active
            assert rx.snapshot.state == "DISCONNECTED"
            assert app.theme == "wx-blue"
            assert app.query_one("#preset", Select).value == Select.NULL
            assert str(app.query_one("#auto", Button).label) == "Auto decode OFF"
            preview = app.query_one("#fax", FaxPreview)
            assert preview.size.height >= 3
            assert app.query_one("#auto").region.right <= size[0]
            assert app.query_one("#manual").region.width >= 12
            assert app.query_one("#release").region.right <= size[0]
            assert preview.region.x >= app.query_one("#tools").region.right
            assert app.query_one("#tools").region.width == (34 if size[0] < 100 else 48)
            assert preview.region.height >= size[1] - 2

    asyncio.run(scenario())


def test_quit_releases_before_prompt_and_cancel_keeps_chart():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            rx.raster.append([np.zeros(1809, np.uint8)])
            app.action_quit_safe()
            await ready(pilot, lambda: isinstance(app.screen, Question))
            assert not rx.active
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert rx.raster.height == 1
            assert app.is_running
            app._saved = app._token()

    asyncio.run(scenario())


def test_confirmed_overwrite_and_invalid_frequency(tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        path = tmp_path / "existing.png"
        path.write_bytes(b"old image")
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append([np.zeros(1809, np.uint8)])
            app.action_save_image()
            await ready(pilot, lambda: isinstance(app.screen, SavePath))
            app.screen.query_one("#save-path", Input).value = str(path)
            await pilot.click("#save-confirm")
            await ready(pilot, lambda: isinstance(app.screen, Question))
            await pilot.click("#replace")
            await ready(pilot, lambda: not app._busy)
            with Image.open(path) as image:
                assert image.size == (1809, 1)
            app.query_one("#frequency", Input).value = "NaN"
            app._request("tune")
            await ready(pilot, lambda: not app._busy)
            assert not rx.active
            assert rx.raster.height == 1

    asyncio.run(scenario())


def test_select_tunes_then_toggle_retains_frequency_and_image():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            assert rx.snapshot.frequency_hz == 8038100
            assert not rx.decoding
            await pilot.click("#auto")
            await ready(pilot, lambda: rx.raster.height > 0)
            assert rx.auto_decode
            await pilot.click("#auto")
            await ready(pilot, lambda: not rx.decoding and not app._busy)
            assert rx.active
            assert rx.snapshot.frequency_hz == 8038100
            assert rx.raster.height > 0
            assert app.query_one("#fax", FaxPreview).pixels.shape[1] == 1809
            app._saved = app._token()

    asyncio.run(scenario())


def test_save_modal_snapshot_overwrite_and_cancel(tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append([np.arange(1809, dtype=np.uint8)])
            app.refresh_receiver()
            app.action_save_image()
            await ready(pilot, lambda: isinstance(app.screen, SavePath))
            path = tmp_path / "fax.png"
            app.screen.query_one("#save-path", Input).value = str(path)
            await pilot.click("#save-confirm")
            await ready(pilot, lambda: path.exists() and not app._busy)
            with Image.open(path) as image:
                assert image.size == (1809, 1)
                assert "NOT WEATHER DATA" in image.info["Source"]
            assert app._saved == app._token()
            old = path.read_bytes()
            rx.raster.append([np.zeros(1809, np.uint8)])
            app.action_save_image()
            await ready(pilot, lambda: isinstance(app.screen, SavePath))
            app.screen.query_one("#save-path", Input).value = str(path)
            await pilot.click("#save-confirm")
            await ready(pilot, lambda: isinstance(app.screen, Question))
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert path.read_bytes() == old
            assert app._saved != app._token()
            app._saved = app._token()

    asyncio.run(scenario())


def test_cancel_replacement_protects_image():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            rx.raster.append([np.zeros(1809, np.uint8)])
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: isinstance(app.screen, Question))
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert rx.raster.height == 1
            assert not rx.active
            app._saved = app._token()

    asyncio.run(scenario())


def test_custom_frequency_input_does_not_tune_until_enter():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(100, 34)) as pilot:
            app.action_settings()
            field = app.query_one("#frequency", Input)
            field.value = "9110.000"
            await pilot.pause()
            assert not rx.active
            field.focus()
            await pilot.press("enter")
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            assert rx.snapshot.frequency_hz == 9108100

    asyncio.run(scenario())


def test_preview_pixel_zoom_renders_only_viewport():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(80, 24)) as pilot:
            preview = app.query_one("#fax", FaxPreview)
            rx.raster.append([np.full(1809, 150, np.uint8) for _ in range(40)])
            app.query_one("#zoom", Select).value = 1.0
            app.refresh_receiver()
            await pilot.pause()
            assert preview.virtual_size.width == 1809
            assert preview.virtual_size.height == 20
            assert preview.render_line(0).cell_length <= 80

    asyncio.run(scenario())
