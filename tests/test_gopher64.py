"""The second emulator for Nintendo 64 games: its settings, its files, and the way to it."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.test_recomps import Server, quiet, recomp_for, server
from tests.test_session import FakeOutput, home
from tubeplay.base import paths, settings
from tubeplay.games import core_options, gopher64, recomps
from tubeplay.games.library import Library
from tubeplay.games.records import TIMINGS
from tubeplay.games.systems import BY_FOLDER, GOPHER64
from tubeplay.input.controllers import CHANGEABLE, SYSTEM_TARGET_NAMES
from tubeplay.play import session
from tubeplay.play.session import Session
from tubeplay.play.stage import StageLaunch

__all__ = ["home", "server"]  # Fixtures.

DEFAULTS = {option.key: option.default for option in GOPHER64.offered}
# gopher64's order of the buttons: see src/ui/input_profile.rs.
START, Z, B, A, C_RIGHT, R = 4, 5, 6, 7, 8, 12


def rom(title: bytes = b"PETREL", code: bytes = b"NPTE") -> bytes:
    header = b"\x80\x37\x12\x40" + bytes(0x1C) + title.ljust(20) + bytes(7) + code
    return header.ljust(0x1000, b"\0")


def written(changes: dict[str, str], pads: list[str], tmp_path: Path, **choices: str) -> Any:
    game = tmp_path / "game.z64"
    game.write_bytes(rom())
    chosen = DEFAULTS | {f"gopher64-{key}": value for key, value in choices.items()}
    recomp = gopher64.adapter(game, chosen, changes, pads)
    recomps.write_settings(recomp, tmp_path)
    return json.loads((tmp_path / "config/gopher64/config.json").read_text())


def controls(config: Any, button: int) -> list[Any]:
    inputs = config["input"]["input_profiles"]["default"]["inputs"]
    assert len(inputs) == 19
    assert all(len(pair) == 2 for pair in inputs)
    return [
        next(iter(item.values()))["id"]
        for item in inputs[button]
        if item is not None and "Key" not in item
    ]


def test_the_buttons_are_those_of_the_core(tmp_path: Path) -> None:
    config = written({}, [], tmp_path)
    found = {name: controls(config, at) for name, at in (("A", A), ("B", B), ("Z", Z), ("R", R))}
    assert found == {"A": [0], "B": [2], "Z": [4], "R": [10]}
    # Every button that the player can move in the PC app is known here, also Select,
    # which is none of the console's.
    assert set(CHANGEABLE) <= set(gopher64._ROLES)
    assert "back" not in gopher64.PROGRAM.hidden
    names = {role for role, _ in gopher64._BUTTONS if isinstance(role, str)}
    assert names == set(SYSTEM_TARGET_NAMES["nintendo_n64"])


def test_the_players_buttons_and_controllers(tmp_path: Path) -> None:
    changes = {"b": "a", "a": "x", "x": "rightright", "back": "lefttrigger"}
    config = written(changes, ["/dev/input/event7", "/dev/input/event9"], tmp_path)
    assert controls(config, A) == [1]
    assert controls(config, B) == [0]
    assert sorted(controls(config, Z)) == [4, 4]  # Button 4, Select, and the trigger's axis 4.
    assert controls(config, C_RIGHT) == [2, 2]  # Button 2, and the stick's axis 2.
    assert config["input"]["controller_assignment"] == [
        *("/dev/input/event7", "/dev/input/event9", None, None)
    ]
    assert config["input"]["controller_enabled"] == [True, True, False, False]
    # A game starts without a controller too, and five are not too many.
    assert written({}, [], tmp_path)["input"]["controller_enabled"] == [True, False, False, False]
    five = written({}, list("abcde"), tmp_path)["input"]["controller_assignment"]
    assert five == list("abcd")


def test_the_players_options(tmp_path: Path) -> None:
    config = written({}, [], tmp_path, upscaling="8x", **{"astick-deadzone": "25"})
    assert config["video"]["upscale"] == 8
    assert config["input"]["input_profiles"]["default"]["deadzone"] == 25
    assert gopher64.crop(DEFAULTS) == 0
    assert gopher64.crop(DEFAULTS | {"gopher64-overscan": "12"}) == 12
    assert gopher64.pak(DEFAULTS) is None
    assert gopher64.pak(DEFAULTS | {"gopher64-pak1": "rumble"}) is not None


@pytest.mark.parametrize(
    ("title", "code", "name"),
    [
        (b"SUPER MARIO 64", b"NSME", "SUPER MARIO 64"),
        (b"Rock'n Roll!\0\0", b"NRRE", "Rockn Roll"),
        (b"\xbd\xba\xb0\xca\xdf\xb0", b"NSPJ", "NSP"),
        (b"", b"\0\0\0\0", "UNK"),
    ],
)
def test_the_name_of_its_files(tmp_path: Path, title: bytes, code: bytes, name: str) -> None:
    data = rom(title, code)
    swapped = bytes(data[at ^ 1] for at in range(len(data)))
    for ending, dump in (("z64", data), ("v64", swapped)):
        game = tmp_path / f"game.{ending}"
        game.write_bytes(dump)
        sha256 = hashlib.sha256(data).hexdigest().upper()
        assert gopher64._name(game) == f"{name}-{sha256}"


def test_a_release_can_be_the_program_itself(server: Server) -> None:
    program = b"\x7fELF"
    recomp = recomp_for(program)
    url = "https://github.com/a/b/releases/download/v1/the-program"
    release = replace(recomp.release, url=url, program="the-program")
    server.files[url] = program
    recomp = replace(recomp, release=release)
    recomps.install(recomp, quiet)
    assert recomps.verify(recomp).read_bytes() == program


class FakeStage:
    """A game that has the TV at once."""

    def __init__(self, launch: StageLaunch, _folder: Path) -> None:
        self.launch = launch

    def lease_status(self) -> str:
        return "shown"

    def returned_tv(self) -> bool:
        return True

    def go_first(self) -> None: ...


@pytest.fixture
def play(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[Session], tuple[StageLaunch, Path]]:
    game = home / "library/roms/nintendo_n64/Homebrew/petrel.z64"
    game.parent.mkdir(parents=True)
    game.write_bytes(rom())
    for name in ("STAGE", "RECOMPS"):
        monkeypatch.setattr(paths, name, home / "home" / name.lower())
    monkeypatch.setattr(recomps, "installed", lambda _: True)
    monkeypatch.setattr(recomps, "verify", lambda _: home / "gopher64")
    monkeypatch.setattr(session, "Stage", FakeStage)

    def begin(current: Session) -> tuple[StageLaunch, Path]:
        found = current.library.find("nintendo_n64/Homebrew/petrel.z64")
        assert found is not None
        chosen = current.in_emulator(found)
        assert chosen.key == found.key  # Favorites and Recents do not notice.
        ready = current.prepare(chosen, quiet)
        assert not isinstance(ready, str), ready
        current.launch(ready, [], lambda: False, quiet)
        assert isinstance(current.game, FakeStage)
        return current.game.launch, paths.RECOMPS / "gopher64/data"

    return begin


def test_a_game_in_the_other_emulator(
    home: Path, play: Callable[[Session], tuple[StageLaunch, Path]]
) -> None:
    system = BY_FOLDER["nintendo_n64"]
    core_options.choices_file(GOPHER64).parent.mkdir(parents=True)
    core_options.choices_file(GOPHER64).write_text('gopher64-overscan = "8"\n')
    current = Session(FakeOutput())
    current.start()
    slow = {"nintendo_n64/Homebrew/petrel.z64": replace(system.timing, refresh=50.0)}
    TIMINGS.change(lambda _: slow)
    settings.change(lambda now: now.with_emulator(system.folder, GOPHER64.emulator))
    assert settings.load().emulators == {"nintendo_n64": "gopher64"}

    launch, data = play(current)
    assert launch.spec.arguments == (str(home / "library/roms/nintendo_n64/Homebrew/petrel.z64"),)
    assert launch.spec.reset == "F12"
    # The rate that the core reported once says nothing here.
    assert abs(launch.mode.refresh - 59.94) < 0.1
    # Eight lines off, and the sides with them. No line of the picture is scaled.
    assert (launch.area.height, launch.area.width) == (240, round(2560 * 240 / 224))
    assert launch.area.x == (2560 - launch.area.width) // 2
    # Its saves are in the Library, and the slots are not those of the core.
    kept = home / "library/saves/nintendo_n64"
    assert (data / "gopher64/saves").resolve() == kept / "gopher64/saves"
    quick = launch.spec.quick_save
    assert quick is not None
    assert Path(quick.file).parent.resolve() == kept / "gopher64/states"
    library = Library(home / "library")
    assert library.states(GOPHER64) == kept / "gopher64/tubeplay"
    assert library.states(system) == kept / "tubeplay"

    settings.change(lambda now: now.with_emulator(system.folder, GOPHER64.emulator))
    found = current.library.find("nintendo_n64/Homebrew/petrel.z64")
    assert found is not None
    assert current.in_emulator(found) is found


def test_state_name_sanitizes_header_code_and_nested_save_backup(tmp_path: Path) -> None:
    rom = bytearray(64)
    rom[0:4] = b"\x80\x37\x12\x40"
    rom[0x20:0x34] = b"\xff" * 20  # Non-UTF-8 title falls back to 3-byte code.
    rom[0x3B:0x3E] = b"../"
    game = tmp_path / "bad.z64"
    game.write_bytes(bytes(rom))
    spec = gopher64.adapter(game, DEFAULTS, {}, [])
    assert spec.quick_save is not None
    assert ".." not in Path(spec.quick_save.file).name
    assert "/" not in Path(spec.quick_save.file).name

    # Existing nested save directory backs up cleanly instead of crashing on `/`.
    data, saves = tmp_path / "data", tmp_path / "saves"
    (data / "gopher64/saves").mkdir(parents=True)
    (saves / "gopher64/saves").mkdir(parents=True)
    recomps._link_saves(gopher64.PROGRAM, data, saves)
    assert (data / "gopher64/saves.before").is_dir()
    assert (data / "gopher64/saves").resolve() == saves / "gopher64/saves"
