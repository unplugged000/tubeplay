"""gopher64, the second emulator for Nintendo 64 games.

It is slower than the RetroArch core and closer to the console. Some homebrew made with
newer compilers needs that: the core's dynarec gives up on it, and its interpreters take
too long. It is a program for the PC and no core, so it runs on the stage as a recomp does,
and this is its adapter. The player's options and controllers go into its settings file.

Read in its source at version 1.2.8:

- It drops the player's options from a settings file with a missing entry. So all entries
  are here.
- It names its files after the title in the game's header and the game's SHA-256.
- It has cheats, but only those of a list of its own, and takes no codes.
"""

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from tubeplay.games.originals import Original, big_endian
from tubeplay.games.recomps import File, QuickSave, Recomp, Release, Step

PROGRAM = Recomp(
    key="gopher64",
    title="gopher64",
    release=Release(
        "1.2.8",
        "https://github.com/gopher64/gopher64/releases/download/v1.2.8/gopher64-linux-x86_64",
        68_733_880,
        "a9cc640edad804a361df519b2a95fdfd4ac47d0486ab4a49759d6c93b91f8551",
        "gopher64-linux-x86_64",
    ),
    original=Original("Any game", ("nintendo_n64",), frozenset()),
    arguments=("{original}",),
    environment={
        "XDG_CONFIG_HOME": "{data}/config",
        "XDG_DATA_HOME": "{data}",
        "XDG_CACHE_HOME": "{data}/cache",
    },
    saves=("gopher64/saves", "gopher64/states"),
    # The console has no Select. The player can make it another button.
    hidden=("guide",),
)
RESET = "F12"
# Its key for the next kind of pak. It starts with the Memory Pak, and the Rumble Pak is
# next. The key counts only when the game looks at the controller while it is down. Games
# do so from their title on, and not in their first seconds.
_NEXT_PAK = Step(10.0, "key comma")


def _button(number: int) -> dict[str, Any]:
    return {"ControllerButton": {"id": number}}


def _axis(number: int, way: int) -> dict[str, Any]:
    return {"ControllerAxis": {"id": number, "axis": way, "initial_state": 0}}


# SDL's numbers for the roles of controllers.py.
_ROLES = {
    "a": _button(0),
    "b": _button(1),
    "x": _button(2),
    "y": _button(3),
    "back": _button(4),
    "start": _button(6),
    "leftstick": _button(7),
    "rightstick": _button(8),
    "leftshoulder": _button(9),
    "rightshoulder": _button(10),
    "lefttrigger": _axis(4, 1),
    "righttrigger": _axis(5, 1),
    "rightright": _axis(2, 1),
    "rightleft": _axis(2, -1),
    "rightdown": _axis(3, 1),
    "rightup": _axis(3, -1),
}
# The buttons of the console's controller in gopher64's order. Each has the role that is
# this button in tubeplay's controller settings, or a fixed part of the controller, and
# the key that gopher64 gives it, by its USB number, for checks without a controller.
_BUTTONS: tuple[tuple[str | dict[str, Any], int], ...] = (
    (_button(14), 7),  # The D-pad: right, left, down, up.
    (_button(13), 4),
    (_button(12), 22),
    (_button(11), 26),
    ("start", 40),
    ("lefttrigger", 29),  # Z.
    ("x", 224),  # B.
    ("a", 225),  # A.
    ("rightright", 15),  # The C buttons.
    ("rightleft", 13),
    ("rightdown", 14),
    ("rightup", 12),
    ("rightshoulder", 6),
    ("leftshoulder", 27),
    (_axis(0, 1), 79),  # The stick.
    (_axis(0, -1), 80),
    (_axis(1, 1), 81),
    (_axis(1, -1), 82),
)
_PAK_KEY = [{"Key": {"id": 54}}, None]


def _inputs(changes: Mapping[str, str]) -> list[list[dict[str, Any] | None]]:
    """Return what presses each button, with the player's changes. There is room for two."""
    result: list[list[dict[str, Any] | None]] = []
    for button, key in _BUTTONS:
        if isinstance(button, str):
            pressing = [
                control for role, control in _ROLES.items() if changes.get(role, role) == button
            ]
        else:
            pressing = [button]
        result.append([*pressing, {"Key": {"id": key}}, None][:2])
    return [*result, _PAK_KEY]


def _settings(
    choices: Mapping[str, str], changes: Mapping[str, str], controllers: Sequence[str]
) -> dict[str, Any]:
    ports = [*controllers[:4], None, None, None, None][:4]
    nothing = [""] * 4
    return {
        "input": {
            "input_profiles": {
                "default": {
                    "inputs": _inputs(changes),
                    "dinput": False,
                    "deadzone": int(choices["gopher64-astick-deadzone"]),
                }
            },
            "input_profile_binding": ["default"] * 4,
            "controller_assignment": ports,
            # The first port has a controller in any case: some games stop without one.
            "controller_enabled": [at == 0 or port is not None for at, port in enumerate(ports)],
            "transfer_pak": [False] * 4,
            "gb_rom_path": nothing,
            "gb_ram_path": nothing,
            "emulate_vru": False,
        },
        "video": {
            "upscale": int(choices["gopher64-upscaling"].removesuffix("x")),
            "ssaa": False,
            "integer_scaling": False,
            "fullscreen": True,
            "widescreen": False,
            "vsync": True,
            "crt": False,
        },
        "emulation": {
            "overclock": False,
            "disable_expansion_pak": False,
            "usb": False,
            "rewind": False,
        },
        "ui": {"theme": 0, "rom_dir": "", "recent_roms": []},
    }


def _name(game: Path) -> str:
    """Return the name that gopher64 gives the files of a game."""
    data = big_endian(game.read_bytes())
    try:
        title = re.sub(r"[^a-zA-Z0-9_ -]", "", data[0x20:0x34].decode()).strip()
    except UnicodeDecodeError:  # A Japanese title.
        title = ""
    code = re.sub(r"[^a-zA-Z0-9_ -]", "", data[0x3B:0x3E].decode("ascii", "replace")).strip()
    title = title or code or "UNK"
    return f"{title}-{hashlib.sha256(data).hexdigest().upper()}"


def adapter(
    game: Path,
    choices: Mapping[str, str],
    changes: Mapping[str, str],
    controllers: Sequence[str],
) -> Recomp:
    """Return the adapter for one start.

    `choices` are the player's options, `changes` those of the buttons, and
    `controllers` the devices of the players, in their order.
    """
    settings = _settings(choices, changes, controllers)
    return replace(
        PROGRAM,
        files=(File("config/gopher64/config.json", always=settings),),
        quick_save=QuickSave(f"{{data}}/gopher64/states/{_name(game)}.state0", "F5", "F7"),
    )


def pak(choices: Mapping[str, str]) -> Step | None:
    """Return what puts the player's pak into the controller while the game runs."""
    return _NEXT_PAK if choices["gopher64-pak1"] == "rumble" else None


def crop(choices: Mapping[str, str]) -> int:
    """Return how many lines the player crops at the top and at the bottom."""
    return int(choices["gopher64-overscan"])
