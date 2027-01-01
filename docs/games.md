# Games

What tubeplay can play, and where each file goes. All of it is in one folder, the
Library, which is `~/tubeplay` unless you chose another one in the PC app.

- [Systems](#systems)
- [Zip files and discs](#zip-files-and-discs)
- [Translations and hacks](#translations-and-hacks)
- [Cheats](#cheats)
- [Nintendo 64: two emulators](#nintendo-64-two-emulators)
- [Recomps](#recomps)
- [Ports](#ports)

## Systems

Games go into a folder for their system. A system with files in the last column needs one
of them, in the Library's `bios` folder.

| System | Folder | BIOS, any one of |
| --- | --- | --- |
| Arcade | `roms/arcade_fbneo` | |
| Arcade (MAME) | `roms/arcade_mame` | |
| Neo-Geo | `roms/snk_ng` | `neogeo.zip`, also beside the games |
| Neo-Geo CD | `roms/snk_ngcd` | `neocd/neocd_z.rom`, `neocd/neocdz.zip`, `neocd/neocd.bin`, `neocd/front-sp1.bin` |
| Nintendo | `roms/nintendo_nes` | |
| Super Nintendo | `roms/nintendo_snes` | |
| Nintendo 64 | `roms/nintendo_n64` | |
| Game Boy | `roms/nintendo_gb` | |
| Game Boy Color | `roms/nintendo_gbc` | |
| Game Boy Advance | `roms/nintendo_gba` | |
| Master System | `roms/sega_sms` | |
| Mega Drive / Genesis | `roms/sega_smd` | |
| Sega CD | `roms/sega_cd` | `bios_CD_U.bin`, `bios_CD_E.bin`, `bios_CD_J.bin` |
| Sega Saturn | `roms/sega_st` | `mpr-17933.bin`, `sega_101.bin` |
| Dreamcast | `roms/sega_dc` | |
| PC Engine | `roms/nec_pce` | |
| PC Engine CD | `roms/nec_pcecd` | `syscard3.pce`, `syscard2.pce`, `syscard1.pce` |
| PlayStation | `roms/sony_psx` | `scph5501.bin`, `scph5500.bin`, `scph5502.bin` |

Some choices in Core Options need a file of their own. UniBIOS on Neo-Geo goes inside
`neogeo.zip`. Another region can need the BIOS of that region.

## Zip files and discs

A cartridge game can stay in a zip file. tubeplay unpacks it when the game starts, and
names its saves after the zip. Games on discs are not read from zips: use CHD files or
standard disc images (such as `.cue`/`.bin`, `.iso`, `.ccd`, `.gdi`, `.cdi` or `.pbp`).

For a game with several discs, put a `.m3u` playlist beside its disc images listing one
file per line (optionally followed by `| Disc name`). The game then appears once in the
list, and you can switch discs from the in-game menu. PC Engine CD does not support `.m3u`
playlists, so each disc appears on its own.

## Translations and hacks

A translation or a hack can stay a patch file beside its game, with the game's name and the
ending `.ips`, `.bps`, `.ups` or `.xdelta`: `Game.sfc` and `Game.ips`, or `Game.zip` and
`Game.ips`. It is applied each time the game starts, and the game file stays as it is. More
patches for the same game end in `.ips1` to `.ips9`.

Patches work for cartridge games. Arcade games and games on discs are not patched, because
their emulators read the files themselves.

## Cheats

To get cheats for most games, download the cheat database of the libretro project in the
PC app, under Library, Cheats. You can also put a cheat file of your own, in
RetroArch's format, beside its game, with the game's name and the ending `.cht`.

A game that has cheats shows Cheats in its in-game menu. A cheat that is on stays on the
next time the game starts. A code that is longer than the system's emulator can read is left
out.

The arcade systems, Neo-Geo, Neo-Geo CD, Dreamcast, PC Engine and PC Engine CD have no
cheats.

## Nintendo 64: two emulators

Nintendo 64 games can run in one of two emulators. In their list on the TV, the left button
of the four (F2 on a keyboard) switches between them, for all Nintendo 64 games. The title
bar says which one is on.

- **Mupen64Plus** is the default.
- **gopher64** is closer to the console. It also runs newer homebrew that stops in
  Mupen64Plus. tubeplay downloads it from its project's page on GitHub when you start the
  first game with it.

gopher64 has the in-game menu with save states and core options, and takes the buttons that
you chose. It does not have:

- Cheats, and Faster (Select+R2).
- Patches. It starts a game that has an `.ips` or `.bps` file beside it without the patch.
- The options Synchronous RDP and VI filters, and None as the pak. Crop overscan crops only
  the sides.
- Your progress from Mupen64Plus. Each emulator has its own saves and save states. Those of
  gopher64 are in `saves/nintendo_n64/gopher64`.

## Recomps

Recomps are old games turned into programs for the PC. Each one needs your own copy of the
original game, in the folder that the table names:

| Recomps | Original in |
| --- | --- |
| 007: The World Is Not Enough, Banjo-Kazooie, Diddy Kong Racing, GoldenEye 007, Perfect Dark, Super Mario 64 | `roms/nintendo_n64` |
| Zelda: Twilight Princess | `roms/nintendo_gc` or `roms/nintendo_wii` |
| Kid Icarus: Uprising | `roms/nintendo_3ds`, as a `.3ds` file that is not encrypted |
| 31 Sega Model 2 games, such as Daytona USA, Sega Rally and Virtua Fighter 2 | `roms/sega_model2`, MAME's sets |
| Scud Race Plus, Daytona USA 2: Power Edition | `roms/sega_model3`, MAME's sets |
| Rave Racer | `roms/namco_s22`, MAME's `raverace.zip` (and `namcoc74.zip` if split) |
| AM2R | `roms/pc`, Windows `AM2R_11.zip` |

The PC app lists all of them under Library, Recomps, and says which version of the
original is missing. Cartridge games, arcade sets and PC zips stay in their zip files. The
others cannot be in a zip.

The TV lists the recomps that can run under Recomps, grouped by their original system. The
first start downloads the program from its project's page on GitHub.

- **Coins:** in an arcade game, Select is the coin.
- **Save states:** the Sega Model 2 games, 007: The World Is Not Enough and Kid Icarus:
  Uprising have them in the in-game menu (Kid Icarus: Uprising's save states have not been
  tested on an original copy yet).
- **Cheats:** no recomp has them.
- **Saves:** they are in the Library, in `saves/recomps`.
- **The recomp's own settings:** they need a mouse and a keyboard. For recomps that have a
  settings screen, a Settings button appears beside the recomp in the PC app once the game
  has run on the TV.

## Ports

Ports are games from [PortMaster](https://portmaster.games/) that have an `x86_64` version.
To browse and install them, use Library, Ports (PortMaster) in the PC app. They appear
under Ports on the TV.

A port is a file `<Game>.sh` in `roms/ports`, with the port's folder beside it. Some ports
that use SDL2 also need these packages:

```sh
sudo apt install libsdl2-image-2.0-0 libsdl2-mixer-2.0-0 libsdl2-net-2.0-0 libsdl2-ttf-2.0-0
```
