"""The systems tubeplay can run.

A system's folder name is part of the Library's layout (docs/adr/0003): a new
name would hide the games and saves that a player keeps under the old one.
"""

from dataclasses import dataclass, field, replace

from tubeplay.base.timing import GameTiming
from tubeplay.games import option_lists
from tubeplay.games.option_lists import Option


@dataclass(frozen=True)
class System:
    folder: str
    name: str
    core: str  # Empty: its games are programs of their own, and run on the stage.
    extensions: frozenset[str]
    timing: GameTiming
    # The rate of a European game in the core, for its first start. The core's own
    # report counts after that.
    pal_rate: float | None = None
    # The screen of a handheld, in pixels. None for systems made for a TV.
    screen: tuple[int, int] | None = None
    # One preemptive frame hides one frame of the game's own delay. It is on
    # where the core is light and its save states are exact.
    run_ahead: bool = False
    # Any one of these files in the Library's bios folder is enough.
    bios: tuple[str, ...] = ()
    # Core options that stay as they are, because the picture or the timing
    # depends on them.
    options: dict[str, str] = field(default_factory=dict)
    # Core options in the in-game menu. The core's other options are hidden and
    # keep the core's own default.
    offered: tuple[Option, ...] = ()
    # The width the core delivers at 1x, if it can render in a higher resolution.
    native_width: int = 0
    arcade: bool = False
    # The system's folder in libretro's cheat database. Empty where tubeplay runs no
    # cheats: the PC Engine core ignores the codes it gets, and the database's
    # arcade cheats are of the kind that RetroArch runs itself. See cheats.py.
    cheats: str = ""
    # The emulator, if it is the second one for these games. It keeps its options, saves
    # and save states apart: neither reads the other's.
    emulator: str = ""

    @property
    def zipped(self) -> frozenset[str]:
        """The endings of games that may be in a zip.

        Arcade cores read zips themselves. Games on discs are too large to unpack at
        every start, and have a compressed format of their own (CHD).
        """
        if self.arcade or ".cue" in self.extensions:
            return frozenset()
        return self.extensions - {".toc"}


def _extensions(text: str) -> frozenset[str]:
    return frozenset("." + name for name in text.split())


NTSC = 59.94

SYSTEMS: tuple[System, ...] = (
    System(
        "arcade_fbneo",
        "Arcade",
        "fbneo",
        _extensions("zip 7z"),
        GameTiming(60.0, 224),
        run_ahead=True,
        options=option_lists.ARCADE,
        offered=option_lists.ARCADE_OFFERED,
        arcade=True,
    ),
    System(
        "arcade_mame",
        "Arcade (MAME)",
        "mame",
        _extensions("zip 7z"),
        GameTiming(60.0, 224),
        options=option_lists.MAME,
        offered=option_lists.MAME_OFFERED,
        arcade=True,
    ),
    System(
        "snk_ng",
        "Neo-Geo",
        "fbneo",
        _extensions("zip 7z"),
        GameTiming(59.185606, 224),
        run_ahead=True,
        bios=("fbneo/neogeo.zip", "neogeo.zip"),
        options=option_lists.ARCADE,
        offered=option_lists.NEO_GEO_OFFERED,
        arcade=True,
    ),
    System(
        "snk_ngcd",
        "Neo-Geo CD",
        "neocd",
        _extensions("cue chd m3u"),
        GameTiming(59.5999, 224),  # 6042000 / (384 * 264)
        bios=("neocd/neocd_z.rom", "neocd/neocdz.zip", "neocd/neocd.bin", "neocd/front-sp1.bin"),
        options=option_lists.NEO_GEO_CD,
        offered=option_lists.NEO_GEO_CD_OFFERED,
    ),
    System(
        "nintendo_nes",
        "Nintendo",
        "fceumm",
        _extensions("fds nes unf unif"),
        GameTiming(60.0988, 240),
        pal_rate=50.007,
        run_ahead=True,
        options=option_lists.NES,
        offered=option_lists.NES_OFFERED,
        cheats="Nintendo - Nintendo Entertainment System",
    ),
    System(
        "nintendo_snes",
        "Super Nintendo",
        "snes9x",
        _extensions("smc sfc swc fig bs st"),
        GameTiming(60.0988, 224),
        pal_rate=50.007,
        run_ahead=True,
        options=option_lists.SNES,
        offered=option_lists.SNES_OFFERED,
        cheats="Nintendo - Super Nintendo Entertainment System",
    ),
    System(
        "nintendo_n64",
        "Nintendo 64",
        "mupen64plus_next",
        _extensions("n64 v64 z64 bin u1"),
        GameTiming(60.0, 240),  # The core reports whole numbers.
        pal_rate=50.0,
        options=option_lists.N64,
        offered=option_lists.N64_OFFERED,
        native_width=640,
        cheats="Nintendo - Nintendo 64",
    ),
    System(
        "nintendo_gb",
        "Game Boy",
        "mgba",
        _extensions("gb sgb"),
        GameTiming(59.7275, 144),
        screen=(160, 144),
        run_ahead=True,
        options=option_lists.GAME_BOY,
        offered=option_lists.GAME_BOY_OFFERED,
        cheats="Nintendo - Game Boy",
    ),
    System(
        "nintendo_gbc",
        "Game Boy Color",
        "mgba",
        _extensions("gbc sgbc"),
        GameTiming(59.7275, 144),
        screen=(160, 144),
        run_ahead=True,
        options=option_lists.GAME_BOY_LATER,
        offered=option_lists.GAME_BOY_COLOR_OFFERED,
        cheats="Nintendo - Game Boy Color",
    ),
    System(
        "nintendo_gba",
        "Game Boy Advance",
        "mgba",
        _extensions("gba"),
        GameTiming(59.7275, 160),
        screen=(240, 160),
        run_ahead=True,
        options=option_lists.GAME_BOY_LATER,
        offered=option_lists.GAME_BOY_ADVANCE_OFFERED,
        cheats="Nintendo - Game Boy Advance",
    ),
    System(
        "sega_sms",
        "Master System",
        "genesis_plus_gx",
        _extensions("sms"),
        GameTiming(59.9227, 192),
        pal_rate=49.7015,
        run_ahead=True,
        options=option_lists.MASTER_SYSTEM,
        offered=option_lists.MASTER_SYSTEM_OFFERED,
        cheats="Sega - Master System - Mark III",
    ),
    System(
        "sega_smd",
        "Mega Drive / Genesis",
        "genesis_plus_gx",
        _extensions("md smd gen bin"),
        GameTiming(59.9227, 224),
        pal_rate=49.7015,
        run_ahead=True,
        options=option_lists.MEGA_DRIVE,
        offered=option_lists.MEGA_DRIVE_OFFERED,
        cheats="Sega - Mega Drive - Genesis",
    ),
    System(
        "sega_cd",
        "Sega CD",
        "genesis_plus_gx",
        _extensions("m3u cue iso chd"),
        GameTiming(59.9227, 224),
        pal_rate=49.7015,
        bios=("bios_CD_U.bin", "bios_CD_E.bin", "bios_CD_J.bin"),
        options=option_lists.SEGA_CD,
        offered=option_lists.MEGA_DRIVE_OFFERED,
        cheats="Sega - Mega-CD - Sega CD",
    ),
    System(
        "sega_st",
        "Sega Saturn",
        "mednafen_saturn",
        _extensions("cue ccd chd toc m3u"),
        GameTiming(59.8265, 240),
        pal_rate=49.9201,
        bios=("mpr-17933.bin", "sega_101.bin"),
        options=option_lists.SATURN,
        offered=option_lists.SATURN_OFFERED,
        cheats="Sega - Saturn",
    ),
    System(
        "sega_dc",
        "Dreamcast",
        "flycast",
        _extensions("chd cdi gdi cue m3u"),
        # 200e6 / (6355 * 525). While it boots, the core reports 59.8266 in 240 lines.
        GameTiming(59.9453, 240),
        pal_rate=50.0,
        options=option_lists.DREAMCAST,
        offered=option_lists.DREAMCAST_OFFERED,
        native_width=640,
    ),
    System(
        "nec_pce",
        "PC Engine",
        "mednafen_pce",
        _extensions("pce sgx toc"),
        GameTiming(59.8261, 240),
        run_ahead=True,
        options=option_lists.PC_ENGINE,
        offered=option_lists.PC_ENGINE_OFFERED,
    ),
    System(
        "nec_pcecd",
        "PC Engine CD",
        "mednafen_pce",
        # No m3u: the core refuses them, so each disc counts as a game of its own.
        _extensions("cue ccd chd"),
        GameTiming(59.8261, 240),
        bios=("syscard3.pce", "syscard2.pce", "syscard1.pce"),
        options=option_lists.PC_ENGINE_CD,
        offered=option_lists.PC_ENGINE_CD_OFFERED,
    ),
    System(
        "sony_psx",
        "PlayStation",
        "swanstation",
        _extensions("exe psexe cue img iso chd pbp ecm mds psf m3u"),
        GameTiming(59.8173, 240),  # 53693175 / (3413 * 263)
        pal_rate=49.7468,  # 53203425 / (3406 * 314)
        bios=("scph5501.bin", "scph5500.bin", "scph5502.bin"),
        options=option_lists.PLAYSTATION,
        offered=option_lists.PLAYSTATION_OFFERED,
        cheats="Sony - PlayStation",
    ),
)

# Old games that were turned into programs for the PC. They come from recomps.py and
# not from a folder of the Library, and no core runs them. So this is no entry of
# SYSTEMS.
RECOMPS = System(
    "recomps",
    "Recomps",
    "",
    frozenset(),
    GameTiming(NTSC, 240),
    # They are drawn in a high resolution, as Nintendo 64 games are.
    native_width=640,
)

# PortMaster x86_64 ports and native Linux games in roms/ports/.
PORTS = System(
    "ports",
    "Ports",
    "",
    frozenset({".sh"}),
    GameTiming(NTSC, 240),
    native_width=640,
)

BY_FOLDER = {system.folder: system for system in (*SYSTEMS, RECOMPS, PORTS)}

GOPHER64 = replace(
    BY_FOLDER["nintendo_n64"],
    core="",
    timing=GameTiming(NTSC, 240),
    options={},
    offered=option_lists.GOPHER64_OFFERED,
    cheats="",
    emulator="gopher64",
)
# The systems whose emulator the player can choose in the TV browser: what it calls the
# first one, and the system with the second one.
EMULATORS = {GOPHER64.folder: ("Mupen64Plus", GOPHER64)}
