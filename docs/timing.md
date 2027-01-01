# Timing

Read this before you change a refresh rate, a CRT mode, the sound settings or
`native/display/tvlease.c`, and when a game stutters.

A game runs evenly when four things agree:

- the rate at which the core runs the game (`game_timing()` in `tubeplay/games/library.py`),
- the refresh rate of the CRT mode (`tubeplay/base/timing.py`),
- the rate at which the sound card takes the game's sound (`tubeplay/play/retroarch.py`),
- the moment of the TV's refresh, as `native/display/tvlease.c` works it out.

## What the player sees when they differ

Measured on the real TV in December 2026.

| Where | Cause | What the player sees |
| --- | --- | --- |
| A first start | A 50 Hz game gets a 60 Hz mode: the system has no `pal_rate`, or `is_european()` does not know the region in the name. | Heavy, regular stutter. A quarter of the frames came late, because RetroArch waits for the sound. |
| A first start | The system's default is a little off, such as 59.94 against the core's 60.00. | The game runs up to 0.5% faster or slower, and RetroArch changes the sound's rate to fit. Above 0.5% (about 0.3 Hz) the sound crackles or frames repeat. |
| The mode | The EDID's pixel clock has steps of 10 kHz, and the line rate has a limit. | Nothing, as a rule. An arcade game above 60.58 Hz runs 0.05% to 2% slower. |
| The sound | PipeWire takes it in large pieces, and RetroArch waits inside the frame. | Repeated frames and more input lag: 2% to 4% late frames on Nintendo 64, before the settings in `tubeplay/play/retroarch.py`. |
| Shaders that the core compiles | Flycast and SwanStation compile one when a game first draws a new effect. | One frame that takes 25 to 440 ms, once for each effect. |
| The TV's clock | `native/display/tvlease.c` has the refresh in the wrong place. | Single repeated frames, and up to 6 ms more input lag. |
| A recomp with a timer of its own | The game counts 60.000 frames a second, and the mode has 59.94. | A repeated frame every 17 seconds, or more. Such a recomp needs `refresh=60.0`. |
| A recomp that is read from its X11 window | `native/stage/tvstage.c` reads at the TV's rate, not in step with the game. | Repeated pictures now and then. |
| A busy PC monitor on the same graphics card | While the desktop redraws, the driver shows a picture on the TV one refresh late, also one sent 10 ms early. | Single repeated frames. With the PC monitor idle there were almost none. |
| The disk | One that wakes slowly from saving power stops a program that writes to it. | A stop of 250 to 570 ms as the game writes a log or a save. The fix is in the PC's power settings. |

## Rules for a measurement

`tools/pace_check.py` measures real games. Its `--help` explains the options and the report.

- **Call a stutter fixed only after a run on the real TV with sound**, frame by frame, with
  a real game. A dry run has no sound and no driver, the core of `python3 -m tubeplay lag`
  does almost no work, and an average rate hides single late frames.
  [Testing on a real TV](development.md#testing-on-a-real-tv) has the safety rules.
- **Compare a game with itself**: the same scene (`--state`), the same shader caches, and
  the PC monitor equally busy.
- **A new system or core needs its default checked**: run one game with `--first-launch`,
  and one European game if the system has a `pal_rate`.
