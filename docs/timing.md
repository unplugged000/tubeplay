# Timing

How a game's refresh rate reaches the TV, where the rates can differ, what the
player sees then, and how to measure it. Read this before you change a refresh
rate, a CRT mode, the sound settings or `native/display/tvlease.c`, and when a game
stutters.

A game runs evenly when four things agree:

- the rate at which the core runs the game,
- the refresh rate of the CRT mode,
- the rate at which the sound card takes the game's sound,
- the moment of the TV's refresh, as `native/display/tvlease.c` works it out.

## Where a game's refresh rate comes from

`Session.mode_for()` in `tubeplay/play/session.py` and `game_timing()` in
`tubeplay/games/library.py` decide it. The first that applies wins:

1. **A core option that sets the rate**, such as a region option
   (`core_options.stated_rate()`, from `rates` in `tubeplay/games/option_lists.py`).
2. **A recomp's own rate**: `refresh` in its adapter in `tubeplay/games/recomps.py`.
3. **A port**: 59.94 Hz (`PORTS` in `tubeplay/games/systems.py`).
4. **What the core reported** the last time the game ran, from `timings.json` in
   tubeplay's data folder. RetroArch's log rounds the rate to two decimals. A
   logged rate within 0.02 Hz of the system's default or of its `pal_rate`
   counts as that value, which has more decimals.
5. **The arcade database** (`tubeplay/data/arcade.tsv.gz`), for arcade systems.
6. **The system's `pal_rate`**, when the game's name says Europe
   (`is_european()` in `tubeplay/games/library.py`). A release for Europe and Brazil
   together is a 50 Hz game. One for Brazil alone, or for the USA and Brazil, is
   a 60 Hz game.
7. **The system's default** in `tubeplay/games/systems.py`.

So a game's first start uses 5 to 7, and every later start uses 4.
`Session._record()` saves the core's rate after the game has closed. It saves
nothing while a core option decides the rate.

The defaults in `systems.py` are the rates that the cores report. These four
differ from the rates usually given for the consoles:

| System | Core | Rate | Why |
| --- | --- | --- | --- |
| Nintendo 64 | Mupen64Plus-Next | 60.0, PAL 50.0 | The core reports whole numbers. |
| Dreamcast | Flycast | 59.9453 | `200e6 / (6355 * 525)`. The core reports 59.8266 while it boots, in 240 lines. |
| PlayStation | SwanStation | 59.8173, PAL 49.7468 | `53693175 / (3413 * 263)` and `53203425 / (3406 * 314)`. |
| Neo-Geo CD | NeoCD | 59.5999 | `6042000 / (384 * 264)`. FinalBurn Neo runs Neo-Geo arcade games at 59.1856. |

With a wrong default, every game of that system stutters or runs at the wrong
speed the first time it starts. The first two rows under
[Where the rates can differ](#where-the-rates-can-differ) say how much.

## From the rate to a CRT mode

- **The modes are planned once, at Start** (`Session._plan()`). The EDID holds
  one mode for each distinct timing in the Library, and for each rate that a
  core option can lead to, at most 91. A game whose rate is new during a
  session gets the nearest mode (`nearest_mode()` in `tubeplay/base/timing.py`). Its
  own mode is there after the next Start.
- **The TV limits clamp the rate** before a mode is chosen
  (`TvLimits.clamp()`).
- **An EDID stores the pixel clock in steps of 10 kHz.** A mode's rate
  therefore differs from the game's by less than 0.002 Hz as a rule.
- **The line rate stops at 15.75 kHz** (`H_FREQ_MAX`). A fast game with many
  lines does not fit, and runs slower: arcade games above 60.58 Hz get a mode
  of 60.5772 Hz.

## The TV's clock

`native/display/tvlease.c` shows each picture on the TV directly. After each refresh it
holds the game back for as long as its recent frames allow, so that the game
reads the controller as late as possible (`hold_back()`). For that it must know
when the TV refreshes. NVIDIA's driver reports that late, so the library works
out the real refresh from many reports.
[ADR 0005](adr/0005-games-borrow-the-tv-from-gnome.md) has the reasons and the
measurements, and `tests/native/test_tvlease.c` plays recorded and made-up
sequences of frames through it.

## Where the rates can differ

Measured on the real TV in December 2026.

| Where | Cause | What the player sees |
| --- | --- | --- |
| The default for a first start | A 50 Hz game gets a 60 Hz mode: the system has no `pal_rate`, or the name's region is not recognised. | Heavy, regular stutter. A quarter of the frames came late, because RetroArch waits for the sound. |
| The default and the core, a little apart | For example 59.94 against the core's 60.00. | The game runs up to 0.5% faster or slower, and RetroArch changes the sound's rate to fit. Above 0.5% (about 0.3 Hz) the sound crackles or frames repeat. |
| The mode and the game | The pixel clock's steps, and the line rate's limit. | Nothing, as a rule. An arcade game above 60.58 Hz runs 0.05% to 2% slower. |
| RetroArch's sound through PipeWire | RetroArch 1.22.2 asks PipeWire for a latency as long as `audio_latency`, and PipeWire then takes the sound in pieces of 21 ms. A core that delivers its sound in bursts fills the buffer, and RetroArch waits inside the frame. | Repeated frames and more input lag: 2% to 4% late frames on Nintendo 64. `tubeplay/play/retroarch.py` sets `audio_latency` to 96 and `PIPEWIRE_LATENCY` to `256/48000` against it. Measure Nintendo 64 and a 50 Hz game before changing either. |
| Shaders that the core compiles | Flycast and SwanStation compile a shader the first time a game draws a new effect. | One frame that takes 25 to 440 ms. The cores keep what they compiled, so each effect costs this once. |
| The TV's clock in `native/display/tvlease.c` | The model of the refresh is in the wrong place. | Single repeated frames, and up to 6 ms more input lag. |
| A recomp with a timer of its own | The game counts 60.000 frames a second, and the mode has 59.94. | A repeated frame every 17 seconds, and more when the game sleeps past the moment the library waits for. Such a recomp has `refresh=60.0`. One that follows the screen keeps 59.94. |
| A recomp whose pictures are read from its X11 window | A 32-bit OpenGL game cannot load `tvframes.so`, so `native/stage/tvstage.c` reads the window at the TV's rate, not in step with the game. | Repeated pictures now and then. |
| A PC monitor that is busy, on the same graphics card | While the desktop redraws, the driver shows a picture on the TV one refresh late, also when it was sent 10 ms early. | Single repeated frames. `pace_check.py` counts them as `clock`. With the PC monitor idle there were almost none. |
| The disk | A disk that takes long to wake from saving power stops a program that writes to it, for 250 to 570 ms. | A game that writes a log or a save stops for that long. The fix is in the PC's power settings for the disk. `pace_check.py` keeps its own logs in memory (`XDG_RUNTIME_DIR`). |

## How to measure

`tools/pace_check.py` runs real games through tubeplay's `Session` and reports
the pace of every frame. `--help` lists its options. It uses copies of the
player's settings and BIOS folder, and an empty saves folder, so the player's
settings and saves stay as they are. `--state` copies one save state in. The
graphics driver's shader cache is the player's own, except with `--cold-cache`
and `--two-pass`.

```sh
PYTHONPATH=. /usr/bin/python3 -u tools/pace_check.py "nintendo_snes/Game (Europe).sfc" recomps/super-mario-64
```

Run `make` first, so that `build/` has the native parts as they are now.

- **On the real TV**, which is the default: with the real refresh, and with
  sound on the TV's output. [development.md](development.md#testing-on-a-real-tv)
  has the safety rules for the TV.
- **`--dry`**: a clock in software stands in for the TV, and no card is opened.
  It has no sound and no driver, so it shows neither waits for the sound nor
  frames that the driver shows late. Use it for the time a core or a recomp
  needs, not to call a stutter fixed.
- **`--first-launch` and `--two-launch`**: the game's saved rate is forgotten
  first. That shows the default against the core.
- **`--two-pass` and `--cold-cache`**: with empty shader caches, and then with
  full ones.
- **`--state N`**: loads a save state after the start, to measure a scene.
- **`--check`**: ends with an error when the core's rate is more than 0.05 Hz
  from the rate that was asked for, when 5% of the waits for sound are longer
  than 1 ms, or when a late frame took longer than a refresh. A pass with empty
  caches may have such frames. With `--dry`, more than 1% of late frames is an
  error too. So is a game that was not measured in one of the passes, because it
  did not start or ended before its first picture.
- **`--keep`** keeps the logs of every frame, and `--json` writes the reports
  to a file.

`python3 -m tubeplay lag` measures input lag with a test core
(`native/libretro/testcore.c`). That core does almost nothing, so its result says
nothing about the pace of a real game.

`tools/optical_lag.py` displays the same shared `CLOCK_MONOTONIC` stopwatch, 0–9 frame
grid and synchronized `uinput` button flashes on both the CRT and the PC monitor so the
full signal chain can be verified optically with a 240 fps camera.

### Reading a report

```
=== nintendo_n64/Game (USA).zip [run] (real-tv-direct) ===
  rate: source=default req=60.0000 Hz  core=60.000000 Hz  tv_mode=60.000220 Hz (15.720 kHz)
  measured: tv=59.134 fps (891 frames)  core=59.152 fps  late=12 (1.35%, +13 rep) [budget=0 margin=1 clock=11]  dupe=384 skip=0 x11_rep=0 drop=0
  core_time: p50=1.19 p95=4.24 p99=6.24 max=9.38 ms
  lease_work: p50=2.11 p95=5.20 p99=7.53 max=10.21 ms  gpu_wait p95=0.49 max=3.09 ms
  audio_wait: p50=0.01 p95=0.02 max=0.04 ms
  tv_clock: steady=True lead=8.0ms extra=0.80ms faults=6 moved=0  full_run(late=18, max_core=14.53ms, max_work=15.27ms)
```

- **`rate`**: where the rate came from (the list above), the rate that tubeplay
  asked for, what the core reported, and the mode's exact rate.
- **`late`**: frames that came more than one and a half refreshes after the one
  before, and how many refreshes were repeated for them. Each has one cause:
  - `budget`: the frame took longer than a refresh.
  - `margin`: the frame was short enough, and the library held it back too long.
  - `clock`: the frame left in time, and the driver showed it a refresh later.
- **`dupe`**: frames for which the core delivered no new picture. A game that
  draws 30 pictures a second has one in every two.
- **`core_time`**: the time inside the core for one frame. `lease_work` is the
  whole frame, from the end of the hold to the finished picture. For a recomp,
  `core_time` runs from the moment `native/stage/tvstage.c` lets the game go on to
  the game's next picture, so it includes the time that the game sleeps.
- **`audio_wait`**: how long RetroArch waited for the sound inside a frame.
  Above 1 ms it costs frames.
- **`stage_draw`**, for recomps: the time `native/stage/tvstage.c` needs to pass a
  picture on.
- **`tv_clock`**: `steady` says that the library uses the real refresh and not
  the driver's reports. `lead` is how much earlier than the refresh a picture
  must be ready. `extra` is the time the library adds after late frames.
  `faults` counts frames that left in time and came late in close succession,
  and `moved` counts how often the library found the refresh in a new place.
- **`full_run`** counts from the start of the game. The other lines leave out
  the first seconds (`--settle`).

Per-frame logs come from three variables, which `pace_check.py` sets:
`TUBEPLAY_PACE_LOG` (`native/display/tvlease.c`), `TUBEPLAY_CORE_LOG`
(`native/libretro/coreoptions.c`) and `TUBEPLAY_STAGE_LOG` (`native/stage/tvstage.c`).

### What affects the numbers

- An active desktop monitor on the same graphics card can introduce occasional
  `clock` late frames that disappear when the desktop is idle.
- Games and recomps with an internal frame timer can show large run-to-run
  swings in `core_time` and `lease_work` depending on where that timer lands in
  the TV's refresh; compare those runs by their late frames rather than raw work
  time.

## Rules for a measurement

- **Call a stutter fixed only after a run on the real TV with sound**, frame by
  frame, with a real game. A dry run has no sound and no driver, the test core
  does almost no work, and an average rate hides single late frames.
- **Compare a game with itself**: the same game, the same scene (`--state`),
  the same state of the shader caches, and the PC monitor equally busy.
- **A new system or core needs its default checked**: run one game with
  `--first-launch`, and one European game if the system has a `pal_rate`.
