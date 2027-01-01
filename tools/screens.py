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
from types import SimpleNamespace
from typing import Any

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_RENDER_DRIVER"] = "software"
for _name in ("DISPLAY", "WAYLAND_DISPLAY"):
    os.environ.pop(_name, None)
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tubeplay.base import paths, settings  # noqa: E402
from tubeplay.base.timing import TvSignal  # noqa: E402
from tubeplay.games import states  # noqa: E402
from tubeplay.games.core_options import LiveOption  # noqa: E402
from tubeplay.games.library import Game, Library  # noqa: E402
from tubeplay.games.records import LISTS, Lists  # noqa: E402
from tubeplay.games.systems import BY_FOLDER  # noqa: E402
from tubeplay.play import failures  # noqa: E402
from tubeplay.play.overlay import OVERLAY_H, OVERLAY_W  # noqa: E402
from tubeplay.screens import tv  # noqa: E402
from tubeplay.screens.browser import Action, Browser, Setting  # noqa: E402
from tubeplay.screens.ingame import InGameMenu, MenuSetting  # noqa: E402
from tubeplay.screens.palettes import PALETTES, Palette  # noqa: E402
from tubeplay.screens.tuner import Tuner  # noqa: E402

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
    """A TV browser screen that nobody sees, and the files its pictures go to."""

    def __init__(self, out: Path, scheme: settings.Scheme) -> None:
        self.out, self.scheme, self.palette = out, scheme, PALETTES[scheme]
        self.screen = tv.Screen(windowed=True)
        library: Any = self.screen.sdl
        library.SDL_RenderReadPixels.restype = ctypes.c_void_p
        library.SDL_RenderReadPixels.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        library.SDL_SaveBMP.restype = ctypes.c_bool
        library.SDL_SaveBMP.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        library.SDL_DestroySurface.argtypes = [ctypes.c_void_p]
        # Nothing shows the picture, so it stays in the renderer to be read.
        self.screen.end = lambda: None  # type: ignore[method-assign]
        self.session: Any = SimpleNamespace(settings=settings.Settings(), slow_mode=object())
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
        self.library = Library(out / "library")
        paths.LISTS = out / "lists.json"  # Not the player's.

    def browser(self, *actions: Action) -> Browser:
        LISTS.change(lambda _: Lists((FAVORITE,), (FAVORITE,)))
        sound = {Setting.VOLUME: "100%", Setting.SOUND: "On"}
        browser = Browser(
            self.library,
            tv.VISIBLE_ROWS,
            values=lambda: sound,
            filters=lambda: {"sega_smd": settings.Filter.GENESIS_NOTCH_LOW},
            emulators=lambda: {"nintendo_n64": "gopher64"},
            scheme=lambda: self.scheme,
        )
        for action in actions:
            browser.act(action)
        return browser

    def system(self, name: str) -> tuple[Action, ...]:
        """Return the way from the first screen into the list of a system."""
        rows = [row.label for row in self.browser().page.rows]
        return (*[Action.DOWN] * rows.index(name), Action.CONFIRM)

    def save(self, name: str) -> Path:
        library = self.screen.sdl
        surface = library.SDL_RenderReadPixels(self.screen.renderer, None)
        bmp = self.out / f"{name}.bmp"
        if not surface or not library.SDL_SaveBMP(surface, str(bmp).encode()):
            raise SystemExit(f"SDL could not read the picture of {name}")
        library.SDL_DestroySurface(surface)
        states.write_png(self.out / f"{name}.png", *bmp_pixels(bmp.read_bytes()))
        bmp.unlink()
        return self.out / f"{name}.png"

    def home(self) -> None:
        tv.draw_browser(self.screen, self.session, self.browser())

    def games(self) -> None:
        """A list of games, with a long name on its way through its row."""
        into = (*self.system("Super Nintendo"), Action.DOWN)
        stood = tv.SLIDE_WAIT + 14.5 * tv.SLIDE_STEP
        tv.draw_browser(self.screen, self.session, self.browser(*into), stood)

    def long(self) -> None:
        """A list that is longer than the screen, with the cursor on its last row."""
        into = self.system("Mega Drive / Genesis")
        down = (Action.DOWN,) * (tv.VISIBLE_ROWS - 1)
        tv.draw_browser(self.screen, self.session, self.browser(*into, *down))

    def favorites(self) -> None:
        """Favorites, after one press of the button that removes a game."""
        browser = self.browser(Action.CONFIRM, Action.REMOVE)
        tv.draw_browser(self.screen, self.session, browser)

    def message(self) -> None:
        """A game that did not start."""
        game = Game(BY_FOLDER["nintendo_n64"], Path("Game.z64"), "Game")
        browser = self.browser()
        browser.message = failures.explain(REFUSED, game, None, 1, started=False)
        tv.draw_browser(self.screen, self.session, browser)

    def settings_list(self) -> None:
        browser = self.browser(Action.UP, Action.UP, Action.CONFIRM)
        tv.draw_browser(self.screen, self.session, browser)

    def audio(self) -> None:
        """The TV's sound, in Settings."""
        into = (Action.UP, Action.UP, Action.CONFIRM, Action.DOWN, Action.CONFIRM)
        tv.draw_browser(self.screen, self.session, self.browser(*into))

    def colors(self) -> None:
        """The color schemes, in Settings. The cursor stands on the one after the chosen one."""
        into = (*[Action.UP] * 2, Action.CONFIRM, *[Action.DOWN] * 2, Action.CONFIRM, Action.DOWN)
        tv.draw_browser(self.screen, self.session, self.browser(*into))

    def emulator(self) -> None:
        """The games of a system with two emulators."""
        into = (*self.system("Nintendo 64"), Action.DOWN, Action.DOWN)
        tv.draw_browser(self.screen, self.session, self.browser(*into))

    def filters(self) -> None:
        """The systems and their analog filters, in Settings."""
        into = (*[Action.UP] * 2, Action.CONFIRM, Action.UP, Action.CONFIRM)
        tv.draw_browser(self.screen, self.session, self.browser(*into))

    def filter(self) -> None:
        """The analog filters of one system."""
        into = (*[Action.UP] * 2, Action.CONFIRM, Action.UP, Action.CONFIRM, Action.DOWN)
        tv.draw_browser(self.screen, self.session, self.browser(*into, Action.CONFIRM))

    def signal(self) -> None:
        tuner = Tuner(TvSignal(-19, -5))
        for action in [Action.PAGE_DOWN] * 6 + [Action.DOWN] * 4:
            tuner.act(action)
        tv.draw_tuner(self.screen, self.session, self.palette, tuner, 0.0)

    def pattern(self) -> None:
        tv.draw_pattern(self.screen, self.session, self.palette)


def menus(out: Path, palette: Palette) -> dict[str, InGameMenu]:
    """The screens of the in-game menu, which is drawn without SDL."""
    options = [
        LiveOption(
            f"option_{number}",
            f"Option {number}",
            "a",
            (("a", "First"), ("b", "Second")),
            "What this option changes, in a text that needs both lines.",
        )
        for number in range(1, 11)
    ]

    def at(*actions: Action) -> InGameMenu:
        shown = InGameMenu(
            "Super Mario World (USA)",
            "Super Nintendo",
            out / "library/saves/nintendo_snes/tubeplay",
            "Super Mario World (USA)",
            has_options=True,
            fast_forward=True,
            palette=palette,
        )
        shown.set_options(options, {}, per_game=False)
        shown.set_discs([f"A Game of Three Discs (USA) (Disc {disc})" for disc in (1, 2, 3)], 0)
        shown.set_cheats([f"Cheat {number}: more of something" for number in range(1, 13)], {1})
        shown.set_settings(
            [
                MenuSetting(
                    "filter",
                    "Filter",
                    "Genesis Notch + Low",
                    "Blends dithering. Colors stay sharp. All Mega Drive / Genesis games.",
                ),
                MenuSetting("volume", "Volume", "100%"),
                MenuSetting("sound", "Sound", "On"),
            ]
        )
        for action in actions:
            shown.act(action)
        return shown

    down = Action.DOWN
    return {
        "menu": at(),
        "slots": at(down, Action.CONFIRM),
        "discs": at(down, down, down, Action.CONFIRM),
        "cheats": at(down, down, down, down, Action.CONFIRM),
        "options": at(down, down, down, down, down, Action.CONFIRM),
        "global": at(*[down] * 6, Action.CONFIRM),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--scheme", default="tubeplay", choices=list(settings.Scheme))
    parser.add_argument("out", type=Path)
    parser.add_argument("screen", nargs="*")
    asked = parser.parse_args()
    out, scheme = asked.out.resolve(), settings.Scheme(asked.scheme)
    out.mkdir(parents=True, exist_ok=True)
    pictures = Pictures(out, scheme)
    screens: dict[str, Callable[[], None]] = {
        "home": pictures.home,
        "games": pictures.games,
        "long": pictures.long,
        "favorites": pictures.favorites,
        "emulator": pictures.emulator,
        "message": pictures.message,
        "settings": pictures.settings_list,
        "audio": pictures.audio,
        "colors": pictures.colors,
        "filters": pictures.filters,
        "filter": pictures.filter,
        "signal": pictures.signal,
        "pattern": pictures.pattern,
    }
    in_game = menus(out, PALETTES[scheme])
    wanted = asked.screen or [*screens, *in_game]
    unknown = [name for name in wanted if name not in screens and name not in in_game]
    if unknown:
        there = ", ".join([*screens, *in_game])
        raise SystemExit(f"no such screen: {', '.join(unknown)}. There are: {there}")
    try:
        for name in wanted:
            if name in in_game:
                states.write_png(out / f"{name}.png", OVERLAY_W, OVERLAY_H, in_game[name].render())
                print(out / f"{name}.png")
                continue
            screens[name]()
            print(pictures.save(name))
    finally:
        pictures.screen.close()


if __name__ == "__main__":
    main()
