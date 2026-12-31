# Games borrow the TV from GNOME and draw on it directly

While a game runs, GNOME lends the TV output to it (a DRM lease). RetroArch
draws into pictures that `native/display/tvlease.c` creates, and that library sends
them to the TV through the kernel. The TV browser still runs on the desktop.
We chose this because GNOME added more than a frame of input lag.

## GNOME can crash when a game gives the TV back

Every open program closes with it. The cause is a bug in GNOME's display
server,
[mutter issue 5299](https://gitlab.gnome.org/GNOME/mutter/-/work_items/5299),
present in 50.1. GNOME holds the graphics card open once for itself and once
for the loan. Each attempt to end a loan gives up one hold, even when it fails.
A second attempt therefore closes the card while it is in use, and GNOME
aborts.

When a game borrows the TV itself and simply exits, the kernel ends the loan
first and GNOME's own attempt fails. tubeplay's change of the layout then makes
GNOME try again. Only the kernel's message about the ended loan prevents the
second attempt, and it can arrive too late.

So `native/display/tvborrow.c` borrows the TV, and runs RetroArch as its child. It holds
the loan until RetroArch has ended in any way, asks GNOME to end the loan while
its file is still open, and waits for the answer. Only then does tubeplay change
the layout:

- `tvborrow` runs in its own process group and is never killed by tubeplay;
  normal-path timeout nesting (`tvstage.c QUIT_MS < tvborrow.c QUIT_MS <
  GIVE_BACK_SECONDS`) and this isolation are enforced in
  `tests/test_tvborrow.py` and `tests/test_layers.py`.
- If `tvborrow` was killed anyway (no confirmation), tubeplay waits two
  seconds before changing the layout.
- When GNOME leaves the screen during a loan (VT switch or user switch),
  it tries to end the loan and fails. Asking it once more would crash it, so
  `tvborrow` waits until GNOME is back, closes the file, and lets GNOME
  notice on its own. It looks for GNOME again just before it acts, because the
  player can leave again while it waits.
- `tvborrow` stays until GNOME is done with the loan, however long that takes. A
  program that leaves makes GNOME try to end its loan. tubeplay itself goes on
  after `GIVE_BACK_SECONDS`.
- RetroArch can take its video driver down and up again during a game without
  losing the loan, because `tvborrow` holds it.

`tests/native/test_tvborrow_orders.c` tries the orders of these events on the real
`tvborrow.c`, with a stand-in for GNOME that follows mutter's source. The player
leaves up to three times there. It leaves out two orders that still crash GNOME,
because `tvborrow` cannot see them:

- The player leaves in the instant between `tvborrow`'s request and GNOME reading it.
- The player leaves and is back before `tvborrow` looks again. It looks every
  `WATCH_MS`, which is 0.1 seconds. A longer time would make this order likelier.

`tools/vm/lease_check.py` tests this in a virtual machine with the same GNOME:

- A game that borrowed the TV itself (`--before`) crashed it at the first game
  when the kernel's message came 0.02 seconds late. Without a delay it survived
  30 games.
- With the two seconds of waiting and a delay of 0.1 seconds, such a game also
  survived 30 times, but each left a failed attempt behind.
- With `tvborrow`, it survived every kind of ending, with and without a delay.
  Attempts failed only at a text console, and when `tvborrow` was killed. There
  was never a second one.
- The first `tvborrow` looked for GNOME only once, and left after five seconds. It
  crashed GNOME when a game ended at a text console and the player came back for a
  moment only (`text console twice as the game stops`).

Not tested there: the NVIDIA driver with a real loan, RetroArch itself with a
real loan, and suspending the computer during a game.

## The driver reports refreshes late

NVIDIA's driver says when a picture went up, but it says so late. Beside a
high-refresh PC monitor, reports that should come every 16.7 ms arrive quantized
to multiples of that monitor's refresh period. A library that trusts
them takes late reports for late frames, and waits longer.

So `native/display/tvlease.c` works out the TV's real refresh. The TV's rate is steady
and a report can only be late, so the earliest of many reports show the
refresh. In a recording from the real TV, that stayed in place within 0.07 ms.
If a picture left in time and still came a refresh later, the layer aims
earlier. After 24 of those it goes back to the reports. The player can choose
that, too. On the real TV it settled 2 ms earlier after two corrections, so
games start with that.

On the real TV, a button press took a median of 13.4 ms, against 19.3 ms with
the reports. Part of that is the measurement, which uses the real refresh too.

The refresh itself can move. It has jumped by 7.4 ms, some four seconds after a
game had taken the TV, and the reports then stayed there within 0.1 ms. A
report proves that a refresh came between sending the picture and the report.
So when the library knows of none there, it begins again with the last reports.
And a single picture that comes late although it was ready changes nothing: the
driver does that now and then. Replayed from recordings of real games, this at
least halved the lost pictures, and took 2 to 7 ms off the input lag.

`tests/native/test_tvlease.c` plays 4,000 frames beside different monitors.
Beside a high-refresh monitor, trusting the reports cost extra lag and dozens of
late frames, and working out the refresh cost none. A PC monitor at almost exactly
the TV's rate stays bad: a report
can then take a whole refresh, and the kernel accepts no picture before it.

The driver has an option for exact times, `nvidia-drm vblank=1`. It is off by
default, needs a restart, and changes the whole desktop, so tubeplay does
without it.

## The driver dithers the picture

NVIDIA's driver dithers a signal of 8 bits per colour while the TV output's
"dithering mode" is `auto`. Captures of the signal showed scattered dots one
step too bright, up to 22% of those near white. So `native/display/tvlease.c` sets the
mode to `off` each time it switches the TV on. A game that runs through the
desktop cannot set it. On the real TV, a capture with the mode `off` had only
the game's own colour levels.

The mode stays as it was last set, even after GNOME has the TV back. So
`native/display/tvborrow.c` notes it when it borrows the TV, and puts it back after the
game has ended in any way, while the TV is still on. On the real TV, the mode
was `auto` again after a game, and captures had the scattered dots again.

## What we measured

On 22 December 2026, on the real TV at 59.94 Hz:

- Through the desktop without frame delay, a button press took a median of
  39.2 ms to reach the TV (29.8 ms with RetroArch's automatic frame delay). No
  frame was shown without a copy. On a hybrid-GPU laptop, GNOME can draw on the
  integrated GPU while games and the HDMI port use the discrete NVIDIA one.
- On a borrowed TV, a frame handed over 0.5 ms before a refresh was still
  shown at that refresh. None of 480 frames was late.

## Consequences

- **The NVIDIA driver's own display route is off limits.** With a lease,
  Vulkan's `VK_KHR_display` ignores our EDID and offers the dongle's PC modes,
  up to 1920x1080, which would harm a CRT TV. The library goes through the
  kernel and rejects any mode outside the shared 15–16.5 kHz window
  (`tests/test_layers.py`, `tests/native/test_tvlease.c`).
- The library is a Vulkan layer that stands in for a display. RetroArch's
  `khr_display` driver uses it unchanged, and so do cores that draw with
  Vulkan themselves, such as the Nintendo 64 one.
- The library decides when each frame starts, so that it is finished just
  before the refresh. RetroArch's own frame delay is off.
- The TV browser closes its window before each game. GNOME would move an open
  one to the main monitor when the TV leaves the desktop.
- The keyboard does not reach a game that has the TV. Controllers do.
- When borrowing fails, the game runs through the desktop. The TV
  says so for three seconds before the game, and the PC app shows a
  banner with the reason. The player can also turn the direct way off.
