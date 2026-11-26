# WX — terminal weather fax
Receive-only FTdx-10 weather-fax application, independent of SW and MIL.
The blue **WX** dock icon opens a WX-only Kitty terminal with native PNG pixels.
WX uses a blue interface theme; warning colors and grayscale chart data remain separate.
Controls are in the scrollable **left toolbar**; the chart occupies the
full-height **right pane**. Direct `~/.local/bin/wxfax` use in other terminals
keeps a portable block preview where Kitty graphics are unavailable.
The original graphical viewer is optional with `wxfax --gui`.

## Installation

### Requirements

- Python **3.12 or newer**, Git, and Python virtual-environment support.
- The separate **`ftdx10-scanner` version 0.1.0** source checkout or installed
  package, which supplies the `ftdxscan` radio/configuration modules. It is
  required even for demo mode and is **not bundled in this repository**.
  Obtain that dependency before following the installation steps below; this
  repository currently does not provide its download URL.
- A terminal for the default Textual interface. Kitty enables native PNG
  previews; other terminals use a portable block preview.
- For live reception: Linux with a running PipeWire session, `pw-dump` and
  `pw-record` on `PATH`, a Yaesu FTdx-10 connected by USB for CAT and audio,
  permission to access its Enhanced CAT serial port, and a suitable HF antenna.
  Live capture currently uses the Linux PipeWire backend; macOS and Windows
  live reception are not documented or verified.
- The optional graphical viewer needs a working Qt desktop environment.
  Python dependencies, including PyQt6, are declared in `pyproject.toml`.

### Install from source

Clone the app and create an isolated environment:

```bash
git clone https://github.com/afrelund/Terminal-Based-Weather-Fax-APP.git
cd Terminal-Based-Weather-Fax-APP
python3 --version
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

If `python3` is older than 3.12, use an installed Python 3.12+ interpreter
instead when creating the environment. On Ubuntu, install the matching
Python venv package if `venv` is unavailable.

Install the scanner dependency first, replacing the example path with its
actual checkout, then install WX:

```bash
python -m pip install -e /path/to/ftdx10-scanner
python -m pip install -e .
python -m pip check
wxfax --help
```

The scanner checkout must identify itself as version `0.1.0`, as required by
WX. All declared dependencies must be available for your Python version and
platform. If pip cannot find a required version, installation is not complete;
do not bypass dependency checks with `--no-deps`.

**Do not use `pip install -r requirements.lock` for a fresh clone.** That file
is a snapshot of the original Ubuntu environment and contains absolute editable
paths under `/home/andrew`; it is not a portable installation lockfile.

The `wx-terminal` wrapper, private Kitty runtime, and desktop/dock launcher
mentioned elsewhere in this guide belong to the original local setup and are
not installed by this repository. Use the `wxfax` command after installation.
Reactivate the environment with `source .venv/bin/activate` in new shells,
or run `.venv/bin/wxfax` directly from the repository.

## Quick start and usage

### Try without a radio

```bash
wxfax --demo
```

Press **F** to choose a preset, then **A** to turn Auto decode ON, or **M** to
start immediately. Synthetic fax data is decoded without opening radio hardware,
USB capture, or audio output. Demo images are marked **NOT WEATHER DATA**.
Use **Ctrl+S** for a manual PNG export and **Q** to quit. Automatic demo PNGs
are saved under `~/Pictures/WXFAX/demo/`.

For native image previews, run the command directly inside Kitty, outside
tmux/screen. For the optional graphical viewer:

```bash
wxfax --gui --demo
```

### Configure live reception

1. Connect the FTdx-10 USB CAT/audio interface. Release radio ownership in any
   other scanner app first.
2. Identify the **Enhanced** CAT interface under `/dev/serial/by-id/` and the
   radio's USB input `node.name` in `pw-dump` output:

   ```bash
   ls -l /dev/serial/by-id/
   pw-dump
   ```

3. Create `radio.toml` with values for your hardware. The paths below are
   placeholders; replace both the serial device and USB audio source:

   ```toml
   serial_port = "/dev/serial/by-id/usb-Silicon_Labs_CP2105_YOUR_RADIO-if00-port0"
   baud = 38400
   audio_source = "alsa_input.usb-YOUR_RADIO_USB_AUDIO_CODEC-00.analog-stereo"
   sample_rate = 48000
   audio_channel = 0
   restore_on_exit = true
   ```

   Match `baud` to the radio's CAT setting (4800, 9600, 19200, or 38400).
   Use the Enhanced CAT port, never the Standard PTT/CW (`if01`) interface.
   Audio must be an explicit `alsa_input.usb-…` source, not a microphone,
   default input, or monitor. Choose channel `0` or `1` for the radio audio.
   Configuration keys are top-level TOML entries, not a `[radio]` section.

4. Launch with that configuration:

   ```bash
   wxfax --config ./radio.toml
   ```

   Without `--config`, the app uses built-in defaults from `ftdxscan`; it does
   not automatically discover `radio.toml` in the current directory.

5. Press **F** to select a station/frequency, then **A** to wait for a fax
   header. Use **M** to join a chart already in progress. Startup is
   disconnected and decoding OFF; choosing a frequency explicitly tunes
   the radio.
6. Leave Auto save PNG ON for automatic saves under `~/Pictures/WXFAX`.
   **Ctrl+S** saves manually, **X** releases the radio, and **Q** quits.
   Auto decode OFF pauses capture but keeps CAT ownership and the current
   tuning; use **X** when another app needs the radio.

Use an SSB receive filter wide enough for 1500–2300 Hz audio. Published
frequencies normally need a −1.9 kHz USB dial offset; presets calculate it.
See [Simple controls](#simple-controls) for scanning, alignment, slant
correction, map selection, and continuous reception.

### Troubleshooting

- **`wxfax: command not found`:** activate `.venv` or use `.venv/bin/wxfax`.
- **`No module named ftdxscan`:** install the separate scanner dependency into
  the same environment. Demo mode needs it too.
- **Serial permission denied / radio busy:** check your user's serial-device
  permissions and release other CAT owners. Do not run the app as root or
  remove another process's lock file to force access.
- **USB capture source missing:** check `pw-dump`, update `audio_source`, and
  ensure `pw-record` is installed and PipeWire is running. WX deliberately
  refuses to fall back to another input.
- **No image yet:** choose a frequency and enable Auto decode; reception waits
  for start/phasing. Use **M** only when you want to decode immediately.
- **Block preview instead of pixels:** run directly in Kitty, or use
  `wxfax --gui`. The preview fallback does not reduce saved PNG resolution.

## Simple controls
- **Choose a frequency** with the top selector or **F**: a popup shows station
  tiles with all preset frequencies. Click a station to open its frequency list,
  including published and USB dial values. Only choosing a frequency tunes the
  FTdx-10; browsing, Back, and Esc never retune. Tab / Shift+Tab and Enter work too.
- **World map** (**W**): open the offline world map from the toolbar, or choose
  **World map W** in the F picker. Click a station marker or its numbered label
  to open the same frequency popup. Arrows cycle stations; **Enter** opens their
  frequencies; **1–8** open a numbered station directly. **Esc / Back** from
  frequencies returns to the map; Esc again closes it without tuning.
  **Station tiles F** switches back to the list, and Custom frequency stays
  available. Map-based tuning is blocked during a preset scan.
- **Scan / Best Signal** (**B**): with Auto decode OFF, scan all preset frequencies
  once and tune to the strongest qualifying fax-like signal. The current chart
  is saved/protected before scanning and retained until a winner is selected.
  B again cancels; **X** releases the radio. Cancellation or no usable signal
  returns to the original frequency without clearing the chart. Starting a scan
  while disconnected releases/restores the radio if cancelled or nothing is found.
  Scanning never interrupts Auto decode or starts decoding automatically.
  After a successful scan, **A** waits for a fresh header; **M** joins mid-chart.
- **Auto decode ON/OFF** (A): ON captures USB audio, waits for fax start/phasing
  and draws the image as scan lines arrive. OFF freezes the image and stops
  capture **without changing the selected radio frequency or releasing CAT**.
  With **Auto save PNG ON**, completed charts are saved and reception automatically
  rearms for the next fax header on the same frequency. Keep both controls ON
  for hands-free consecutive charts; startup still opens disconnected.
- **Start now** (M): decode immediately on the selected frequency, without
  waiting for start/phasing. Works from OFF or while Auto decode is waiting.
  While already decoding, it resets the current line boundary but keeps received rows.
  Use Auto decode OFF to stop; use Align if a mid-chart start shifts the picture sideways.
- **Auto align** (L): estimate the horizontal chart edge after at least 16 rows,
  using a sync-like band or a clear blank margin. It preserves raw pixels and
  current Slant/Invert, does not retune or restart reception, and leaves Align
  unchanged when the image is blank, noisy or ambiguous. This is a one-shot
  horizontal adjustment, not automatic slant correction; rerun it as more detail arrives.
  Its correction resets for a new chart rather than shifting the next reception.
- **Auto slant** (S): after at least 128 rows, estimate gradual sideways drift
  from a consistent sync-like band or unique chart margin. This sets an absolute
  correction in pixels per 1000 original rows, not an accumulating adjustment.
  It keeps Align and Invert unchanged, preserves raw data, and affects both live
  display and saved PNGs without retuning or restarting decoding. Blank, noisy,
  ambiguous, curved or undersampled edge tracks leave manual Slant unchanged.
  A one-shot estimate applies only to the current chart; receive more lines and
  try again if uncertain. Use Auto align afterward if the chart also needs centering.
- **Save PNG** (Ctrl+S): enter a path to save the full-resolution chart, during
  reception or afterward. Later scan lines remain unsaved until another save.
- **Auto save PNG** defaults **ON**, saving under `~/Pictures/WXFAX` (synthetic
  images go in `demo/`). One unique UTC/frequency-named PNG per chart is updated
  atomically every 30 seconds and on completion, fault, stop, release or clean
  quit. Before clearing/replacing a chart, WX saves it automatically; a failure
  retains the image and existing manual Save/Discard/Cancel protection.
  The checkbox persists in `~/.config/wxfax/autosave.json`. Manual exports remain
  independent. Current Align/Slant/Invert corrections apply to automatic PNGs too.
- **Release radio** (X): stop capture, safely restore the original frequency/mode
  if ownership permits, and release the shared CAT lock.
- **Schedule PDF** (T): open the locally bundled NOAA worldwide radiofax schedule
  in the default browser, without changing reception. Internet is not needed.
  The PDF is a downloaded reference, not a live or automatically updated schedule.
- **Quit** (Q): release safely and offer Save/Discard/Cancel for unsaved work.

Startup is disconnected, with no selected frequency and decoding OFF.
Preset selection is an explicit tuning action, not passive browsing. A preset
that cannot acquire the radio reports a fault; it does not steal another app's
connection. Release ownership in SW/MIL first.

Scanning samples three seconds of settled USB audio and takes three S-meter
readings per preset; a full live pass normally takes **2–3 minutes**, depending
on CAT/capture startup and settling. Progress appears in the radio message.
The winner has the highest median **raw meter value (0–255, not calibrated S units)**
among qualifying signals; audio quality breaks ties. Station-specific shifts,
including Hamburg's 850 Hz, apply automatically.
The audio heuristic recognizes headers/phasing and plausible fax-band FM while
rejecting obvious broadband noise, silence, steady carriers, and stop sequences.
It is not guaranteed fax identification: a blank chart may be missed and other
FM/FSK signals may resemble fax. Quality percentages are heuristic scores, not
decoding-success probabilities. Frequencies are checked sequentially, so the
result reflects conditions at sampling time, not simultaneous measurements.
There is no background rescanning or schedule-driven hopping.
Demo scans use clearly identified deterministic synthetic signals and no hardware.

The world map uses the requested **Ultimaps high-resolution dark world map**,
stored locally at
`~/.local/share/wxfax/maps/ultimaps-blank-map-of-world-dark-hq.png`
(or the corresponding `XDG_DATA_HOME` directory). Its original 3600×3600 PNG is
kept unchanged; the app fits the map area to the window and uses its Mercator
projection for station placement. **Map: Ultimaps.com** is credited beside it.
The WX/Kitty launcher displays real PNG pixels with sharp outlines and station
labels. Other terminals retain a lower-detail cell-rendered interactive map.
There are no runtime downloads, API keys, map-service calls, or extra dependencies.
If the local Ultimaps asset is missing/invalid, a bundled public-domain Natural
Earth map remains available offline. The Ultimaps download is not included in
distributable app/package assets, in accordance with its ready-made-map license.
Its labeled points represent **approximate station areas**, not surveyed antenna
positions, coverage, reception availability, or current signal strength. All
frequencies at a location remain grouped together. Labels are repositioned to
avoid overlaps, especially Northwood and Hamburg. Very small terminals can use
the Station tiles button instead; mouse and keyboard selection share the same
save-before-replacement safeguards.

In **Frequency / settings**, enter a custom frequency and press **Enter** to tune;
typing alone does not retune. Published/assigned frequencies normally need a
**−1.9 kHz USB dial offset**, calculated and displayed automatically. Check
**Already USB dial** only when the source already provides a dial value.
Typical settings are **120 LPM / IOC 576 / 800 Hz shift**; Hamburg presets select
850 Hz. Rate/IOC/shift changes apply on selection or the next Auto decode ON.

Automatic reception needs a start or phasing sequence. Selecting during the
middle of a fax may require waiting for the next header, or press **Start now / M**
to bypass the wait. Manual start will also decode noise if no fax is present.
A completed fax is retained while its final corrected PNG is saved. With Auto
decode and Auto save ON, WX then starts a new blank chart and waits for a fresh
header, without retuning. Each chart has a separate file. If saving fails, autosave
is disabled, the output file is missing, or no image was decoded, continuous
reception pauses and retains the chart. Receiver faults and the image limit also
pause safely instead of reconnecting or starting another chart automatically.
Starting a replacement, changing frequency with an existing chart, clearing, and
quitting protect unsaved work: autosave is attempted first, with a manual prompt
if disabled or unsuccessful. Canceling a frequency change leaves decoding paused
and retains the image. Quit first releases the radio, even if its save prompt is
later canceled.

## Live terminal image
The dock uses actual lossless **PNG pixels**, not block characters. Its preview
border reads **Kitty pixels / PNG**. JPEG would not add detail to the source scan.
**Fit picture** (default) uses both pane width and height to show the whole chart.
**Fit width**, **25%**, **50%** and **1:1 pixels**
allow closer inspection. Focus the image to scroll/pan using arrows or the mouse.
Turn **Follow** off to browse older rows. Align is pixels, and Slant is pixels per
1000 scan lines. Invert, alignment and slant also affect PNG exports without
destroying the original received rows.

Extreme terminal/font dimensions may limit preview scaling to a bounded cell
grid. Saved PNGs still contain all decoded pixels, not a screenshot or preview.
Auto save alone never turns decoding on. When Auto decode is already ON, a
successful final save permits the next receive cycle. OFF, Release, Quit, Clear
and frequency changes cancel any pending old-page handoff, including a slow save.
Manual start only skips the current header; subsequent automatic pages wait for
a new header. The remaining stop signal is not treated as a new picture.
Stop detection tolerates modest tuning/keying-rate offsets and brief dropouts.
If a stop is missing, five seconds of near-silent input after image reception,
or a fresh start header, also completes the old chart through the same
save-before-reset workflow. Short fades and a steady carrier do not end a chart;
HF background noise is not treated as silence.
Files are not automatically deleted. A forced kill/power loss can lose work since
the last checkpoint; unsaved or failed writes are never presented as successful.
Memory is capped at 4000 rows (about 33 minutes
at 120 LPM). Normal charts often take 5–15 minutes.

## Demo and safety
Run `~/.local/bin/wx-terminal --demo` for native graphics, or `wxfax --demo`
in another terminal. Choose a frequency and turn Auto decode ON for synthetic FM
audio through the same DSP at 8× speed. No radio, USB capture or audio output is
opened. Images and exports are marked **NOT WEATHER DATA**.

Live reception reuses the reviewed `ftdxscan` CAT allowlist, Enhanced CP2105 port
validation, exclusive serial access, TX/operator-ownership checks, and canonical
`~/.local/share/ftdx10-scanner/locks/radio.lock`. One worker serializes tuning,
capture, decoding and release. Rapid superseded selections are not published as
confirmed tuning. Capture drops/disconnections freeze the chart and fault safely.
Ownership checks remain active while decoding is OFF.

There is no transmit API, default microphone fallback, playback, unattended
frequency hopping or chart upload. Use an SSB receive filter wide enough for
1500–2300 Hz audio (normally 2.4 kHz or wider); noise reduction/notching can distort
fax signals. The app does not change filters/gain/audio routing or TX settings.
This is not certified navigation or emergency-weather equipment.

## Development
The local `.venv` reuses Ubuntu's PyQt6/Qt and Pillow; local SciPy 1.18+ matches
NumPy 2.5. The shared `../ftdx10-scanner` and WX are editable local dependencies.
Existing system packages and SW/MIL environments are not changed.
`requirements.lock` records resolved application/development dependencies.
Two unrelated inherited distro dependency gaps (`charset-normalizer`, `suds`)
are satisfied in this venv only.

Run `.venv/bin/python -m pytest`, `.venv/bin/ruff check src tests`,
`.venv/bin/mypy --config-file pyproject.toml src/wxfax`,
and `.venv/bin/python -m pip check`. Tests block real radio/capture and cover
synthetic DSP, receiver sequencing, Textual controls/dialogs, PNG exports, and the
optional graphical viewer. Terminal entry does not import Qt.

Kitty 0.51.0 is isolated at `~/.local/opt/wx-kitty-0.51.0`; its official download
URL and verified SHA-256 are recorded in `wx-runtime.json` inside that directory.
The `wx-terminal` wrapper configures this runtime for WX only, without changing
the default terminal, MIME handlers, shell configuration, SW or MIL. The desktop
entry has `Terminal=false` because the wrapper starts the terminal itself.
The native renderer is pinned to `textual-image==0.14.4`.

## Frequency sources
[NOAA worldwide radiofax, March 7 2025](https://www.weather.gov/media/marine/rfax.pdf),
the individually linked NOAA text schedules, and
[fldigi WEFAX documentation](https://www.w1hkj.org/FldigiHelp/wefax_page.html).
References checked 2026-11-21; underlying schedules may be older or change.
Presets are not live activity or propagation reports.

The bundled `src/wxfax/data/world-land.png` is an equirectangular land mask derived
from [Natural Earth 1:110m land polygons](https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_110m_land.geojson).
Made with Natural Earth; the source data is
[public domain](https://www.naturalearthdata.com/about/terms-of-use/).
It is the fallback basemap. The primary local map comes from
[Ultimaps blank world maps](https://ultimaps.com/blank-maps/world/), under their
[content license, section 1.4](https://ultimaps.com/license/).
