"""Run inside the WX-only Kitty; an external verifier captures this window."""

import asyncio
import json
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path

import numpy as np
from PIL import Image
from textual.widgets import Button, Input, Select

from wxfax.pixels import PixelPreview, make_preview
from wxfax.receiver import Receiver
from wxfax.terminal import SavePath, WXApp

output = Path(sys.argv[1])


def forbidden():
    raise AssertionError("Pixel verification must not access hardware")


class VerificationApp(WXApp):
    def on_mount(self):
        super().on_mount()
        self.run_worker(self.verify(), group="verification")

    async def until(self, predicate, seconds=60):
        end = time.monotonic() + seconds
        while not predicate():
            if time.monotonic() > end:
                raise TimeoutError("Native pixel verification timed out")
            if self.receiver.snapshot.state == "FAULT":
                raise AssertionError(self.receiver.snapshot.message)
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)

    async def verify(self):
        try:
            assert isinstance(self.preview, PixelPreview), "Kitty pixel backend was not selected"
            assert not self.receiver.active
            self.query_one("#preset", Select).value = 2
            await self.until(lambda: self.receiver.snapshot.state == "TUNED")
            self.action_auto_decode()
            await self.until(lambda: self.receiver.raster.height >= 320)
            self.action_auto_decode()
            await self.until(lambda: not self.receiver.decoding and not self._busy)
            self.refresh_receiver()
            await asyncio.sleep(0.5)
            pixels, _ = self.receiver.raster.render()
            self.action_save_image()
            await self.until(lambda: isinstance(self.screen, SavePath))
            path = output / "native-export.png"
            self.screen.query_one("#save-path", Input).value = str(path)
            self.screen.query_one("#save-confirm", Button).press()
            await self.until(lambda: path.exists() and not self._busy)
            with Image.open(path) as image:
                np.testing.assert_array_equal(np.asarray(image), pixels)
            geometry = self.preview.geometry
            assert geometry is not None
            assert geometry.rows <= self.preview.scrollable_content_region.height
            assert self.preview.region.x >= self.query_one("#tools").region.right
            (output / "report.json").write_text(
                json.dumps(
                    {
                        "status": "ready",
                        "renderer": self.preview.renderer_label,
                        "image_widget": type(self.preview._image_widget).__name__,
                        "decoded_size": [pixels.shape[1], pixels.shape[0]],
                        "display_geometry": asdict(geometry),
                        "chart_region": list(self.preview.region),
                        "toolbar_region": list(self.query_one("#tools").region),
                    },
                    indent=2,
                )
            )
            await self.until(lambda: (output / "close").exists(), seconds=90)
            self.action_quit_safe()
        except Exception:
            (output / "error.txt").write_text(traceback.format_exc())
            self.receiver.stop()
            self.exit(return_code=1)


preview = make_preview()
VerificationApp(
    Receiver(demo=True, radio_factory=forbidden, audio_factory=forbidden),
    preview=preview,
    autosave_directory=output / "autosaves",
).run()
