"""The colors of each color scheme, for the TV browser and the in-game menu.

Every scheme has a dark background. A CRT ages where it is lit, and a bright
picture glares at the short distance of a small TV. tests/test_palettes.py
checks that each text can be read on what it stands on.
"""

from dataclasses import dataclass

from tubeplay.base.settings import Scheme

Colour = tuple[int, int, int]


def _between(first: Colour, second: Colour, part: float) -> Colour:
    red, green, blue = (round(a + (b - a) * part) for a, b in zip(first, second, strict=True))
    return red, green, blue


@dataclass(frozen=True)
class Palette:
    """The colors of one color scheme."""

    name: str
    background: Colour
    panel: Colour  # The title bar, the in-game menu's last line, and messages.
    bar: Colour  # The row under the cursor.
    text: Colour
    bright: Colour  # Text on `bar`, and in messages.
    dim: Colour  # What matters less: counts, and the names of buttons.
    accent: Colour  # Titles, folders, values that can change, and news.
    # The line under the title: one color, or four side by side.
    trim: tuple[Colour] | tuple[Colour, Colour, Colour, Colour]
    danger: Colour = (232, 88, 88)  # A warning, on `panel` or on `background`.
    used: Colour = (96, 216, 136)  # The mark of a save state slot that is in use.

    @property
    def stripe(self) -> Colour:
        """Every second row of a list in the in-game menu."""
        return _between(self.background, self.panel, 0.3)

    @property
    def frame(self) -> Colour:
        """What lies behind a screenshot."""
        return _between(self.background, (0, 0, 0), 0.5)


PALETTES = {
    # The box of a blank video tape: black, with stripes from yellow to purple.
    Scheme.TUBEPLAY: Palette(
        "tubeplay",
        background=(8, 7, 10),
        panel=(40, 32, 46),
        bar=(172, 36, 108),
        text=(222, 214, 208),
        bright=(255, 255, 255),
        dim=(146, 134, 146),
        accent=(255, 200, 56),
        trim=((248, 196, 40), (244, 112, 32), (228, 44, 48), (112, 48, 176)),
        danger=(255, 112, 96),
    ),
    # Green, with the red of its logo and the gold of its better tapes.
    Scheme.FUJI: Palette(
        "Fuji VHS",
        background=(6, 12, 9),
        panel=(12, 68, 44),
        bar=(0, 116, 66),
        text=(210, 218, 208),
        bright=(255, 255, 255),
        dim=(128, 156, 138),
        accent=(236, 204, 124),
        trim=((216, 32, 40),),
        danger=(255, 136, 120),
        used=(236, 204, 124),
    ),
    # Yellow and red.
    Scheme.KODAK: Palette(
        "Kodak VHS",
        background=(13, 10, 4),
        panel=(74, 52, 0),
        bar=(188, 20, 28),
        text=(226, 216, 190),
        bright=(255, 255, 255),
        dim=(162, 144, 100),
        accent=(255, 200, 0),
        trim=((255, 188, 0),),
        danger=(255, 128, 104),
    ),
    # Black and white, with the sea green of its everyday tapes.
    Scheme.MAXELL: Palette(
        "Maxell VHS",
        background=(8, 11, 11),
        panel=(38, 46, 46),
        bar=(0, 114, 100),
        text=(212, 218, 216),
        bright=(255, 255, 255),
        dim=(132, 146, 144),
        accent=(120, 232, 204),
        trim=((24, 160, 132),),
        danger=(255, 120, 112),
    ),
    # Its magenta label over dark gray, and the colors of the shapes below.
    Scheme.MEMOREX: Palette(
        "Memorex VHS",
        background=(15, 13, 17),
        panel=(148, 16, 88),
        bar=(28, 84, 180),
        text=(218, 214, 222),
        bright=(255, 255, 255),
        dim=(172, 162, 176),
        accent=(255, 224, 96),
        trim=((255, 208, 48), (224, 40, 48), (40, 96, 208), (120, 184, 48)),
        danger=(255, 184, 120),
    ),
    # Dark blue, with the yellow, orange and red stripes of its older tapes.
    Scheme.SONY: Palette(
        "Sony VHS",
        background=(8, 10, 32),
        panel=(24, 32, 96),
        bar=(40, 64, 192),
        text=(208, 208, 224),
        bright=(255, 255, 255),
        dim=(120, 128, 168),
        accent=(255, 208, 64),
        trim=((252, 200, 48), (248, 152, 32), (240, 96, 32), (220, 36, 44)),
    ),
    # A golden ball under a purple sky.
    Scheme.TDK: Palette(
        "TDK VHS",
        background=(14, 8, 26),
        panel=(60, 28, 108),
        bar=(148, 84, 12),
        text=(218, 210, 226),
        bright=(255, 255, 255),
        dim=(150, 136, 178),
        accent=(250, 204, 108),
        trim=((232, 168, 56),),
        danger=(255, 136, 136),
    ),
    # The gray console with its black band, and the red of its logo and buttons.
    Scheme.NES: Palette(
        "Nintendo",
        background=(14, 14, 15),
        panel=(62, 60, 60),
        bar=(168, 16, 28),
        text=(212, 208, 200),
        bright=(255, 255, 255),
        dim=(146, 142, 138),
        accent=(255, 176, 152),
        trim=((208, 24, 36),),
        danger=(255, 136, 120),
    ),
    # The American console: two purples on gray.
    Scheme.SNES: Palette(
        "Super Nintendo",
        background=(18, 14, 30),
        panel=(66, 54, 112),
        bar=(104, 76, 176),
        text=(214, 210, 226),
        bright=(255, 255, 255),
        dim=(148, 140, 176),
        accent=(212, 196, 255),
        trim=((176, 160, 232),),
        danger=(255, 136, 136),
    ),
    # The Japanese and European one: the four colors of its buttons on gray.
    Scheme.SUPER_FAMICOM: Palette(
        "Super Famicom",
        background=(16, 16, 20),
        panel=(60, 60, 70),
        bar=(0, 104, 72),
        text=(212, 212, 218),
        bright=(255, 255, 255),
        dim=(144, 144, 156),
        accent=(255, 212, 72),
        trim=((216, 40, 56), (248, 200, 40), (32, 88, 200), (0, 152, 88)),
        danger=(255, 136, 136),
    ),
    # The four colors of its logo.
    Scheme.N64: Palette(
        "Nintendo 64",
        background=(6, 12, 28),
        panel=(8, 40, 112),
        bar=(184, 24, 28),
        text=(212, 216, 224),
        bright=(255, 255, 255),
        dim=(124, 140, 172),
        accent=(255, 204, 40),
        trim=((0, 144, 64), (255, 192, 0), (216, 32, 32), (32, 88, 216)),
        danger=(255, 128, 128),
    ),
    # The four greens of its screen, and the magenta of its buttons.
    Scheme.GAME_BOY: Palette(
        "Game Boy",
        background=(10, 30, 14),
        panel=(28, 68, 36),
        bar=(64, 108, 32),
        text=(168, 196, 72),
        bright=(224, 240, 136),
        dim=(112, 148, 72),
        accent=(208, 228, 72),
        trim=((168, 32, 96),),
        danger=(255, 160, 136),
        used=(208, 228, 72),
    ),
    # It could show red, and nothing else.
    Scheme.VIRTUAL_BOY: Palette(
        "Virtual Boy",
        background=(20, 0, 0),
        panel=(76, 0, 0),
        bar=(140, 0, 4),
        text=(236, 72, 60),
        bright=(255, 200, 188),
        dim=(212, 60, 48),
        accent=(255, 144, 128),
        trim=((228, 0, 8),),
        danger=(255, 200, 188),
        used=(255, 144, 128),
    ),
    # The black console and the red of its lettering.
    Scheme.MASTER_SYSTEM: Palette(
        "Master System",
        background=(10, 10, 12),
        panel=(140, 12, 24),
        bar=(76, 76, 88),
        text=(212, 212, 216),
        bright=(255, 255, 255),
        dim=(148, 148, 156),
        accent=(255, 216, 208),
        trim=((232, 232, 236),),
        danger=(255, 184, 96),
    ),
    # The American name of the Mega Drive: black, white, and the red of its boxes.
    Scheme.GENESIS: Palette(
        "Genesis",
        background=(6, 6, 8),
        panel=(34, 34, 38),
        bar=(176, 12, 32),
        text=(208, 208, 212),
        bright=(255, 255, 255),
        dim=(132, 132, 140),
        accent=(240, 240, 244),
        trim=((208, 16, 40),),
    ),
    # The gold "16-BIT" on the black console.
    Scheme.MEGA_DRIVE: Palette(
        "Mega Drive",
        background=(8, 8, 10),
        panel=(36, 34, 32),
        bar=(120, 84, 20),
        text=(214, 208, 196),
        bright=(255, 255, 255),
        dim=(142, 134, 118),
        accent=(240, 200, 104),
        trim=((216, 168, 72),),
    ),
    # The orange swirl.
    Scheme.DREAMCAST: Palette(
        "Dreamcast",
        background=(14, 16, 20),
        panel=(56, 60, 68),
        bar=(160, 64, 0),
        text=(214, 216, 220),
        bright=(255, 255, 255),
        dim=(140, 146, 156),
        accent=(255, 184, 104),
        trim=((248, 112, 0),),
        danger=(255, 136, 136),
    ),
    # The gray console and the four signs on its buttons.
    Scheme.PLAYSTATION: Palette(
        "PlayStation",
        background=(16, 18, 24),
        panel=(64, 66, 80),
        bar=(0, 92, 120),
        text=(212, 214, 222),
        bright=(255, 255, 255),
        dim=(146, 148, 164),
        accent=(255, 184, 216),
        trim=((56, 184, 152), (224, 64, 72), (96, 136, 216), (216, 120, 184)),
        danger=(255, 136, 136),
    ),
}
