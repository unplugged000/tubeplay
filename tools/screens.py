"""Draw the screens of the TV into PNG files, without a TV and without a window.

    python3 tools/screens.py [--scheme NAME] OUT [SCREEN...]

SDL's "dummy" video driver opens no window and talks to no desktop, so this
runs anywhere, also while the TV is in use. Every screen is drawn by the code
that draws it on the TV: the TV browser's at three times their 320x240, the
in-game menu's as it is. Without a SCREEN, all of them are drawn. NAME is a
color scheme, such as mega-drive. The games in the pictures are empty files in
OUT/library.
"""

import argparse
import ctypes
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_RENDER_DRIVER"] = "software"
for _name in ("DISPLAY", "WAYLAND_DISPLAY"):
    os.environ.pop(_name, None)
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tests.player import BrowserPlayer, MenuPlayer  # noqa: E402
from tubeplay.base import paths, sdl, settings  # noqa: E402
from tubeplay.base.timing import TvSignal  # noqa: E402
from tubeplay.crt.picture import Area  # noqa: E402
from tubeplay.games import states  # noqa: E402
from tubeplay.games.cheats import Cheat  # noqa: E402
from tubeplay.games.library import Game  # noqa: E402
from tubeplay.games.records import LISTS, Lists  # noqa: E402
from tubeplay.games.systems import BY_FOLDER  # noqa: E402
from tubeplay.play import failures  # noqa: E402
from tubeplay.screens import draw, tuner  # noqa: E402
from tubeplay.screens.draw import SLIDE_STEP, SLIDE_WAIT, VISIBLE, Scene  # noqa: E402
from tubeplay.screens.palettes import PALETTES, Palette  # noqa: E402
from tubeplay.screens.window import Action, Window  # noqa: E402

GAMES = (
    "ActRaiser (USA)",
    "Donkey Kong Country 2 - Diddy's Kong Quest (USA) (En,Fr) (Rev 1)",
    "Legend of Zelda, The - A Link to the Past (USA)",
    "Super Mario World (USA)",
)
FAVORITE = f"nintendo_snes/{GAMES[2]}.sfc"
REFUSED = "[ERROR] [Content] Failed to load content.\n"


def bmp_pixels(data: bytes) -> tuple[int, int, bytes]:
    """Return the width, the height and the RGBA pixels of a BMP as SDL writes it."""
    start = int.from_bytes(data[10:14], "little")
    width = int.from_bytes(data[18:22], "little", signed=True)
    height = int.from_bytes(data[22:26], "little", signed=True)
    depth = int.from_bytes(data[28:30], "little")
    compression = int.from_bytes(data[30:34], "little")
    if depth not in (24, 32) or compression not in (0, 3):
        raise SystemExit(f"a BMP of {depth} bits with compression {compression}: not read here")
    places = (2, 1, 0)  # Blue comes first in a BMP.
    if compression == 3:
        masks = [int.from_bytes(data[54 + 4 * n : 58 + 4 * n], "little") for n in range(3)]
        places = tuple(((mask & -mask).bit_length() - 1) // 8 for mask in masks)  # type: ignore[assignment]
    step = depth // 8
    stride = (width * step + 3) // 4 * 4
    rows = []
    for line in range(abs(height)):
        # A BMP with a positive height has its bottom line first.
        at = start + stride * (abs(height) - 1 - line if height > 0 else line)
        row = bytearray()
        for x in range(width):
            pixel = data[at + x * step : at + (x + 1) * step]
            row += bytes((pixel[places[0]], pixel[places[1]], pixel[places[2]], 255))
        rows.append(bytes(row))
    return width, abs(height), b"".join(rows)


class Pictures:
    """A TV browser window that nobody sees, and the files its pictures go to."""

    def __init__(self, out: Path, palette: Palette) -> None:
        self.out, self.palette = out, palette
        self.window = Window(sdl.load(), windowed=True)
        library: Any = self.window.sdl
        library.SDL_RenderReadPixels.restype = ctypes.c_void_p
        library.SDL_RenderReadPixels.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        library.SDL_SaveBMP.restype = ctypes.c_bool
        library.SDL_SaveBMP.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        library.SDL_DestroySurface.argtypes = [ctypes.c_void_p]
        folder = out / "library/roms/nintendo_snes"
        folder.mkdir(parents=True, exist_ok=True)
        for name in GAMES:
            (folder / f"{name}.sfc").touch()
        # A list that is longer than the screen.
        (out / "library/roms/sega_smd").mkdir(parents=True, exist_ok=True)
        for number in range(1, 41):
            (out / f"library/roms/sega_smd/Game {number:02} (World).md").touch()
        # And one of a system with two emulators.
        (out / "library/roms/nintendo_n64/Homebrew").mkdir(parents=True, exist_ok=True)
        (out / "library/roms/nintendo_n64/Homebrew/Flight.z64").touch()
        for number in range(1, 41):
            (out / f"library/roms/nintendo_n64/Game {number:02} (USA).z64").touch()

    def browser(self, *way: str) -> BrowserPlayer:
        """Return the TV browser after a way through its lists."""
        LISTS.change(lambda _: Lists((FAVORITE,), (FAVORITE,)))
        player = BrowserPlayer(self.out / "library")
        player.app.volume = "100%"
        player.go(*way)
        return player

    def list(self, *way: str, then: tuple[Action, ...] = (), stood: float = 0.0) -> Scene:
        player = self.browser(*way)
        player.press(*then)
        row, look = player.row, self.palette
        if row.swatch is not None:
            look = PALETTES[row.swatch]
        return draw.browser(player.pages, look, stood, player.browser.words())

    def message(self) -> Scene:
        """A game that did not start."""
        game = Game(BY_FOLDER["nintendo_n64"], Path("Game.z64"), "Game")
        player = self.browser()
        player.pages.message = failures.explain(REFUSED, game, None, 1, started=False)
        return draw.browser(player.pages, self.palette, 0, player.browser.words())

    def signal(self) -> Scene:
        placed = tuner.Tuner(TvSignal(-19, -5))
        for action in [Action.PAGE_DOWN] * 6 + [Action.DOWN] * 4:
            placed.act(action)
        return tuner.scene(placed, self.palette, 0.0, both=True)

    def save(self, name: str, scene: Scene) -> None:
        library, (dots, rows) = self.window.sdl, self.window.size()
        # Nothing shows the picture, so it stays in the renderer to be read.
        self.window.show(scene, Area(0, 0, dots, draw.HEIGHT), rows / draw.HEIGHT)
        surface = library.SDL_RenderReadPixels(self.window.renderer, None)
        bmp = self.out / f"{name}.bmp"
        if not surface or not library.SDL_SaveBMP(surface, str(bmp).encode()):
            raise SystemExit(f"SDL could not read the picture of {name}")
        library.SDL_DestroySurface(surface)
        states.write_png(self.out / f"{name}.png", *bmp_pixels(bmp.read_bytes()))
        bmp.unlink()


def menus(out: Path) -> dict[str, MenuPlayer]:
    """The lists of the in-game menu, which is drawn without SDL."""
    options = "".join(
        f"option\toption_{number}\ta\t0\tOption {number}\t"
        "What this option changes, in a text that needs both lines.\n"
        "value\ta\tFirst\nvalue\tb\tSecond\n"
        for number in range(1, 11)
    )
    cheats = [Cheat(f"Cheat {number}: more of something", str(number)) for number in range(1, 13)]
    title = "Super Mario World (USA)"
    game = Game(BY_FOLDER["nintendo_snes"], Path(f"{title}.sfc"), title)

    def at(*way: str) -> MenuPlayer:
        player = MenuPlayer(out / "library", *cheats, game=game, drive=(0, 3))
        player.running.live_options.write_text(options)
        player.session.cheats_on, player.app.volume = ["2"], "100%"
        player.go(*way)
        return player

    return {
        "menu": at(),
        "slots": at("Save State"),
        "discs": at("Change Disc"),
        "cheats": at("Cheats"),
        "options": at("Core Options"),
        "global": at("Settings"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--scheme", default="tubeplay", choices=list(settings.Scheme))
    parser.add_argument("out", type=Path)
    parser.add_argument("screen", nargs="*")
    asked = parser.parse_args()
    out, look = asked.out.resolve(), PALETTES[settings.Scheme(asked.scheme)]
    out.mkdir(parents=True, exist_ok=True)
    for name in ("SETTINGS", "LISTS", "CORE_OPTIONS"):  # Not the player's.
        setattr(paths, name, out / name.lower())
    settings.change(
        scheme=settings.Scheme(asked.scheme),
        filters={"sega_smd": settings.Filter.GENESIS_NOTCH_LOW},
        emulators={"nintendo_n64": "gopher64"},
    )
    pictures = Pictures(out, look)
    down, shown = Action.DOWN, pictures.list
    screens: dict[str, Callable[[], Scene]] = {
        "home": shown,
        # A long name on its way through its row.
        "games": lambda: shown(
            "Super Nintendo", then=(down,), stood=SLIDE_WAIT + 14.5 * SLIDE_STEP
        ),
        # With the cursor on the last row that shows.
        "long": lambda: shown("Mega Drive / Genesis", then=(down,) * (VISIBLE - 1)),
        # After one press of the button that removes a game.
        "favorites": lambda: shown("Favorites", then=(Action.REMOVE,)),
        "emulator": lambda: shown("Nintendo 64", then=(down, down)),
        "message": pictures.message,
        "settings": lambda: shown("Settings"),
        "audio": lambda: shown("Settings", "Audio"),
        # The cursor stands on the one after the chosen one.
        "colors": lambda: shown("Settings", "Colors", then=(down,)),
        "filters": lambda: shown("Settings", "Analog Filters"),
        "filter": lambda: shown("Settings", "Analog Filters", "Mega Drive / Genesis"),
        "signal": pictures.signal,
        "pattern": lambda: tuner.pattern(look),
    }
    in_game = menus(out)
    wanted = asked.screen or [*screens, *in_game]
    unknown = [name for name in wanted if name not in screens and name not in in_game]
    if unknown:
        there = ", ".join([*screens, *in_game])
        raise SystemExit(f"no such screen: {', '.join(unknown)}. There are: {there}")
    try:
        for name in wanted:
            if name in in_game:
                frame = draw.pixels(draw.menu(in_game[name].pages, look, 0))
                states.write_png(out / f"{name}.png", draw.WIDTH, draw.HEIGHT, frame)
            else:
                pictures.save(name, screens[name]())
            print(out / f"{name}.png")
    finally:
        pictures.window.close()


if __name__ == "__main__":
    main()
