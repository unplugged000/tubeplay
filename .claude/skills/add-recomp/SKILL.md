---
name: add-recomp
description: Add a recomp (a native PC port of a console or arcade game) to tubeplay, or update one to a newer release. Use when the user names a game or project to support as a recomp, or asks whether recomps have updates.
---

# Add or update a recomp

A recomp is **data**: one `Recomp` in `tubeplay/games/recomps.py`, whose fields are explained
there. The stage (`native/stage/tvstage.c`, `tubeplay/play/stage.py`) does what all games need. Why it
is built this way: `docs/adr/0008-recomps-on-a-stage-of-their-own.md`.

- To add one, follow "Add", then "Check", then "Finish".
- To update, follow "Update", then "Check", then "Finish".

Runs are silent and off the TV by default. Before running a timing check, verify no
stage game is already running (`pgrep -f build/tvstage`) so a second game does not
disturb its timing. Only run on the real TV or with a virtual controller when asked.

## Add

### 1. Read the project

Take a release that its project publishes on GitHub for Linux x86_64. A release that brings
the game's own files along is out: say so, and stop.

A release is untrusted. Read before running, at the tag of the release and not at the
default branch, and unpack into a temporary directory (for example `mktemp -d`). Run it
only through step 4.

Done when each of these has an answer from the source or the documents, or is marked as
unknown for step 4:

- which original it takes: version, region, format, checksum
- how to start it straight into the game, windowed or fullscreen, in 4:3, with sync on
- its settings file, and the names for shape, resolution, sync, frame rate, update checks,
  crash reports, Discord, and pausing without focus
- how it paces frames and checks VSync (Xvfb can report `0 Hz`, making some ports fall back
  to a software timer unless VSync is forced)
- what it writes during play: saves (folder or single files), debug logs, input/replay
  recordings, and telemetry, and how to turn recordings off or route logs to `/dev/stderr`
- default analog stick deadzone/centering and, for arcade dumps, whether bundled EEPROM data
  carries cabinet calibration
- what it asks at the first start, and which file it has made afterwards
- which key and which controller buttons open its own settings
- whether it has save states: the keys, the file, and whether it reads the file again at each
  load
- what SIGTERM does, and what closing its window does

### 2. Have the original at hand

Only a game that can be played here gets an adapter. Look for the original in the Library
(the `library` in `~/.config/tubeplay/settings.json`).

When it is missing, give the player the exact version, format and folder, with what step 1
found, and stop.

`tubeplay/games/originals.py` recognises a game by its content, because file names lie:

- **A console it knows**: use the code from the header.
- **A new console**: add a reader for its header and its name in `SYSTEM_NAMES` there, and
  a test. An encrypted dump has no code.
- **An arcade set**: use the CRC-32 of one chip of the program. Compare *every* chip with the
  checksums in the recomp's source first. Merged and split sets both occur.

### 3. Write the adapter

Start from the adapter that is most like it:

| The game | Model |
| --- | --- |
| stops at its own launcher at each start | `BANJO` (`steps`, `thread`) |
| asks questions at the first start only | `GHOSTSHIP` (`first_steps`, `made`) |
| converts files first, then stops at a menu | `_cab603` (`made`, `then`, `sets`) |
| is one of many that one program plays | `_remodel` (`family`) |
| draws with OpenGL | `PERFECT_DARK` (`opengl`) |
| saves into single files, or refuses a link | `GOLDENEYE` (`save_files`) |
| has TOML settings | `UPRISING` (text values carry their own quotes) |

What the fields do not say:

- `always` holds what the TV needs: 4:3, sync on, no internal FPS cap (`FpsCap=0` or
  similar so the TV sets the pace), and update checks, crash reports, Discord, and automatic
  input recordings off. Keep file logs bounded (raise log level to `warning`, or route debug
  logs to `/dev/stderr` so they stay in `stage.log`, truncated on each launch). `first` is
  for taste and sensible defaults (such as tighter stick deadzone or return speed when the
  port's defaults feel sluggish). Every key in `on_pc` is in `always` too, or it would stay
  on the TV.
- `refresh` is the game's true pacing clock: `60.0` when the recomp paces to an integer
  60 Hz timer (N64ModernRuntime/RT64, Ghostship, GameMaker, `fps60` limiters), `59.94` for
  pure VSync console ports, or the arcade board's native rate (e.g. `57.524`, `59.904060`).
  Check the source for its frame-pacing loop and whether a `0 Hz` Xvfb display mode disables
  VSync (e.g. `RR_VSYNC=1` in `RAVE_RACER`). Any rate other than `59.94` is also told to the
  game when it expects one: look for "synced" or the like in its log.
- `screen` is 1280x960 when its letters have a fixed size, so that they are readable in 240
  lines.
- `hidden` keeps Select and Home from the game. Arcade games keep Select as coin, and hide
  Start/R3 when the original cabinet has no Start button and the port binds them to its menu.
- `opengl=True` runs through Mesa Zink. Keep Zink's defaults unless gameplay testing hits a
  stall or crash; when it does, isolate per-game workarounds such as `mesa_glthread=false`,
  `ZINK_DEBUG=noshobj,nobgc`, or disabling large dirty-rect texture atlases (see `RAVE_RACER`).
- `quit` is "term" when SIGTERM ends it cleanly, and "close" when its handler hangs or
  crashes.
- `quick_save` gives the in-game menu its save states. The file has to appear complete, in
  one step. The check saves, plays on and loads: compare the pictures "saved" and "loaded".
- `menu_key` opens its settings in a window on the PC, never on the TV. When the key does
  something else there, `pc_arguments` can start it with its menu.

When data is not enough, extend the stage for all games. Code for a single game is the last
resort: tell the player what it is for and how long it is.

### 4. Find the way in

    /usr/bin/python3 tools/recomp_check.py LIBRARY OUT KEY --try "6 shot key:Return 2 shot"

OUT is a temporary directory (for example `mktemp -d`). Look at each picture, and try again until the game itself
runs. For `thread`, compare the names between the launcher and the game. For `made`, take
the file that is written *last*.

Done when a first start and a second one (`--keep`) both reach the game with nobody at the
keyboard, and `--try` with `menu_key` shows its settings.

## Update

1. `/usr/bin/python3 tools/recomp_releases.py` lists what is new, with the sizes and
   checksums for `Release`. Skip previews. REPLACED means that the project put another file
   in the place of ours: new installations fail until it is updated. Use its date as the
   version.
2. Read the project's changes between the two versions for everything in the list of "Add",
   step 1. Its save format matters most: tell the player before a change that an older
   version cannot read, because installing removes the old one. Save states of the old version
   are lost if the new one refuses them.
3. Change `Release`, with its `program` path, and what step 2 found. A `family` shares one
   release, so all its games are updated together. Look for games that the new version adds.
4. Copy the player's saves for the game from `saves/recomps/KEY` in the Library to
   `OUT/saves/KEY`, and run the check with `--keep`. The new version has to find them.
   Clicks in `first_steps` need a check without `--keep` as well: a dialog may have moved.

## Check

    /usr/bin/python3 tools/recomp_check.py LIBRARY OUT KEY... --seconds 24 --every 8

Name every game that the change touches: all of a `family`, and all recomps after a change
to the stage. Done when, for each:

- it says `ok`, twice: at a first start and with `--keep`
- you have looked at its pictures: the game and not a launcher, round things round, nothing
  cut off, words readable
- `OUT/KEY.log` reaches the full `refresh` in one of its ten-second spans. A dip of a third
  of a second is loading. A steady loss is a finding: trace it, and leave the limit as it is
- the log names no window but the game's own, and no failure
- `OUT/recomps/KEY/data` contains only expected settings, caches, and saves — no unexpected
  or growing log or input-recording files

Then run the offline pacing gate (no TV) and `./check`, with tests for whatever is new:

    PYTHONPATH=. /usr/bin/python3 -u tools/pace_check.py --dry --check --settle 4 --seconds 20 recomps/KEY...

For a new recomp, also exercise live gameplay beyond the title screen (via `--try` keys or
demo/attract scenes) before finishing: static title screens miss texture-atlas stalls, Zink
crashes, and control/calibration bugs.

Done when `--check` passes with no steady-state over-budget frames or beat drift, gameplay
frames stay on budget, and `./check` passes.

## Finish

- `docs/games.md`: the table of recomps. For a new console, also the folder and the format.
- What only the player can try on the TV: the picture, sound from the TV and its stop with
  the pause, the controller and its rumble, that Select and Start together open only
  tubeplay's menu, and that a save is found again. Put it in the report.
- What the game cannot do here, and what was worked around: a comment beside the line in its
  adapter that depends on it, or a known limit
  ([Where a fact goes](../../../docs/development.md#where-a-fact-goes)).

Report which games ran, for how long and what they showed, what is untested, and how many
lines outside `recomps.py` the game needed. Commit when the player says so.
