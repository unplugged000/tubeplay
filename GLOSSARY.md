# tubeplay

tubeplay lets a PC play classic games on a CRT TV at their original
resolution and refresh rate.

## Language

### Surfaces

**PC app**:
The mouse-and-keyboard window on the PC monitor where the player configures tubeplay and starts or stops a session.
_Avoid_: setup window, GUI, config app, settings app

**TV browser**:
The screens shown on the TV for choosing a game: the Systems list, Favorites, Recents and each system's game list.
_Avoid_: frontend, UI, launcher menu

**In-game menu**:
The menu opened during a game to resume, save or load a save state, change the disc, switch cheats, change core options or tubeplay's own settings, reset the console, relaunch or close the game. The game is paused while it is open.
_Avoid_: pause menu, quick menu, system menu

**Color scheme**:
The colors of the TV browser and the in-game menu, named after the console or the brand of video tapes that they come from. The player chooses one on the TV.
_Avoid_: theme, skin, palette (for the scheme as the player sees it)

**Relaunch**:
Closing the running game and starting it again, so that it takes every change that waits for a new start.
_Avoid_: restart, reload

**Console Reset**:
The reset button of the console. The game begins again, and the emulator keeps running as it is.
_Avoid_: restart, reset game

**Menu button**:
The control that opens and closes the in-game menu: the controller's Home button, or Select and Start together.
_Avoid_: hotkey, guide button

**Stage**:
The private screen that a recomp runs on, which nobody sees, and the program that brings its pictures to the TV.
_Avoid_: sandbox, virtual desktop, wrapper

**Curtain**:
What the TV shows in place of a recomp's picture until the game itself has begun. Behind it, tubeplay passes the recomp's own launcher.
_Avoid_: loading screen, splash

**Controller mapping**:
The record of which physical button on a controller plays which role, made in the PC app's mapping screen. It can hold changes for one system.
_Avoid_: profile, remap, bindings

**Session**:
The period between Start and Stop, during which the TV output is on and the TV shows the TV browser or a game.

**Screen saver**:
The black picture with one moving word that replaces a picture that has stood still for some minutes. It spares the TV's tube.
_Avoid_: screensaver, attract mode, burn-in protection

### Library

**Library**:
The folder holding the player's games, BIOS files and saves.
_Avoid_: ROM dir, collection, storage

**System**:
A console, computer or arcade platform whose games tubeplay can run.
_Avoid_: platform

**System folder**:
The folder for one system's games inside the Library, for example `sega_smd`.

**Game**:
One entry in a system folder that the player can launch.
_Avoid_: ROM, content, title

**Vertical game**:
An arcade game made for a screen that stood on its short side. tubeplay shows it upright, with black bars left and right.
_Avoid_: TATE, rotated game

**Recomp**:
An old game turned into a program for the PC, by translating the original's code or from source code that fans restored. It runs without RetroArch and without a core.
_Avoid_: native game, decomp

**Port**:
A Linux `x86_64` PortMaster game in `roms/ports/`, launched through a `.sh` script on the stage.

**Original**:
The player's own copy of the game that a recomp was made from. The recomp takes its pictures, sound and levels from it.
_Avoid_: source ROM, base game, asset file

**Release**:
One version of a recomp as its project published it. tubeplay knows one release of each recomp, and downloads no other.
_Avoid_: build, binary

**Core**:
The emulator program that runs the games of one system.
_Avoid_: emulator, engine

**Second emulator**:
A program that runs the games of a system instead of its core, on the stage as a recomp does. The player chooses between the two in the TV browser. Only Nintendo 64 has one: gopher64.
_Avoid_: standalone, alternative core

**Core option**:
A setting of a core or of a second emulator. tubeplay offers a few of them in the in-game menu, keeps the player's choice, and fixes or hides the rest.
_Avoid_: core setting, variable

**Save**:
A game's own progress data, written by the game as it would be on the original hardware.
_Avoid_: SRAM, battery save

**Save state**:
A snapshot of a running game, stored in a numbered slot from the in-game menu.
_Avoid_: state, snapshot

**Disc**:
One of the CD images of a game, in the order of its M3U file. The in-game menu changes the disc in the drive, and tubeplay starts the game with the disc it was closed with.
_Avoid_: disk, image, CD

**Cheat**:
A code that changes a game while it runs, such as one for lives that do not run out. It comes from a cheat file with the game's name, and the in-game menu switches it on or off.
_Avoid_: hack, trainer, code (for the cheat as the player sees it)

**Cheat database**:
The cheat files that tubeplay downloads from the libretro build server, for the systems whose cores run cheats.
_Avoid_: cheat pack, cheat list

**Fast-forward**:
Running a game faster than the console would, while Select and R2 are held. The picture skips frames and the sound is off.
_Avoid_: turbo, speed-up, frame skip

**Favorites**:
The games the player has marked for quick access in tubeplay, across all systems.

**Recents**:
The games the player launched last in tubeplay, newest first, across all systems.

### Picture

**TV output**:
The PC video output that is wired to the TV.
_Avoid_: HDMI port, second screen

**CRT mode**:
One of the progressive video modes tubeplay can send on the TV output at the TV's 15 kHz line rate, defined by its line count and refresh rate. tubeplay sends the one closest to the game's timing.
_Avoid_: 240p mode, modeline, resolution

**Game timing**:
A game's original refresh rate and line count. It decides which CRT mode the game uses.

**Super resolution**:
A CRT mode width many times wider than any game's, so that every game width scales cleanly.

**Picture area**:
The part of the CRT mode's visible area that the game picture occupies. The player can shift and shrink it to fit the TV.
_Avoid_: viewport, overscan setting

**Line blend**:
Showing a 480-line game in a 240-line CRT mode by averaging each pair of lines.
_Avoid_: deinterlacing, downscaling

**Full screen**:
The optional handheld picture scaled up to fill the picture area, either with the correct shape or stretched to 4:3.
_Avoid_: zoom

**Signal position** and **signal width**:
Where the whole signal sits on the TV's screen, and how much of the screen's width it fills. Changing them cuts and scales nothing, but the TV has to lock again. The picture area moves and resizes the picture inside the signal. 50 Hz modes can have a signal position and width of their own.
_Avoid_: centring, offset

**Signal screen**:
The screen of the TV browser on which the player places the signal with the controller. It previews a position, tries it, and keeps it only when the player confirms the picture.
_Avoid_: calibration, geometry menu

**50 Hz mode**:
A CRT mode slower than 54.7 Hz, which has 288 lines or more from one picture to the next. A TV may show such a picture in another place than a 60 Hz one, so these modes can have their own signal position. A game with 268 lines or more also gets one, because it does not fit the line rate at 60 Hz.
_Avoid_: PAL mode

**TV limits**:
The range of refresh rates and the highest line count that the player's TV shows well. A game outside them uses the nearest CRT mode inside them.

**TV guard**:
The protection that keeps the TV output switched off whenever no session is running, so the TV only ever receives a CRT mode.
_Avoid_: lock, safety switch
