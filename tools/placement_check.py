"""Check that windows open on the TV when it joins a desktop like the real one.

    python3 tools/simtv.py --desktop 3840x2160 -- python3 tools/placement_check.py LIBRARY OUTPUT

The main monitor is at 200% and the TV touches only its far corner. The TV
joins the desktop right before the session opens its window, as at Start.
"""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import gi  # noqa: E402

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

from tools.display_check import MODE, simulated_tv  # noqa: E402
from tools.simtv import screenshot  # noqa: E402
from tubeplay.base.settings import Scheme  # noqa: E402
from tubeplay.crt.display import Display, State  # noqa: E402
from tubeplay.screens.palettes import PALETTES  # noqa: E402

BACKGROUND = PALETTES[Scheme.TUBEPLAY].background


def load(path: Path) -> Any:
    return GdkPixbuf.Pixbuf.new_from_file(str(path))


def is_browser(path: Path, x: int, y: int) -> bool:
    image = load(path)
    at = y * image.get_rowstride() + x * image.get_n_channels()
    return tuple(image.get_pixels()[at : at + 3]) == BACKGROUND


def join_desktop(display: Display) -> None:
    """Take the TV away, and put it back at the far corner of a 200% monitor."""
    layout = [replace(p, scale=2.0) for p in display.state().layout if p.primary]
    display.hide(layout)
    time.sleep(0.8)
    display.show(layout, MODE)


def attempt(display: Display, output: Path, env: dict[str, str], delay: float) -> bool:
    join_desktop(display)
    time.sleep(delay)
    log = (output / f"wayland-{delay}.txt").open("wb")
    session = subprocess.Popen(
        [sys.executable, "-m", "tubeplay", "session"],
        cwd=ROOT,
        env=env | {"WAYLAND_DEBUG": "client"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=log,
    )
    try:
        time.sleep(2.5)
        shot = output / f"placement-{delay}.png"
        screenshot(shot)
    finally:
        session.terminate()
        session.wait(6)
    # The screenshot uses the largest scale, so the TV's 2560 dots are doubled.
    image = load(shot)
    on_main = is_browser(shot, 100, 1500)
    on_tv = is_browser(shot, image.get_width() - 100, image.get_height() - 100)
    print(
        f"{'ok ' if on_tv and not on_main else 'BAD'} {delay} s after the TV joined: "
        f"on the TV {on_tv}, on the main monitor {on_main}",
        flush=True,
    )
    return on_tv and not on_main


def main() -> None:
    library, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    home = output / "home"
    (home / "config/tubeplay").mkdir(parents=True, exist_ok=True)
    (home / "config/tubeplay/settings.json").write_text(json.dumps({"library": str(library)}))
    env = os.environ | {
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_STATE_HOME": str(home / "state"),
    }
    State.tv = simulated_tv  # type: ignore[assignment,method-assign]
    display = Display()
    results = [attempt(display, output, env, delay) for delay in (0.0, 1.5)]
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
