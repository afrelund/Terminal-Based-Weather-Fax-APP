import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from ftdxscan.audio import PipeWireCapture
from ftdxscan.cat import CatRadio
from PyQt6.QtWidgets import QApplication


@pytest.fixture(autouse=True)
def forbid_real_hardware(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must never access radio or USB capture")

    monkeypatch.setattr(CatRadio, "open", forbidden)
    monkeypatch.setattr(PipeWireCapture, "start", forbidden)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("WX_AUTOSAVE_DIR", str(tmp_path / "autosaves"))
    monkeypatch.setenv("WX_AUTOSAVE", "0")


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])
