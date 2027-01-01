# tubeplay

Play classic games from a PC on a CRT TV, at their original resolution, through an
HDMI-to-VGA dongle and an adapter for the TV's input, such as VGA to SCART or component.

Most CRT setups ask for a dedicated OS, a dual boot, a separate machine, or an older AMD
card. tubeplay runs as a regular app on your existing Ubuntu desktop, using a spare HDMI
port for the TV. You keep your normal GNOME Wayland session on your main monitor, without
rebooting, switching to X11, or configuring emulators by hand.

| On the TV: the start screen | On the TV: the in-game menu |
| --- | --- |
| ![The list of systems, with the number of games of each](docs/images/start-screen.png) | ![A paused game, with entries to save and load its state](docs/images/in-game-menu.png) |

In the PC app, you choose the games' folder, set up the picture and the controllers, and
start tubeplay on the TV:

<img src="docs/images/pc-app.png" alt="The PC app, with a Start button, the Library and the sound" width="480">

The game in the picture is [Gothicvania](https://github.com/donth77/snes-homebrew) by Tom
D (under the [MIT license](https://github.com/donth77/snes-homebrew/blob/main/LICENSE)),
with graphics adapted from
[GothicVania Cemetery](https://ansimuz.itch.io/gothicvania-cemetery) by
[ansimuz](https://ansimuz.itch.io/)
([CC0](https://creativecommons.org/publicdomain/zero/1.0/)), shown here scaled down.

## What it plays

- **Consoles:** NES, SNES, Nintendo 64, Master System, Mega Drive / Genesis, Sega CD, Sega
  Saturn, Dreamcast, PC Engine, PC Engine CD, Neo-Geo, Neo-Geo CD and PlayStation.
- **Handhelds:** Game Boy, Game Boy Color and Game Boy Advance.
- **Arcade games:** MAME and FBNeo.
- **Recomps**, such as Perfect Dark and Daytona USA.
- **Ports** from PortMaster.

[docs/games.md](docs/games.md) has the full list, with the folder structure and the
required BIOS files of each system. [docs/features.md](docs/features.md) lists what
tubeplay can do.

## What it needs

tubeplay was tested on Ubuntu 26.04 with an NVIDIA graphics card. Other systems or hardware
may need changes to the code.

- Ubuntu 26.04 with GNOME on Wayland.
- An NVIDIA graphics card with the open kernel modules.
- An HDMI-to-VGA dongle (a DAC) that passes a signal with a TV's line rate of 15 kHz. Not
  every dongle does. The one used here is from Benfei.
  [DAC Test Results](https://github.com/kurohouou/DAC-Test-Results) has the video levels
  that were measured on many such dongles.
- An adapter from VGA to an input that the TV has. The one used here is Bitfunx's VGA to
  Component adapter, for a TV with a component input.
- A CRT TV.
- A controller.
- Your own games. tubeplay comes with no games and no BIOS files.

## Install

> **Keep the TV unplugged until step 3.** A PC picture has at least twice the line rate that
> a CRT TV is made for.

1. Download and install tubeplay:

   ```sh
   sudo apt install git retroarch
   git clone https://github.com/unplugged000/tubeplay.git tubeplay-app
   cd tubeplay-app
   ./install.sh
   ```

   The folder is called `tubeplay-app` because `~/tubeplay` is where your games go. If other
   packages are missing, the installer names them. Install them and run it again.

2. Connect the dongle to the PC, with the TV still unplugged from it, and check the signal:

   ```sh
   /usr/bin/python3 -m tubeplay signal
   ```

   The PC's screen may blink. The last line says whether you can connect the TV. If you
   cannot, look up the message in
   [docs/hardware-check.md](docs/hardware-check.md#2-check-the-signal-tv-unplugged).

3. On the TV side, connect the TV and choose the input that the adapter is on.

4. On the PC side, open tubeplay from the application list and press **Start**. The start
   screen appears on the TV. If the picture rolls or is torn, press Stop, unplug the adapter
   from the TV, and see [If the picture is wrong](#if-the-picture-is-wrong).

5. On the TV side, center the picture with the controller: open Settings, then Signal
   Position. The direction buttons move a test pattern, and L and R change its width. To try
   the position on the TV, press the rightmost of the four face buttons (B on Xbox, Circle on
   PlayStation). Press it again within 15 seconds to keep the position.

To update tubeplay, run `git pull` in its folder and then `./install.sh` again. Also run
`./install.sh` again if you move the folder. `./uninstall.sh` removes what `install.sh`
added, and leaves your games, saves and settings.

### Note: the TV's HDMI port stays off

While tubeplay is not running, the HDMI port that the TV uses is switched off. It stays off
after a restart too. This is the **TV guard**.

Without it, Ubuntu would treat the TV as one more monitor and send it a PC picture. Many TVs
then only show a rolling picture or nothing, but it can damage some of them.

To use the port for an ordinary monitor, unplug the TV, and turn off the TV guard in the PC
app, under TV output. Turn it on again before you connect the TV.

The TV guard starts with Ubuntu, and the PC can send a picture before that. So keep the TV
switched off while the PC starts.

### If the picture is wrong

| On the TV | What to try |
| --- | --- |
| The start screen rolls or is torn | Follow the steps below. |
| Nothing, or "no signal" | Check the TV's input. Then give the dongle or the adapter a USB power supply of its own, if it has a socket for one. |
| Only some games roll | In the PC app, under TV output, raise the lowest refresh rate. Those games then run a little faster. |
| Faint lines move through the picture | This is electrical noise. Power the adapter from a USB supply of its own. |
| The picture is too tall for the screen | In the PC app, under Picture, lower the height of the picture area. |

If the start screen rolls or is torn, the TV cannot follow the signal. With the TV unplugged:

1. Run the signal check of step 2 again. It checks what the PC sends. If it passes, the
   problem is in the dongle, the adapter, the cables or the TV.
2. Check that the adapter is a converter and takes 15 kHz. A plain cable from VGA to
   component is not enough, because the two carry the colors and the sync in different ways.
3. Check which input the TV is on. Some TVs share the green socket between composite and
   component, and have to be set to component.
4. Try another dongle. Some do not pass 15 kHz correctly.

If it still rolls, [open an issue](https://github.com/unplugged000/tubeplay/issues) with what
the signal check printed, and the names of the dongle, the adapter and the TV.

## Use

1. Open tubeplay from the application list.
2. Put your games in the Library, which is `~/tubeplay` unless you choose another folder.
   Each system has a folder of its own: open Games in the PC app to see them.
3. Press **Start**, and choose a game on the TV with the controller. The first time you play
   a system, the PC needs an internet connection, because tubeplay downloads the emulator.
4. In a game, press Home, or Select and Start together, for the in-game menu. It has save
   states, the game's options and the way back to the list. Steam can react to Home, too,
   while it runs.

[docs/games.md](docs/games.md) explains more about translations and hacks, cheats, recomps
and ports.

## Input lag

Games draw directly to the TV over a DRM lease instead of going through the desktop,
keeping input lag within one frame. To verify the full signal chain optically (December
2026), we ran a shared `CLOCK_MONOTONIC` stopwatch and synchronized `uinput` button
flashes side by side on the 60 Hz CRT (direct DRM lease, 0 late frames in 1,162) and a
fullscreen 165 Hz 4K monitor on the same NVIDIA GPU (VSync Vulkan), filmed at 240 fps:
the CRT began scanning each new frame 16 to 21 ms ahead of the monitor and beat or tied
it on 23 of 24 button flashes (median 8.3 ms ahead at the bottom flash box), confirming
zero hidden frame buffering in the driver or HDMI-to-VGA chain.

## Development

`./check` runs the linters and the tests. It needs [uv](https://docs.astral.sh/uv/), and
neither a TV nor a desktop.

- The commands, the code map and the tests: [docs/development.md](docs/development.md)
- The full test on a real TV: [docs/hardware-check.md](docs/hardware-check.md)
- What tubeplay does and why: [docs/design.md](docs/design.md)
- Words used in the code and the docs: [GLOSSARY.md](GLOSSARY.md)
- Decisions with lasting consequences: [docs/adr](docs/adr)
- How a game's refresh rate reaches the TV, and how to measure it:
  [docs/timing.md](docs/timing.md)

## License

tubeplay is free software under the GNU General Public License, version 3 or later. See
[LICENSE](LICENSE).

Parts from elsewhere keep their own terms:

- `native/libretro/libretro.h` is the libretro API header, under the MIT license in its
  first lines.
- `tubeplay/data/fsr_easu.slang` and `tubeplay/data/fsr_rcas.slang` are adapted from AMD
  FidelityFX Super Resolution 1.0, and `cas_vertical` in `tubeplay/data/crt.slang` is
  adapted from AMD FidelityFX CAS, under the MIT license notices in those files.
- `tubeplay/data/arcade.tsv.gz` holds names, refresh rates, line counts and orientations
  from MAME's game list (GPL-2.0-or-later).
- `tubeplay/screens/font.py` uses `font8x8_basic` from
  [font8x8](https://github.com/dhepper/font8x8) by Daniel Hepper, in the public domain.
- `docs/images/in-game-menu.png` shows a scaled-down frame of
  [Gothicvania](https://github.com/donth77/snes-homebrew) (Copyright (c) 2026 Tom D,
  [MIT license](https://github.com/donth77/snes-homebrew/blob/main/LICENSE)), with
  graphics adapted from
  [GothicVania Cemetery](https://ansimuz.itch.io/gothicvania-cemetery) by
  [ansimuz](https://ansimuz.itch.io/)
  ([CC0](https://creativecommons.org/publicdomain/zero/1.0/)).
