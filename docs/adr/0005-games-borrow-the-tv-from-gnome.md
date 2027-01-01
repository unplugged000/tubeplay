# Games borrow the TV from GNOME and draw on it directly

While a game runs, GNOME lends the TV output to it (a DRM lease), and
`native/display/tvlease.c` sends the pictures to the TV through the kernel. The TV
browser still runs on the desktop. We chose this because GNOME added more than a frame
of input lag. From a button press to the TV, measured on the real one at 59.94 Hz in
December 2026:

| Way | Median |
| --- | --- |
| Through the desktop | 39.2 ms |
| Through the desktop, with RetroArch's automatic frame delay | 29.8 ms |
| Borrowed TV, timed by the driver's reports | 19.3 ms |
| Borrowed TV, timed by its real refresh | 13.4 ms |

Part of the last step is the measurement: it takes the time of the picture from the same
real refresh that `tvlease.c` works out.

## What it costs

- **GNOME 50.1 can crash when the TV comes back**, and every open program closes with
  it ([mutter issue 5299](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5299)).
  Each attempt of GNOME's to end a loan gives up one of its holds on the graphics card,
  also a failed one, and without a hold it aborts. So a program of its own,
  `native/display/tvborrow.c`, borrows the TV, outlives the game, and ends the loan
  without asking GNOME. `tests/native/test_tvborrow_orders.c` tries every order of events,
  and `tools/vm/lease_check.py` asks a real GNOME.
- **GNOME then keeps one hold too many for each game**, until the next login. So it keeps
  the card open also while all its monitors are off, and the second graphics card of a
  laptop may not go to sleep.
- **NVIDIA's driver reports a refresh late**, by up to a refresh of the PC's monitor.
  So `tvlease.c` works out the real one. The driver can report exact times
  (`nvidia-drm vblank=1`), but that needs a restart and changes the whole desktop.
- **The keyboard does not reach a game** that has the TV. Controllers do.

## Considered options

- **Vulkan's own way to a borrowed display** (`VK_KHR_display`). NVIDIA's driver ignores
  our EDID there and offers the dongle's PC modes, which would harm a CRT TV.
- **The game borrows the TV itself.** GNOME then tries to end the loan, also when the
  game crashes.
