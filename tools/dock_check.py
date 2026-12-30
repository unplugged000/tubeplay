"""Check that Ubuntu's dock stays off the TV when a game changes the TV's mode.

    python3 tools/simtv.py --dock -- python3 tools/dock_check.py LIBRARY OUTPUT

LIBRARY needs a Game Boy Advance game. Its full-screen picture leaves black
bars, so anything else at the bottom of the TV is the dock.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tools.placement_check import BACKGROUND, load  # noqa: E402
from tools.play_check import Driver  # noqa: E402
from tubeplay.games.library import Library  # noqa: E402

SYSTEM = "nintendo_gba"
BLACK = (0, 0, 0)


def bottom_is(shot: Path, colour: tuple[int, int, int]) -> bool:
    """Return whether the TV's last lines are of one colour, wherever the TV is."""
    image = load(shot)
    data, stride, step = image.get_pixels(), image.get_rowstride(), image.get_n_channels()

    def pixel(x: int, y: int) -> tuple[int, ...]:
        return tuple(data[y * stride + x * step : y * stride + x * step + 3])

    # The simulator moves the TV by 100 lines to stand for a new mode.
    return any(
        all(pixel(x, top + line) == colour for x in range(1960, 4460, 50) for line in (232, 236))
        for top in (0, 100)
    )


def main() -> None:
    os.environ["TUBEPLAY_TEST_SHOTS"] = "game,after"
    library, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    folders = [system.folder for system in Library(library).systems()]
    driver = Driver(library, output)
    try:
        driver.wait_for("browsing", 10)
        driver.play(folders.index(SYSTEM), SYSTEM)
    finally:
        driver.close()
    good = True
    for name, colour in (("game", BLACK), ("after", BACKGROUND)):
        clear = bottom_is(output / f"{SYSTEM}-{name}.png", colour)
        good &= clear
        print(
            f"{'ok ' if clear else 'BAD'} {name}: the dock is {'away' if clear else 'in the way'}"
        )
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
