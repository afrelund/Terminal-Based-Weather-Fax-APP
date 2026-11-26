from __future__ import annotations

from dataclasses import dataclass

WORLDWIDE = "https://www.weather.gov/media/marine/rfax.pdf"
REFERENCE_DATE = "2026-11-21"


@dataclass(frozen=True)
class Station:
    name: str
    published_hz: int
    source: str = WORLDWIDE
    shift_hz: float = 800
    notes: str = "Reference preset, not a live activity report. Consult the UTC schedule."

    @property
    def dial_hz(self) -> int:
        return self.published_hz - 1900

    @property
    def label(self) -> str:
        return f"{self.name} — {self.published_hz / 1000:g} kHz"


def _group(
    name: str, frequencies: list[float], source: str = WORLDWIDE, shift: float = 800
) -> list[Station]:
    return [Station(name, round(frequency * 1000), source, shift) for frequency in frequencies]


# Assigned frequencies, NOT USB dial values. All entries use the -1900 Hz convention.
# NOAA worldwide edition 2025-03-07; underlying station schedules have older dates.
STATIONS = [
    *_group("Northwood UK / GYA", [2618.5, 4610, 8040, 11086.5]),
    *_group("Hamburg / DDH3-DDK3-DDK6", [3855, 7880, 13882.5], shift=850),
    *_group("Tokyo / JMH", [3622.5, 7795, 13988.5]),
    *_group(
        "Boston / NMF", [4235, 6340.5, 9110, 12750], "https://tgftp.nws.noaa.gov/fax/hfmarsh.txt"
    ),
    *_group(
        "New Orleans / NMG",
        [4317.9, 8503.9, 12789.9, 17146.4],
        "https://tgftp.nws.noaa.gov/fax/hfgulf.txt",
    ),
    *_group(
        "California / Point Reyes / NMC",
        [4346, 8682, 12786, 17151.2, 22527],
        "https://tgftp.nws.noaa.gov/fax/hfreyes.txt",
    ),
    *_group("Kodiak / NOJ", [2054, 4298, 8459, 12412.5], "https://tgftp.nws.noaa.gov/fax/hfak.txt"),
    *_group("Honolulu / KVM70", [9982.5, 11090, 16135], "https://tgftp.nws.noaa.gov/fax/hfhi.txt"),
]


@dataclass(frozen=True)
class StationSite:
    label: str
    latitude: float
    longitude: float


# Approximate station/city areas for orientation, not surveyed antenna sites.
# Names correspond to the station groups in the bundled NOAA reference.
STATION_SITES = {
    "Northwood UK / GYA": StationSite("Northwood", 51.6, -0.4),
    "Hamburg / DDH3-DDK3-DDK6": StationSite("Hamburg", 53.7, 9.8),
    "Tokyo / JMH": StationSite("Tokyo", 35.7, 139.8),
    "Boston / NMF": StationSite("Boston", 42.4, -71.1),
    "New Orleans / NMG": StationSite("N.Orleans", 30.0, -90.1),
    "California / Point Reyes / NMC": StationSite("Pt.Reyes", 38.0, -122.7),
    "Kodiak / NOJ": StationSite("Kodiak", 57.8, -152.4),
    "Honolulu / KVM70": StationSite("Honolulu", 21.3, -157.9),
}


def station_groups() -> list[tuple[str, list[int]]]:
    groups: dict[str, list[int]] = {}
    for index, station in enumerate(STATIONS):
        groups.setdefault(station.name, []).append(index)
    return list(groups.items())
