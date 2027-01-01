"""The recomps that tubeplay knows: old games turned into programs for the PC.

Each one has an adapter here, which is mostly data: where its release is, which original
game it needs, what goes into its settings, and how to get past its launcher. stage.py
runs them. See docs/adr/0008.

What holds for all of them is not here. The stage gives every game a 4:3 screen,
and scales the picture. So an adapter sets only what a game would get wrong by
itself.

To add one:

1. Pin a release: the address of the file, its size and its SHA-256.
2. Name the original by the code in its header, and by its SHA-1 if the recomp
   insists on one version.
3. Run it with `tools/recomp_check.py LIBRARY OUT KEY` and look at the pictures.
4. Add settings until it starts by itself, fills 4:3, and does not ask anything.
5. Read the pictures a second. Half of the TV's rate can be the game's own limiter,
   when it counts from the end of a picture: switch the limiter off.
"""

import hashlib
import json
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from tubeplay.base import paths
from tubeplay.games import archives
from tubeplay.games import originals as copies
from tubeplay.games.originals import Found, Original, big_endian

type Settings = Mapping[str, Any]
TV_REFRESH = 59.94
Say = Callable[[str], None]


class RecompError(Exception):
    """A recomp cannot run, with a message for the player."""


@dataclass(frozen=True)
class Release:
    """One version of a recomp, as its project published it."""

    version: str
    url: str
    size: int
    sha256: str
    program: str  # Inside the unpacked release.
    # An AppImage in the release, which is unpacked as well. "." is the release itself.
    appimage: str = ""


@dataclass(frozen=True)
class Step:
    """Something to do on the private screen, some seconds after the step before."""

    after: float
    command: str  # See native/stage/tvstage.c.


@dataclass(frozen=True)
class File:
    """A settings file of a game: JSON, or lines such as `Key=Value`.

    In the second kind, a group of settings is a section, with its name in brackets.
    """

    name: str
    # tubeplay writes these at every start, and the player cannot change them.
    always: Settings = field(default_factory=dict)
    # And these only once. The player can change them in the game.
    first: Settings = field(default_factory=dict)
    # In a window on the PC, these take the place of some that it always writes.
    on_pc: Settings = field(default_factory=dict)


@dataclass(frozen=True)
class QuickSave:
    """The one save state that a game keeps by itself. tubeplay makes its slots of it."""

    # An update of the recomp makes the older ones useless.

    file: str
    save: str  # The key that writes it.
    load: str


@dataclass(frozen=True)
class Recomp:
    key: str
    title: str
    release: Release
    original: Original
    # In these texts, {data} is the game's own folder, {original} the player's
    # game, {folder} the one that it is in, {code} its number if it is a Nintendo 3DS game,
    # and {program} the folder of the release.
    arguments: tuple[str, ...] = ()
    # In a window on the PC, if it needs others there to offer its settings.
    pc_arguments: tuple[str, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)
    # The folder that the program starts in.
    folder: str = "{program}"
    # The name of the copy of a cartridge game in {data}. Empty: it is read in place.
    copy: str = ""
    files: tuple[File, ...] = ()
    # Folders in {data} with the player's progress. They are kept in the Library.
    saves: tuple[str, ...] = ()
    # And single files, or folders of a game that refuses links. The Library gets a copy
    # after each game.
    save_files: tuple[str, ...] = ()
    # Without one, the in-game menu offers no save states.
    quick_save: QuickSave | None = None
    # What to do after the first picture, to get past a launcher.
    steps: tuple[Step, ...] = ()
    # And what to do before that while the file `made` in {data} is missing, which
    # the game makes from the original.
    first_steps: tuple[Step, ...] = ()
    made: str = ""
    # What to do when it has made that file: the way from its launcher into the game.
    then: tuple[Step, ...] = ()
    # The start of the name of a thread that exists only while the game itself runs, and
    # not its launcher. Until there is one, the last step is done again and again.
    thread: str = ""
    # Seconds from the last step until the picture is worth showing.
    settles: float = 0.0
    # The key that opens the game's own settings, in a window on the PC. See onpc.py.
    menu_key: str = ""
    # How it is asked to end: "term", or "close" for its window.
    quit: str = "term"
    # The controller's buttons that the game does not get to see. Select and Home
    # open tubeplay's menu, and would open the game's own menu as well. In an arcade game
    # Select is the coin.
    hidden: tuple[str, ...] = ("back", "guide")
    # Pictures a second, which the TV follows.
    refresh: float = TV_REFRESH
    # Several games that one program plays share its download under this name.
    family: str = ""
    # The arcade sets that the game looks for in {data}/roms: links to the player's.
    sets: tuple[str, ...] = ()
    # It draws with OpenGL, which needs Mesa's Zink on the NVIDIA driver.
    opengl: bool = False
    # It has functions of its own with the names of the C library's: see native/stage/tvapart.c.
    apart: bool = False
    # A folder of the release that is really one in {data}: a tool that comes with the
    # game writes beside itself.
    writes: tuple[str, str] | None = None
    # How native/stage/tvstage.c takes pictures from the game: "vulkan" (default) or "x11".
    capture: str = "vulkan"
    # Percent of the TV picture area to fill. Below 100 pulls a PC game's HUD out of CRT overscan.
    overscan: int = 100
    screen: tuple[int, int] = (2560, 1920)


def _github(project: str, tag: str, name: str) -> str:
    return f"https://github.com/{project}/releases/download/{tag}/{name}"


BANJO = Recomp(
    key="banjo-kazooie",
    title="Banjo-Kazooie",
    release=Release(
        "1.0.2",
        _github("BanjoRecomp/BanjoRecomp", "v1.0.2", "BanjoRecompiled-v1.0.2-Linux-X64.tar.gz"),
        8_380_240,
        "a34a4d361221171ea638e0165301fff817c53b9cd46167c5affd37867cfc7ad0",
        "BanjoRecompiled",
    ),
    original=Original(
        "Banjo-Kazooie (USA), the first version",
        ("nintendo_n64",),
        frozenset({"NBKE.0"}),
        "1fe1632098865f639e22c11b9a81ee8f29c75d7a",
    ),
    environment={
        "APP_FOLDER_PATH": "{data}",
        # Otherwise it asks "Are you sure?" when it is told to end.
        "SDL_NO_SIGNAL_HANDLERS": "1",
    },
    copy="bk.n64.us.1.0.z64",
    files=(
        # It needs every one of these: it stops at a missing number.
        File(
            "graphics.json",
            always={
                "res_option": "Auto",
                "ds_option": 0,
                "ar_option": "Original",
                "hr_option": "Original",
                "cutscene_aspect_ratio_mode": "Original",
                # The stage averages 64 pixels for four dots, which smooths the edges.
                "msaa_option": "None",
                "rr_option": "Manual",
                "rr_manual_value": 60,
                "wm_option": "Fullscreen",
                "api_option": "Vulkan",
                "hpfb_option": "Off",
                "developer_mode": False,
            },
            on_pc={"wm_option": "Windowed"},
        ),
    ),
    saves=("saves",),
    # Its launcher. How many presses it takes depends on how far its animation is: one
    # ends that, one chooses "Start Game", and one starts it.
    steps=(Step(1.0, "key Return"), Step(0.7, "key Return")),
    thread="[Game]",
    settles=0.5,
    menu_key="Escape",
    # N64ModernRuntime's VI thread and RT64 present limiter run at exact 60 Hz.
    refresh=60.0,
)

DUSKLIGHT = Recomp(
    key="twilight-princess",
    title="Zelda: Twilight Princess",
    release=Release(
        "2.0.4",
        _github("TwilitRealm/dusklight", "v2.0.4", "Dusklight-v2.0.4-linux-x86_64.AppImage"),
        43_010_552,
        "63f677eb2514ac7763aca1d52618a7e991d939181f55781c7d433dd955d06cfd",
        "usr/bin/dusklight",
        appimage=".",
    ),
    original=Original(
        "Zelda: Twilight Princess for the GameCube or the Wii",
        ("nintendo_gc", "nintendo_wii"),
        frozenset({"GZ2E01.0", "GZ2P01.0", "GZ2J01.0"})
        | frozenset({"RZDE01.0", "RZDE01.2", "RZDP01.0", "RZDJ01.0"}),
    ),
    arguments=(
        *("--backend", "vulkan", "--log-level", "warning"),
        *("--user-dir", "{data}", "--dvd", "{original}"),
    ),
    environment={
        "XDG_DATA_HOME": "{data}/cache",
        # No reports of crashes to its makers.
        "BOREALIS_SENTRY_ENABLED": "0",
    },
    files=(
        File(
            "config.json",
            always={
                "video.enableFullscreen": True,
                "video.enableVsync": True,
                "video.lockAspectRatio": False,
                # As many pixels as the stage's screen has.
                "game.internalResolutionScale": 0,
                # The game runs at 30 pictures a second. This draws those in between.
                "game.enableFrameInterpolation": 2,
                # With true, a mod that comes with it brings the launcher back.
                "backend.skipPreLaunchUI": False,
                "backend.wasPresetChosen": True,
                "backend.checkForUpdates": False,
                "backend.checkForModUpdates": False,
                "backend.showPipelineCompilation": False,
                "game.enableDiscordPresence": False,
                "game.enableControllerToasts": False,
                "game.pauseOnFocusLost": False,
                "game.allowBackgroundInput": True,
                # In percent. Its own words have to be read on 240 lines.
                "video.uiScale": 300,
            },
            first={"audio.masterVolume": 100, "game.enableAchievementToasts": False},
            on_pc={"video.enableFullscreen": False, "video.uiScale": 100},
        ),
    ),
    saves=("USA", "EUR", "JAP"),
    menu_key="F1",
)

GHOSTSHIP = Recomp(
    key="super-mario-64",
    title="Super Mario 64",
    release=Release(
        "3.0.0",
        _github("HarbourMasters/Ghostship", "3.0.0", "Nautilus-Alfa-Linux.zip"),
        18_060_413,
        "f295cb24bfd78660a9caa834e267cc009b4ccdb4ebe68005ab677dc5e4417e83",
        "usr/bin/Ghostship",
        appimage="ghostship.appimage",
    ),
    original=Original(
        "Super Mario 64 (USA)",
        ("nintendo_n64",),
        frozenset({"NSME.0"}),
        "9bef1128717f958171a4afac3ed78ee2bb4e86ce",
    ),
    environment={"SHIP_HOME": "{data}"},
    folder="{data}",
    copy="sm64.z64",
    files=(
        File(
            "ghostship.cfg.json",
            always={
                "Window": {
                    "Backend": {"Id": 4, "Name": "Vulkan"},
                    "Width": 1280,
                    "Height": 960,
                    # It counts the clicks below from here.
                    "PositionX": 0,
                    "PositionY": 0,
                    "Fullscreen": {"Enabled": False},
                    "AudioBackend": "sdl",
                },
                "CVars": {
                    "gSettings": {
                        "InterpolationFPS": 60,
                        "MSAAValue": 1,
                        # As many pixels as the other games have. See `screen` below.
                        "InternalResolution": 2.0,
                        "VsyncEnabled": 1,
                        # The largest letters that it has.
                        "ImGuiScale": 3,
                    },
                    # It would connect to a server of its makers at every start.
                    "gDeveloperTools": {"Satella": 0},
                },
            },
            on_pc={"CVars": {"gSettings": {"ImGuiScale": 1}}},
        ),
    ),
    # Its letters have a fixed size. On a smaller screen they are larger.
    screen=(1280, 960),
    saves=("saves",),
    # "No O2R files found. Generate one now?" and "Generate game files from it?" Both
    # clicks are on "Yes". Where the second one goes, the first question has nothing.
    first_steps=(Step(1.5, "click 367,542"), Step(1.5, "click 414,550")),
    made="sm64.o2r",
    settles=0.5,
    menu_key="Escape",
    # A signal ends in its own crash handler, which hangs.
    quit="close",
    # Ghostship's SetTargetFps(60) interpolation loop runs at exact 60 Hz.
    refresh=60.0,
)

PERFECT_DARK = Recomp(
    key="perfect-dark",
    title="Perfect Dark",
    release=Release(
        "2026-08-13",
        # The project has no versions, and puts each new build in the place of the one
        # before. A build that tubeplay does not know is refused, until its number is here.
        _github("fgsfdsfgs/perfect_dark", "ci-dev-build", "pd-x86_64-linux.tar.gz"),
        22_213_594,
        "0f28fd59b488e0a919aae4350083059faebd462fce52df7bfdc9a4aec26f92ae",
        "pd-x86_64-linux/pd.x86_64",
    ),
    original=Original(
        "Perfect Dark (USA), revision 1",
        ("nintendo_n64",),
        frozenset({"NPDE.1"}),
        "af8788ac4d1a57260eae9c53ffe851fcf2a3319b",
    ),
    arguments=("--basedir", "{data}", "--savedir", "{data}"),
    copy="pd.ntsc-final.z64",
    files=(
        File(
            "pd.ini",
            always={
                "Video": {
                    "DefaultFullscreen": 0,
                    "DefaultWidth": 2560,
                    "DefaultHeight": 1920,
                    "VSync": 1,
                    "FramerateLimit": 0,
                    "MSAA": 1,
                },
                "Input": {"MouseEnabled": 0},
            },
        ),
    ),
    save_files=("eeprom.bin", "mpsetups.bin"),
    quit="close",
    opengl=True,
)

GOLDENEYE = Recomp(
    key="goldeneye-007",
    title="GoldenEye 007",
    release=Release(
        "0.7.0",
        _github(
            "jkdansereau/goldeneye-pc-port",
            "v0.7.0",
            "goldeneye-pc-port-0.7.0-linux-x86_64.tar.gz",
        ),
        26_918_843,
        "08f9b2739e0177b3885c28e5f02a433aa6f2cf25808fd92f6b14b901c0332436",
        "goldeneye-pc-port-0.7.0-linux-x86_64/ge007.x86_64",
    ),
    original=Original(
        "GoldenEye 007 (USA)",
        ("nintendo_n64",),
        frozenset({"NGEE.0"}),
        "abe01e4aeb033b6c0836819f549c791b26cfde83",
    ),
    environment={"GE_NOMSGBOX": "1"},
    folder="{data}",
    copy="data/ge007.ntsc-final.z64",
    files=(
        File(
            "data/ge007.ini",
            always={
                "Video": {
                    "AspectMode": 1,
                    "Fullscreen": 0,
                    "VSync": 1,
                    # 0 = uncapped (VSync only); -1 = Auto adds an internal sleep cap.
                    "FpsCap": 0,
                    "MSAA": 1,
                },
                "Window": {"Width": 2560, "Height": 1920, "X": 0, "Y": 0},
                "Input": {"MouseEnabled": 0},
                "Game": {"CheckUpdates": 0},
            },
            on_pc={"Window": {"Width": 1280, "Height": 960}},
        ),
    ),
    save_files=("data/ge007.eep",),
    menu_key="F10",
    quit="close",
    refresh=60.0,
    opengl=True,
    apart=True,
    writes=("goldeneye-pc-port-0.7.0-linux-x86_64/data", "data"),
)

DIDDY_KONG_RACING = Recomp(
    key="diddy-kong-racing",
    title="Diddy Kong Racing",
    release=Release(
        "1.0.24",
        _github("ThatGuyMcd/DKR-R", "Version1.0.24", "DKR-R-Version1.0.24-Linux-x86_64.AppImage"),
        99_711_480,
        "fc77f3d75cdab87d76e983f9bbebc70edb5e256e182bef2226a55f9d896903b1",
        "AppRun",
        appimage=".",
    ),
    original=Original(
        "Diddy Kong Racing (USA)",
        ("nintendo_n64",),
        frozenset({"NDYE.0", "NDYE.1"}),
    ),
    arguments=("--rom", "{original}", "--config", "{data}/config"),
    copy="game.z64",
    files=(
        File(
            "config/dkr-port-settings.ini",
            always={
                # "Modern" draws the pictures between those of the game, which runs at
                # 30 a second. With these it keeps the shape of the original.
                # Without the version, it takes the file for an old one and resets this.
                "settings_version": 9,
                "presentation_profile": 1,
                "modern_aspect": 0,
                "modern_resolution": 2,
                "modern_antialiasing": 0,
                "modern_refresh_rate": 2,
                "modern_refresh_target": 60,
                "window_mode": 1,
                "crt_enabled": 0,
                "settings_complete": 1,
            },
            on_pc={"window_mode": 0},
        ),
        # It asks whether it may send reports about crashes. The answer is no, until the
        # player says yes in its own settings.
        File(
            "config/crash-reports/consent.json",
            first={"schema": 1, "choice": 0, "dumps": False, "since": 0},
        ),
    ),
    # Its letters have a fixed size. On a smaller screen they are larger.
    screen=(1280, 960),
    # It refuses to save through a link.
    save_files=("config/saves",),
    menu_key="F1",
    quit="close",
    # N64ModernRuntime's VI thread and RT64 present limiter run at exact 60 Hz.
    refresh=60.0,
)

TWINE = Recomp(
    key="the-world-is-not-enough",
    title="007: The World Is Not Enough",
    release=Release(
        "0.1.96",
        _github(
            "riseio/TWIPE_00Sheven",
            "ICHGYTW_0.1.96",
            "ICHGYTW-SteamDeck-x86_64.AppImage",
        ),
        100_067_832,
        "6e4c3f12baa3cfe817bc13cb7cec39649925859b4d68f5b2fc17038f93786cef",
        "AppRun",
        appimage=".",
    ),
    original=Original(
        "007: The World Is Not Enough (USA), revision 0",
        ("nintendo_n64",),
        frozenset({"NO7E.0"}),
        "d347159808f0374a93cf44cfb6135d8f56279f7b",
    ),
    environment={
        "APP_FOLDER_PATH": "{data}",
        # Send TWINE's appended debug output to stage.log instead of growing a file in {data}.
        "TWINE_DEBUG_LOG": "/dev/stderr",
        # Otherwise it asks "Are you sure?" when it is told to end.
        "SDL_NO_SIGNAL_HANDLERS": "1",
    },
    copy="twine.n64.us.1.0.z64",
    files=(
        File(
            "graphics.json",
            always={
                "res_option": "Auto",
                "ds_option": 0,
                "ar_option": "Original",
                "hr_option": "Original",
                # The stage averages 64 pixels for four dots, which smooths the edges.
                "msaa_option": "None",
                "rr_option": "Manual",
                "rr_manual_value": 60,
                "wm_option": "Fullscreen",
                "api_option": "Vulkan",
                "hpfb_option": "Off",
                "developer_mode": False,
            },
            on_pc={"wm_option": "Windowed"},
        ),
    ),
    saves=("saves", "paks", "states"),
    quick_save=QuickSave("{data}/states/manual.twinestate", save="F5", load="F8"),
    # The first start compiles the native game module locally from the ROM.
    made="cache/local-aot/2dea216d750d62f1407b32508df06d8a53b3cacc038683c9eabda2b2928bc8cd/receipt.txt",
    thread="TWINE ",
    # Select stays hidden: it shows the game's objectives.
    settles=0.5,
    menu_key="Escape",
    # N64ModernRuntime's VI thread and RT64 present limiter run at exact 60 Hz.
    refresh=60.0,
)

UPRISING = Recomp(
    key="kid-icarus-uprising",
    title="Kid Icarus: Uprising",
    release=Release(
        "0.4.3",
        _github(
            "Angle-Brackets/UprisingRecompiled", "v0.4.3", "uprising-recompiled-linux-x64.tar.gz"
        ),
        20_466_727,
        "1c981976e5e801978043658a3a856838d3344bcd1dfcffe2bed5189fa89fa529",
        "uprising-recompiled",
    ),
    original=Original(
        "Kid Icarus: Uprising, not encrypted",
        ("nintendo_3ds",),
        frozenset({"0004000000030100", "0004000000030200", "0004000000030000"}),
    ),
    arguments=("--rom", "{original}", "--data", "{data}"),
    folder="{data}",
    files=(
        File(
            "settings.toml",
            always={
                "top_shape": '"classic4x3"',
                # Otherwise it goes back to a wide picture, once.
                "widescreen_default_migrated": "true",
                "vsync": "true",
                "pause_unfocused": "false",
                "discord_presence": "false",
                "scale": 6,
            },
            # Of the size that the 3DS has. With 6, the window is larger than some screens.
            on_pc={"scale": 3},
        ),
    ),
    saves=("user", "states"),
    # Nobody has tried it yet.
    quick_save=QuickSave("{data}/states/{code}/1.state", save="F5", load="F8"),
    menu_key="Escape",
    quit="close",
    # Zakuro's default fps_limit = "fps60" runs at exact 60 Hz.
    refresh=60.0,
)

# The boards of these arcade games have one clock, and it is not a TV's.
_ARCADE_REFRESH = 57.524


def _cab603(key: str, title: str, game: str, chip: str, sets: tuple[str, ...]) -> Recomp:
    """Return one of the two Sega Model 3 games that Cab603, an emulator, plays."""
    return Recomp(
        key=key,
        title=title,
        family="cab603",
        release=Release(
            "0.3.1",
            _github("robotdevl1/Cab603", "v0.3.1", "Cab603-linux-x64.tar.gz"),
            3_846_987,
            "d23b057753cce82659c55e206bfd54a4ea92f08e0241d53f251eb38b11e99871",
            "Cab603/cab603",
        ),
        original=Original(f"MAME's {sets[0]}.zip", ("sega_model3",), frozenset({chip})),
        arguments=("--game", game, "--no-menu", "--4:3"),
        pc_arguments=("--4:3",),
        folder="{data}",
        files=(
            File(
                "save/settings.ini",
                always={"game": game, "fullscreen": 1, "widescreen": 0},
                on_pc={"fullscreen": 0},
            ),
        ),
        saves=("save",),
        # The first start converts the set, and then stops at its own title and menu.
        made=f"data/{game}/logo.version",
        then=(Step(3.0, "key Return"), Step(2.0, "key Return")),
        settles=1.0,
        menu_key="Return",
        hidden=("guide",),
        refresh=_ARCADE_REFRESH,
        sets=sets,
    )


CAB603 = (
    _cab603("scud-race-plus", "Scud Race Plus", "scudplus", "a94ec57e", ("scud", "scudplus")),
    _cab603("daytona-usa-2", "Daytona USA 2: Power Edition", "dayto2pe", "004ad6ad", ("dayto2pe",)),
)

# The Sega Model 2 games that reModel plays, by the name of MAME's set: the title, and the
# CRC-32 of a chip of the program that reModel wants.
_MODEL_2 = {
    "bel": ("Behind Enemy Lines", "4abc6b59"),
    "daytona": ("Daytona USA", "48b94318"),
    "desert": ("Desert Tank", "d036dff0"),
    "doa": ("Dead or Alive", "8a10a944"),
    "dynabb97": ("Dynamite Baseball '97", "d99ed1b2"),
    "dynamcop": ("Dynamite Cop", "b8fc8ff7"),
    "fvipers": ("Fighting Vipers", "7334de7d"),
    "gunblade": ("Gunblade NY", "f63f1ad2"),
    "hotd": ("The House of the Dead", "03da5623"),
    "indy500": ("Indianapolis 500", "3cdcac0f"),
    "lastbrnx": ("Last Bronx", "c0aebab2"),
    "manxtt": ("Manx TT Superbike", "4f435990"),
    "motoraid": ("Motor Raid", "f040c108"),
    "overrev": ("Over Rev", "74beb8d7"),
    "pltkids": ("Pilot Kids", "bdde5b41"),
    "rchase2": ("Rail Chase 2", "bfca0314"),
    "schamp": ("Sonic Championship", "b942ef21"),
    "segawski": ("Sega Water Ski", "89c9cb0d"),
    "sgt24h": ("Super GT 24h", "593952fd"),
    "skisuprg": ("Sega Ski Super G", "1df948a7"),
    "skytargt": ("Sky Target", "fde9c00a"),
    "srallyc": ("Sega Rally Championship", "3d6808aa"),
    "stcc": ("Sega Touring Car Championship", "9d6a1965"),
    "topskatr": ("Top Skater", "b80633b9"),
    "vcop": ("Virtua Cop", "a5647c59"),
    "vcop2": ("Virtua Cop 2", "1858988b"),
    "vf2": ("Virtua Fighter 2", "78ed2d41"),
    "von": ("Cyber Troopers Virtual-On", "6499cc59"),
    "vstriker": ("Virtua Striker", "afc69b54"),
    "waverunr": ("Wave Runner", "5df58604"),
    "zerogun": ("Zero Gunner", "10125381"),
}


def _remodel(game: str, title: str, chip: str) -> Recomp:
    return Recomp(
        key=f"model2-{game}",
        title=title,
        family="remodel",
        release=Release(
            "0.24.0",
            _github(
                "asdfgasfhsn/reModel", "v0.24.0", "remodel-0.24.0-x86_64-unknown-linux-gnu.tar.gz"
            ),
            21_944_644,
            "298a528ebb3b8e5e4a3b089abdc4674a23db2e1be7f2d56273f3e7605b967af7",
            "remodel-0.24.0-x86_64-unknown-linux-gnu/remodel-play",
        ),
        original=Original(f"MAME's {game}.zip", ("sega_model2",), frozenset({chip})),
        arguments=(
            *("--rom", "{folder}", "--game", game, "--no-splash"),
            *("--aspect", "4:3", "--bezel", "off", "--shader", "off"),
        ),
        environment={"RECOMPLAUNCHER_DATA": "{data}"},
        folder="{data}",
        files=(
            File("play-settings.txt", always={"fullscreen": "true"}, on_pc={"fullscreen": "false"}),
        ),
        saves=(game,),
        quick_save=QuickSave(f"{{data}}/{game}/saves/quick.save", save="F5", load="F9"),
        screen=(1280, 960),  # Its text has a fixed size, and is larger here.
        menu_key="Escape",
        hidden=("guide",),
        refresh=_ARCADE_REFRESH,
    )


REMODEL = tuple(_remodel(game, title, chip) for game, (title, chip) in _MODEL_2.items())

# Namco System 22 dot clock: 25.6 MHz / 814 / 525 = 59.90406 Hz.
_NAMCO_S22_REFRESH = 59.904060

RAVE_RACER = Recomp(
    key="rave-racer",
    title="Rave Racer",
    release=Release(
        "0.12.1",
        _github("spacestate1/namco22-decompile", "0.12.1", "RaveRacer-x86_64.AppImage"),
        3_459_576,
        "6c5a5c063ed3157022489e48bd54dfa0144515278ae68ed0423dd2d4c671f801",
        "usr/lib/namco-2x-systems/rr",
        appimage=".",
    ),
    original=Original(
        "MAME's raverace.zip (and namcoc74.zip if split)",
        ("namco_s22",),
        frozenset({"3017cd1e"}),
    ),
    # Disable rr's automatic input-change recording (rr_last.rec) during normal play.
    arguments=("extracted", "--window", "--fullscreen", "--record", "/dev/null"),
    pc_arguments=("extracted", "--window", "--record", "/dev/null"),
    # Xvfb reports 0 Hz, so eng_vsync would fall back to its own 59.906 Hz software
    # timer instead of letting the stage's Vulkan present pace to the TV's 59.904 Hz.
    # Disable the 4096x4096 texture atlas under Zink (>100 dirty-rect glTexSubImage2D
    # uploads trigger 30-45 ms copy-box stalls), disable per-bake texture orphaning,
    # and turn off Zink's EXT_shader_object / async pipeline compile + Mesa glthread
    # to prevent heap corruption / SIGSEGV inside Mesa Zink + libnvidia-glcore.
    environment={
        "RR_VSYNC": "1",
        "PROPCYCL_TEXATLAS": "0",
        "PROPCYCL_TEXORPHAN": "0",
        "ZINK_DEBUG": "noshobj,nobgc",
        "mesa_glthread": "false",
    },
    folder="{data}",
    files=(
        File(
            "rr_controls.cfg",
            always={
                "window_mode": 1,
                "fullscreen": 1,
                "widescreen": 0,
                "aspect": "4:3",
                "resolution": "native",
                "scaling": "smooth",
                "frame_rate": 60,
            },
            first={
                # Default pad_deadzone=8000 (24%) leaves a quarter of the stick dead and
                # steer_return=160 lags centering by 9 frames (150 ms) after stick release.
                "pad_deadzone": 4000,
                "stick_steering": 1,
                "steer_return": 480,
                # The arcade draws 5 pieces of track ahead, and this 24 more.
                "draw_distance": "maximum",
            },
            on_pc={"window_mode": 0, "fullscreen": 0},
        ),
    ),
    save_files=("rr_eeprom.nv",),
    menu_key="Escape",
    # Arcade Rave Racer has no Start button; Start and R3 open the port's own menu.
    # Hide them so Select+Start opens only tubeplay's menu, while keeping Select as coin.
    hidden=("guide", "start", "rightstick"),
    refresh=_NAMCO_S22_REFRESH,
    sets=("raverace", "namcoc74"),
    opengl=True,
)

# Pinned commit of AM2R-Community-Developers/AM2R-Autopatcher-Linux (v1.5.5).
_AM2R_COMMIT = "fce0308d81b07e8064d7894da12456450d22549a"
# Exact SHA-256 digests from AM2R-Autopatcher-Linux/patcher.sh for AM2R_11.zip.
_AM2R_11_HASHES = {
    "AM2R.exe": "fe6e75f402235e126eb75a16d2a918dc2aef1b1e3f41e5c36d198d277bc94267",
    "data.win": "36e4a251d7b687f2d742a8e911cb1e1185aea99e36529fcf32cd18d445a355e3",
    "D3DX9_43.dll": "0b28546be22c71834501f7d7185ede5d79742457331c7ee09efc14490dd64f5f",
}
_MAX_AM2R_UNPACKED = 256 * 1024 * 1024
_LD_LINUX_32 = Path("/lib/ld-linux.so.2")

_AM2R_GPTK = """up = up
down = down
left = left
right = right
left_analog_up = up
left_analog_down = down
left_analog_left = left
left_analog_right = right
a = z
x = x
b = a
y = s
l1 = leftshift
l2 = c
r1 = space
r2 = leftctrl
start = enter
"""

_AM2R_RUN_SH = """#!/bin/bash
dir="$(cd "$(dirname "$0")" && pwd)"
if [ -n "${TUBEPLAY_REPO:-}" ]; then
  export PYTHONPATH="${TUBEPLAY_REPO}${PYTHONPATH:+:$PYTHONPATH}"
  /usr/bin/python3 -m tubeplay.input.gptokeyb -c "$dir/am2r.gptk" &
  gpt_pid=$!
  trap 'kill "$gpt_pid" 2>/dev/null || true' EXIT
fi
"$dir/runner"
"""

AM2R = Recomp(
    key="am2r",
    title="AM2R",
    release=Release(
        "1.5.5",
        (
            "https://github.com/AM2R-Community-Developers/AM2R-Autopatcher-Linux/"
            f"archive/{_AM2R_COMMIT}.zip"
        ),
        353_281_518,
        "90c8a7be9e9734bf6d9e1f95882b5a096ca611c88a133f8161bff28a6e2ddb85",
        f"AM2R-Autopatcher-Linux-{_AM2R_COMMIT}/data/AM2R.xdelta",
    ),
    original=Original(
        "AM2R v1.1 (Windows AM2R_11.zip)",
        ("pc",),
        frozenset({_AM2R_11_HASHES["data.win"]}),
    ),
    environment={
        "HOME": "{data}",
        "LD_LIBRARY_PATH": f"{paths.NATIVE / 'lib32'}:{{data}}/lib32",
        "TUBEPLAY_REPO": str(paths.PROJECT),
        "TUBEPLAY_CONFIG_HOME": str(paths.CONFIG.parent.resolve()),
        "mesa_glthread": "false",
    },
    folder="{data}",
    files=(
        File(
            ".config/AM2R/config.ini",
            always={
                "Screen": {
                    "Widescreen": '"0.000000"',
                    "Fullscreen": '"1.000000"',
                    "VSync": '"1.000000"',
                    "Scale": '"0.000000"',
                },
                # GameMaker 1.4's Linux /dev/input/js reader breaks on modern Bluetooth/USB
                # controllers; disable it and drive AM2R's keyboard bindings via
                # tubeplay/input/gptokeyb.py.
                "Control": {
                    "EnableXBJoypad": '"0.000000"',
                    "EnableJoystick": '"0.000000"',
                    "KeyboardButtonUp": '"38.000000"',
                    "KeyboardButtonDown": '"40.000000"',
                    "KeyboardButtonLeft": '"37.000000"',
                    "KeyboardButtonRight": '"39.000000"',
                    "KeyboardButtonA": '"90.000000"',
                    "KeyboardButtonB": '"88.000000"',
                    "KeyboardButtonX": '"17.000000"',
                    "KeyboardButtonL": '"16.000000"',
                    "KeyboardButtonL2": '"67.000000"',
                    "KeyboardButtonR": '"65.000000"',
                    "KeyboardButtonR2": '"32.000000"',
                    "KeyboardButtonSelect": '"83.000000"',
                    "KeyboardButtonStart": '"13.000000"',
                    "KeyboardButtonMenuOK": '"90.000000"',
                    "KeyboardButtonMenuCancel": '"65.000000"',
                    "KeyboardButtonExit": '"27.000000"',
                    "EnableExitButton": '"0.000000"',
                },
            },
            first={
                "Control": {
                    "AimStyle": '"1.000000"',
                    "MissileStyle": '"1.000000"',
                    "MorphStyle": '"1.000000"',
                    "SpiderballStyle": '"0.000000"',
                    "AnalogWalk": '"1.000000"',
                    "AutoClimb": '"1.000000"',
                    "AutoMorph": '"1.000000"',
                },
                "Sound": {
                    "SoundEffects": '"1.000000"',
                    "MusicVolume": '"70.000000"',
                    "SoundVolume": '"70.000000"',
                },
                "Screen": {
                    "Language": '"0.000000"',
                    "ShowHUD": '"1.000000"',
                    "ShowHUDMap": '"1.000000"',
                    "ShowHUDCounter": '"1.000000"',
                    "ShowHints": '"1.000000"',
                    "ShowMedalMessage": '"1.000000"',
                    "ShowLogMessage": '"1.000000"',
                    "LowEnergyNotificationStyle": '"0.000000"',
                    "SensitivityMode": '"0.000000"',
                },
                "Extras": {
                    "Controller": '"0.000000"',
                    "EarlyBaby": '"0.000000"',
                    "LowHealthWarning": '"1.000000"',
                    "FusionSuitMSR": '"1.000000"',
                    "ExtremeLabMonsters": '"0.000000"',
                    "DisplayIGT": '"0.000000"',
                    "MapItemsCollected": '"0.000000"',
                },
                "GameplayMenu": {
                    "InsanityMode": '"0.000000"',
                },
            },
        ),
    ),
    save_files=(".config/AM2R",),
    quit="term",
    # GameMaker 1.4 room_speed runs at exact 60 Hz.
    refresh=60.0,
    opengl=True,
    capture="x11",
    overscan=90,
    screen=(320, 240),
)

RECOMPS: tuple[Recomp, ...] = (
    *(
        BANJO,
        DIDDY_KONG_RACING,
        GOLDENEYE,
        PERFECT_DARK,
        GHOSTSHIP,
        TWINE,
        DUSKLIGHT,
        UPRISING,
        AM2R,
        RAVE_RACER,
    ),
    *CAB603,
    *REMODEL,
)
BY_KEY = {recomp.key: recomp for recomp in RECOMPS}


# --- The original game --------------------------------------------------------


def originals(root: Path) -> dict[str, Found]:
    """Return the player's originals in a Library, by the recomp's key."""
    return copies.find(root, {recomp.key: recomp.original for recomp in RECOMPS})


def advice(root: Path, recomp: Recomp) -> str:
    """Return what the player can do about a missing original."""
    return copies.advice(root, recomp.original)


def outlook(root: Path, recomp: Recomp, found: Mapping[str, Found]) -> str:
    """Return whether a recomp can run, or what is missing, for the PC app."""
    if recomp.key not in found:
        return advice(root, recomp)
    if installed(recomp):
        return "Ready"
    return f"Ready. The first start downloads {recomp.release.size / 1_000_000:.0f} MB"


# --- The release --------------------------------------------------------------

# GitHub sends downloads on to servers of its own under these names.
_EXACT_SERVERS = ("github.com", "codeload.github.com")
_SUFFIX_SERVERS = (".githubusercontent.com",)
_PIECE = 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
_MARK = "tubeplay.json"


def _allowed(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (host in _EXACT_SERVERS or host.endswith(_SUFFIX_SERVERS))


class _KnownServers(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that leaves HTTPS or GitHub."""

    def redirect_request(self, *arguments: object) -> urllib.request.Request | None:
        if not _allowed(str(arguments[-1])):
            raise RecompError("the download server sent us elsewhere")
        return super().redirect_request(*arguments)  # type: ignore[arg-type]


def download_github(
    url: str,
    target: Path,
    say: Say,
    *,
    max_bytes: int,
    expected_size: int = 0,
    sha256: str = "",
    md5: str = "",
) -> tuple[int, str, str]:
    """Download a file from GitHub over HTTPS, enforcing size and optional checksums."""
    if not _allowed(url):
        raise RecompError("downloads are only allowed from GitHub")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})  # noqa: S310
    sha_hash, md5_hash, size = hashlib.sha256(), hashlib.md5(usedforsecurity=False), 0
    try:
        opener = urllib.request.build_opener(_KnownServers)
        with opener.open(request, timeout=30) as response, target.open("wb") as file:
            total = expected_size or int(response.headers.get("Content-Length") or 0)
            while piece := response.read(_PIECE):
                size += len(piece)
                if size > max_bytes or (expected_size and size > expected_size):
                    raise RecompError("the download is larger than it should be")
                sha_hash.update(piece)
                md5_hash.update(piece)
                file.write(piece)
                if total > 0:
                    say(f"Downloading... {min(100, 100 * size // total)}%")
    except urllib.error.URLError as error:
        raise RecompError("no connection to GitHub") from error
    got_sha, got_md5 = sha_hash.hexdigest(), md5_hash.hexdigest()
    if (
        (expected_size and size != expected_size)
        or (sha256 and got_sha != sha256)
        or (md5 and got_md5 != md5)
    ):
        raise RecompError("the download is not the file that tubeplay knows")
    return size, got_sha, got_md5


def _fetch(release: Release, target: Path, say: Say) -> None:
    """Download a release, and compare it with what the adapter says."""
    download_github(
        release.url,
        target,
        say,
        max_bytes=release.size,
        expected_size=release.size,
        sha256=release.sha256,
    )


def extract_zip(archive: Path, dest: Path, max_bytes: int, *, preserve_mode: bool = False) -> None:
    """Extract a zip safely into `dest`, streaming with a strict cumulative byte limit."""
    dest_resolved = dest.resolve()
    total = 0
    try:
        with zipfile.ZipFile(archive) as zf:
            entries = zf.infolist()
            for info in entries:
                part = PurePosixPath(info.filename)
                if part.is_absolute() or ".." in part.parts:
                    raise RecompError(f"unsafe path in archive: {info.filename}")
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise RecompError(f"unsafe symlink in archive: {info.filename}")
                target = (dest_resolved / info.filename).resolve()
                if target != dest_resolved and not target.is_relative_to(dest_resolved):
                    raise RecompError(f"unsafe path in archive: {info.filename}")
                if not info.is_dir() and info.compress_type not in (
                    zipfile.ZIP_STORED,
                    zipfile.ZIP_DEFLATED,
                ):
                    raise RecompError(f"unsupported compression in archive: {info.filename}")
            for info in entries:
                target = (dest_resolved / info.filename).resolve()
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as dst:
                    while chunk := src.read(_PIECE):
                        total += len(chunk)
                        if total > max_bytes:
                            raise RecompError("the archive is too large")
                        dst.write(chunk)
                if preserve_mode and (perm := (info.external_attr >> 16) & 0o777):
                    target.chmod(perm)
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, OSError) as error:
        raise RecompError(f"the archive cannot be unpacked: {error}") from error


def _unpack(archive: Path, folder: Path) -> None:
    """Unpack a release whose checksum was right."""
    name = PurePosixPath(archive.name)
    try:
        if name.suffix == ".zip":
            with zipfile.ZipFile(archive) as file:
                if sum(entry.file_size for entry in file.infolist()) > MAX_UNPACKED:
                    raise RecompError("the release is too large")
                file.extractall(folder)  # noqa: S202 - the checksum was right
        else:
            with tarfile.open(archive) as file:
                file.extractall(folder, filter="data")
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as error:
        raise RecompError("the release cannot be unpacked") from error


def _unpack_appimage(image: Path, folder: Path) -> None:
    """Let an AppImage unpack itself. Running it as it is would need a mount."""
    image.chmod(0o755)
    try:
        subprocess.run(
            [image.resolve(), "--appimage-extract"],
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RecompError("the release cannot be unpacked") from error


def program_folder(recomp: Recomp) -> Path:
    return paths.RECOMPS / (recomp.family or recomp.key) / "program" / recomp.release.version


def data_folder(recomp: Recomp) -> Path:
    return paths.RECOMPS / recomp.key / "data"


def installed(recomp: Recomp) -> bool:
    return (program_folder(recomp) / _MARK).is_file()


def _sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def install(recomp: Recomp, say: Say) -> None:
    """Download a recomp and unpack it. Nothing half-done stays where it is looked for."""
    release, target = recomp.release, program_folder(recomp)
    work = target.with_name("new")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    try:
        archive = work / PurePosixPath(urllib.parse.urlsplit(release.url).path).name
        _fetch(release, archive, say)
        say("Unpacking...")
        folder = work / "release"
        folder.mkdir()
        image = archive
        if archive.name == release.program:  # The release is only the program.
            archive.rename(folder / archive.name)
        elif release.appimage != ".":
            _unpack(archive, folder)
            image = folder / release.appimage
        if release.appimage:
            _unpack_appimage(image, work)
            shutil.rmtree(folder)
            (work / "squashfs-root").rename(folder)
        program = folder / release.program
        if not program.is_file():
            raise RecompError("the release does not contain the game")
        program.chmod(0o755)
        (folder / _MARK).write_text(json.dumps({"program": _sha256(program)}))
        shutil.rmtree(target, ignore_errors=True)
        folder.rename(target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    # The versions before this one. The player's data is not in there.
    for old in target.parent.iterdir():
        if old != target:
            shutil.rmtree(old, ignore_errors=True)


def verify(recomp: Recomp) -> Path:
    """Return the program after comparing it with what was installed."""
    folder = program_folder(recomp)
    program = folder / recomp.release.program
    try:
        known = json.loads((folder / _MARK).read_text())["program"]
        if _sha256(program) == known:
            return program
    except OSError, ValueError, KeyError, TypeError:
        pass
    raise RecompError(f"{recomp.title} has changed since it was installed")


# --- Getting it ready ---------------------------------------------------------


@dataclass(frozen=True)
class Place:
    """Where everything of a recomp is, for one start."""

    program: Path
    data: Path
    original: Path

    def fill(self, text: str, recomp: Recomp) -> str:
        """Put the folders into one of an adapter's texts."""
        return text.format(
            data=self.data,
            original=self.original,
            folder=self.original.parent,
            code=copies.card_code(Found(self.original)),
            program=program_folder(recomp),
        )


def _merged(old: object, new: Settings, *, replace: bool) -> dict[str, Any]:
    """Return settings with new values in them, at any depth."""
    result: dict[str, Any] = dict(old) if isinstance(old, dict) else {}
    for key, value in new.items():
        if isinstance(value, Mapping):
            result[key] = _merged(result.get(key), value, replace=replace)
        elif replace or key not in result:
            result[key] = value
    return result


def _in_json(text: str, file: File) -> str:
    try:
        old = json.loads(text)
    except ValueError:
        old = {}
    new = _merged(_merged(old, file.first, replace=False), file.always, replace=True)
    return text if new == old else json.dumps(new, indent=2) + "\n"


def _in_lines(text: str, file: File) -> str:
    """Change settings of the kind `Key=Value`. Every other line stays as it is."""
    # By section and key: the line's value, and whether it replaces the player's.
    wanted: dict[tuple[str, str], tuple[str, bool]] = {}
    for settings, forced in ((file.first, False), (file.always, True)):
        for name, value in settings.items():
            inside = isinstance(value, Mapping)
            for key, setting in value.items() if inside else ((name, value),):
                wanted[name if inside else "", key] = str(setting), forced
    # Each section with its lines. What comes before the first one has no name.
    groups: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        if line.startswith("[") and "]" in line:
            groups.append((line[1 : line.index("]")], [line]))
            continue
        name, lines = groups[-1]
        key, equals, _ = line.partition("=")
        new = wanted.pop((name, key.strip()), None) if equals else None
        if new is not None and new[1]:
            line = f"{key}={' ' if key.endswith(' ') else ''}{new[0]}"
        lines.append(line)
    for (name, key), (said, _) in wanted.items():
        lines = next((lines for known, lines in groups if known == name), [])
        if not lines and name:
            lines.append(f"[{name}]")
            groups.append((name, lines))
        elif not lines:
            lines = groups[0][1]
        end = len(lines)
        while end and not lines[end - 1].strip():
            end -= 1  # Before the empty lines that separate it from the next section.
        lines.insert(end, f"{key}={said}")
    return "\n".join(line for _, lines in groups for line in lines) + "\n"


def write_settings(recomp: Recomp, data: Path, *, on_pc: bool = False) -> None:
    """Bring a game's settings into shape. The player's own choices stay."""
    for file in recomp.files:
        if on_pc:
            file = replace(file, always=_merged(file.always, file.on_pc, replace=True))
        path = data / file.name
        try:
            old = path.read_text(errors="replace")
        except OSError:
            old = ""
        new = _in_json(old, file) if path.suffix == ".json" else _in_lines(old, file)
        if new != old:
            path.parent.mkdir(parents=True, exist_ok=True)
            paths.write_atomic(path, new)


def _copy_cartridge(recomp: Recomp, found: Found, target: Path) -> None:
    """Put the game where the recomp looks for it, in the console's byte order."""
    if target.is_file():
        return  # It was checked when it was written.
    try:
        if found.member:
            unpacked = target.with_name("original.new")
            archives.unpack(found.path, found.member, unpacked)
            data = unpacked.read_bytes()
            unpacked.unlink()
        else:
            data = found.path.read_bytes()
    except archives.ArchiveError as error:
        raise RecompError(f"{found.path.name} cannot be unpacked: {error}") from error
    data = big_endian(data)
    if recomp.original.sha1 and hashlib.sha1(data).hexdigest() != recomp.original.sha1:  # noqa: S324
        raise RecompError(
            f"{found.path.name} is damaged or changed.\n\nIt needs {recomp.original.name}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".new")
    partial.write_bytes(data)
    partial.replace(target)


def _link_sets(recomp: Recomp, data: Path, folder: Path) -> None:
    """Give an arcade game its own sets, and no others: it offers a choice of all it finds."""
    for name in recomp.sets:
        link, there = data / "roms" / f"{name}.zip", folder / f"{name}.zip"
        link.parent.mkdir(exist_ok=True)
        link.unlink(missing_ok=True)
        if there.is_file():
            link.symlink_to(there)


def _link_saves(recomp: Recomp, data: Path, saves: Path) -> None:
    """Keep the player's progress in the Library, and let the game find it in its folder."""
    for name in recomp.saves:
        kept, link = saves / name, data / name
        if link.is_symlink():
            if link.readlink() == kept:
                kept.mkdir(parents=True, exist_ok=True)
                continue
            link.unlink()  # The Library has moved.
        kept.parent.mkdir(parents=True, exist_ok=True)
        if link.is_dir():
            if kept.exists():
                # Never replace one save with another.
                link.rename(link.with_name(f"{link.name}.before"))
            else:
                shutil.copytree(link, kept)
                shutil.rmtree(link)
        kept.mkdir(exist_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(kept)


def share_files(recomp: Recomp, saves: Path) -> None:
    """Bring the saves that are copied together, in the Library and in the game's folder.

    Of each file the newer one wins. The Library keeps the older one beside it, once.
    """
    for name in recomp.save_files:
        here, there = data_folder(recomp) / name, saves / PurePosixPath(name).name
        for inner in sorted(_files_in(here) | _files_in(there)):
            _share_file(here / inner, there / inner)


def _files_in(path: Path) -> set[Path]:
    """Return the files in a folder, as seen from there. A file counts as its own folder."""
    if path.is_file():
        return {Path()}
    found = (file for file in path.rglob("*") if file.is_file())
    # Copies of tubeplay's own, and the marks of a game that runs.
    others = (".before", ".new", ".lock")
    return {file.relative_to(path) for file in found if file.suffix not in others}


def _share_file(here: Path, there: Path) -> None:
    times = [path.stat().st_mtime_ns if path.is_file() else 0 for path in (here, there)]
    if times[0] == times[1]:
        return
    new, old = (here, there) if times[0] > times[1] else (there, here)
    old.parent.mkdir(parents=True, exist_ok=True)
    if old.is_file():
        shutil.copy2(old, there.with_name(there.name + ".before"))
    partial = old.with_name(old.name + ".new")
    shutil.copy2(new, partial)
    partial.replace(old)


def _require_xdelta3() -> str:
    """Return the system xdelta3 binary, or raise with install instructions."""
    system = shutil.which("xdelta3")
    if system is None:
        raise RecompError(
            "AM2R needs xdelta3 to patch the game (on Ubuntu/Debian: sudo apt install xdelta3)"
        )
    return system


def _am2r_hashes(data: Path) -> dict[str, str]:
    """Return SHA-256 digests and symlink targets for AM2R's built runner and lib32."""
    found: dict[str, str] = {}
    runner = data / "runner"
    if runner.is_file() and not runner.is_symlink():
        found["runner"] = _sha256(runner)
    lib32 = data / "lib32"
    if lib32.is_dir() and not lib32.is_symlink():
        for entry in sorted(lib32.rglob("*")):
            rel = f"lib32/{entry.relative_to(lib32).as_posix()}"
            if entry.is_symlink():
                found[rel] = f"-> {entry.readlink()}"
            elif entry.is_file():
                found[rel] = _sha256(entry)
    return found


def _build_am2r(patcher_data: Path, source_zip: Path, data: Path, version: str, say: Say) -> Path:
    """Patch AM2R_11.zip into the native Linux 1.5.5 runner inside `data`."""
    runner = data / "runner"
    mark = data / "tubeplay-version"
    if mark.is_file():
        try:
            stored = json.loads(mark.read_text())
        except OSError, ValueError:
            stored = None
        if (
            isinstance(stored, dict)
            and stored.get("version") == version
            and isinstance(stored.get("files"), dict)
        ):
            if _am2r_hashes(data) != stored["files"]:
                raise RecompError("AM2R has changed since it was installed")
            if (data / "assets" / "game.unx").is_file():
                return runner

    xdelta = _require_xdelta3()
    say("Patching AM2R to 1.5.5...")
    with tempfile.TemporaryDirectory(prefix="tubeplay-am2r-") as tmp:
        work = Path(tmp)
        orig_dir = work / "orig"
        orig_dir.mkdir()
        extract_zip(source_zip, orig_dir, _MAX_AM2R_UNPACKED)
        # Check the unpacked files, because these are the bytes that get patched: two
        # entries of a zip can unpack to the same file.
        for name, expected in _AM2R_11_HASHES.items():
            unpacked = orig_dir / name
            if not unpacked.is_file():
                raise RecompError(f"{source_zip.name} is missing {name}")
            if _sha256(unpacked) != expected:
                raise RecompError(f"{source_zip.name} has an unexpected {name} (need AM2R v1.1)")

        built = work / "built"
        assets = built / "assets"
        assets.mkdir(parents=True)

        def lower_names() -> None:
            for path in sorted(assets.rglob("*")):
                if path.is_file() and path.name != path.name.lower():
                    path.rename(path.with_name(path.name.lower()))

        # In this order: the zip's other files, which nothing checks, then the
        # patcher's files, then the patched game. So no file of the zip can take
        # the place of one that was checked or built, whatever its name.
        for item in orig_dir.iterdir():
            if item.name in ("AM2R.exe", "data.win", "D3DX9_43.dll", "lang"):
                continue
            if item.is_file():
                shutil.copy2(item, assets / item.name)
            elif item.is_dir():
                shutil.copytree(item, assets / item.name, dirs_exist_ok=True)
        lower_names()
        shutil.copytree(patcher_data / "files_to_copy", assets, dirs_exist_ok=True)
        hq_music = patcher_data / "HDR_HQ_in-game_music"
        if hq_music.is_dir():
            for ogg in hq_music.iterdir():
                if ogg.is_file() and ogg.suffix.lower() == ".ogg":
                    shutil.copy2(ogg, assets / ogg.name)
        lower_names()
        for src, patch, dst in (
            (orig_dir / "AM2R.exe", patcher_data / "AM2R.xdelta", built / "runner"),
            (orig_dir / "data.win", patcher_data / "game.xdelta", assets / "game.unx"),
        ):
            try:
                subprocess.run(
                    [str(xdelta), "-dfs", str(src), str(patch), str(dst)],
                    check=True,
                    capture_output=True,
                )
            except (OSError, subprocess.SubprocessError) as error:
                raise RecompError(f"xdelta3 failed while patching AM2R: {error}") from error
        (built / "runner").chmod(0o755)

        for name, src_dir in (
            ("assets", assets),
            ("lib32", patcher_data / "AM2R.AppDir" / "usr" / "lib32"),
        ):
            if src_dir.is_dir():
                staged = data / f"{name}.new"
                shutil.rmtree(staged, ignore_errors=True)
                shutil.copytree(src_dir, staged, symlinks=True)
                shutil.rmtree(data / name, ignore_errors=True)
                staged.replace(data / name)
        runner_new = data / "runner.new"
        shutil.copy2(built / "runner", runner_new)
        runner_new.chmod(0o755)
        runner_new.replace(runner)
        paths.write_atomic(mark, json.dumps({"version": version, "files": _am2r_hashes(data)}))
    return runner


_RAVE_RACER_EEPROM_SIZE = 8192
# Zero-points matching namco22-decompile's handle_driving_io offsets
# (steer_add=32 -> 0x0820, gas_add=992 -> 0x03E0, brake_add=3008 -> 0x0BC0).
_RAVE_RACER_CAL_ZERO = struct.pack(">HHH", 0x0820, 0x03E0, 0x0BC0)


def _calibrate_rave_racer_eeprom(data: Path, original: Path) -> None:
    """Align Rave Racer's EEPROM wheel/pedal zero-points with namco22-decompile's I/O offsets.

    Older MAME sets (such as raveracw) carry an rv1eeprm.9e dumped from a different cabinet
    whose calibration block at 0x200 expects different resting ADC values, making the car pull
    off-center and hold the brake at rest.
    """
    nv = data / "rr_eeprom.nv"
    raw: bytes | None = None
    if nv.is_file() and nv.stat().st_size == _RAVE_RACER_EEPROM_SIZE:
        raw = nv.read_bytes()
    elif original.is_file():
        try:
            with zipfile.ZipFile(original) as zf:
                for info in zf.infolist():
                    if "/" not in info.filename and info.filename.lower() == "rv1eeprm.9e":
                        if info.file_size == _RAVE_RACER_EEPROM_SIZE:
                            raw = zf.read(info)
                        break
        except OSError, zipfile.BadZipFile, zlib.error:
            return
    if raw is None or len(raw) != _RAVE_RACER_EEPROM_SIZE:
        return
    blk = bytearray(raw[0x200:0x220])
    if blk[0x1A:0x1E] != b"V154":
        return
    if struct.unpack_from(">H", blk, 30)[0] != (~sum(blk[:30]) & 0xFFFF):
        return
    if blk[:6] == _RAVE_RACER_CAL_ZERO:
        return
    blk[:6] = _RAVE_RACER_CAL_ZERO
    struct.pack_into(">H", blk, 30, ~sum(blk[:30]) & 0xFFFF)
    patched = bytearray(raw)
    patched[0x200:0x220] = blk
    patched[0x220:0x240] = blk
    partial = nv.with_name(nv.name + ".new")
    partial.write_bytes(patched)
    partial.replace(nv)


def prepare(recomp: Recomp, found: Found, saves: Path, say: Say, *, on_pc: bool = False) -> Place:
    """Get a recomp ready to start. Raises RecompError, or OSError for the disk."""
    if recomp.key == "am2r":
        if not _LD_LINUX_32.exists():
            raise RecompError(
                "AM2R needs 32-bit Linux support (on Ubuntu/Debian: "
                "sudo dpkg --add-architecture i386 && "
                "sudo apt install libgl1:i386 libgl1-mesa-dri:i386 libopenal1:i386)"
            )
        if not installed(recomp):
            _require_xdelta3()
    if not installed(recomp):
        say(f"Downloading {recomp.title}...")
        install(recomp, say)
    program = verify(recomp)
    data = data_folder(recomp)
    data.mkdir(parents=True, exist_ok=True)
    if recomp.key == "am2r":
        _build_am2r(program.parent, found.path, data, recomp.release.version, say)
        paths.write_atomic(data / "am2r.gptk", _AM2R_GPTK)
        launcher = data / "run.sh"
        paths.write_atomic(launcher, _AM2R_RUN_SH)
        launcher.chmod(0o755)
        program = launcher
    original = found.path
    if recomp.copy:
        original = data / recomp.copy
        _copy_cartridge(recomp, found, original)
    _link_sets(recomp, data, found.path.parent)
    _link_saves(recomp, data, saves)
    share_files(recomp, saves)
    if recomp.key == "rave-racer":
        _calibrate_rave_racer_eeprom(data, original)
    write_settings(recomp, data, on_pc=on_pc)
    if recomp.writes is not None:
        link, target = program_folder(recomp) / recomp.writes[0], data / recomp.writes[1]
        if link.is_dir() and not link.is_symlink():
            shutil.rmtree(link)
        link.unlink(missing_ok=True)
        link.symlink_to(target)
    if recomp.made:
        # Files that another version made from the original may not fit this one.
        mark = data / "tubeplay-version"
        if not mark.is_file() or mark.read_text() != recomp.release.version:
            (data / recomp.made).unlink(missing_ok=True)
            mark.write_text(recomp.release.version)
    return Place(program, data, original)


def first_start(recomp: Recomp, data: Path) -> bool:
    """Return whether the game still has to make its files from the original."""
    return bool(recomp.made) and not (data / recomp.made).is_file()


def environment(recomp: Recomp, place: Place, *, on_pc: bool = False) -> dict[str, str]:
    """Return what the game's own environment needs beside the stage's.

    In a window on the PC it draws as its makers meant it to, without Zink.
    """
    result = {
        "SDL_VIDEODRIVER": "x11",
        "SDL_VIDEO_DRIVER": "x11",
        # The controller is read by position, through the same device as tubeplay does.
        "SDL_JOYSTICK_HIDAPI": "0",
        "SDL_GAMECONTROLLER_USE_BUTTON_LABELS": "0",
        # A question in a window stays on the private screen. The portal would open it
        # on the player's desktop.
        "GTK_USE_PORTAL": "0",
        "NO_AT_BRIDGE": "1",
        "GTK_A11Y": "none",
    }
    if recomp.opengl and not on_pc:
        result |= {
            "__GLX_VENDOR_LIBRARY_NAME": "mesa",
            "MESA_LOADER_DRIVER_OVERRIDE": "zink",
            "GALLIUM_DRIVER": "zink",
            "LIBGL_KOPPER_DRI2": "1",
        }
    if recomp.apart and not on_pc:
        result["TUBEPLAY_STAGE_PRELOAD"] = str(paths.NATIVE / "tvapart.so")
    own = {key: place.fill(value, recomp) for key, value in recomp.environment.items()}
    return result | own
