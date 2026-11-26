import asyncio
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from test_pixels import FakeImage
from test_terminal import ready
from textual.widget import Widget
from textual.widgets import Select

from wxfax import mapassets, worldmap
from wxfax.mapassets import MapSource, project_normalized, project_site
from wxfax.picker import FrequencyChoices, StationPicker
from wxfax.pixels import PixelPreview
from wxfax.receiver import Receiver
from wxfax.stations import STATION_SITES, STATIONS, station_groups
from wxfax.terminal import Question, WXApp
from wxfax.worldmap import StationMap, map_layout, native_map_image


@pytest.fixture(autouse=True)
def isolated_maps(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    mapassets.ultimaps_image.cache_clear()
    yield
    mapassets.ultimaps_image.cache_clear()


@pytest.fixture
def ultimaps_asset():
    path = mapassets.local_ultimaps_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Synthetic source image; never redistribute or download the licensed map in tests.
    image = Image.new("RGB", (3600, 3600), "#646464")
    image.paste("#2b3340", (500, 800, 1800, 1800))
    image.save(path)
    return path


def test_every_station_has_an_approximate_map_site():
    assert set(STATION_SITES) == {name for name, _ in station_groups()}
    for site in STATION_SITES.values():
        assert -90 <= site.latitude <= 90 and -180 <= site.longitude <= 180


@pytest.mark.parametrize("source", [MapSource(), MapSource(Path("local-map.png"))])
@pytest.mark.parametrize("size", [(40, 10), (74, 14), (104, 28), (256, 80)])
def test_labels_are_disjoint_and_every_marker_and_label_is_clickable(source, size):
    layout = map_layout(*size, source)
    assert len(layout.markers) == 8
    occupied = set()
    for marker in layout.markers:
        assert layout.hit(marker.x + layout.left, marker.y + layout.top) == marker.group
        cells = {(x, marker.label_y) for x in range(marker.label_x, marker.label_x + len(marker.label))}
        assert not occupied.intersection(cells)
        occupied.update(cells)
        for x, y in cells:
            assert 0 <= x < layout.width and 0 <= y < layout.height
            assert layout.hit(x + layout.left, y + layout.top) == marker.group
    assert layout.hit(-1, -1) is None
    assert layout.hit(size[0] + 1, size[1] + 1) is None
    northwood, hamburg = layout.markers[:2]
    assert (northwood.x, northwood.y) != (hamburg.x, hamburg.y)


def test_local_asset_validation_and_crop(ultimaps_asset):
    source = mapassets.map_source()
    assert source.path == ultimaps_asset
    assert source.credit == "Map: Ultimaps.com"
    assert mapassets.ultimaps_image(ultimaps_asset).size == (3540, 2328)
    assert source.aspect == pytest.approx(1.5207, abs=0.001)


def test_missing_or_invalid_ultimaps_uses_packaged_natural_earth():
    assert not mapassets.map_source().ultimaps
    path = mapassets.local_ultimaps_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not an image")
    assert not mapassets.map_source().ultimaps
    Image.new("RGB", (20, 20)).save(path)
    assert not mapassets.map_source().ultimaps
    assert worldmap.LAND_MASK.is_file()


def test_mercator_calibration_and_projection_edges():
    source = MapSource(Path("ultimaps.png"))
    # Reference centers read from the user's SVG; station-area approximations
    # need not match surveyed coordinates to sub-pixel precision.
    x, y = project_normalized(1.35, 103.82, source)
    assert x * 1180 == pytest.approx(930.2525, abs=0.2)
    assert y * mapassets.ULTIMAPS_HEIGHT == pytest.approx(544.648, abs=0.2)
    _, y = project_normalized(54.23, -4.55, source)
    assert y * mapassets.ULTIMAPS_HEIGHT == pytest.approx(336.6825, abs=0.2)
    for latitude, longitude in ((90, 180), (-90, -180), (0, 0)):
        for mode in (MapSource(), source):
            x, y = project_site(latitude, longitude, 100, 50, mode)
            assert 0 <= x < 100 and 0 <= y < 50


def test_native_image_is_bounded_and_geographic_points_match_hit_targets(ultimaps_asset):
    source = mapassets.map_source()
    layout = map_layout(104, 28, source)
    image = native_map_image(layout, source, 0, 12, 24)
    assert image.width > layout.width * 8
    assert image.height > layout.height * 8
    assert image.width <= 2048 and image.height <= 1536
    for group, (name, _) in enumerate(station_groups()):
        site = STATION_SITES[name]
        px, py = project_site(site.latitude, site.longitude, layout.width * 12, layout.height * 24, source)
        assert layout.hit(px // 12 + layout.left, py // 24 + layout.top) == group
    huge = native_map_image(layout, source, 0, 128, 256)
    assert huge.width <= 2048 and huge.height <= 1536


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
@pytest.mark.parametrize("target", ["marker", "label"])
def test_map_click_opens_frequency_popup_then_tunes(ultimaps_asset, size, target):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=size) as pilot:
            await pilot.press("w")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker) and app.screen.map_view)
            world = app.screen.query_one(StationMap)
            layout = world.layout_map
            marker = layout.markers[1]
            assert world.source.ultimaps and world._native is None
            assert len(layout.markers) == 8
            assert app.screen.query_one("#picker-actions").region.bottom <= size[1]
            text = str(app.screen.query_one("#map-caption").render())
            assert "Map: Ultimaps.com" in text
            assert not rx.active
            x, y = (marker.x, marker.y) if target == "marker" else (marker.label_x + 2, marker.label_y)
            await pilot.click("#station-map", offset=(layout.left + x, layout.top + y))
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            assert app.screen.indices == [4, 5, 6]
            assert not rx.active
            await pilot.click("#frequency-4")
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            assert rx.snapshot.frequency_hz == STATIONS[4].dial_hz
            assert rx.settings.shift_hz == 850 and not rx.auto_decode

    asyncio.run(scenario())


def test_toolbar_world_map_button_opens_without_radio():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.click("#world-map")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker) and app.screen.map_view)
            assert not rx.active
            await pilot.press("escape")
            assert not rx.active

    asyncio.run(scenario())


def test_tiny_terminal_can_switch_to_station_tiles():
    async def scenario():
        app = WXApp(Receiver(demo=True))
        async with app.run_test(size=(60, 18)) as pilot:
            await pilot.press("w")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            world = app.screen.query_one(StationMap)
            assert "more space" in world.render().plain
            assert not world._map_drawn
            assert app.screen.query_one("#picker-actions").region.bottom <= 18
            await pilot.press("f")
            assert not app.screen.map_view
            await pilot.press("escape")

    asyncio.run(scenario())


def test_missing_fallback_asset_keeps_tiles_available(monkeypatch, tmp_path):
    monkeypatch.setattr(worldmap, "LAND_MASK", tmp_path / "missing.png")
    worldmap.land_pixels.cache_clear()

    async def scenario():
        app = WXApp(Receiver(demo=True))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("w")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            world = app.screen.query_one(StationMap)
            assert "unavailable" in world.render().plain
            assert not world._map_drawn
            await pilot.press("f", "enter")
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            assert app.screen.indices == [0, 1, 2, 3]
            assert not app.receiver.active

    try:
        asyncio.run(scenario())
    finally:
        worldmap.land_pixels.cache_clear()


def test_keyboard_all_numbered_stations_arrows_back_tiles_and_cancel():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            await pilot.click("#picker-map")
            await ready(pilot, lambda: app.screen.map_view)
            for group, (_, indices) in enumerate(station_groups()):
                await pilot.press(str(group + 1))
                await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
                assert app.screen.indices == indices
                assert not rx.active
                await pilot.press("escape")
                await ready(pilot, lambda: isinstance(app.screen, StationPicker))
                assert app.screen.map_view
            world = app.screen.query_one(StationMap)
            before = world.selected
            world.focus()
            await pilot.press("right")
            assert world.selected == (before + 1) % 8
            await pilot.press("enter")
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            await pilot.press("escape", "f")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker) and not app.screen.map_view)
            await pilot.press("w")
            assert app.screen.map_view
            await pilot.press("escape")
            assert not rx.active

    asyncio.run(scenario())


def test_map_selection_keeps_unsaved_chart_until_save_discard_confirmation():
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=False)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset", Select).value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            rx.raster.append([np.zeros(rx.raster.width, np.uint8)])
            raster = rx.raster
            await pilot.press("w", "2")
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            await pilot.click("#frequency-4")
            await ready(pilot, lambda: isinstance(app.screen, Question))
            assert rx.raster is raster and rx.snapshot.frequency_hz == STATIONS[2].dial_hz
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert rx.raster is raster
            assert app.query_one("#preset", Select).value == 2
            app._saved = app._token()

    asyncio.run(scenario())


def test_map_entry_is_blocked_while_scanning(monkeypatch):
    async def scenario():
        rx = Receiver(demo=True)
        monkeypatch.setattr(rx, "_measure_candidate", lambda *args: rx._scan_cancel.wait(5) and None)
        app = WXApp(rx)
        async with app.run_test(size=(120, 40)) as pilot:
            app.action_scan()
            await ready(pilot, lambda: rx.scanning and not app._busy)
            app.action_world_map()
            await pilot.pause()
            assert not isinstance(app.screen, StationPicker)
            assert "Cancel the preset scan" in str(app.query_one("#notice").render())
            app.action_scan()
            await ready(pilot, lambda: not rx.scanning)

    asyncio.run(scenario())


def test_native_widget_receives_real_pixels_resizes_and_releases(monkeypatch, ultimaps_asset):
    class FakeMapImage(Widget):
        def __init__(self):
            super().__init__(id="map-native")
            self.image = None

    monkeypatch.setattr(worldmap, "native_map_widget", FakeMapImage)

    async def scenario():
        rx = Receiver(demo=True)
        preview = PixelPreview(FakeImage(), 8, 16, id="fax")
        app = WXApp(rx, preview=preview)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("w")
            await ready(pilot, lambda: isinstance(app.screen, StationPicker))
            world = app.screen.query_one(StationMap)
            await ready(pilot, lambda: world._native is not None and world._native.image is not None)
            native = world._native
            assert native.image.width > world.layout_map.width
            old_size = native.image.size
            await pilot.resize_terminal(100, 34)
            await pilot.pause()
            assert native.image.size != old_size
            layout = world.layout_map
            marker = layout.markers[2]
            # Click the child pixel image, using screen-space bubbling to hit the parent map.
            await pilot.click("#map-native", offset=(marker.label_x + 1, marker.label_y))
            await ready(pilot, lambda: isinstance(app.screen, FrequencyChoices))
            assert app.screen.indices == station_groups()[2][1]
            assert not rx.active
            await pilot.press("escape", "escape")
            await pilot.pause()
            assert native.image is None

    asyncio.run(scenario())
