# Recomps run on a private screen, and tubeplay shows their pictures

**Accepted and built on 24 December 2026:** `native/stage/tvstage.c`, `native/stage/tvframes.c`,
`tubeplay/games/recomps.py`, `tubeplay/play/stage.py`.

A **recomp** is an old game turned into a program for the PC: a static
recompilation such as Banjo: Recompiled, or a port made from a decompilation such
as Dusklight (Twilight Princess) and Ghostship (Super Mario 64). Each one is a
desktop program with its own renderer, settings and launcher. None of them knows a
TV with 240 lines, and none takes commands while it runs.

gopher64, the second emulator for Nintendo 64 games, is such a program too, and runs here in
the same way since 29 December 2026.

So tubeplay does not ask them to fit the TV. It gives each one a desktop that is
easy to live in, and takes the finished pictures away from it:

- **The stage** (`native/stage/tvstage.c`) starts an X server that nobody sees (Xvfb),
  with one 4:3 monitor of 2560x1920, and is its window manager. Every window
  fills the monitor. So every game gets the shape of the TV, whatever its own
  settings say. This is the global configuration: it needs nothing from the game.
- **A Vulkan layer in the game** (`native/stage/tvframes.c`) answers for the window. It
  makes the window's pictures in memory that the stage can open as well, and says
  when one is finished. A game with OpenGL gets there through Mesa's Zink. Games that
  cannot load the 64-bit Vulkan layer (32-bit OpenGL ports such as AM2R, or X11
  software renderers) fall back to XShm capture from Xvfb (`TUBEPLAY_STAGE_CAPTURE`).
- **The stage scales** each picture to the TV's lines with the averages of
  `crt.slang`: eight rows of the game make one line of the TV. It shows them
  through `native/display/tvlease.c` and `native/display/tvoverlay.c`, which are the same as for
  RetroArch. Without a borrowed TV it opens a window on the TV instead.
- **An adapter for each game** (`tubeplay/games/recomps.py`) says the rest: where the
  release is, which original game it needs, which settings to write, how to get
  past its launcher, and how it wants to be closed.

## What follows from it

- **Any game can be paused.** The game is another process, so the stage stops it as
  a whole (SIGSTOP) while the in-game menu is open. The stage goes on drawing.
- **Input lag should be as low as for RetroArch.** The game waits inside its own
  `vkQueuePresentKHR` until the TV is ready for the next picture, and no picture
  waits in a queue. That holds for a game that begins its next picture when the
  wait ends. It was tested without the TV, and the lag was never measured on it.
- **Nothing reaches the PC's desktop.** No window, no dialog, no keyboard. The
  game gets names for the Wayland desktop and the session bus that do not exist.
  A game that asks a question in a window waits for ever, so the log names every
  window that opens.
- **A game's own settings open on the PC only.** They are made for a mouse and a
  keyboard, and on the TV a player could not get out of them with the controller. The
  PC app starts the game in a window of its own, with the same folder, so what is
  changed there holds on the TV.
- **What a game writes over its picture has to be readable in 240 lines.** Games with
  fixed-size text (Super Mario 64, Diddy Kong Racing, the 31 reModel games, and PortMaster
  ports) get a private screen of 1280x960, where the letters are larger; AM2R runs at
  320x240.
- **A game is data, as far as that goes.** An adapter is about 50 lines of settings, and
  what holds for all games belongs into the stage. A new game that needs a
  mechanism of its own, or C code, can have it when there is no other way:
  `native/stage/tvapart.c` is ten lines for GoldenEye, and `native/stage/tvxf86vm.c` is a minimal
  32-bit `XFree86-VidModeExtension` shim for GameMaker 1.4's runner (AM2R) inside Xvfb.
  But that is what breaks and costs time later, so only games that somebody can play and
  test get an adapter.
- **Save states only where the game has its own.** reModel, 007: The World Is Not Enough
  and Kid Icarus: Uprising write one file at a key press, and read it again at another
  (`quick_save` in the adapter). tubeplay makes its ten slots of that: to save, it lets the
  game run for the moment that the file takes, and moves the file to the slot. To load, it
  copies the slot back first. That file is tubeplay's from then on: a quick save that the
  player makes in the game's window on the PC is replaced. gopher64's works in the same way. The other games have none, and
  the menu leaves them out.
- **No fast-forward and no core options.** They belong to libretro. gopher64 has options all
  the same: tubeplay writes the player's choices into its settings before each start.
- **Releases are pinned.** tubeplay downloads one version of each game from the
  project's own release page, and compares it with a SHA-256 in the source. An
  adapter knows the settings and the launcher of that version only.
- **No game data comes with it.** The player's own copy in the Library is checked
  by its hash and converted when the recomp wants another form.

## Considered options

- **Use or fork a launcher for recomps.** Those that exist download games, and
  some write settings into them, game by game. None sets a resolution and shape
  for all games, and none can draw on a TV like this one.
- **Only a window size and settings, on the TV's own mode.** A window of 2560x240
  has the shape 32:3 for a game, which thinks that dots are square. Most games
  would draw a wide, flat picture.
- **A ready-made nested compositor.** It nests a game in the same way. But it
  cannot borrow a TV from GNOME: it shows its picture through GNOME, which cost
  more than a frame of lag ([ADR 0005](0005-games-borrow-the-tv-from-gnome.md)),
  or needs the graphics card for itself.
- **Everything in one layer inside the game**, without another process. That saves
  a switch between processes for each picture. But a game that crashes would
  take the TV with it, stopping the game would stop the menu too, and
  `tvlease.c` would have to live with whatever queues a game uses.
- **SDL's own ways out** (its `kmsdrm` and `offscreen` drivers). They differ
  between SDL 2 and 3, and Dusklight accepts only X11 and Wayland.

## Limits and workarounds

- The picture is copied between two processes, and the game waits for its own
  graphics work to finish.
- A game can hang when one of its threads misses a wake-up call. So the stage stops a
  game for 20 ms when no picture has come for two seconds: Linux then makes every
  sleeping thread look again.
- The controller's presses while the menu is open wait in the kernel and reach
  the game when it goes on. Banjo-Kazooie, GoldenEye and Super Mario 64 do
  nothing with them, because they look only at the last state.
- A game's own frame limiter runs beside the TV's clock. At 60 against 59.94 Hz one
  picture in 17 seconds is shown twice or dropped. A limiter that counts from
  the end of a picture halves the rate.
- Twilight Princess runs at 30 steps a second and draws the pictures in between by the
  clock, which it reads when it draws. Every second picture computes a step first, so its
  clock is a little later, and motion is slightly uneven also when no picture is late.
  That is from its source code, and how much it matters was not measured.
- reModel (31 Sega Model 2 games) and Cab603 (2 Sega Model 3 games) are emulators for one
  board rather than recomps of one game. They are here because they are programs with a
  window like the others. So their own menus stay on the PC. Select is the coin, so these
  games see it. Select and Start together open tubeplay's menu and stop the game in the same
  moment.
- A save state fits one version of the recomp. After an update the game refuses the older
  ones, and says so over its picture. A state of 007: The World Is Not Enough has up to
  64 MB and takes 1 to 3 seconds. Now and then that game misses the key: the menu then says
  that it could not save, or the game goes on where it was.
- The save states of Kid Icarus: Uprising follow its source code and were never tried.
- Launchers are passed with key presses and clicks on the private screen, at
  places that hold for the pinned version. When a game has not made its files
  after some seconds, the clicks are repeated.
- **Perfect Dark's project replaces its only release with each new build.** When
  that happens, tubeplay refuses the new file and a new installation of the game
  fails, until somebody checks the new build and puts its number into
  `recomps.py`. An installed one keeps working.
- Diddy Kong Racing refuses a save folder that is a link, and GoldenEye, Perfect
  Dark, Rave Racer and AM2R save into single files or fixed config folders. Their
  saves are copied to the Library after each game, and the newer one wins. A save
  file that a game deletes comes back.
- OpenGL games need Mesa's Zink on the NVIDIA driver. Perfect Dark hangs there with
  two pictures in turn, so games always get three.
- Twilight Princess ignores the sound output that it is told, and begins on the PC's
  own one. tubeplay moves the sound within a quarter of a second.
- Diddy Kong Racing asks whether it may send reports about crashes. tubeplay answers
  no, once. The player can change that in the game's settings, on the PC.
- 007: The World Is Not Enough compiles its recomp module offline from the original
  on its first start (tens of seconds on a modern PC, tracked through
  `cache/local-aot/receipt.txt`). Because `SLOW_SECONDS` in `tubeplay/play/stage.py`
  is 40, the curtain can briefly warn that starting is slow right before it finishes;
  later starts take under three seconds. The game also binds Select to its objectives
  overlay, which tubeplay keeps hidden so Select+Start stays reserved for the in-game
  menu.
- Rave Racer (`namco22-decompile`) uses a 4096x4096 OpenGL texture atlas by default,
  which causes 30 to 47 ms stalls in Mesa Zink on scene changes. `PROPCYCL_TEXATLAS=0`
  switches it to per-quad textures and removes those stalls, and
  `PROPCYCL_TEXORPHAN=0`, `ZINK_DEBUG=noshobj,nobgc` and `mesa_glthread=false` avoid
  crashes in Mesa Zink on NVIDIA during long races and shutdown. `RR_VSYNC=1` makes it
  follow the TV's 59.904 Hz refresh instead of its internal timer on Xvfb (which
  reports 0 Hz), and `--record /dev/null` stops it from writing input recordings on
  every run. Start and R3 are hidden because the arcade cabinet had no Start button
  and the port binds both to its own menu. Older MAME sets (`raveracw`) also ship
  EEPROM calibration for a different cabinet's wheel and pedals, so `recomps.prepare`
  realigns that calibration block when needed and seeds tighter stick defaults on
  first run.
- The controller's buttons cannot be changed for each game in tubeplay, as they can for
  a system. The recomps have settings of their own for that.
- When the stage itself is killed by force, programs that the game started live on.
  The game itself ends.
