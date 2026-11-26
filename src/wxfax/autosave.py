from __future__ import annotations

import asyncio
import json
import os
import tempfile
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .image import Raster, save_png

CHECKPOINT_SECONDS = 30.0


def preference_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return base / "wxfax" / "autosave.json"


def default_directory() -> Path:
    return Path(os.environ.get("WX_AUTOSAVE_DIR", str(Path.home() / "Pictures" / "WXFAX")))


def load_enabled() -> tuple[bool, str]:
    override = os.environ.get("WX_AUTOSAVE")
    if override in ("0", "1"):
        return override == "1", ""
    path = preference_path()
    if not path.exists():
        return True, ""
    try:
        value = json.loads(path.read_text())["enabled"]
        if not isinstance(value, bool):
            raise ValueError("enabled must be a boolean")
        return value, ""
    except (OSError, ValueError, KeyError, TypeError):
        return False, "Invalid Auto save preference; disabled until explicitly enabled."


def save_enabled(enabled: bool) -> None:
    path = preference_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, prefix=".autosave-", delete=False
        ) as stream:
            temporary = stream.name
            json.dump({"enabled": enabled}, stream)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


@dataclass(frozen=True)
class SavedPicture:
    path: Path
    revision: int
    width: int
    height: int


class AutoSaver:
    """One unique destination per chart, with at most one encoding/write at a time."""

    def __init__(self, directory: Path | None = None, demo: bool = False):
        self.directory = directory if directory is not None else default_directory()
        if demo:
            self.directory = self.directory / "demo"
        self.demo = demo
        self._paths: weakref.WeakKeyDictionary[Raster, Path] = weakref.WeakKeyDictionary()
        self._gate = asyncio.Lock()

    async def save(
        self, raster: Raster, corrections: tuple[int, float, bool], metadata: dict[str, str]
    ) -> SavedPicture | None:
        async with self._gate:
            job = asyncio.create_task(
                asyncio.to_thread(self._write, raster, corrections, dict(metadata))
            )
            try:
                return await asyncio.shield(job)
            except asyncio.CancelledError:
                # Hold the gate until disk I/O really ends; a final save must not
                # race a canceled worker that is still writing an older snapshot.
                await job
                raise

    def _write(
        self, raster: Raster, corrections: tuple[int, float, bool], metadata: dict[str, str]
    ) -> SavedPicture | None:
        pixels, revision = raster.render(*corrections)
        if not pixels.size:
            return None
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._paths.get(raster)
        if path is None:
            prefix = "DEMO-NOT-WEATHER" if self.demo else "WX"
            try:
                frequency = int(metadata.get("USB dial Hz", "0"))
            except ValueError:
                frequency = 0
            while True:
                name = (
                    f"{prefix}-{datetime.now(UTC):%Y%m%d-%H%M%SZ}-"
                    f"{max(0, frequency)}Hz-{uuid4().hex[:12]}.png"
                )
                candidate = self.directory / name
                if not candidate.exists():
                    path = candidate
                    break
            self._paths[raster] = path
        save_png(path, pixels, metadata)
        return SavedPicture(path, revision, pixels.shape[1], pixels.shape[0])
