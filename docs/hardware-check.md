# Hardware check

The first test on the real TV. Do the steps in order. Each one says what to do if it fails.

You need the HDMI-to-VGA dongle, the adapter from VGA to the TV's input, the
TV, and a controller. The [README](../README.md#what-it-needs) names the ones
that were used.

> **Keep the TV unplugged until step 2 passes.** A PC picture mode has twice
> the line rate a CRT TV is made for.

## 1. Install

In the folder that holds tubeplay:

```sh
./install.sh
```

It asks for your password and shows which video output it will use. From then
on the TV guard keeps that HDMI port switched off outside sessions.

Open tubeplay from the application list. It creates `~/tubeplay` with a folder
for each system. On the Play page, open the Games list to see which folder
belongs to which system, and click one to open it. To use a Library that you
already have, choose its folder there.

## 2. Check the signal, TV unplugged

Connect the dongle to the PC. **Leave the TV off the other end.**

```sh
/usr/bin/python3 -m tubeplay signal
```

It should list modes with a line rate between 15.6 and 15.8 kHz, and end with
"The PC's signal is right for a CRT TV. You can connect the TV." The PC's
screen may blink. If it ends with "Leave the TV unplugged", the line above
that says why:

| It says | Do this |
| --- | --- |
| nothing is connected to the TV output | The dongle may need power or the TV. Try another USB power source for it first. |
| the driver added a mode of its own | Stop here. Do not connect the TV. Report the message in an issue. |
| GNOME did not notice the TV output | Run it once more. If it repeats, report it with the output of `journalctl -k -b \| grep -iE "edid\|HDMI-A\|DP-"` (or your configured connector from `sudo /usr/local/libexec/tubeplay-helper status`). |
| the TV output does not offer 240 lines | The driver refused the mode. Report it with the same log. |

## 3. Picture

Connect the TV and choose the input that the adapter is on. In tubeplay, press
**Start**. The TV browser should appear.

- **Rolling or torn picture:** press Stop at once, and unplug the TV.
- **Black picture:** wait five seconds, then press Stop. Note whether the TV
  showed "no signal".
- **Too bright or too dark blacks:** note it. The dongle expects full range.

On the Picture page, switch on the test pattern. Center the white box with the
signal position first, and make it narrower with the signal width, because
those cut and scale nothing. Then use the picture area if the box is still too
tall for the screen.

A TV may show a 50 Hz picture in another place. If the lowest refresh rate
allows 50 Hz modes, choose "50 Hz games" under "Position for". The test pattern
moves to a 50 Hz mode, and the position you set applies to those modes only.

The same can be done from the sofa: Settings under the first list,
then Signal Position. The direction buttons move a preview of the pattern, L and R change its
width, and Confirm tries the position on the TV. Confirm again within 15
seconds to keep it. Check that the picture lands where the preview was.

## 4. A game, sound and the menu

Under a game list, two lines name the buttons for the list and for the row,
and in Favorites and Recents the game's system. Note it if the TV cuts into
the lower one, or into the title above the list, or if the small pictures of the
buttons or the narrow letters of a game's region are hard to read. Add a game to
Favorites with the top button: it gets a heart. Open Favorites, and press Select: the TV asks. Press Select
again: the game leaves the list.

In a long game list, hold Down: the cursor starts slowly and gets faster.
Let it stand on a name that does not fit: the name slides through its row.
Note it if either is too fast or too slow to follow on the TV.

Open Settings under the first list, then Audio. On Volume, Right makes
the TV louder and Left quieter, and the PC app shows the new volume. On
Sound, Confirm switches the sound off and on.

In Settings, open Analog Filters and a system, and choose a filter with Confirm.
The PC app shows it on the Picture page, and the system's next game has it.
In a game, Settings in the in-game menu changes the filter of the game's system:
the picture has it when the menu is closed.

Start a NES or Mega Drive game.

- The sound comes from the TV. If it does not, choose "The PC" on the Play
  page and note it.
- Home opens and closes the menu. So do Select and Start together.
- Close the menu with Back in a game where that button does something at
  once, such as a jump: the game must not take the press.
- In a game that has cheats, open Cheats in the menu and switch one on, such
  as one for lives that do not run out. Back in the game, it works. Close the
  game and start it again: the cheat is still on.
- Hold Select and R2: the game runs faster and is silent. Let go: it runs as
  before, with sound. The picture stays steady all the time.
- Save a state, load it, and close the game from the menu. Loading and closing
  ask for a second press.

## 5. Modes and limits

- Start games of different systems. Note how long the TV takes to lock when
  the mode changes.
- On the TV output page, lower the lowest refresh rate to 54, press Stop and
  Start, and try Mortal Kombat II or R-Type. Keep the lowest rate that the TV
  shows steadily.

## 6. Input lag

With no session running:

```sh
/usr/bin/python3 -m tubeplay lag
```

It takes under a minute. The TV shows a small grey square now and then.

- The target is a median of at most 16.7 ms.
- It measures two ways to draw: directly on the TV, which games use, and
  through the desktop, which is the fallback.
- "Not measured" and a reason after "directly on the TV" means that borrowing
  the TV failed. Games still run, with the extra input lag.

## 7. Scaling by eye

- A Nintendo 64 game in high resolution: text should be readable and steady.
- A GBA game in the three picture sizes, with vertical scrolling.

## 8. Stop, and the guard

- Press Stop. The TV loses its signal and the desktop looks as before.
- Restart the PC with the dongle connected. The TV must show nothing
  until you press Start.
- To use an ordinary monitor on that port, turn the TV guard off on the TV
  output page, after unplugging the TV.

## If something goes wrong

- **Faint lines roll through the picture:** electrical noise. Power the adapter
  from a USB supply of its own, not from another device in the chain.
- Unplug the TV first. Nothing else is urgent.
- `./uninstall.sh` removes the guard and the helper. A restart also clears
  any mode that tubeplay loaded.
- A game's log is in `~/.local/state/tubeplay/retroarch/retroarch.log`.
