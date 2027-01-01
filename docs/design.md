# How tubeplay works

tubeplay plays classic games from a PC on a CRT TV, through an HDMI-to-VGA dongle and an
adapter for the TV's input, while Ubuntu stays the desktop. The
[README](../README.md#what-it-needs) names the hardware.

1. The player opens the **PC app** on the PC monitor, and sets tubeplay up with mouse and
   keyboard.
2. The player presses Start. The **TV browser** appears on the TV.
3. The player picks a **game** with the gamepad. It runs in the **CRT mode** that matches
   its **game timing**.
4. The **in-game menu** pauses the game and offers save states.

Terms in bold are in [GLOSSARY.md](../GLOSSARY.md). Decisions that would be hard to take
back are in [adr](adr). The rest is explained where it happens: this page only says where.

## What comes first

- **The TV must not get a signal that it is not built for.** So tubeplay makes every mode
  itself, the administrator helper checks each one again, and the TV output is off outside
  sessions.
- **One line of a game is one line of the TV**, unchanged. Where that cannot be, a shader
  mixes lines, in linear light.
- **At most one frame of input lag**, as the median. About 12 ms is the goal.
- **The player's files stay theirs.** Games, BIOS files and saves are in one folder that can
  move to another PC. tubeplay never changes a game.
- **Python does no work for each frame.** RetroArch, its cores and the shaders do, and what
  tubeplay adds to a frame is C, in `native/`. So Python is fast enough for the rest.

tubeplay has no box art, no save state on exit, and no language but English.

## Where to look

| Question | Answer |
| --- | --- |
| Which modes does the TV get, and what are its limits? | `tubeplay/base/timing.py`, `tubeplay/crt/edid.py` |
| Which rate does a game run at? | `Session.mode_for()`, and `game_timing()` in `tubeplay/games/library.py` |
| Why does a game stutter? | [timing.md](timing.md) |
| How is a picture scaled and placed? | `tubeplay/data/crt.slang`, `tubeplay/crt/picture.py`, and `native/stage/tvstage.frag` for recomps |
| What do the analog filters do? | `tubeplay/data/filter.slang` |
| What keeps input lag low? | `native/display/tvlease.c`, `run_ahead` in `tubeplay/games/systems.py`, `tubeplay/play/priority.py`, `tubeplay/play/awake.py` |
| How is input lag measured? | `tubeplay/play/lag.py` |
| Who has the TV, and how does GNOME get it back? | `native/display/tvborrow.c` |
| What does each system need? | `tubeplay/games/systems.py` |
| Which core options are fixed or offered, and how is one added? | `tubeplay/games/option_lists.py` |
| How do choices, cheats and discs reach a core? | `native/libretro/coreoptions.c` |
| What does each recomp need, and how is one added? | `tubeplay/games/recomps.py` |
| What do the buttons do? | `tubeplay/screens/browser.py` and `menu.py`, `_ROLES` in `tubeplay/screens/window.py` |
| Why did a game not start? | `tubeplay/play/failures.py` |
| What does not work yet? | `./check` prints the known limits: those in C first, the others at the end. Each test says what to do about it |
