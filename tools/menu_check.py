"""Open a system's Core Options in RetroArch's menu fallback (without tvoverlay).

    python3 tools/simtv.py -- python3 tools/menu_check.py OUTPUT BIOS SYSTEM GAME [SYSTEM GAME...]

It sends commands to RetroArch and needs no gamepad, so it cannot disturb a
player on the same computer. It checks that every offered option is in the file
of choices afterwards, and saves a picture of RetroArch's menu.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from tools.shader_check import AREA, MODE
from tools.simtv import screenshot
from tubeplay.base import paths
from tubeplay.base.settings import Settings
from tubeplay.games import core_options
from tubeplay.games.cores import Cores
from tubeplay.games.library import Game
from tubeplay.games.systems import BY_FOLDER
from tubeplay.play.retroarch import Launch, RetroArch
from tubeplay.play.session import picture_for


def check(output: Path, bios: Path, folder: str, content: Path) -> bool:
    system, cores = BY_FOLDER[folder], Cores()
    home = output / folder
    paths.CORE_OPTIONS = home / "choices"
    picture = picture_for(Settings(), Game(system, Path(content.name), content.stem), AREA.height)
    choices = core_options.choices_file(system)
    choices.unlink(missing_ok=True)
    launch = Launch(
        core=cores.path(system.core),
        content=content.resolve(),
        mode=MODE,
        area=AREA,
        picture=picture,
        monitor=1,
        saves=home / "saves",
        states=home / "states",
        bios=bios,
        options=system.options,
        offered=system.offered,
        choices=choices,
        core_title=cores.title(system.core),
    )
    game = RetroArch(launch, home)
    try:
        time.sleep(2.5)
        # From Resume to Core Options, and there over Manage Core Options.
        for command in ("TOGGLE", *["DOWN"] * 6, "A", "DOWN", "RIGHT"):
            game.command(f"MENU_{command}")
            time.sleep(0.3)
        # RetroArch's own screenshots leave the menu out.
        screenshot(output / f"{folder}.png")
    finally:
        game.stop(4)
    text = choices.read_text() if choices.exists() else ""
    missing = [
        option.label
        for option in system.offered
        if f"{option.key} = " not in text and "*" not in option.key
    ]
    first = system.offered[0]
    changed = f'{first.key} = "{first.default}"' not in text
    good = changed and not missing
    print("ok " if good else "BAD", folder, *(() if good else (missing, changed, text)), flush=True)
    return good


def main() -> None:
    output, bios = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    pairs = zip(sys.argv[3::2], sys.argv[4::2], strict=True)
    results = [check(output, bios, folder, Path(content)) for folder, content in pairs]
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
