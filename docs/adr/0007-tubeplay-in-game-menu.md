# tubeplay draws its own in-game menu and save-state screen through a Vulkan layer

**Accepted and built on 22 December 2026:** `native/display/tvoverlay.c`, `tubeplay/play/overlay.py`,
`tubeplay/games/states.py`, `tubeplay/screens/ingame.py`, and `tubeplay/screens/font.py`.

RetroArch's low-resolution menu (RGUI) cannot show a clean save-state browser
with all slots, timestamps and screenshot previews, and its graphical menus
(Ozone, XMB) assume square pixels and become unreadable on 2560x240 and
3840x240 super resolutions.

Because games borrow the TV directly from GNOME ([ADR 0005](0005-games-borrow-the-tv-from-gnome.md)),
tubeplay cannot open a second SDL window on top of a running game. Instead, a
small Vulkan layer (`VK_LAYER_TUBEPLAY_overlay`, `native/display/tvoverlay.c`) sits
above `native/display/tvlease.c` (on the borrowed TV) or above the compositor's Vulkan
WSI (on the desktop and in `tools/simtv.py`).

## How it works

- **During gameplay:** the layer checks two atomics in a shared memory file and
  passes `vkQueuePresentKHR` straight through without touching the GPU. Input
  lag is unchanged.
- **Opening the menu:** pressing Home or Select+Start pauses RetroArch via
  `PAUSE_TOGGLE`. On the next present, the layer captures the clean game frame
  from the swapchain into a 160x120 RGBA buffer before clearing the swapchain
  image and blitting tubeplay's 320x240 RGBA menu into the player's picture
  area.
- **Save and load states:** tubeplay lists 10 numbered slots (0 to 9) with
  timestamps and screenshot previews. Saving sends `STATE_SLOT_PLUS`/`MINUS`
  and `SAVE_STATE` over RetroArch's standard input and writes the captured
  screenshot atomically beside the `.state` file (`<game>.stateN.png`). Loading
  sends `LOAD_STATE` and immediately resumes. Deleting asks for a second press
  of Select and removes both files.
- **A second press before progress is lost:** Load State, Console Reset,
  Relaunch and Close Game ask on the last line, and act when the same button
  is pressed again. Any other button means no.
- **One slot step per frame:** RetroArch reads its commands once a frame, and
  takes a slot step only when the frame before read none. Steps sent together
  count as one, and the state then goes to another slot. So after each step
  tubeplay sends `VERSION` twice and waits for each answer on RetroArch's
  standard output (`RetroArch.select_slot`): the first answer comes from the
  frame that read the step, the second from a frame that read no step.
  `GET_STATUS` would answer too, but RetroArch 1.22.2 crashes on it in a
  tubeplay game. `LOAD_STATE_SLOT n` needs no steps, but it does not reset the
  preemptive frames as `LOAD_STATE` does.
- **Core options:** tubeplay renders Core Options directly inside its own
  in-game menu, using the exact option list resolved by `native/libretro/coreoptions.c`
  from `tubeplay/games/option_lists.py` (including dynamic arcade dipswitches), with
  no duplicate definitions. Changes are saved to the same per-system or
  per-game files and pushed live to `native/libretro/coreoptions.c` through the shared
  header (`options_gen`) and `live-choices.txt`. RetroArch's RGUI is never
  opened during normal play. RetroArch gets option files of its own, because
  it writes the values it started with when a game closes.

## Consequences

- Save state files remain RetroArch's own `.state` / `.stateN` format with
  paired `.png` thumbnails, in the Library ([ADR 0003](0003-library-layout.md)).
- If `tvoverlay.so` is absent, tubeplay falls back to RetroArch's own menu.
