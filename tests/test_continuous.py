import asyncio
import threading
import time

import numpy as np
import pytest
from ftdxscan.audio import AudioFrame
from PIL import Image
from test_decoder import apt_audio
from test_engine import Radio, wait_until
from test_terminal import ready

from wxfax import autosave as save_module
from wxfax.decoder import DecoderSettings
from wxfax.receiver import CompletedPage, Receiver
from wxfax.synthetic import synthetic_audio
from wxfax.terminal import WXApp


def completed_pictures(app):
    found = []
    for path in app.autosaver.directory.glob("*.png"):
        if path.name.startswith("."):
            continue
        with Image.open(path) as image:
            if image.info.get("State at export") == "COMPLETE":
                found.append(path)
    return found


def demo_sequence(monkeypatch, stop_tail=False):
    import wxfax.receiver as module

    state = {"calls": [], "prefix": False}

    def stream(image, settings):
        number = len(state["calls"])
        state["calls"].append(number)
        if number and stop_tail:
            state["prefix"] = True
            # Remaining FM-keyed stop signal, followed by silence: NOT a new header.
            t = np.arange(48000 * 5)
            level = ((t * 900 // 48000) % 2 == 0).astype(float)
            signal = 0.7 * np.cos(np.cumsum(2 * np.pi * (1500 + 800 * level) / 48000))
            for offset in range(0, len(signal), 4800):
                yield signal[offset : offset + 4800]
            for _ in range(50):
                yield np.zeros(4800)
            state["prefix"] = False
        shade = 50 if number % 2 == 0 else 180
        yield from synthetic_audio(np.full((4, settings.width), shade, np.uint8), settings)

    monkeypatch.setattr(module, "synthetic_audio", stream)
    return state


@pytest.mark.parametrize("cancel", ["off", "stop", "retune", "manual"])
def test_stale_completion_cannot_rearm(monkeypatch, cancel):
    demo_sequence(monkeypatch)
    rx = Receiver(demo=True)
    try:
        rx.select_frequency(8038100, DecoderSettings(ioc=288), "demo", auto_decode=True)
        wait_until(lambda: rx.completed_page is not None)
        page = rx.completed_page
        assert not rx.resume_after_save(CompletedPage(page.version, page.raster))
        if cancel == "off":
            rx.set_auto_decode(False)
        elif cancel == "stop":
            rx.stop()
        elif cancel == "retune":
            rx.select_frequency(4608100, DecoderSettings(ioc=288), "other")
        else:
            rx.manual_start()
        assert not rx.resume_after_save(page)
    finally:
        rx.stop()
        rx._thread.join(4)


def test_resume_is_one_shot_and_clears_manual_header_bypass(monkeypatch):
    demo_sequence(monkeypatch, stop_tail=True)
    rx = Receiver(demo=True)
    try:
        rx.select_frequency(
            8038100, DecoderSettings(ioc=288, auto_sync=False), "manual", auto_decode=True
        )
        wait_until(lambda: rx.completed_page is not None)
        page = rx.completed_page
        with rx._lock:
            rx._force.set()
            assert rx.resume_after_save(page)
            assert not rx._force.is_set()
        assert not rx.resume_after_save(page)
        wait_until(lambda: rx.raster is not page.raster)
        assert rx.settings.auto_sync
        time.sleep(0.15)
        assert rx.raster.height == 0
    finally:
        rx.stop()
        rx._thread.join(4)


def test_two_pages_saved_and_stop_tail_does_not_make_a_page(monkeypatch, tmp_path):
    state = demo_sequence(monkeypatch, stop_tail=True)

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(
                pilot,
                lambda: (
                    len(completed_pictures(app)) >= 1
                    and len(state["calls"]) >= 2
                    and state["prefix"]
                ),
                seconds=6,
            )
            assert rx.raster.height == 0
            assert len(completed_pictures(app)) == 1
            await ready(pilot, lambda: len(completed_pictures(app)) >= 2, seconds=6)
            assert app._continuous_armed
            app.action_auto_decode()
            await ready(pilot, lambda: not app._busy and not rx.decoding)
            saved = completed_pictures(app)
            assert len(saved) >= 2
            assert len({path.name for path in saved}) == len(saved)
            shades = set()
            for path in saved:
                with Image.open(path) as image:
                    pixels = np.asarray(image).astype(float)
                    for shade in (50, 180):
                        if np.any(np.mean(abs(pixels - shade), axis=1) < 3):
                            shades.add(shade)
            assert shades == {50, 180}
            assert rx.snapshot.frequency_hz == 8038100

    asyncio.run(scenario())


class Capture:
    def __init__(self, number):
        self.dropped = 0
        self.frames = iter(
            synthetic_audio(
                np.full((4, 1809), 50 + 100 * (number % 2), np.uint8), DecoderSettings()
            )
        )

    def start(self):
        pass

    def reset_epoch(self):
        return 1

    def read_frame(self, epoch, not_before, timeout=2):
        time.sleep(0.002)
        samples = next(self.frames)
        end = time.monotonic()
        return AudioFrame(samples, end - 0.1, end, epoch)

    def stop(self):
        pass


def test_continuation_never_retunes_radio(tmp_path):
    radio, captures = Radio(), []

    def make_capture():
        capture = Capture(len(captures))
        captures.append(capture)
        return capture

    async def scenario():
        rx = Receiver(radio_factory=lambda: radio, audio_factory=make_capture)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(pilot, lambda: len(completed_pictures(app)) >= 2, seconds=6)
            app.action_auto_decode()
            await ready(pilot, lambda: not app._busy and not rx.decoding)
            assert len(captures) >= 2
            assert [event for event in radio.events if isinstance(event, tuple)] == [
                ("tune", 8038100, "USB")
            ]
            assert "restore" not in radio.events

    asyncio.run(scenario())
    assert radio.events[-2:] == ["restore", "close"]


@pytest.mark.parametrize("ending", ["detuned-stop", "silence", "next-header"])
def test_imperfect_page_boundary_saves_and_rearms(tmp_path, ending):
    settings = DecoderSettings()
    first = list(synthetic_audio(np.full((8, settings.width), 50, np.uint8), settings))
    # Omit the ideal 1.5-second stop and final 0.1-second flush.
    frames = first[:-16]
    if ending == "detuned-stop":
        tail = apt_audio(460, offset=200)
    elif ending == "silence":
        tail = np.zeros(48000 * 6)
    else:
        tail = apt_audio(300)
    frames.extend(tail[pos : pos + 4800] for pos in range(0, len(tail), 4800))
    frames.extend(synthetic_audio(np.full((4, settings.width), 180, np.uint8), settings))
    stream = iter(frames)
    radio = Radio()

    class ContinuousCapture:
        dropped = 0

        def start(self):
            pass

        def reset_epoch(self):
            return 1

        def stop(self):
            pass

        def read_frame(self, epoch, not_before, timeout=2):
            time.sleep(0.01)
            samples = next(stream, np.zeros(4800))
            end = time.monotonic()
            return AudioFrame(samples, end - 0.1, end, epoch)

    async def scenario():
        rx = Receiver(radio_factory=lambda: radio, audio_factory=ContinuousCapture)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(pilot, lambda: len(completed_pictures(app)) >= 2, seconds=8)
            app.action_auto_decode()
            await ready(pilot, lambda: not app._busy and not rx.decoding)
            pictures = sorted(completed_pictures(app), key=lambda path: path.stat().st_mtime_ns)
            assert len(pictures) == 2
            for path, shade, other in zip(pictures, (50, 180), (180, 50), strict=True):
                with Image.open(path) as image:
                    pixels = np.asarray(image).astype(float)
                    assert np.any(np.mean(abs(pixels - shade), axis=1) < 3)
                    assert not np.any(np.mean(abs(pixels - other), axis=1) < 3)
            assert [event for event in radio.events if isinstance(event, tuple)] == [
                ("tune", 8038100, "USB")
            ]

    asyncio.run(scenario())


def test_failed_save_pauses_without_replacing_chart(monkeypatch, tmp_path):
    state = demo_sequence(monkeypatch)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(save_module, "save_png", fail)

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(
                pilot,
                lambda: (
                    rx.snapshot.state == "COMPLETE"
                    and not app._autosave_running
                    and not app._continuous_armed
                ),
                seconds=5,
            )
            page = rx.raster
            assert page.height > 0 and not rx.auto_decode
            await pilot.pause(0.5)
            assert rx.raster is page
            assert len(state["calls"]) == 1
            assert "paused" in app._autosave_status.lower()
            app.autosave_enabled = False

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["off", "release", "retune"])
def test_control_during_slow_save_cancels_old_handoff(monkeypatch, tmp_path, operation):
    state = demo_sequence(monkeypatch, stop_tail=True)
    entered, release = threading.Event(), threading.Event()
    original = save_module.save_png

    def delayed(path, pixels, metadata):
        if metadata.get("State at export") == "COMPLETE" and not entered.is_set():
            entered.set()
            assert release.wait(5)
        original(path, pixels, metadata)

    monkeypatch.setattr(save_module, "save_png", delayed)

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=True, autosave_directory=tmp_path)
        async with app.run_test(size=(120, 40)) as pilot:
            try:
                app.query_one("#preset").value = 2
                await ready(pilot, lambda: rx.snapshot.state == "TUNED")
                app.action_auto_decode()
                await ready(pilot, entered.is_set, seconds=5)
                if operation == "off":
                    app.action_auto_decode()
                elif operation == "release":
                    app.action_release()
                else:
                    app.query_one("#preset").value = 1
                await pilot.pause(0.05)
                assert not app._continuous_armed
                release.set()
                await ready(pilot, lambda: not app._busy and not app._autosave_running)
                if operation == "retune":
                    await ready(pilot, lambda: rx.snapshot.frequency_hz == 4608100)
                    app.action_auto_decode()
                    await ready(pilot, lambda: not app._busy and not rx.decoding)
                    assert len(state["calls"]) <= 2
                else:
                    await pilot.pause(0.5)
                    assert len(state["calls"]) == 1
                    assert not rx.auto_decode
                    if operation == "release":
                        assert not rx.active
            finally:
                release.set()

    asyncio.run(scenario())


def test_disabled_autosave_does_not_auto_replace(monkeypatch):
    state = demo_sequence(monkeypatch)

    async def scenario():
        rx = Receiver(demo=True)
        app = WXApp(rx, autosave=False)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#preset").value = 2
            await ready(pilot, lambda: rx.snapshot.state == "TUNED")
            app.action_auto_decode()
            await ready(
                pilot,
                lambda: rx.snapshot.state == "COMPLETE" and not app._continuous_armed,
                seconds=5,
            )
            assert rx.raster.height > 0 and not rx.auto_decode
            await pilot.pause(0.4)
            assert len(state["calls"]) == 1
            app._saved = app._token()

    asyncio.run(scenario())
