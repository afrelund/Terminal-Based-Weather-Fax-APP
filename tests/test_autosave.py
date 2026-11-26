import asyncio
import json
import threading
import time

import numpy as np
import pytest
from PIL import Image
from test_terminal import ready
from textual.widgets import Checkbox, Input

from wxfax import autosave as module
from wxfax.autosave import AutoSaver, load_enabled, preference_path, save_enabled
from wxfax.image import Raster
from wxfax.receiver import Receiver
from wxfax.terminal import Question, WXApp


def add_rows(raster, count=2):
    raster.append([np.arange(raster.width, dtype=np.uint8) for _ in range(count)])


def pictures(app):
    return [path for path in app.autosaver.directory.glob("*.png") if not path.name.startswith(".")]


def test_default_enabled_and_preference_validation(monkeypatch):
    monkeypatch.delenv("WX_AUTOSAVE")
    assert load_enabled() == (True, "")
    save_enabled(False)
    assert load_enabled() == (False, "")
    assert preference_path().stat().st_mode & 0o777 == 0o600
    preference_path().write_text('{"enabled":"yes"}')
    enabled, error = load_enabled()
    assert not enabled and error
    save_enabled(True)
    assert load_enabled() == (True, "")


def test_autosave_one_path_per_chart_and_demo_separation(tmp_path):
    async def scenario():
        saver = AutoSaver(tmp_path / "pictures", demo=True)
        first = Raster(904)
        assert await saver.save(first, (0, 0, False), {}) is None
        assert not saver.directory.exists()
        add_rows(first)
        saved = await saver.save(first, (3, 1000, True), {"USB dial Hz": "8038100"})
        assert saved is not None
        assert saved.path.parent == tmp_path / "pictures/demo"
        assert "DEMO-NOT-WEATHER" in saved.path.name and "8038100Hz" in saved.path.name
        with Image.open(saved.path) as image:
            np.testing.assert_array_equal(np.asarray(image), first.render(3, 1000, True)[0])
        add_rows(first, 1)
        update = await saver.save(first, (0, 0, False), {})
        assert update.path == saved.path and update.height == 3
        other = Raster(904)
        add_rows(other)
        second = await saver.save(other, (0, 0, False), {})
        assert second.path != saved.path
        assert len(list(saver.directory.glob("*.png"))) == 2

    asyncio.run(scenario())


def test_actual_synthetic_fax_completion_is_saved(monkeypatch, tmp_path):
    import wxfax.receiver as receiver_module

    original = receiver_module.synthetic_audio
    monkeypatch.setattr(
        receiver_module,
        "synthetic_audio",
        lambda image, settings: original(np.full((3, settings.width), 127, np.uint8), settings),
    )

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(
                pilot,
                lambda: len(pictures(app)) >= 1 and not app._autosave_running,
                seconds=5,
            )
            first_picture = pictures(app)[0]
            app.action_auto_decode()
            await ready(pilot, lambda: not app._busy and not rx.decoding)
            assert not rx.auto_decode and rx.active
            with Image.open(first_picture) as image:
                assert image.height >= 3
                assert image.info["State at export"] == "COMPLETE"

    asyncio.run(scenario())


def test_manual_saved_token_does_not_skip_archive_before_replacement(tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)) as pilot:
            rx._publish(state="TUNED")
            add_rows(rx.raster)
            app._saved = app._token()  # A successful manual export is tracked independently.
            app._request("clear")
            await ready(pilot, lambda: not app._busy and rx.raster.height == 0)
            assert len(pictures(app)) == 1

    asyncio.run(scenario())


def test_failed_update_preserves_last_checkpoint(monkeypatch, tmp_path):
    async def scenario():
        saver, raster = AutoSaver(tmp_path), Raster(904)
        add_rows(raster)
        previous = await saver.save(raster, (0, 0, False), {})
        content = previous.path.read_bytes()

        def fail(*args):
            raise OSError("disk full")

        monkeypatch.setattr(module, "save_png", fail)
        add_rows(raster)
        with pytest.raises(OSError, match="disk full"):
            await saver.save(raster, (0, 0, False), {})
        assert previous.path.read_bytes() == content
        assert list(tmp_path.glob("*.png")) == [previous.path]

    asyncio.run(scenario())


def test_canceled_writer_finishes_before_new_snapshot(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    original = module.save_png
    calls = []

    def delayed(path, pixels, metadata):
        calls.append(len(pixels))
        if len(calls) == 1:
            entered.set()
            assert release.wait(3)
        original(path, pixels, metadata)

    monkeypatch.setattr(module, "save_png", delayed)

    async def scenario():
        saver, raster = AutoSaver(tmp_path), Raster(904)
        add_rows(raster, 1)
        first = asyncio.create_task(saver.save(raster, (0, 0, False), {}))
        assert await asyncio.to_thread(entered.wait, 2)
        first.cancel()
        add_rows(raster, 1)
        second = asyncio.create_task(saver.save(raster, (0, 0, False), {}))
        try:
            await asyncio.sleep(0.05)
            assert calls == [1]
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        saved = await second
        assert calls == [1, 2]
        with Image.open(saved.path) as image:
            assert image.size == (904, 2)

    asyncio.run(scenario())


@pytest.mark.parametrize("state", ["COMPLETE", "FAULT", "IMAGE LIMIT"])
def test_terminal_end_states_autosave_corrected_image(state, tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)) as pilot:
            assert app.query_one("#autosave", Checkbox).value
            assert not pictures(app)
            add_rows(rx.raster, 8)
            app.query_one("#align", Input).value = "5"
            app.query_one("#slant", Input).value = "1000"
            app.query_one("#invert", Checkbox).value = True
            rx._publish(state=state, frequency_hz=8038100)
            app.refresh_receiver()
            await ready(pilot, lambda: len(pictures(app)) == 1 and not app._autosave_running)
            path = pictures(app)[0]
            with Image.open(path) as image:
                np.testing.assert_array_equal(np.asarray(image), rx.raster.render(5, 1000, True)[0])
                assert image.info["State at export"] == state
                assert "NOT WEATHER DATA" in image.info["Source"]
            assert app._saved == app._token()
            add_rows(rx.raster, 1)
            app.refresh_receiver()
            await ready(pilot, lambda: app._saved == app._token() and not app._autosave_running)
            assert pictures(app) == [path]
            with Image.open(path) as image:
                assert image.height == 9

    asyncio.run(scenario())


def test_periodic_checkpoint_and_disable_preference(tmp_path, monkeypatch):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)) as pilot:
            rx._publish(state="receiving")
            add_rows(rx.raster)
            app.refresh_receiver()
            await pilot.pause()
            assert not pictures(app)
            app._last_auto_attempt = time.monotonic() - 31
            app.refresh_receiver()
            await ready(pilot, lambda: len(pictures(app)) == 1 and not app._autosave_running)
            app.query_one("#autosave", Checkbox).value = False
            await ready(pilot, lambda: not app.autosave_enabled and preference_path().exists())
            monkeypatch.delenv("WX_AUTOSAVE")
            assert load_enabled() == (False, "")
            assert json.loads(preference_path().read_text()) == {"enabled": False}

    asyncio.run(scenario())


def test_stop_decoding_autosaves_without_releasing_frequency(tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(pilot, lambda: rx.raster.height >= 16)
            app.action_auto_decode()
            await ready(
                pilot, lambda: not rx.decoding and not app._busy and len(pictures(app)) == 1
            )
            assert rx.active and rx.snapshot.frequency_hz == 8038100
            with Image.open(pictures(app)[0]) as image:
                assert image.height == rx.raster.height

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["clear", "quit", "tune"])
def test_image_saved_before_replacement_or_quit(operation, tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)) as pilot:
            rx._publish(state="TUNED")
            add_rows(rx.raster)
            if operation == "tune":
                app.query_one("#preset").value = 2
            else:
                app._request(operation)
            await ready(pilot, lambda: len(pictures(app)) == 1 and not app._busy)
            assert not isinstance(app.screen, Question)
            with Image.open(pictures(app)[0]) as image:
                assert image.size == (1809, 2)
            if operation != "quit":
                await ready(pilot, lambda: rx.raster.height == 0)

    asyncio.run(scenario())


def test_failed_autosave_keeps_discard_prompt_and_image(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("must stay untouched")

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=blocked)
        async with app.run_test(size=(120, 40)) as pilot:
            rx._publish(state="TUNED")
            add_rows(rx.raster)
            app._request("clear")
            await ready(pilot, lambda: isinstance(app.screen, Question))
            assert "failed" in app._autosave_status.lower()
            assert app._saved is None and rx.raster.height == 2
            await pilot.click("#cancel")
            await ready(pilot, lambda: not app._busy)
            assert rx.raster.height == 2
            assert blocked.read_text() == "must stay untouched"
            app.autosave_enabled = False

    asyncio.run(scenario())


def test_saved_revision_is_not_overstated(monkeypatch, tmp_path):
    original = module.save_png

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)):
            rx._publish(state="receiving")
            add_rows(rx.raster, 1)

            def append_while_writing(path, pixels, metadata):
                add_rows(rx.raster, 1)
                original(path, pixels, metadata)

            with monkeypatch.context() as scoped:
                scoped.setattr(module, "save_png", append_while_writing)
                assert await app._autosave_now("test checkpoint")
            assert app._saved != app._token()
            with Image.open(pictures(app)[0]) as image:
                assert image.height == 1

    asyncio.run(scenario())


def test_close_saves_last_snapshot_without_a_dialog(tmp_path):
    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path / "pictures")
        async with app.run_test(size=(120, 40)):
            rx._publish(state="receiving")
            add_rows(rx.raster, 1)
            app.query_one("#align", Input).value = "7"
            app.refresh_receiver()
        assert len(pictures(app)) == 1
        with Image.open(pictures(app)[0]) as image:
            np.testing.assert_array_equal(np.asarray(image), rx.raster.render(7)[0])

    asyncio.run(scenario())
