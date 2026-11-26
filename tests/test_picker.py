import asyncio

import numpy as np
import pytest
from test_terminal import ready
from textual.widgets import Button, Collapsible, Select

from wxfax.picker import FrequencyChoices, StationPicker, station_groups
from wxfax.receiver import Receiver
from wxfax.stations import STATIONS
from wxfax.terminal import WXApp


def test_groups_cover_every_preset_once():
    groups = station_groups()
    assert len(groups) == 8
    assert sorted(index for _, indices in groups for index in indices) == list(range(len(STATIONS)))
    assert all(STATIONS[index].name == name for name, indices in groups for index in indices)


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_mouse_station_then_frequency_applies_settings_and_fits(size):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=size) as pilot:
            await pilot.click("#preset")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            assert len(app.screen.query(".station-tile")) == 8
            assert app.screen.query_one("#picker-cancel").region.bottom <= size[1]
            tile = app.screen.query_one("#station-1", Button)
            tile.scroll_visible(animate=False)
            await pilot.pause()
            await pilot.click("#station-1")
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            assert len(app.screen.query("Button")) == 4
            assert app.screen.query_one("#back").region.bottom <= size[1]
            await pilot.click("#frequency-4")
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            assert rx.snapshot.frequency_hz == STATIONS[4].dial_hz
            assert rx.settings.shift_hz == 850
            assert not rx.auto_decode

    asyncio.run(scenario())


def test_back_cancel_and_custom_never_tune_just_from_browsing():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f", "enter")
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            await pilot.press("escape")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            await pilot.press("escape")
            assert not rx.active
            await pilot.press("f")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            await pilot.click("#custom-frequency")
            await ready(pilot, lambda: app.query_one("#preset", Select).value == -1)
            assert not app.query_one("#settings", Collapsible).collapsed
            assert not rx.active

    asyncio.run(scenario())


def test_cancel_picker_retains_existing_chart_and_selection():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            rx.raster.append([np.zeros(rx.raster.width, np.uint8)])
            raster = rx.raster
            await pilot.press("f")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            await pilot.press("escape")
            assert rx.raster is raster and raster.height == 1
            assert rx.snapshot.frequency_hz == STATIONS[2].dial_hz
            assert app.query_one("#preset", Select).value == 2
            app._saved = app._token()

    asyncio.run(scenario())
