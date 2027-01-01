# The Library is one folder, and saves are the cores' own files

The Library is one folder with a fixed layout: `roms/<system folder>/`, `bios/` and
`saves/<system folder>/`. A game's save there is the file that its core writes by default,
such as `Game.srm`. We chose this so that the folder can move between machines: another
libretro frontend that runs the same core reads the same saves.

What does not travel is kept apart. Save states load only in the same version of a core,
so tubeplay's are in a folder of their own. Favorites and Recents are not in the Library.

## Consequences

- A machine that runs another core for a system may not read the save.
- The options that decide how a core saves are fixed (`tubeplay/games/option_lists.py`).
