# How tubeplay works

tubeplay plays classic games from a PC on a CRT TV, through an HDMI-to-VGA
dongle and an adapter for the TV's input, while Ubuntu stays the desktop. The
[README](../README.md#what-it-needs) names the hardware.

1. The player opens the **PC app** on the PC monitor and sets tubeplay
   up with mouse and keyboard.
2. The player presses Start. The **TV browser** appears on the TV.
3. The player picks a **game** with the gamepad. It runs in the **CRT mode**
   that matches its **game timing**.
4. The **in-game menu** pauses the game and offers save states.

tubeplay sends progressive modes only. Games that output 480 lines are shown in
240 with **line blend**, because the NVIDIA driver cannot send 480i.

Terms in bold are defined in [GLOSSARY.md](../GLOSSARY.md). The decisions with
lasting consequences are recorded in [adr](adr). How a game's refresh rate reaches
the TV, and how to measure it, is in [timing.md](timing.md).

## Decisions

| Area | Decision |
| --- | --- |
| Engine | RetroArch runs the games. tubeplay draws the TV browser, the PC app and the in-game menu ([ADR 0001](adr/0001-retroarch-as-the-engine.md)). |
| In-game menu | tubeplay's own 320x240 overlay (`native/display/tvoverlay.c`, [ADR 0007](adr/0007-tubeplay-in-game-menu.md)): Resume, Save State and Load State with all 10 slots and screenshot previews, Change Disc for a game with several discs, Cheats for a game that has some, Core Options (live via `native/libretro/coreoptions.c`), Settings, which are tubeplay's own (the system's analog filter, handheld full-screen scaling, the TV's volume and sound, and controller rumble) and hold for other games too, Console Reset, which is the button on the console, Relaunch, which closes the game and starts it again, and Close Game. The game pauses while it is open. Its text keeps 18 lines from the top and the bottom of the picture, as the TV browser's does. It runs again only when the button that closed the menu is let go, a second later at most: the game has that button too, and Back would be its B. |
| Disc change | In the in-game menu, by the disc's number. `native/libretro/coreoptions.c` calls the core's own functions for its drive: the tray opens, takes the disc, and closes 60 frames later, while the game runs again. RetroArch does not hear of this change. So tubeplay keeps which disc was in when the game closed, in `<game>.disc` beside the save states, and starts the game with it; RetroArch's own record is switched off (`initial_disk_change_enable`). |
| Cheats | Cheat files in RetroArch's format (`.cht`), found by the game's exact name: the player's own beside the game, then the database from the libretro build server (`assets/frontend/cheats.zip`, the file behind RetroArch's "Update Cheats"), also with the name of a cheat device after the game's, as in `Game (USA) (Game Genie).cht`. The same game from another region or in another revision often needs other codes, so there is no looser match. The PC app and `python3 -m tubeplay cheats` download the database: about 15,000 files and 60 MB for the systems with cheats, replaced as a whole. The in-game menu switches cheats on and off. `native/libretro/coreoptions.c` gives the core the codes that are on, with the core's own cheat functions: at the start, and when the menu changed one. tubeplay keeps which cheats are on in `<game>.cheats` beside the save states, and starts the game with them. A game that fails to start has them off the next time, because nobody reaches the menu of a game that a cheat stops. Without the in-game menu there are no cheats. Cheats of the kind that RetroArch runs itself, by writing to the game's memory (`cheatN_handler = 1`: the database's arcade and rumble files), are left out. The arcade systems, Neo-Geo, Neo-Geo CD, Dreamcast, PC Engine and PC Engine CD have no cheats. The build server signs nothing, and a code is read by a parser inside the core, written in C. tubeplay passes on only codes from the set of characters that the database's codes use (digits, letters and `+ ? : ; $ * . # _ -`), and only as long as that parser takes, as read in the source of each core on 23 December 2026. The Super Nintendo core copies a code into 256 bytes without looking at its length, older builds of the Nintendo core do the same, and the Mega Drive core cuts a code there: they get codes of at most 255 characters, and so does a core that nobody has read. The Game Boy core takes a code of any length and gets up to 8,192 characters. So does the Nintendo 64 core, with at most 256 numbers in a code, which is the room it has. A code beyond that stays out of the list: cut short it would be another code. That is 51 of the database's 564,102 codes. The Mega Drive core has room for 150 codes at a time, and the menu refuses to switch on more. `native/libretro/coreoptions.c` looks at a code's length again before the core gets it. |
| A game that does not run | The TV says why in plain words, and what to do (`tubeplay/play/failures.py`). RetroArch and the cores say it in RetroArch's log, each in its own words. tubeplay knows the lines that RetroArch 1.22.2 and the cores of December 2026 wrote when they were given games that cannot start: a file that is empty or cannot be read, a file that the core refuses, a BIOS file that the core looked for and names, and an arcade game (in FBNeo or MAME) whose romset is unknown, lacks files or needs another romset beside it. tubeplay itself looks whether a disc has every file that its `.cue` or `.m3u` names. How RetroArch ended tells a crash from a game that tubeplay had to close by force. Any other log is answered with RetroArch's last error as it is. FinalBurn Neo reports a picture of 640x480 and runs nothing when a romset is not complete, so RetroArch counts such a game as started. tubeplay does not: the player gets the message after closing it, the game stays out of Recents, and that picture's timing is not kept as the game's. |
| Core options | A short list per system, in the in-game menu. The choices are kept. See [Core options](#core-options). |
| Signal | CRT modes come from a generated EDID, loaded at Start and removed at Stop ([ADR 0002](adr/0002-crt-modes-through-a-generated-edid.md)). |
| CRT modes | One per distinct game timing in the Library, at most 91. European games that run at 50 Hz get a 50 Hz mode, if the lowest refresh rate in the PC app allows it. |
| Super resolution | 2560 wide by default, 3840 as a choice. |
| RGB range | Always full range (0 to 255), which the dongle's converter expects. There is no setting, because nothing could apply one: the NVIDIA driver sends RGB in full range unless it is asked for limited, and from Wayland nothing can ask (`nvidia-drm` has no property for it). The EDID offers RGB only and calls the range selectable, so the driver also labels the signal as full range. Checked in the source of NVIDIA's open kernel modules: `nvkms-dpy.c` (the default), `nvkms-evo.c` (`nvChooseColorRangeEvo`) and `nvkms-hdmi.c` (the label). |
| Timing base | Sync widths and porches start from Switchres's generic 15 kHz preset. |
| TV limits | A setting. A game outside them uses the nearest allowed CRT mode. |
| Signal position | A setting, with the signal width: where the whole signal sits on the screen. **50 Hz modes** can have their own, because a TV may show its 50 Hz picture in another place. Until the player moves it, it follows the other one. The test pattern appears in a mode of the kind that is being placed (`timing.SLOW_LINES`). The player can also place the signal from the TV, on the **signal screen**. |
| Signal screen | Signal Position, in the TV browser's Settings. The buttons move a preview of the test pattern, because a real move makes the TV go dark for some seconds. Confirm tries the position. It is saved only when the player confirms the picture within 15 seconds. Otherwise the old position comes back, so a position that the TV cannot show never stays (`tubeplay/screens/tuner.py`). |
| TV guard | Keeps the TV output off outside sessions. The player can turn it off to use the port for an ordinary monitor. |
| TV and desktop | During a session the TV is a normal extra GNOME monitor, placed at a far corner and never primary. |
| Audio | Over HDMI to the dongle. The EDID declares audio support. tubeplay sends full level, because Linux starts a new output at 40% (-24 dB), and gives the output its old volume back at Stop. The TV shares its sound card with a PC monitor on the same graphics card, and the card plays to one of them at a time: tubeplay waits for the output of the TV's own port. A game that borrows the TV interrupts the signal for about a second, and the output goes away with it. Until it is back, a game's sound goes to the PC, so a game starts muted until then, for 3 seconds at most. |
| Volume on the TV | Audio, in the TV browser's Settings, has two rows. On Volume, Left and Right change the TV's volume in steps of 5%, from 10% to 150%. On Sound, they and Confirm switch the sound off and on. The volume is the PC app's "TV volume": the session saves it a second after the last step and tells the window. Sound that is switched off comes back with the next change of the volume, and at the next Start. With the sound on the PC, Audio only says so. |
| Library | One folder: `roms/<system folder>/`, `bios/` and `saves/<system folder>/`. Saves are the cores' standard files. Save states, Favorites and Recents are tubeplay's own ([ADR 0003](adr/0003-library-layout.md)). |
| Systems | NES, SNES, Master System, Mega Drive/Genesis, Sega CD, Sega Saturn, Dreamcast, PC Engine, Game Boy, Game Boy Color, Game Boy Advance, Nintendo 64, FBNeo arcade, MAME arcade, Neo-Geo, PlayStation, PC Engine CD and Neo-Geo CD. |
| Recomps and ports | A recomp, an old game turned into a program for the PC, runs on a private screen, and tubeplay brings its pictures to the TV ([ADR 0008](adr/0008-recomps-on-a-stage-of-their-own.md)). PortMaster's `x86_64` ports run the same way (`tubeplay/games/portmaster.py`). |
| Vertical arcade games | Shown upright, three quarters as wide as tall, with black bars at the sides. See [Vertical scaling](#vertical-scaling). |
| Game timing | A table per system and an arcade database derived from MAME's game list, which also gives arcade games their real names. tubeplay corrects its record from the timing the core reports. |
| Cores | tubeplay downloads a core over HTTPS the first time a game needs it ([ADR 0004](adr/0004-tubeplay-downloads-cores-itself.md)). |
| TV browser | Systems list, Favorites, Recents, game lists with subfolders, paging and letter jump, empty systems hidden, the signal screen, and an Exit entry. A name that is too long for its row slides through the row while the cursor stands on it: it waits 1.2 seconds, moves five characters a second until its end shows, waits, and starts over. A list shows 16 rows, and its text keeps 18 lines away from the top and the bottom of the picture, because a TV hides its edges. A list that is longer has a scroll bar at its right side, and an arrow at each end that has more; so do the long lists of the in-game menu. In the first list, Settings and Exit stay on the screen under a line, while the systems above them scroll, and the line under the list says how many systems are below. A game's region and revision, the brackets at the end of its name, have the narrow letters and the color of what matters less. A heart marks a favorite in Recents and in the list of its system. Two lines stand under the list. The first says what just happened. Otherwise it names the game's system in Favorites and Recents, which mix the systems, and in a list of one system that is longer than the screen it names the buttons that go through it faster: the jump to the next letter and the page. The second names the buttons that are not found by trying, for the row under the cursor: the one that adds a favorite, the one that removes a game from Favorites or Recents, the one that switches the emulator, and those that change a setting. The letters of both lines are three quarters as wide as the others, which leaves room for 46 of them instead of 35. Buttons appear in them as pictures (`tubeplay/screens/icons.py`): controllers have different letters on the same place, so a face button is a diamond of four with that one lit, and Select, L, R and R2 are keys with their name. The title bar names the emulator of a system that has two. The in-game menu names the buttons that run the game faster, for RetroArch systems with core options (`System.offered`). `tools/screens.py` draws these screens and those of the in-game menu into PNG files without a TV and without a window. |
| Color schemes | Colors, in the TV browser's Settings, lists tubeplay's own colors, which are those of the box of a blank video tape, and those of six brands of tapes and eleven consoles (`tubeplay/screens/palettes.py`), each with a small picture of its colors. The whole screen takes the scheme under the cursor at once. Confirm keeps it, and Back brings the old one back. The in-game menu, the signal screen and the messages have the same colors. All schemes have a dark background, because a CRT ages where it is lit, and `tests/test_palettes.py` checks that every text can be read. To add one, add it to `Scheme` in `settings.py` and to `PALETTES`. |
| Screen saver | A picture that stands still goes dark after 5 minutes: the TV browser, the in-game menu and the test pattern. One dim word moves over the black picture, so that the TV does not look switched off. The first press only brings the picture back. A game that runs is left alone. A setting: never, or 1 to 15 minutes (`tubeplay/screens/saver.py`). |
| 480-line games | Line blend to 240 lines. Applies to Nintendo 64, PlayStation and any other game that switches to 480 lines. See [Vertical scaling](#vertical-scaling). |
| Analog filters | Off by default, chosen per system in the PC app, or on the TV: with Analog Filters in Settings, and with Settings in the in-game menu, which changes the picture of the game at once. They soften the picture as a video cable does ([ADR 0006](adr/0006-analog-filters-in-a-pass-of-their-own.md)). |
| Handheld picture | For GBA, and separately for Game Boy and Game Boy Color: Original (one game line per TV line, centered, the default), Full screen with the correct shape, or Full screen stretched. Full-screen scaling offers Box (even coverage, default), Sharp (Lanczos-2 with anti-ringing and vertical CAS), or Edge-adaptive (FSR 1.0 EASU + RCAS). See [Vertical scaling](#vertical-scaling). |
| Nintendo 64 | Mupen64Plus-Next with ParaLLEl-RDP on Vulkan, rendered at 4x, which gives every dot of a TV line its own detail. The player can choose 1x to 8x. See [Higher resolution](#higher-resolution). The right stick is the C buttons by default. The player can switch to gopher64 in the list of the games (`tubeplay/games/gopher64.py`). It runs homebrew that the core stops at: the core's fast translation of the console's code gives up on some of what newer compilers make, and its slower ways did not draw such a game within 25 seconds. gopher64 is no core, so it runs on the stage, as recomps do. Its saves and save states are its own, because neither emulator reads the other's. |
| Controls | Gamepad: Up/Down move, faster the longer they are held (10 rows a second at first, 40 after three seconds), Left/Right change page, L/R jump to the next letter, East confirms, South goes back, North adds a favorite, West switches the emulator in the list of Nintendo 64 games, Select pressed twice removes one (the first press asks, and any other button means no), the **menu button** (Home, or Select+Start) opens and closes the in-game menu. In a game, holding Select and R2 runs it faster. On a setting, Left and Right change its value. Keyboard: arrows, Page Up/Down, Return, Backspace, Insert, F2. |
| Fast-forward | While Select and R2 are held on one controller, the game runs up to 4 frames for each one shown, without sound, and does not see the two buttons. `native/libretro/coreoptions.c` runs the core that many times within one frame of RetroArch, as long as that fits into half a frame's time. The part of a frame that RetroArch takes does not count as the core's: on the TV it waits there for the next frame of the screen. RetroArch still shows one picture per frame of the TV, so the signal and the timing of the pictures stay as they are. RetroArch's own fast-forward does not work on a borrowed TV: it asks the driver for pictures without waiting for the screen. A heavy game runs fewer frames: Nintendo 64 games run 2 to 3 for each one shown. |
| Lost controller | When a controller that was pressed since the last game goes away during a game, the game pauses: tubeplay opens the in-game menu, which says "Controller disconnected". A controller that nobody pressed can come and go. |
| Controller mapping | Known controllers work without setup. A mapping screen in the PC app covers the rest and lets the player change any controller. |
| PC app | Library folder, games, recomps, PortMaster ports, cheats, TV output and width, audio output, signal position for 60 Hz and for 50 Hz modes, picture area with a test pattern, analog filters, input lag settings, TV limits, screen saver, TV guard, handheld pictures, controllers and rumble strength, development live-reload toggle, Start and Stop with status. |
| Session end | The Stop button, closing the PC app, or Exit in the TV browser, which asks for a second press. |
| Technology | Python 3.14, fully typed. PC app in GTK4/libadwaita, TV browser in SDL3. Ruff formats and lints, mypy runs in strict mode. See [Why Python](#why-python). |
| Input lag | Measured. Target: a median of at most one frame, less if possible. See [Input lag](#input-lag). |

### Vertical scaling

One RetroArch shader, `crt.slang`, places and scales the emulators' pictures
(with `fsr_easu.slang` and `fsr_rcas.slang` ahead of it when handheld
Edge-adaptive (FSR) scaling is chosen), and `native/stage/tvstage.frag` does
the same for a recomp. If an analog filter is on, it runs before `crt.slang`,
in a shader of its own. Each TV line is the average
of the game lines it covers, weighted by how much of each it covers, and
computed in linear light so that brightness is preserved. Every dot of a TV
line is the average of the game pixels it covers in the same way. Most games
are far narrower than the super resolution, so their pixels stay as they are.

- **Same line count:** every game line passes through unchanged.
- **480 lines to 240 (line blend):** each TV line is the average of two game
  lines. The core must combine both fields into one 480-line image (its
  "weave" option). Fine text gets softer and fast motion shows a slight
  ghost, but nothing flickers. The shader reads the game's line count on
  every frame, so a game that changes between 240 and 480 lines needs no TV
  re-sync.
- **Fewer lines than the game** (the player lowered the height): by default
  most game lines stay exact, and here and there one TV line shows two of
  them averaged. From 240 to 230 lines, 10 TV lines are such pairs. The other
  choice blends every line evenly, which is softer and ripples less when the
  game scrolls up or down.
- **Vertical arcade games:** the core delivers the picture lying on its side,
  and RetroArch stands it upright. Its rows then run down the TV, and most
  games have more of them than the TV has lines: Pac-Man's 288 rows become 240
  TV lines, in the way the player chose for a lowered height. With merging, 48
  TV lines show two rows averaged. No analog filter applies, because a filter
  works along the game's own lines, and those stand on end here.
- **Full screen, correct shape:** the largest picture that keeps the
  handheld's proportions. GBA fills the width and uses 213 lines, with thin
  bars above and below. Game Boy uses all 240 lines and 83% of the width.
- **Full screen, stretched:** the whole 4:3 screen. On GBA two game lines
  become three TV lines: the first line, an even mix, the second line. The
  picture is 12.5% taller than on a real GBA.
- **Full-screen handheld scaling:** applies whenever a handheld's full-screen
  height exceeds its own line count. **Box (even)** is the linear-light coverage
  average above. **Sharp (Lanczos)** uses the same linear-light horizontal
  coverage averaging as Box and replaces vertical box averaging in `crt.slang`
  with 4-tap anti-ringing Lanczos-2 plus 1D vertical contrast adaptive
  sharpening. **Edge-adaptive (FSR)** runs two passes (`fsr_easu.slang` and
  `fsr_rcas.slang`) directly to the target scanline height in square pixels
  (320×213 for GBA Full, 320×240 for Stretched, 267×240 for GB/GBC Full), so
  `crt.slang` places each line 1:1 without a second vertical resample; analog
  filters are disabled while FSR is active ([ADR 0006](adr/0006-analog-filters-in-a-pass-of-their-own.md)).

### Higher resolution

The Nintendo 64 core can draw 3D in a higher resolution than the console did.
The TV still shows 240 lines, but each line has 2560 dots, so the extra detail
across is really visible. The extra detail down becomes smoothing: a TV line is
the average of all the rows it covers.

| Setting | A 240-line game | A 480-line game | Mario Kart 64 | Vigilante 8 | GPU memory |
| --- | --- | --- | --- | --- | --- |
| 1x | 640x240 | 640x480 | 3.7 / 7.2 / 9.0 ms | 2.0 / 7.3 / 9.4 ms | 0.4 GB |
| 2x | 1280x480 | 1280x960 | 3.0 / 6.7 / 9.5 ms | 2.3 / 10.5 / 13.7 ms | 0.7 GB |
| **4x** | 2560x960 | 2560x1920 | 4.0 / 6.6 / 9.2 ms | 2.6 / 8.1 / 10.0 ms | 1.5 GB |
| 8x | 5120x1920 | 5120x3840 | 4.1 / 12.1 / 14.9 ms | 3.3 / 15.8 / 18.6 ms | 4.7 GB |

The sizes are what the core delivers to the shader. The times are the work for
one frame, up to the finished picture, on the direct path: the median, and what
95% and 99% of the frames stay under. They were measured in the games' own
demos on the simulated TV on 22 December 2026, and vary by a few milliseconds
with what else the GPU does. A frame has 16.7 ms.

- **4x is the default.** It gives one column per dot, and costs hardly more time
  than 1x. 8x looks almost the same, takes three times the GPU memory, and
  missed 31 of 777 refreshes in Vigilante 8. It also costs input lag, because
  the direct path can hold a slow frame back for less time.
- **Text and 2D pictures stay as sharp as at 1x.** The core draws them at the
  original resolution (its "native TEX_RECT" option).
- **Line counts:** the core always delivers 640 columns times the setting, so
  the shader works out the setting from the width, and the game's own line
  count from that. The core reports 640x480 at every setting, so the CRT mode
  does not depend on it.
- **480-line games** use "weave" at every setting. The core advises "bob" above
  1x, but bob moves the picture up and down by a quarter of a TV line between
  fields.
- PlayStation runs on SwanStation (Vulkan): 4x internal resolution, PGXP
  geometry correction, 24-bit true color, 4x MSAA, and FMV chroma smoothing are
  on by default, with optional Box/Adaptive downsampling, texture filtering,
  overscan cropping and CPU overclocking in Core Options. Memory card saves use
  the standard 128 KB libretro `.srm` format.
- Dreamcast runs on Flycast (Vulkan) at 4x (2560x1920) by default, with 1x to 8x
  scaling, alpha sorting, and anisotropic filtering in Core Options.

### Core options

A core has dozens of options, and RetroArch 1.22 cannot show only some of
them. So tubeplay puts a small library between RetroArch and the core
(`native/libretro/coreoptions.c`). RetroArch hears only of the options that a system
offers in `tubeplay/games/option_lists.py`, with short names that fit the TV. For every
other option the core gets tubeplay's fixed value, or its own default, so
nothing that the picture depends on can be changed by accident.
[core-options.md](core-options.md) lists the options and the reasons.

- **Kept:** tubeplay's in-game menu writes a choice at once, one file per
  system in `~/.local/share/tubeplay/core-options`. It leaves out the values
  that equal tubeplay's default, so that a better default reaches the player
  later. RetroArch writes its options when a game closes, and it never hears of
  a change made in tubeplay's menu. So it gets option files of its own for the
  game (`own-options` in its folder), and cannot put old values over the
  player's choices.
- **For one game:** Core Options, Change for This Game. From then on, a choice goes
  to the game's own file. What was chosen before it stays with the whole system.
- **Undo:** Core Options, Reset to Defaults, or delete the file.
- **Without tubeplay's menu** (`tvoverlay.so` is missing), RetroArch's own menu
  shows the options and RetroArch writes the choices when the game closes.
  tubeplay then removes the values that equal its default.
- **"(Relaunch)"** in a name means that the core reads the option only when a
  game starts. The menu's Relaunch closes the game and starts it again. Its
  Console Reset is not enough, because the core stays loaded.

- **Fixed values always win.** A saved choice can never replace one, and a saved
  value that is not offered, or that the core no longer has, counts as the
  default.

To offer another option, add an `Option` to the system's list in `option_lists.py`: the
core's key, a label, tubeplay's default, and names for the values. Its other
fields:

- `info`: one line at the bottom of the menu, at most 47 characters.
- `restart`: the core keeps the old value until the next start, and the menu
  says "(Relaunch)". Use it for every option that does harm in a running
  game, or that makes RetroArch rebuild its video driver, which can lose a
  borrowed TV.
- `also`: other core options that follow from a value, for one label that sets
  several.
- `rates`: the refresh rate that a value leads to, such as 60.0988 Hz for a
  European game at 60 Hz. tubeplay then knows the right CRT mode before the
  start. What the core reports is recorded only while no value decides the rate,
  so the game's own rate is still known after a change back.
- `for_tv`: a handheld's picture then fills the TV's shape, as with the Super
  Game Boy's frame.
- `controller`: the values are libretro's controller types, for every player,
  and not an option of the core.

A key that ends in `*` stands for every option of the core whose key starts like
it and whose name starts with the label. Arcade games need that, because their
switches differ from game to game and FBNeo names them only while it loads one.

`tools/options_check.py SYSTEM` lists what a core has, and without a system it
compares the lists with the installed cores. `tools/core_check.py SYSTEM GAME`
then tries every value in a game.

### Input lag

Measured from the button press reaching Linux to the start of scanout of the
first frame that changes, with a test core that responds in the same frame.

- **Target:** a median of at most 16.7 ms, one frame.
- **Goal beyond it:** about 12 ms. A press waits half a frame on average
  before the game next reads the controller, so 8 ms is the floor at 60 Hz
  without running ahead.
- **Not counted:** the controller's own delay, and frames the game itself
  takes to react. Streets of Rage 2 takes one.

What keeps it low:

1. Vulkan with two swapchain images, and late input polling
   (`tubeplay/play/retroarch.py`).
2. A display lease: the game draws on the TV directly, because GNOME adds more
   than a frame. `native/display/tvlease.c` times each frame by the TV's real refresh.
   See [ADR 0005](adr/0005-games-borrow-the-tv-from-gnome.md). A game that runs
   through the desktop uses RetroArch's automatic frame delay.
3. One preemptive frame, which hides one frame of the game's own delay. It is
   on where the core is light and its save states are exact: the 2D cartridge
   systems and the arcade systems of FinalBurn Neo. It is off for Nintendo 64,
   MAME and the disc systems (`run_ahead` in `tubeplay/games/systems.py`). The
   player can switch it off everywhere.
4. The game's process goes before others (`tubeplay/play/priority.py`), and the
   graphics card keeps its clocks up (`tubeplay/play/awake.py`).

Result on the TV on 22 December 2026: a median of 13.4 ms, and 95% under 21.0 ms.
Through the desktop it was 29.8 ms with RetroArch's automatic frame delay (39.2 ms
without it; see [ADR 0005](adr/0005-games-borrow-the-tv-from-gnome.md)).

### Why Python

During a game, tubeplay's Python does no work per frame. Emulation, video,
audio and input run in RetroArch and its cores, which are C and C++, and
scaling runs on the GPU. What tubeplay adds to every frame is C, in `native/`.
The TV browser draws a list of text at 240 lines.

## Rules

- Every game line maps to exactly one TV line. A game with fewer lines than
  the CRT mode is centered with black bars. The exceptions are 480-line
  games, vertical arcade games, handheld full screen, and games that exceed the
  TV limits. All four use the shader in [Vertical scaling](#vertical-scaling).
- The picture's width follows the system's original aspect ratio inside the
  picture area, except in the stretched handheld picture.
- The picture area is one setting for all games. It moves and resizes the
  picture inside the CRT mode and does not change the signal timing.
- A game added during a session whose timing is new uses the nearest CRT mode
  until the next Start.
- Favorites and Recents are stored in tubeplay's own data folder, not in the
  Library.
- A patch file beside a game, with the game's name, is applied by RetroArch as
  the game loads: `.ips`, `.bps`, `.ups` or `.xdelta`, then the same with 1 to
  9. RetroArch looks beside the file it loads, so tubeplay copies the patches
  of a zipped game beside the unpacked file. In a zip with several games, a
  patch has the name of its game, not of the zip. RetroArch patches only a
  game that it reads itself: cartridge cores let RetroArch apply patches, while
  the arcade and disc cores read their own files.
- tubeplay uses its own RetroArch configuration and leaves
  `~/.config/retroarch` alone.
- Controllers use RetroArch's automatic profiles until the player maps them.
  The mapping screen asks for each button in turn, by position, and includes
  Home. A button the controller lacks can be skipped. One mapping serves both
  the TV browser and RetroArch.
- A controller mapping can have changes for one system, mainly for the
  Nintendo 64's C buttons and Z. RetroArch reads them when a game starts, and
  has no command to read them again. So the PC app locks the changes of
  the system whose game runs, and shows that system when the game starts. The
  changes of the other systems stay free.
- Home and Select+Start both work at all times. There is no setting to choose
  between them. Steam can also react to Home while it is running.
- No automatic save state on exit, no box art, English only.
- Multi-disc games appear once, through their M3U file. BIOS
  files for PlayStation and the CD systems are read from the Library's
  `bios/` folder. A line of the M3U can name its disc after a `|`.
- The PC Engine CD core (`mednafen_pce`) has no disc drive that a frontend can
  reach, and it refuses every M3U file: its loader never reports success for
  one. So a PC Engine CD game with several discs cannot be played from an M3U
  file. Each disc works as a game of its own.
- The administrator helper is installed once and then runs without a
  password. It is owned by root, uses only Python's standard library, and
  runs in Python's isolated mode. It only loads or removes an EDID and
  switches the TV output, only for the configured output, and it refuses an
  EDID that contains any mode outside the 15 kHz line-rate window.
- If tubeplay crashes during a session, the output stays in a CRT mode. The
  next launch cleans up, and the TV guard switches the output off at the next
  boot.
- Installation is a script plus a desktop entry, run from this repo.
