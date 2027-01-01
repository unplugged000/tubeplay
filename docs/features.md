# Features

What tubeplay can do, one line each. The README says how to begin, and
[games.md](games.md) what it plays.

<!-- tests/test_features.py compares the names in the comments with the code: each setting,
entry of the in-game menu and command needs a line here. -->

## On the TV

- Lists of games by system, with Favorites, Recents and a jump to the next letter
- A second emulator for Nintendo 64 games <!-- emulators -->
- Colors of old video tapes and consoles <!-- scheme -->
- A screen saver, to spare the tube <!-- screen_saver -->
- Placing the picture on the screen, apart for 60 Hz and 50 Hz games <!-- signal, signal_50 -->
- The TV's volume, and sound on the TV or on the PC <!-- volume, audio, pc_sink -->

## In a game

- A menu over the game, which waits meanwhile <!-- Resume, Relaunch, Close Game -->
- Ten save states with pictures <!-- Save State, Load State -->
- Changing discs <!-- Change Disc -->
- Cheats from libretro's database, or your own <!-- Cheats, tubeplay cheats -->
- The options of the emulator that are worth changing, for a system or one game <!-- Core Options -->
- The console's Reset button <!-- Console Reset -->
- Filter, scaling, volume and rumble, without leaving the game <!-- Settings -->
- Faster, while Select and R2 are held
- Translations and hacks as patch files, see [games.md](games.md#translations-and-hacks)
- A pause when the controller disconnects

## Picture

- Each game at its own refresh rate, within the limits that you set for your TV <!-- limits -->
- The game's lines one to one on the TV's, where they fit, and a choice of how fine the
  columns are <!-- width -->
- Filters that soften the picture as a video cable does, for most systems <!-- filters -->
- Handheld games in their original size or on the full screen <!-- gba_picture, gb_picture, handheld_scaler -->
- A picture that can move and shrink, for a TV that hides its edges <!-- area -->
- Lines that do not fit are merged, which is sharper, or blended, which is smoother <!-- sharp -->

## Input lag

- Games are drawn directly on the TV, past the desktop <!-- direct -->
- Games follow the TV's own refresh, and read the controller as late as they can <!-- real_refresh -->
- One frame of the game's own lag is hidden, where the emulator is fast enough <!-- run_ahead -->
- You can measure it: `/usr/bin/python3 -m tubeplay lag` <!-- tubeplay lag -->

## On the PC

- An app to choose the games' folder and most settings, and to start and stop <!-- library -->
- Most controllers work at once. Buttons can be changed for all systems or for one, and rumble
  has a strength <!-- rumble -->
- A guard that keeps the TV output off while tubeplay is not running
- A test of the signal before you connect the TV <!-- tubeplay signal -->
- The TV's lists without the app (`/usr/bin/python3 -m tubeplay session`), or in a window on
  the PC (`/usr/bin/python3 -m tubeplay window`) <!-- tubeplay session, tubeplay window -->
- For developers: taking over changed code while it runs <!-- live_code -->
