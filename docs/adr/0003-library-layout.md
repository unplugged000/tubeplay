# The Library is one folder, and saves are the cores' own files

The Library is one folder with a fixed layout: `roms/<system folder>/`, `bios/`
and `saves/<system folder>/`. tubeplay reads and writes each game's own save
there as the core's standard file (`Game.srm`), under the game's name. We
chose this so that the folder can move between machines: another libretro
frontend that runs the same core reads the same saves.

## Boundaries

- **Save states** are tubeplay's own, in `saves/<system folder>/tubeplay/`.
  tubeplay never changes a save state outside that folder. A save state only
  loads in the same core version, so it does not travel as a save does.
- **Favorites and Recents** are tubeplay's own lists. They are not stored in
  the Library.
- A save is only as compatible as the cores that write it. So the fixed core
  options keep each core's standard save files
  ([core-options.md](../core-options.md#fixed)), and PlayStation runs on
  SwanStation, whose memory card has the standard libretro `.srm` format.

## Consequences

- A save that tubeplay writes can be unreadable on another machine, if that
  machine runs a different core for the system.
- tubeplay reads cartridge games from zips. A save has the zip's name, so it
  still fits when the game is unpacked under the same name.
