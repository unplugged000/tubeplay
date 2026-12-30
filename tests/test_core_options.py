"""Which core options the player can change, and how the choices are kept."""

import ctypes
import shutil
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tubeplay.base import paths
from tubeplay.base.settings import PictureArea, Settings
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt.picture import Picture, place_area
from tubeplay.games import cheats, core_options
from tubeplay.games.library import Game
from tubeplay.games.option_lists import Option
from tubeplay.games.systems import BY_FOLDER, GOPHER64, SYSTEMS, System
from tubeplay.play.overlay import Overlay
from tubeplay.play.retroarch import Launch, RetroArch, write_files
from tubeplay.play.session import picture_for

N64 = BY_FOLDER["nintendo_n64"]
DETAIL = "mupen64plus-parallel-rdp-upscaling"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "CORE_OPTIONS", tmp_path / "core-options")
    monkeypatch.setattr(paths, "NATIVE", tmp_path)
    (tmp_path / "coreoptions.so").write_text("library")
    return tmp_path


def launch(folder: Path, offered: tuple[Option, ...]) -> Launch:
    return Launch(
        core=folder / "cores/x_libretro.so",
        content=None,
        mode=make_mode(GameTiming(60, 240)),
        area=place_area(PictureArea(), 2560, 240),
        picture=Picture(),
        monitor=1,
        saves=folder / "saves",
        states=folder / "states",
        bios=folder / "bios",
        options={"x_fixed": "on"},
        offered=offered,
        choices=folder / "core-options/x.cfg",
    )


def test_every_offered_option_fits_the_menu() -> None:
    for system in (*SYSTEMS, GOPHER64):
        for option in system.offered:
            assert not option.values or option.default in option.values
            others = [o.key for o in system.offered if o is not option and "*" not in o.key]
            implied = [key for more in option.also.values() for key in more]
            assert not {option.key, *implied} & {*system.options, *others}
            assert {*option.also, *option.rates, *option.for_tv} <= set(option.values)
            label = option.label + (core_options.RELAUNCH if option.restart else "")
            longest = max((len(name) for name in option.values.values()), default=0)
            assert len(label) + longest <= 42, label
            names = list(option.values.values())
            if "Off" in names and "On" in names:
                assert names.index("Off") < names.index("On"), label
            numbers = [int(name[:-1]) for name in names if name[:-1].isdigit()]
            assert numbers == sorted(numbers), label
            assert len(option.info) <= 47, option.info
            assert core_options.entries(system.options, system.offered)


@pytest.mark.usefixtures("folder")
def test_see_through_stripes_are_joined_unless_the_player_says_otherwise() -> None:
    """A TV joins them by itself. A sharp RGB picture needs the core to do it."""
    system = BY_FOLDER["nintendo_snes"]
    game = Game(system, Path("Game.sfc"), "Game")
    assert core_options.active(game, "Snes9x")["snes9x_hires_blend"] == "merge"
    assert "offer\tsnes9x_hires_blend\tmerge\t" in core_options.entries(
        system.options, system.offered
    )
    path = core_options.choices_file(system)
    path.parent.mkdir(parents=True)
    path.write_text('snes9x_hires_blend = "disabled"\n')
    assert core_options.active(game, "Snes9x")["snes9x_hires_blend"] == "disabled"


@pytest.mark.usefixtures("folder")
def test_per_game_options_work_when_core_title_is_empty() -> None:
    system = BY_FOLDER["nintendo_snes"]
    game = Game(system, Path("Game.sfc"), "Game")
    option = core_options.LiveOption(
        "snes9x_hires_blend", "Hi-Res Blending", "merge", (("disabled", "Off"), ("merge", "Merge"))
    )
    core_options.save_choices(game, "", [option], {"snes9x_hires_blend": "disabled"}, per_game=True)
    assert core_options.saved_map(game, "") == ({"snes9x_hires_blend": "disabled"}, True)
    assert core_options.active(game, "")["snes9x_hires_blend"] == "disabled"
    core_options.clear_game_choices(game, "")
    assert core_options.saved_map(game, "") == ({}, False)


def test_entries() -> None:
    option = Option("x_size", "Size", "2", {"1": "Small", "2": "Large"}, "Why.", restart=True)
    assert core_options.entries({"x_fixed": "on"}, [option]) == (
        "fixed\tx_fixed\ton\n"
        "offer\tx_size\t2\tr\tSize (Relaunch)\tWhy.\n"
        "value\t1\tSmall\n"
        "value\t2\tLarge\n"
    )
    with pytest.raises(ValueError, match="tab"):
        core_options.entries({"x": "a\tb"}, [])


def test_only_the_players_changes_are_kept(folder: Path) -> None:
    path = core_options.choices_file(N64)
    core_options.forget_defaults(N64)  # Nothing was ever written.
    path.parent.mkdir()
    path.write_text(f'{DETAIL} = "2x"\n')
    core_options.forget_defaults(N64)
    assert path.read_text() == f'{DETAIL} = "2x"\n'
    default = N64.offered[0].default
    path.write_text(f'gone = "1"\n{DETAIL} = "{default}"\n')
    core_options.forget_defaults(N64)
    assert not path.exists()
    assert folder.exists()


def test_retroarch_shows_the_options_only_where_there_are_some(folder: Path) -> None:
    offered = (Option("x_size", "Size", "2"),)
    text = write_files(launch(folder, offered), folder / "ra").read_text()
    assert 'kiosk_mode_enable = "false"' in text
    assert 'quick_menu_show_options = "true"' in text
    assert f'core_options_path = "{folder}/core-options/x.cfg"' in text
    assert (folder / "ra/x_libretro.so").read_text() == "library"
    assert (folder / "ra/offered-options.txt").read_text().startswith("fixed\tx_fixed\ton\n")

    text = write_files(replace(launch(folder, ()), offered=()), folder / "rb").read_text()
    assert 'kiosk_mode_enable = "true"' in text
    assert 'quick_menu_show_options = "false"' in text
    assert (folder / "rb/core-options.cfg").read_text() == 'x_fixed = "on"\n'
    assert not (folder / "rb/x_libretro.so").exists()


def test_retroarch_cannot_write_over_choices_made_in_tubeplays_menu(folder: Path) -> None:
    offered = (Option("x_size", "Size", "2"),)
    own = folder / "ra/own-options"
    own.mkdir(parents=True)
    (own / "core-options.cfg").write_text('x_size = "stale"\n')
    with_menu = replace(launch(folder, offered), overlay=folder / "overlay.bin")
    text = write_files(with_menu, folder / "ra").read_text()
    assert f'core_options_path = "{own}/core-options.cfg"' in text
    assert f'rgui_config_directory = "{own}"' in text
    assert str(folder / "core-options") not in text
    assert list(own.iterdir()) == []


def test_the_wrapper_core_is_told_the_disc_and_the_speed(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[dict[str, str]] = []

    def start(_command: list[str], **options: Any) -> SimpleNamespace:
        started.append(options["env"])
        return SimpleNamespace()

    monkeypatch.setattr(subprocess, "Popen", start)
    offered = (Option("x_size", "Size", "2"),)
    with_menu = replace(launch(folder, offered), overlay=folder / "overlay.bin", disc=2)
    RetroArch(with_menu, folder / "ra")
    assert started[0]["TUBEPLAY_DISC"] == str(folder / "ra/disc.txt")
    assert started[0]["TUBEPLAY_DISC_START"] == "2"
    assert started[0]["TUBEPLAY_FAST_FORWARD"] == "4"
    assert started[0]["TUBEPLAY_CHEATS"] == str(folder / "ra/cheats.txt")
    assert started[0]["TUBEPLAY_CHEAT_LENGTH"] == "255"
    assert not (folder / "ra/cheats.txt").exists()
    assert 'initial_disk_change_enable = "false"' in (folder / "ra/retroarch.cfg").read_text()
    # The cheats that are on are there before the game starts. The next game
    # does not get them.
    game = RetroArch(replace(with_menu, cheats=("C0DE", "AB+CD")), folder / "ra")
    assert (folder / "ra/cheats.txt").read_text() == "C0DE\nAB+CD\n"
    game.set_cheats(["AB+CD"])
    assert (folder / "ra/cheats.txt").read_text() == "AB+CD\n"
    RetroArch(with_menu, folder / "ra")
    assert not (folder / "ra/cheats.txt").exists()
    del started[1:]
    # With RetroArch's own menu, discs change through RetroArch, which remembers them.
    # Nobody could switch a cheat off there.
    RetroArch(launch(folder, offered), folder / "rb")
    assert "TUBEPLAY_DISC" not in started[1]
    assert "TUBEPLAY_CHEATS" not in started[1]
    assert started[1]["TUBEPLAY_FAST_FORWARD"] == "4"
    assert "initial_disk_change_enable" not in (folder / "rb/retroarch.cfg").read_text()
    # Without the wrapper core there is nobody to tell.
    RetroArch(replace(launch(folder, ()), offered=()), folder / "rc")
    assert [name for name in started[2] if name.startswith("TUBEPLAY_")] == ["TUBEPLAY_OUTPUT"]


TYPE = Option(
    "x_type",
    "Type",
    "auto",
    {"auto": "Automatic", "plain": "Plain", "large": "Large"},
    restart=True,
    rates={"plain": 60.0, "large": 61.168},
    for_tv=("large",),
)
GAME_BOY = replace(BY_FOLDER["nintendo_gb"], offered=(TYPE,))


def test_the_games_own_file_comes_before_its_folders_and_the_systems(folder: Path) -> None:
    game = Game(GAME_BOY, Path("Hacks/A.gb"), "A")
    beside = Game(GAME_BOY, Path("B.gb"), "B")

    def value(which: Game = game) -> str:
        return core_options.active(which, "Core")["x_type"]

    assert value() == "auto"
    write(core_options.choices_file(GAME_BOY), 'x_type = "plain"\n')
    assert value() == "plain"
    write(folder / "core-options/Core/Hacks.opt", 'x_type = "large"\n')
    assert (value(), value(beside)) == ("large", "plain")
    write(folder / "core-options/Core/A.opt", 'x_type = "gone"\n')
    assert value() == "auto"


def test_a_choice_can_decide_the_rate_and_the_shape() -> None:
    game = Game(GAME_BOY, Path("A.gb"), "A")
    assert core_options.stated_rate(GAME_BOY, {"x_type": "auto"}) is None
    assert core_options.stated_rate(GAME_BOY, {"x_type": "large"}) == 61.168
    assert picture_for(Settings(), game, 240, {"x_type": "plain"}).width_share < 1
    assert picture_for(Settings(), game, 240, {"x_type": "large"}) == Picture(sharp=True)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Value(ctypes.Structure):
    _fields_ = (("value", ctypes.c_char_p), ("label", ctypes.c_char_p))


class Definition(ctypes.Structure):
    _fields_ = (
        *((name, ctypes.c_char_p) for name in ("key", "desc", "desc2", "info", "info2", "group")),
        ("values", Value * 128),
        ("default", ctypes.c_char_p),
    )


class Announced(ctypes.Structure):
    _fields_ = (("groups", ctypes.c_void_p), ("definitions", ctypes.POINTER(Definition)))


class Variable(ctypes.Structure):
    _fields_ = (("key", ctypes.c_char_p), ("value", ctypes.c_char_p))


class Frontend:
    """RetroArch, for native/libretro/coreoptions.c, with the test core behind it."""

    GET_VARIABLE, SET_VARIABLES, GET_VARIABLE_UPDATE = 15, 16, 17
    SET_CORE_OPTIONS_DISPLAY, SET_CORE_OPTIONS_V2 = 55, 67

    def __init__(
        self,
        folder: Path,
        monkeypatch: pytest.MonkeyPatch,
        system: System,
        chosen: dict[bytes, bytes],
    ) -> None:
        self.chosen = chosen
        self.announced: dict[bytes, tuple[bytes | None, list[bytes]]] = {}
        self.labels: dict[bytes, bytes] = {}
        # Copies of their own, because the libraries remember things.
        for name in ("coreoptions.so", "tubeplay_test_libretro.so"):
            if not (BUILD / name).exists():
                pytest.skip("run make first")
            shutil.copyfile(BUILD / name, folder / name)
        core = folder / "tubeplay_test_libretro.so"
        (folder / "entries").write_text(core_options.entries(system.options, system.offered))
        monkeypatch.setenv("TUBEPLAY_CORE", str(core))
        monkeypatch.setenv("TUBEPLAY_CORE_OPTIONS", str(folder / "entries"))
        self.library = ctypes.CDLL(str(folder / "coreoptions.so"))
        self.core = ctypes.CDLL(str(core))
        self.core.tubeplay_test_value.restype = ctypes.c_char_p
        self.core.tubeplay_test_update.restype = ctypes.c_bool
        kind = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint, ctypes.c_void_p)
        self.callback = kind(self.environment)
        self.library.retro_set_environment(self.callback)

    def environment(self, command: int, data: int) -> bool:
        # The core's own list, and its wish to hide an option, stay behind the library.
        assert command not in (self.SET_VARIABLES, self.SET_CORE_OPTIONS_DISPLAY)
        if command == self.SET_CORE_OPTIONS_V2:
            entry = Announced.from_address(data).definitions
            at = 0
            while entry[at].key:
                values = [value.value for value in entry[at].values if value.value]
                self.announced[entry[at].key] = (entry[at].default, values)
                self.labels[entry[at].key] = entry[at].desc
                at += 1
            return True
        if command == self.GET_VARIABLE:
            asked = Variable.from_address(data)
            default, values = self.announced.get(asked.key, (None, []))
            chosen = self.chosen.get(asked.key)
            asked.value = chosen if chosen in values else default
            return True
        if command == self.GET_VARIABLE_UPDATE:  # The player just left the menu.
            ctypes.c_bool.from_address(data).value = True
            return True
        return False

    def hears_of_a_change(self) -> bool:
        return bool(self.core.tubeplay_test_update())

    def value(self, key: str) -> bytes | None:
        found: bytes | None = self.core.tubeplay_test_value(key.encode())
        return found


BUILD = Path(__file__).parent.parent / "build"


def test_retroarch_hears_only_of_the_offered_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    speed = Option("test_speed", "Speed", "fast", {"slow": "Slow", "fast": "Fast", "gone": "Gone"})
    system = replace(
        N64, options={"test_border": "on"}, offered=(speed, Option("no_such", "No", "x"))
    )
    chosen = {b"test_speed": b"gone", b"test_border": b"off", b"test_hidden": b"b"}
    frontend = Frontend(tmp_path, monkeypatch, system, chosen)
    assert frontend.announced == {b"test_speed": (b"fast", [b"slow", b"fast"])}
    assert frontend.value("test_speed") == b"fast"  # The core has no value "gone".
    assert frontend.value("test_border") == b"on"  # Fixed, whatever was saved.
    assert frontend.value("test_hidden") == b"a"  # The core's own default.
    assert frontend.value("no_such") is None
    assert not frontend.hears_of_a_change()
    frontend.chosen[b"test_speed"] = b"slow"
    assert frontend.hears_of_a_change()
    assert frontend.value("test_speed") == b"slow"
    assert not frontend.hears_of_a_change()


def test_an_option_can_stand_for_all_with_a_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offered = (Option("test_*", "Hid", "", restart=True), Option("other_*", "Speed", ""))
    system = replace(N64, options={}, offered=offered)
    frontend = Frontend(tmp_path, monkeypatch, system, {b"test_hidden": b"b"})
    assert frontend.announced == {b"test_hidden": (b"a", [b"a", b"b"])}
    assert frontend.labels == {b"test_hidden": b"Hidden (Relaunch)"}
    assert frontend.value("test_hidden") == b"b"
    assert frontend.value("test_speed") == b"slow"
    monkeypatch.setattr(paths, "CORE_OPTIONS", tmp_path / "choices")
    path = core_options.choices_file(system)
    write(path, 'test_hidden = "b"\nother = "1"\n')
    core_options.forget_defaults(system)
    assert path.read_text() == 'test_hidden = "b"\n'


def test_one_choice_sets_several_options_and_waits_for_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    speed = Option(
        "test_speed",
        "Speed",
        "slow",
        {"slow": "Slow", "fast": "Fast"},
        restart=True,
        also={"fast": {"test_border": "on"}},
    )
    pad = Option("pad", "Controller", "1", {"1": "Normal", "257": "Other"}, controller=True)
    system = replace(N64, options={}, offered=(speed, pad))
    frontend = Frontend(tmp_path, monkeypatch, system, {b"test_speed": b"fast", b"pad": b"257"})
    assert frontend.announced[b"pad"] == (b"1", [b"1", b"257"])
    assert frontend.value("test_border") == b"on"
    assert frontend.value("test_speed") == b"fast"
    frontend.chosen[b"test_speed"] = b"slow"
    assert not frontend.hears_of_a_change()
    assert frontend.value("test_speed") == b"fast"
    assert frontend.value("test_border") == b"on"
    device = ctypes.c_uint.in_dll(frontend.core, "tubeplay_test_device")
    frontend.library.retro_set_controller_port_device(0, 1)
    assert device.value == 257
    frontend.library.retro_set_controller_port_device(0, 0)
    assert device.value == 0


def test_live_options_bridge_updates_running_core_without_rgui(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    speed = Option("test_speed", "Speed", "fast", {"slow": "Slow", "fast": "Fast"}, "How fast.")
    region = Option("test_region", "Region", "auto", {"auto": "Auto", "ntsc": "NTSC"}, restart=True)
    system = replace(N64, options={"test_border": "on"}, offered=(speed, region))
    overlay = Overlay(tmp_path / "overlay.bin")
    live_options = tmp_path / "live-options.txt"
    live_choices = tmp_path / "live-choices.txt"
    core_options.write_live_choices(live_choices, {"test_speed": "slow", "test_region": "auto"})
    monkeypatch.setenv("TUBEPLAY_OVERLAY", str(overlay.path))
    monkeypatch.setenv("TUBEPLAY_LIVE_OPTIONS", str(live_options))
    monkeypatch.setenv("TUBEPLAY_LIVE_CHOICES", str(live_choices))
    try:
        frontend = Frontend(tmp_path, monkeypatch, system, {})
        parsed = core_options.read_live_options(live_options, system.offered)
        assert [opt.key for opt in parsed] == ["test_speed"]
        assert parsed[0].values == (("slow", "Slow"), ("fast", "Fast"))
        assert parsed[0].info == "How fast."
        assert frontend.value("test_speed") == b"slow"
        assert not frontend.hears_of_a_change()

        # Live change takes effect on the next GET_VARIABLE_UPDATE after bump_options().
        core_options.write_live_choices(live_choices, {"test_speed": "fast"})
        overlay.bump_options()
        assert frontend.hears_of_a_change()
        assert frontend.value("test_speed") == b"fast"
        assert not frontend.hears_of_a_change()
    finally:
        overlay.close()


@pytest.mark.usefixtures("folder")
def test_save_and_clear_per_game_and_system_choices() -> None:
    game = Game(GAME_BOY, Path("A.gb"), "A")
    live = [
        core_options.LiveOption(
            "x_type",
            "Type (Relaunch)",
            "auto",
            (("auto", "Automatic"), ("plain", "Plain"), ("large", "Large")),
            restart=True,
        )
    ]
    core_options.save_choices(game, "Core", live, {"x_type": "plain"}, per_game=False)
    assert core_options.saved_map(game, "Core") == ({"x_type": "plain"}, False)

    core_options.save_choices(game, "Core", live, {"x_type": "large"}, per_game=True)
    assert core_options.saved_map(game, "Core") == ({"x_type": "large"}, True)

    core_options.clear_game_choices(game, "Core")
    assert core_options.saved_map(game, "Core") == ({"x_type": "plain"}, False)

    # Saving the default removes the system file cleanly.
    core_options.save_choices(game, "Core", live, {"x_type": "auto"}, per_game=False)
    assert not core_options.choices_file(GAME_BOY).exists()


class Console(Frontend):
    """A frontend that also runs the game, frame by frame."""

    SET_PIXEL_FORMAT = 10
    GET_LOG_INTERFACE = 27
    ALL_BUTTONS = 256  # RETRO_DEVICE_ID_JOYPAD_MASK

    def __init__(
        self,
        folder: Path,
        monkeypatch: pytest.MonkeyPatch,
        discs: int = 0,
        start: int = 0,
        **test: str,
    ) -> None:
        """Start the test core, with `test` in its environment. See testcore.c."""
        # What the frontend got, and the buttons held: (controller, button).
        self.pictures = self.samples = 0
        self.buttons: set[tuple[int, int]] = set()
        self.wait = 0.0  # Seconds the frontend takes for a picture and for sound.
        # What the library wrote into RetroArch's log. It hands over whole lines.
        self.log: list[str] = []
        line = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p)
        self.write = line(lambda _level, form, text: self.log.append((form % text).decode()))
        for name, value in test.items():
            # These are variables themselves.
            own = name in ("TEST", "FAST_FORWARD", "CHEATS", "CHEAT_LENGTH")
            monkeypatch.setenv(f"TUBEPLAY_{name}" if own else f"TUBEPLAY_TEST_{name}", value)
        self.overlay = Overlay(folder / "overlay.bin")
        self.disc_file = folder / "disc.txt"
        monkeypatch.setenv("TUBEPLAY_OVERLAY", str(self.overlay.path))
        monkeypatch.setenv("TUBEPLAY_DISC", str(self.disc_file))
        if discs:
            monkeypatch.setenv("TUBEPLAY_TEST_DISCS", str(discs))
        monkeypatch.setenv("TUBEPLAY_DISC_START", str(start))
        super().__init__(folder, monkeypatch, N64, {})
        nothing = ctypes.CFUNCTYPE(None)(lambda: None)
        state = ctypes.CFUNCTYPE(ctypes.c_int16, *[ctypes.c_uint] * 4)(self.button)
        frame = ctypes.CFUNCTYPE(None, ctypes.c_void_p, *[ctypes.c_uint] * 2, ctypes.c_size_t)(
            self.picture
        )
        sound = ctypes.CFUNCTYPE(ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)(self.sound)
        self.kept = (nothing, state, frame, sound)  # ctypes does not keep them alive.
        self.library.retro_set_input_poll(nothing)
        self.library.retro_set_input_state(state)
        self.library.retro_set_video_refresh(frame)
        self.library.retro_set_audio_sample_batch(sound)
        self.library.retro_init()
        self.library.retro_load_game.restype = ctypes.c_bool
        assert self.library.retro_load_game(None)

    def environment(self, command: int, data: int) -> bool:
        if command == self.GET_LOG_INTERFACE:
            ctypes.c_void_p.from_address(data).value = ctypes.cast(
                self.write, ctypes.c_void_p
            ).value
            return True
        # The test core starts a game only with a frontend that takes its pixel format.
        return command == self.SET_PIXEL_FORMAT or super().environment(command, data)

    def button(self, port: int, device: int, _index: int, button: int) -> int:
        if device != 1:  # Not a gamepad.
            return 0
        if button == self.ALL_BUTTONS:
            return sum(1 << held for pad, held in self.buttons if pad == port)
        return int((port, button) in self.buttons)

    def picture(self, *_: object) -> None:
        self.pictures += 1
        time.sleep(self.wait)

    def sound(self, _data: int, count: int) -> int:
        self.samples += count
        time.sleep(self.wait)
        return count

    def run(self, frames: int = 1) -> tuple[int, int, int]:
        """Run frames. Return what came of them: frames of the core, pictures and samples."""
        self.core.tubeplay_test_frames.restype = ctypes.c_ulong
        before = (self.core.tubeplay_test_frames(), self.pictures, self.samples)
        for _ in range(frames):
            self.library.retro_run()
        after = (self.core.tubeplay_test_frames(), self.pictures, self.samples)
        return after[0] - before[0], after[1] - before[1], after[2] - before[2]

    def seen(self) -> set[tuple[int, int]]:
        """Return the buttons the core saw in its last frame: (controller, button)."""
        self.core.tubeplay_test_seen.restype = ctypes.c_uint
        bits = self.core.tubeplay_test_seen()
        return {divmod(bit, 16) for bit in range(32) if bits >> bit & 1}

    def drive(self) -> str:
        """Return what happened to the drive, each with its frame. See testcore.c."""
        text = (ctypes.c_char * 512).in_dll(self.core, "tubeplay_test_drive").value
        return text.decode().strip()

    def disc(self) -> str:
        return self.disc_file.read_text() if self.disc_file.exists() else ""

    def cheats(self) -> str:
        """Return what was done to the core's cheats. See testcore.c."""
        text = (ctypes.c_char * 2048).in_dll(self.core, "tubeplay_test_cheats").value
        return text.decode().strip()


def test_the_core_gets_the_cheats_that_are_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = tmp_path / "cheats.txt"
    codes.write_text("7E0DBE:63\nAAAA-BBBB+CCCC-DDDD\n")
    console = Console(tmp_path, monkeypatch, 0, 0, CHEATS=str(codes))
    try:
        # They are on before the game's first frame. A code of several parts stays whole.
        done = "reset 0+7E0DBE:63 1+AAAA-BBBB+CCCC-DDDD"
        assert console.cheats() == done
        console.run(3)
        assert console.cheats() == done
        # The player switches one off. The core hears of it when tubeplay says so.
        codes.write_text("AAAA-BBBB+CCCC-DDDD\n")
        console.run(3)
        assert console.cheats() == done
        console.overlay.bump_options()
        console.run(3)
        done += " reset 0+AAAA-BBBB+CCCC-DDDD"
        assert console.cheats() == done
        # A change of the core options alone leaves the cheats as they are.
        console.overlay.bump_options()
        console.run(3)
        assert console.cheats() == done
        # RetroArch clears the core's cheats: tubeplay's go back in.
        console.library.retro_cheat_reset()
        done += " reset 0+AAAA-BBBB+CCCC-DDDD"
        assert console.cheats() == done
        # All off.
        codes.write_text("")
        console.overlay.bump_options()
        console.run()
        done += " reset"
        assert console.cheats() == done
        console.library.retro_cheat_reset()
        assert console.cheats() == done + " reset"
    finally:
        console.overlay.close()


def test_as_many_cheats_as_tubeplay_allows_all_reach_the_core(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = "A" * 99
    count = cheats.MAX_ON // (len(code) + 1)
    codes = tmp_path / "cheats.txt"
    codes.write_text(f"{code}\n" * count)
    assert codes.stat().st_size == cheats.MAX_ON
    console = Console(tmp_path, monkeypatch, 0, 0, CHEATS=str(codes))
    try:
        got = [
            ctypes.c_uint.in_dll(console.core, name).value
            for name in ("tubeplay_test_cheats_set", "tubeplay_test_cheats_bytes")
        ]
        assert got == [count, count * len(code)]
    finally:
        console.overlay.close()


def test_a_code_longer_than_the_core_takes_does_not_reach_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # tubeplay leaves such codes out. The wrapper core looks again: some cores
    # copy a code into 256 bytes without looking at its length.
    short, long = "A" * 255, "B" * 256
    for at, (test, expected) in enumerate(
        (
            ({}, [1, 255]),  # Without a word from tubeplay: short codes only.
            ({"CHEAT_LENGTH": "255"}, [1, 255]),
            ({"CHEAT_LENGTH": "8192"}, [2, 511]),
            ({"CHEAT_LENGTH": "0"}, [0, 0]),
        )
    ):
        (tmp_path / str(at)).mkdir()
        codes = tmp_path / str(at) / "cheats.txt"
        codes.write_text(f"{long}\n{short}\n")
        console = Console(tmp_path / str(at), monkeypatch, 0, 0, CHEATS=str(codes), **test)
        try:
            got = [
                ctypes.c_uint.in_dll(console.core, name).value
                for name in ("tubeplay_test_cheats_set", "tubeplay_test_cheats_bytes")
            ]
            assert got == expected, test
        finally:
            console.overlay.close()
        monkeypatch.delenv("TUBEPLAY_CHEAT_LENGTH", raising=False)


def test_a_game_without_cheats_gets_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # No file is named, or the one that is named is not there.
    for at, test in enumerate(({}, {"CHEATS": str(tmp_path / "none.txt")})):
        (tmp_path / str(at)).mkdir()
        console = Console(tmp_path / str(at), monkeypatch, 0, 0, **test)
        try:
            console.overlay.bump_options()
            console.run(3)
            assert console.cheats() == ""
        finally:
            console.overlay.close()


def test_a_disc_goes_in_through_an_open_tray(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    console = Console(tmp_path, monkeypatch, discs=3)
    try:
        console.run()
        assert console.disc() == "0 3\n"
        assert console.drive() == ""
        console.overlay.want_disc(2)
        console.run()
        # The tray opened and took the disc before the game's next frame.
        assert console.drive() == "o1 21"
        console.run(59)
        assert console.drive() == "o1 21"
        assert console.disc() == "0 3\n"  # Not until the tray is closed.
        console.run()
        assert console.drive() == "o1 21 c61"  # After 60 frames with an open tray.
        assert console.disc() == "2 3\n"
        console.run(100)
        assert console.drive() == "o1 21 c61"  # Asked once, done once.
    finally:
        console.overlay.close()


def test_a_second_wish_changes_the_disc_in_the_open_tray(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    console = Console(tmp_path, monkeypatch, discs=3)
    try:
        console.overlay.want_disc(1)
        console.run(10)
        console.overlay.want_disc(2)
        console.run(60)
        assert console.drive() == "o0 10 o10 210"
        assert console.disc() == ""
        console.run()
        assert console.drive() == "o0 10 o10 210 c70"
        assert console.disc() == "2 3\n"
    finally:
        console.overlay.close()


@pytest.mark.parametrize("discs", [0, 2])
def test_a_disc_that_is_not_there_is_not_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, discs: int
) -> None:
    """Neither of a core without a drive, nor one past the last disc."""
    console = Console(tmp_path, monkeypatch, discs=discs)
    try:
        console.overlay.want_disc(2)
        console.run(70)
        assert console.drive() == ""
        assert console.disc() == ("0 2\n" if discs else "")
        # The wish is gone. It does not come true when a disc is changed later.
        console.overlay.want_disc(1)
        console.run(61)
        assert console.drive() == ("o70 170 c130" if discs else "")
    finally:
        console.overlay.close()


@pytest.mark.parametrize(
    ("start", "drive", "disc"),
    [
        (2, "o0 20 c0", "2 3\n"),  # In, before the game's first frame.
        (0, "", "0 3\n"),
        (3, "", "0 3\n"),  # The playlist lost a disc since.
        (-1, "", "0 3\n"),
    ],
)
def test_a_game_starts_with_the_disc_of_the_last_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: int, drive: str, disc: str
) -> None:
    console = Console(tmp_path, monkeypatch, discs=3, start=start)
    try:
        assert console.drive() == drive
        console.run()
        assert console.drive() == drive
        assert console.disc() == disc
    finally:
        console.overlay.close()


SELECT, START, R2 = 2, 3, 13
# Five frames a second, so that no hiccup of the PC is longer than half a frame.
UNHURRIED = "320x240@5:rows"
SAMPLES = 48000 // 5


def test_holding_select_and_r2_runs_the_game_faster(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    console = Console(tmp_path, monkeypatch, TEST=UNHURRIED, FAST_FORWARD="4")
    try:
        assert console.run(10) == (10, 10, 10 * SAMPLES)
        console.buttons = {(0, SELECT), (0, R2), (0, START)}
        # Four frames of the game for each picture, and no sound.
        assert console.run(10) == (40, 10, 0)
        assert console.seen() == {(0, START)}  # The game sees neither of the two.
        console.buttons = {(0, SELECT), (0, START)}
        assert console.run(10) == (10, 10, 10 * SAMPLES)
        assert console.seen() == {(0, SELECT), (0, START)}
        console.buttons = {(0, R2)}
        assert console.run(10) == (10, 10, 10 * SAMPLES)
        assert console.seen() == {(0, R2)}
        # One button on each of two controllers is not the combination.
        console.buttons = {(0, SELECT), (1, R2)}
        assert console.run(10) == (10, 10, 10 * SAMPLES)
        assert console.seen() == {(0, SELECT), (1, R2)}
        # The second controller can hold it too. The first one plays on.
        console.buttons = {(1, SELECT), (1, R2), (0, SELECT)}
        assert console.run(10) == (40, 10, 0)
        assert console.seen() == {(0, SELECT)}
        # RetroArch's log says which build runs, and what came of each time
        # the buttons were held: a TV shows only that a game did not run faster.
        console.buttons = set()
        console.run()
        said = [line.strip() for line in console.log if "fast-forward" in line]
        assert said[0] == "tubeplay: fast-forward: Select and R2, up to 4 frames for a picture"
        assert [line.rsplit(",", 1)[0] for line in said[1:]] == [
            "tubeplay: fast-forward: 40 frames for 10 pictures"
        ] * 2
    finally:
        console.overlay.close()


def test_the_wait_for_the_tv_is_not_the_games_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    console = Console(tmp_path, monkeypatch, TEST=UNHURRIED, FAST_FORWARD="4")
    try:
        # RetroArch waits for the TV's next frame while it takes a picture, and
        # for room while it takes sound: here for over half a frame together.
        # The game needs next to nothing, so three more frames of it fit.
        console.wait = 0.06
        assert console.run(2) == (2, 2, 2 * SAMPLES)
        console.buttons = {(0, SELECT), (0, R2)}
        assert console.run(3) == (12, 3, 0)
    finally:
        console.overlay.close()


def test_a_game_that_asks_for_all_buttons_at_once_sees_neither(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    console = Console(tmp_path, monkeypatch, TEST=UNHURRIED, FAST_FORWARD="4")
    try:
        ask = console.core.tubeplay_test_ask  # As the core asks, through the library.
        ask.restype = ctypes.c_int16
        console.buttons = {(0, SELECT), (0, R2), (0, START)}
        assert ask(0, 1, 0, Console.ALL_BUTTONS) == 1 << START
        assert ask(1, 1, 0, Console.ALL_BUTTONS) == 0
        console.buttons = {(0, SELECT), (0, START)}
        assert ask(0, 1, 0, Console.ALL_BUTTONS) == 1 << SELECT | 1 << START
    finally:
        console.overlay.close()


@pytest.mark.parametrize(
    ("test", "seen", "why"),
    [
        ({"TEST": UNHURRIED}, [SELECT, R2], "tubeplay did not ask for it"),
        ({"TEST": UNHURRIED, "FAST_FORWARD": "1"}, [SELECT, R2], "one frame is no faster"),
        # The buttons still mean fast-forward, and the sound stays.
        ({"TEST": "320x240@60:rows", "FAST_FORWARD": "4", "SLEEP": "20"}, [], "the PC is slow"),
    ],
)
def test_some_games_do_not_run_faster(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    test: dict[str, str],
    seen: list[int],
    why: str,
) -> None:
    console = Console(tmp_path, monkeypatch, 0, 0, **test)
    try:
        samples = 48000 // (60 if "SLEEP" in test else 5)
        assert console.run(3) == (3, 3, 3 * samples), why
        console.buttons = {(0, SELECT), (0, R2)}
        assert console.run(3) == (3, 3, 3 * samples), why
        assert console.seen() == {(0, button) for button in seen}, why
        console.buttons = set()
        console.run()
        # The log tells the PC that is too slow from buttons that never arrived.
        held = [line for line in console.log if " pictures" in line]
        assert len(held) == ("SLEEP" in test), why
        assert all("3 frames for 3 pictures" in line for line in held), why
    finally:
        console.overlay.close()
