# RetroArch runs the games

tubeplay starts RetroArch for each game. tubeplay itself draws the TV browser,
the PC app and the in-game menu
([ADR 0007](0007-tubeplay-in-game-menu.md)). We chose this because RetroArch
already provides cores, audio sync, controller profiles, pause and save states.

## Considered options

- **Our own libretro frontend.** It gives one consistent look and full control
  of timing, but means writing video output, audio sync, input mapping, save
  states and core options before anything is playable.

## Consequences

- tubeplay keeps its own RetroArch configuration and never edits the player's
  `~/.config/retroarch`.
- tubeplay controls RetroArch through its standard-input command interface.
  The UDP command port stays off: it listens on every network interface
  without authentication.
