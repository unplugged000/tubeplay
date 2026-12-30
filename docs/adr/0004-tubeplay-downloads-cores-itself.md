# tubeplay downloads cores itself, on first need

When a game needs a core that is not installed, tubeplay downloads it from the
libretro build server over HTTPS into its own folder and records the file's
SHA-256. We chose this so that the player never has to install cores by hand,
and so that a core cannot change without tubeplay noticing.

## Considered options

- **RetroArch's online updater.** It has no command to fetch a core on
  request, so the player would install cores by hand in RetroArch's own
  interface.
- **Ubuntu's packages.** They need no download code, but several are old
  builds and FBNeo and MAME are not packaged.

## Consequences

- tubeplay carries download code and a table of core file names per system.
- The build server publishes no signatures. tubeplay trusts the first
  download and refuses a later file whose checksum differs, unless the player
  asks for an update.
- Downloads run as the player, never with administrator rights.
