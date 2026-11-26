import asyncio
import threading

import numpy as np
import pytest
from PIL import Image
from test_scan_receiver import CHOICES, make_receiver
from test_terminal import ready
from textual.widgets import Button, Select

from wxfax import receiver as receiver_module
from wxfax.receiver import Receiver
from wxfax.stations import STATIONS
from wxfax.terminal import Question, WXApp


@pytest.mark.parametrize("control", ["button", "key"])
def test_scan_selects_result_without_starting_decode(monkeypatch, control):
    monkeypatch.setattr(receiver_module, "STATIONS", CHOICES)

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            if control == "button":
                await pilot.click("#scan")
            else:
                await pilot.press("b")
            await ready(pilot, lambda: app._scan_seen is not None, seconds=5)
            assert rx.snapshot.state == "TUNED"
            assert rx.snapshot.frequency_hz == CHOICES[2].dial_hz
            assert app.query_one("#preset", Select).value == STATIONS.index(CHOICES[2])
            assert app.query_one("#shift", Select).value == 850
            assert not rx.auto_decode and not app._continuous_armed
            assert str(app.query_one("#scan", Button).label) == "Scan / Best Signal B"
            assert "Best fax-like signal" in str(app.query_one("#notice").render())

    asyncio.run(scenario())


def test_scanning_protects_unsaved_chart_and_canceling_prompt_does_not_tune():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=False)
        async with app.run_test(size=(120, 40)) as pilot:
            rx.raster.append([np.zeros(rx.raster.width, np.uint8)])
            raster = rx.raster
            await pilot.press("b")
            await ready(pilot, lambda: isinstance(app.screen, Question))
            assert not rx.scanning and not rx.active
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert not rx.scanning and not rx.active
            assert rx.raster is raster
            app._saved = app._token()

    asyncio.run(scenario())


def test_b_cancels_scan_and_retains_saved_chart_and_original_metadata(monkeypatch, tmp_path):
    monkeypatch.setattr(receiver_module, "STATIONS", CHOICES)
    gate = threading.Event()
    rx, radio, captures = make_receiver(gate=gate)

    async def scenario():
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            try:
                app.query_one("#preset", Select).value = 2
                await ready(pilot, lambda: rx.snapshot.state == "TUNED")
                rx.raster.append([np.full(rx.raster.width, 127, np.uint8)])
                raster = rx.raster
                await pilot.press("b")
                await ready(pilot, lambda: captures and captures[0].entered.is_set())
                assert list(tmp_path.glob("*.png"))
                with Image.open(next(tmp_path.glob("*.png"))) as image:
                    assert image.info["USB dial Hz"] == str(STATIONS[2].dial_hz)
                assert app._image_metadata("during scan")["USB dial Hz"] == str(STATIONS[2].dial_hz)
                assert rx.raster is raster
                assert app.query_one("#auto", Button).disabled
                await pilot.press("b")
                gate.set()
                await ready(pilot, lambda: not rx.scanning and app._scan_seen is not None)
                assert rx.scan_result.cancelled
                assert radio.hz == STATIONS[2].dial_hz
                assert rx.raster is raster
                assert app.query_one("#preset", Select).value == 2
                assert not app.query_one("#auto", Button).disabled
            finally:
                gate.set()

    asyncio.run(scenario())


def test_scan_is_rejected_during_auto_decode_without_stopping_it():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(pilot, lambda: rx.auto_decode and not app._busy)
            app.action_scan()
            await pilot.pause(0.1)
            assert not rx.scanning
            assert rx.auto_decode
            assert "OFF before scanning" in str(app.query_one("#notice").render())
            app.action_auto_decode()
            await ready(pilot, lambda: not app._busy and not rx.decoding)
            app._saved = app._token()

    asyncio.run(scenario())
