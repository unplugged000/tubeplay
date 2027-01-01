# Recomps run on a private screen, and tubeplay shows their pictures

A **recomp** is an old game turned into a program for the PC, with its own renderer,
settings and launcher. None of them knows a TV with 240 lines, and none takes commands
while it runs. gopher64, PortMaster's ports and two emulators of arcade boards are such
programs, too.

So tubeplay does not ask them to fit the TV. It gives each one a desktop that is easy to
live in, and takes the finished pictures away from it:

- **The stage** (`native/stage/tvstage.c`) starts an X server that nobody sees, with one 4:3
  monitor, scales each picture to the TV's lines, and shows it as RetroArch's are shown.
- **A Vulkan layer in the game** (`native/stage/tvframes.c`) hands over its pictures.
- **An adapter for each game** (`tubeplay/games/recomps.py`) says the rest.

What holds for all games belongs in the stage, and an adapter is data where possible. A
mechanism for a single game is what breaks and costs time later. So a game gets an adapter
only when somebody can play and test it, and code of its own only when there is no other
way.

## Considered options

- **Use or fork a launcher for recomps.** None sets a resolution and shape for all games,
  and none can draw on a TV like this one.
- **Only a window size and settings, on the TV's own mode.** A window of 2560x240 has the
  shape 32:3 for a game, which thinks that dots are square.
- **A ready-made nested compositor.** It cannot borrow a TV from GNOME: it shows its picture
  through GNOME, which costs more than a frame of lag
  ([ADR 0005](0005-games-borrow-the-tv-from-gnome.md)), or needs the graphics card for
  itself.
- **Everything in one layer inside the game.** That saves a switch between processes for
  each picture. But a game that crashes would take the TV with it, and stopping the game
  would stop the menu.
- **SDL's own ways out** (its `kmsdrm` and `offscreen` drivers). They differ between SDL 2
  and 3, and some games accept only X11 and Wayland.
