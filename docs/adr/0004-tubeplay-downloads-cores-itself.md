# tubeplay downloads cores itself, on first need

When a game needs a core that is not installed, tubeplay downloads it from the libretro
build server and records its SHA-256. We chose this so that the player never has to
install cores by hand, and so that a core cannot change without tubeplay noticing. The
build server signs nothing, so the first download is trusted.

## Considered options

- **RetroArch's online updater.** It has no command to fetch a core on request, so the
  player would install cores by hand in RetroArch's own interface.
- **Ubuntu's packages.** They need no download code, but several are old builds, and FBNeo
  and MAME are not packaged.
