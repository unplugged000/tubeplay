# tubeplay draws its own in-game menu through a Vulkan layer

RetroArch's low-resolution menu (RGUI) cannot show save states with times and pictures.
Its graphical menus (Ozone, XMB) assume square pixels, and cannot be read on 2560x240. So
tubeplay draws a menu of its own.

A game that has the TV leaves no room for a second window
([ADR 0005](0005-games-borrow-the-tv-from-gnome.md)). So a small Vulkan layer,
`native/display/tvoverlay.c`, draws the menu into the game's own pictures, and takes the
picture for a save state before that. While the menu is closed it passes each picture on
untouched, so it adds no input lag.

Save states stay RetroArch's own files, with a picture beside each. When the layer is
missing, RetroArch's own menu opens instead. Recomps and ports then have none.
