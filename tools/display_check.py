"""Check tubeplay's GNOME display calls against the simulated TV.

    python3 tools/simtv.py -- python3 tools/display_check.py

The virtual TV stands in for a monitor with our EDID.
"""

import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from tubeplay.base.timing import CrtMode
from tubeplay.crt.display import Display, DisplayError, Monitor, State

MODE = CrtMode(2560, 104, 248, 393, 240, 1, 3, 18, 51_970_000)


def simulated_tv(state: State) -> Monitor | None:
    return next((m for m in state.monitors.values() if m.modes[0].height == 240), None)


def main() -> None:
    State.tv = simulated_tv  # type: ignore[assignment,method-assign]
    display = Display()
    before = display.state()
    tv = display.wait_for_tv()
    print("monitors", [(m.connector, m.modes[0].id) for m in before.monitors.values()])

    display.hide(before.layout)
    time.sleep(0.5)
    hidden = display.state()
    assert all(tv.connector not in p.connectors for p in hidden.layout), "the TV is still shown"  # noqa: S101

    display.show(before.layout, MODE)
    time.sleep(0.5)
    shown = display.state()
    place = next(p for p in shown.layout if tv.connector in p.connectors)
    print("the TV is at", (place.x, place.y), "primary" if place.primary else "not primary")
    assert not place.primary and (place.x, place.y) == (1920, 1079), "the TV is misplaced"  # noqa: S101
    print("ok  hide and show", flush=True)

    # `Display._change` relies on this: a list of monitors from before the last
    # change does not count any more.
    old = replace(shown, serial=shown.serial - 1)
    try:
        display.apply(old, shown.layout, {})
    except DisplayError as error:
        print("ok  an old list is refused:", error, flush=True)
    else:
        raise SystemExit("BAD GNOME took a layout for an old list of monitors")


if __name__ == "__main__":
    main()
