# Development

The commands, the code map and the tests. For why a part works as it does, see
[design.md](design.md) and [adr](adr).

## Commands

| Command | What it does |
| --- | --- |
| `/usr/bin/python3 -m tubeplay` | Opens the PC app |
| `/usr/bin/python3 -m tubeplay session` | Runs a session without the PC app |
| `/usr/bin/python3 -m tubeplay window` | Shows the TV browser in a window on the PC monitor |
| `/usr/bin/python3 -m tubeplay signal` | Lists the modes on the TV output, switches it off, and says whether the TV can be connected |
| `/usr/bin/python3 -m tubeplay lag` | Measures input lag on the TV |
| `/usr/bin/python3 -m tubeplay cheats` | Downloads the cheat database |

## Where things are

`tubeplay/` has one folder for each part. A part imports only from itself and from the rows
below its own, and `crt`, `input` and `games` do not import each other.
`tests/test_layers.py` enforces those boundaries along with cross-language contracts
(helper stdlib isolation, 15 kHz limits, lease shutdown timeouts, overlay shared-memory
ABI, shader parameters, and `docs/games.md` sync).

| Part | What it is | Files |
| --- | --- | --- |
| `screens/` | What the player sees | `browser.py` (what the TV browser does), `tv.py` (draws it, and runs a session from it), `tuner.py` (places the signal), `saver.py` (screen saver), `palettes.py` (color schemes), `icons.py` (pictures of the buttons), `ingame.py` and `font.py` (in-game menu), `setup.py` (PC app), `live.py` (takes code changes while tubeplay runs) |
| `play/` | Running a game | `session.py`, `retroarch.py`, `failures.py` (why a game did not run), `stage.py` (recomps and ports), `onpc.py` (opens a recomp on the PC, for its settings), `overlay.py` (the way to the in-game menu's layer), `lag.py` (measures input lag), `awake.py`, `unlocked.py` and `priority.py` (what the PC does meanwhile) |
| `games/` | What can be played, and what each game needs | `systems.py`, `library.py`, `archives.py` (cartridge games in zips), `cores.py`, `option_lists.py` (which core options), `core_options.py`, `cheats.py`, `states.py` (save state slots), `records.py` (Favorites, Recents, timings), `recomps.py` (which ones, and what each needs), `gopher64.py` (the second Nintendo 64 emulator), `originals.py` (finds the player's copies), `portmaster.py` (PortMaster's `x86_64` ports) |
| `input/` | Controllers | `evdev.py`, `controllers.py`, `pads.py` (a process of its own, because a Bluetooth controller can block for seconds), `gptokeyb.py` (controller to keyboard, for ports) |
| `crt/` | The TV | `edid.py`, `connectors.py`, `display.py` (GNOME), `outputs.py`, `helper.py` (runs as root, and alone), `picture.py`, `audio.py` |
| `base/` | What all of them share | `paths.py`, `settings.py`, `timing.py` (CRT modes), `lines.py`, `sdl.py` |

`tubeplay/data/` has the shaders ([ADR 0006](adr/0006-analog-filters-in-a-pass-of-their-own.md))
and the arcade database.

`native/` is in C. `make` builds it into `build/`.

| Part | What it is | Files |
| --- | --- | --- |
| `display/` | Drawing on the TV | `tvborrow.c` (borrows the TV from GNOME), `tvlease.c` (draws on it), `tvoverlay.c` and `tvoverlay.h` (in-game menu, screenshots, and shared-memory ABI), `tvwindow.c` (places windows), see [ADR 0005](adr/0005-games-borrow-the-tv-from-gnome.md) and [ADR 0007](adr/0007-tubeplay-in-game-menu.md) |
| `stage/` | Running a recomp or a port out of sight | `tvstage.c` (a private screen, and the way to the TV), `tvframes.c` (takes the pictures out of the game), `tvapart.c` and `tvxf86vm.c` (for single games), see [ADR 0008](adr/0008-recomps-on-a-stage-of-their-own.md) |
| `libretro/` | RetroArch's cores | `coreoptions.c` (stands between RetroArch and a core), `testcore.c` (a core for tests and for input lag) |

`tests/` is what `./check` runs. In `tools/`, a name that ends in `_check` is a check that
passes or fails, `vm/` and `simtv.py` are places to run one in, and the others show something
or bring data up to date.

## Check a change

`./check` runs everything that needs neither the TV nor a desktop, in under a
minute: formatter, linter, type checker, C compiler warnings and the tests. It
needs [uv](https://docs.astral.sh/uv/). `./check --desktop` adds the calls to
GNOME and the PC app on the simulated desktop, about a minute more.
`./check --mutate` runs diff-scoped mutation testing (`tools/mutate_check.py`)
on modified hotspot files listed under `[tool.mutmut].only_mutate` in
`pyproject.toml` (pass `--all` or file paths to widen the scope); `./check`
prints a reminder whenever those files change.
`make` builds the native parts.

Six kinds of test look for what types and linters cannot see:

- `tests/test_layers.py` enforces module layer boundaries, canonical UI background
  tasks, root helper stdlib isolation, and cross-language constant/ABI contracts.
- `tests/test_properties.py` runs deterministic Hypothesis property and stateful
  checks on CRT safety, scaling/filter invariants, and pure UI/option state machines.
- `tests/test_faults.py` runs a whole session again and again, and lets one step
  fail each time: the helper, GNOME, the sound, the disk, the game, Stop, a
  signal, the TV's cable. The TV must end switched off, with no game running. A
  new call to another program or to GNOME needs a stand-in in `tests/world.py`.
- `tests/test_window.py` runs the real PC app on a display that nobody
  sees. A slow call on the window's thread or an error in a callback fails it.
- `tests/native/test_tvborrow_orders.c` and `tests/test_settings_orders.py` try every
  order of events between programs, on the real code: the end of a loan of the TV, and
  the two writers of `settings.json`. A failure prints the order that caused it.
- `tests/native/` tests the C code with ASan/UBSan in `make check`: `test_tvlease.c`
  (mode selection, frame timing, and randomized steady/stress traces), `test_tvframes.c`
  (recomp frame sharing), `test_tvoverlay.c` (in-game menu overlay and screenshot
  capture), `test_tvborrow.c` (dithering restore, lease acquisition, and mutter #5299
  teardown ordering), `test_coreoptions.c` (option precedence, wildcard families, cheat
  length limits, 60-frame disc swaps, and fast-forward), `test_tvwindow.c` (Wayland
  varargs parsing, fullscreen lock, and presentation feedback logging), and `test_tvstage.c`
  (area parsing, frame hashing, overlay header state, and `SCM_RIGHTS` socket passing).

### When programs depend on each other

A test of one program passes while the two together fail. So when a change adds a
message, a timeout or a file that two programs share, add it to one of the tests that
try every order, or write another one like them:

- The program under test is the real code. Only the other side is a stand-in.
- The stand-in follows the other side's source, and a message can arrive late.
- What is right comes from what the player did, and not from what the code made of it.
- Bring an old bug back once, and see the test fail.

The stand-in for GNOME can become outdated. After an update of mutter, run
`tools/vm/lease_check.py`, which asks the real one.

## See a change while tubeplay runs

Switch on "Follow code changes" in the PC app, under TV output
(`tubeplay/screens/live.py`):

- In the game list, the session starts again with the new code, and the TV goes
  dark for some seconds. The list opens at its first page.
- During a game, the in-game menu changes, also while it is open. The game goes on.
- Relaunch in the in-game menu starts the game from a new session. That is the way
  to new core options.

New code is taken a second after the last edit, and only if another Python can
load it and draw the in-game menu with it. The log says why not. An error that
shows only when a button is pressed can still end a game. The PC app itself
does not follow, and neither do the native parts: a game loads those when it starts.

## The simulated TV

What `./check` leaves out is tested on a simulated TV: a headless GNOME session with a
2560x240 monitor. It never touches the real outputs, and it runs in a group
with a memory limit, one at a time.

```sh
S="python3 tools/simtv.py"
$S -- python3 tools/shader_check.py                      # every scaled line, compared with the rules
$S -- python3 tools/display_check.py                     # the calls to GNOME
$S --desktop 3840x2160 -- python3 tools/placement_check.py LIBRARY OUT  # windows open on the TV
$S --dock -- python3 tools/dock_check.py LIBRARY OUT     # Ubuntu's dock stays off the TV
$S -- python3 tools/play_check.py LIBRARY OUT SYSTEM...  # plays games with a virtual gamepad
$S -- python3 tools/setup_check.py LIBRARY OUT           # walks through the PC app
$S -- python3 tools/frame_size.py SYSTEM GAME            # the frame size a core delivers
$S -- python3 tools/menu_check.py OUT BIOS SYSTEM GAME   # Core Options, without a gamepad
```

`setup_check.py` puts its settings and state inside `OUT/home` when `XDG_CONFIG_HOME`,
`XDG_DATA_HOME` and `XDG_STATE_HOME` are not set, so your own settings stay untouched.
`play_check.py` and `dock_check.py` write their saves inside `OUT/home` and leave the
Library's own saves alone.

A virtual monitor cannot be lent to a game, so games run through the desktop
there. With `TUBEPLAY_TEST_LEASE=1` they take the direct way
without showing anything: all of it runs except the TV itself.

## Checks without a TV or a window

Core options:

```sh
python3 tools/options_check.py            # option_lists.py against the installed cores
python3 tools/core_check.py SYSTEM GAME   # every offered value, in a game
```

The TV's screens. This draws the TV browser and the in-game menu into PNG files, with the
code that draws them on the TV:

```sh
python3 tools/screens.py OUT              # or only some: home games favorites message signal pattern menu
python3 tools/screens.py --scheme mega-drive OUT  # in the colors of a scheme
```

Recomps. This plays each one, or only some, and checks that it
starts by itself, keeps the TV's rate, can be paused and ends when asked. Look at
the pictures that it writes. It makes no sound, and its saves go to `OUT`:

```sh
python3 tools/recomp_check.py LIBRARY OUT                # or name some: LIBRARY OUT perfect-dark
python3 tools/recomp_releases.py                         # which projects have a newer release
```

`recomp_check.py` runs with `TUBEPLAY_LEASE_DRY=1`, which opens no graphics card. Do not give
that variable a device such as `/dev/dri/card0` on a computer that somebody uses: while the
screen is locked GNOME lets go of the card, a test can become its master, and GNOME then gets
no picture onto its monitors.

`python3 tools/port_check.py LIBRARY OUT` does the same for the installed ports, but with the
player's own settings and saves. Only its pictures go to `OUT`.

The checklist in `.claude/skills/add-recomp/SKILL.md` goes through all that a new recomp
or a newer release needs.

## The virtual machine

Lending the TV for real can crash GNOME, so that is tested in a virtual machine
with a GNOME and a graphics card of its own:

```sh
python3 tools/vm/vm.py create  # once, about 3 minutes, and 5 GB in ~/.cache/tubeplay-vm
V="python3 tools/vm/vm.py run --"
$V python3 -m tools.vm.lease_check                    # games that end in every possible way
$V python3 -m tools.vm.lease_check --rounds 3 --event-delay 0.1  # and with a slow kernel message
$V python3 -m tools.vm.lease_check --help             # its other options
$V sh tools/vm/look.sh                                # the state of the machine's desktop
python3 tools/vm/vm.py delete
```

Each run copies in the project as it is on disk, starts in about 10 seconds, and
forgets its changes. The machine takes 3 GB of memory, and only one runs at a
time. It needs `qemu-system-x86`, `qemu-utils`, `xorriso`, `gpgv`, and access to
`/dev/kvm`. GNOME's messages land in `build/vm/gnome.log`. To test a newer
GNOME, run `create` again.

## Testing on a real TV

Use the real TV for what `./check` and the simulated TV cannot show: the signal, the real
modes, and games drawn directly on the TV.

Check the helper's state first (this only reads):

```sh
sudo -n /usr/local/libexec/tubeplay-helper status
```

After every run, check that `status` says `disconnected`.

If a run fails and leaves the TV on, send `SIGTERM` to the game (`retroarch` or `tvstage`)
and wait for `tvborrow` to exit on its own — never `SIGKILL` `tvborrow`, as killing it or
unloading the TV while a game holds the lease can crash GNOME
([ADR 0005](adr/0005-games-borrow-the-tv-from-gnome.md)). Once both have exited, run:

```sh
sudo -n /usr/local/libexec/tubeplay-helper unload
```

Otherwise `tubeplay` runs `load` and `unload` itself. Leave the TV guard on: with the guard
off, the desktop can send the CRT a signal it is not built for.

## Frame rate and frame pacing

`tools/pace_check.py` measures both in real games, on the real TV or on a software clock.
[timing.md](timing.md) says how to read its report.

## The arcade database

`tubeplay/data/arcade.tsv.gz` comes from MAME's game list. See `tools/build_arcade_db.py`.
