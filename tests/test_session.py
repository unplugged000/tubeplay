"""Settings, picture placement, RetroArch's files, and the session's decisions."""

import json
import os
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest

from tubeplay.base import paths, settings
from tubeplay.base.settings import Filter, Handheld, PictureArea, Scaler, Settings
from tubeplay.base.timing import CrtMode, GameTiming, TvLimits, TvSignal, make_mode
from tubeplay.crt import audio
from tubeplay.crt.picture import (
    Area,
    Picture,
    fsr_size,
    handheld_picture,
    place_area,
    shader_parameters,
)
from tubeplay.games import cheats, core_options, states
from tubeplay.games.cores import CoreError
from tubeplay.games.library import Library
from tubeplay.games.option_lists import Option
from tubeplay.games.systems import BY_FOLDER, SYSTEMS
from tubeplay.play import lag, session
from tubeplay.play.overlay import capture_area
from tubeplay.play.retroarch import Launch, write_files
from tubeplay.play.session import PreparedCore, Session, SessionError, TvOutput, stage_area

MODE = make_mode(GameTiming(60, 240))


class FakeOutput:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.modes: list[CrtMode] = []

    def start(self, modes: list[CrtMode], first: CrtMode) -> None:
        assert first in modes
        self.modes = modes
        self.calls.append("start")

    def show(self, mode: CrtMode) -> None:
        self.calls.append(f"show {mode.refresh:.2f}")

    def move(self, modes: list[CrtMode], first: CrtMode) -> None:
        assert first in modes
        self.modes = modes
        self.calls.append("move")

    def lend(self) -> dict[str, str]:
        self.calls.append("lend")
        return {}

    def lent_to(self, _returned: object) -> None:
        self.calls.append("lent to")

    def stop(self) -> None:
        self.calls.append("stop")

    def position(self) -> int:
        return 1


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in (
        "SETTINGS",
        "CONTROLLERS",
        "CORES",
        "LISTS",
        "TIMINGS",
        "RETROARCH",
        "CORE_OPTIONS",
        "UNPACKED",
    ):
        monkeypatch.setattr(paths, name, tmp_path / "home" / name.lower())
    monkeypatch.setattr(paths, "NATIVE", tmp_path)
    for name in ("tvborrow", "tvlease.so", "tvlease.json"):
        (tmp_path / name).touch()
    for name in ("nintendo_nes/a.nes", "arcade_fbneo/mk2.zip", "nec_pcecd/x.cue"):
        path = tmp_path / "library/roms" / name
        path.parent.mkdir(parents=True)
        path.touch()
    settings.save(Settings(library=str(tmp_path / "library"), audio=settings.Audio.PC))
    return tmp_path


def test_settings_survive_damage(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    chosen = Settings(
        library="/x",
        width=3840,
        area=PictureArea(5, -3, 95, 230),
        gba_picture=Handheld.FULL,
        handheld_scaler=Scaler.FSR,
        pc_sink="speakers",
    )
    settings.save(chosen, path)
    assert settings.load(path) == chosen
    path.write_text(
        json.dumps(
            {
                "width": "x",
                "area": {"width": 1000},
                "limits": 3,
                "gba_picture": "?",
                "handheld_scaler": "?",
            }
        )
    )
    loaded = settings.load(path)
    assert (loaded.width, loaded.area.width, loaded.gba_picture, loaded.handheld_scaler) == (
        2560,
        100,
        Handheld.ORIGINAL,
        Scaler.BOX,
    )
    path.write_text('{"volume": NaN, "area": {"height": Infinity}}')
    assert (settings.load(path).volume, settings.load(path).area.height) == (100, 288)
    path.write_text("{")
    assert settings.load(path) == Settings()


def test_an_old_picture_shift_becomes_a_signal_position(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"area": {"shift_x": -19, "shift_y": -5, "width": 98}}))
    loaded = settings.load(path)
    assert loaded.signal == TvSignal(-19, -5)
    assert loaded.area == PictureArea(0, 0, 98, 240)
    path.write_text(json.dumps({"area": {"shift_x": -80, "shift_y": 4}}))
    loaded = settings.load(path)
    assert loaded.signal == TvSignal(-57, 1)
    assert loaded.area == PictureArea(-23, 3)
    path.write_text(json.dumps({"signal": {"x": 3, "width": 10}}))
    assert settings.load(path).signal == TvSignal(3, 0, 80)
    settings.save(replace(loaded, area=PictureArea(-3, -3)), path)
    assert settings.load(path).area == PictureArea(-3, -3)


def test_a_50_hz_signal_is_kept_apart(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    assert settings.load(path).signal_50 is None
    chosen = Settings(signal=TvSignal(-19, -5), signal_50=TvSignal(8, 20, 95))
    settings.save(chosen, path)
    assert settings.load(path) == chosen
    path.write_text(json.dumps({"signal_50": {"x": 500, "y": -90, "width": 1}}))
    assert settings.load(path).signal_50 == TvSignal(24, -35, 80)
    path.write_text(json.dumps({"signal": {"y": -5}, "signal_50": 3}))
    assert settings.load(path).signal_50 is None


def test_handheld_pictures() -> None:
    assert handheld_picture(Handheld.ORIGINAL, 240, 160, 240) == Picture(0.75)
    assert handheld_picture(Handheld.FULL, 240, 160, 240) == Picture(1.0, 213)
    assert handheld_picture(Handheld.STRETCHED, 240, 160, 240) == Picture(1.0, 240)
    assert round(handheld_picture(Handheld.FULL, 160, 144, 240).width_share, 4) == 0.8333


def test_picture_area_moves_and_shrinks() -> None:
    area = place_area(PictureArea(shift_x=10, shift_y=2, width=90, height=216), 2560, 240)
    assert (area.x, area.y, area.width, area.height) == (128 + 26, 14, 2304, 216)
    assert place_area(PictureArea(height=288), 2560, 240).height == 240
    assert shader_parameters(area, Picture())["TP_LINES"] == "0"


def test_retroarch_files(tmp_path: Path) -> None:
    launch = Launch(
        core=tmp_path / "core.so",
        content=None,
        mode=MODE,
        area=place_area(PictureArea(), 2560, 240),
        picture=Picture(),
        monitor=1,
        saves=tmp_path / "saves",
        states=tmp_path / "states",
        bios=tmp_path / "bios",
        run_ahead=True,
        remap={"input_player1_btn_x": "23"},
        core_title="Test Core",
    )
    text = write_files(launch, tmp_path / "ra").read_text()
    assert 'network_cmd_enable = "false"' in text
    assert 'preemptive_frames_enable = "true"' in text
    assert 'config_save_on_exit = "false"' in text
    # The core of a vertical arcade game asks RetroArch to stand it upright.
    assert 'video_allow_rotate = "true"' in text
    remap = tmp_path / "ra/remaps/Test Core/Test Core.rmp"
    assert remap.read_text() == 'input_player1_btn_x = "23"\n'
    preset = (tmp_path / "ra/crt.slangp").read_text()
    names = "TP_AREA_X;TP_AREA_Y;TP_AREA_W;TP_AREA_H;TP_WIDTH;TP_LINES;TP_SHARP;TP_NATIVE_W"
    assert f'parameters = "{names}"' in preset


def test_session_plans_modes_from_the_library(home: Path) -> None:
    output = FakeOutput()
    current = Session(output)
    current.start()
    rates = sorted(round(mode.refresh, 2) for mode in output.modes)
    # Mortal Kombat II runs at 54.7 Hz, below the TV limit of 55.
    assert rates == [55.0, 59.83, 59.94, 60.1]
    library = Library(home / "library")
    game = library.games(BY_FOLDER["arcade_fbneo"])[0]
    assert current.mode_for(game).refresh == pytest.approx(55, abs=0.01)
    current.stop()
    assert output.calls == ["start", "stop"]


@pytest.mark.parametrize(
    ("name", "limits", "lines", "refresh", "moves"),
    [
        ("nintendo_gba/new.gba", TvLimits(), 240, 59.7275, 1),
        ("arcade_fbneo/bchopper.zip", TvLimits(min_refresh=50, max_lines=288), 256, 55.0176, 1),
        # A 50 Hz mode of 240 lines is always there, for the test pattern.
        ("nintendo_nes/new (Europe).nes", TvLimits(min_refresh=50), 240, 50.007, 0),
    ],
)
def test_a_game_that_is_new_since_start_gets_a_mode_of_its_own(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    limits: TvLimits,
    lines: int,
    refresh: float,
    moves: int,
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "made", [])
    monkeypatch.setattr(FakeGame, "timing", lambda _: None)
    settings.save(replace(settings.load(), limits=limits))
    output = FakeOutput()
    current = Session(output)
    current.start()
    path = home / "library/roms" / name
    path.parent.mkdir(exist_ok=True)
    path.touch()
    current.library.reload()
    game = current.library.find(name)
    assert game is not None
    for _ in range(2):  # Once is enough: the TV goes dark each time.
        current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
        mode = FakeGame.made[-1].mode
        assert mode in output.modes
        assert mode.lines == lines
        assert mode.refresh == pytest.approx(refresh, abs=0.01)
        assert output.calls.count("move") == moves
        current.finish(game)


@pytest.mark.usefixtures("home")
def test_a_game_that_was_there_at_start_moves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "timing", lambda _: None)
    output = FakeOutput()
    current = Session(output)
    current.start()
    for system in current.library.systems():
        for game in current.library.games(system):
            # What its core reports is never exactly what was planned.
            timing = current.timing_of(game)
            current.timings[game.key] = replace(timing, refresh=timing.refresh + 0.03)
            current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
            current.finish(game)
    assert "move" not in output.calls


@pytest.mark.usefixtures("home")
def test_a_rate_from_a_core_option_is_known_before_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    region = Option(
        "x_region", "Region", "auto", {"auto": "Automatic", "fast": "60 Hz"}, rates={"fast": 58.5}
    )
    nes = replace(BY_FOLDER["nintendo_nes"], offered=(region,))
    others = tuple(system for system in SYSTEMS if system.folder != nes.folder)
    monkeypatch.setattr("tubeplay.games.library.SYSTEMS", (nes, *others))
    current = Session(FakeOutput())
    current.start()
    game = replace(current.library.games(nes)[0], system=nes)
    current.timings[game.key] = GameTiming(55.5, 240)  # A European game, on Automatic.
    assert current.mode_for(game, {"x_region": "auto"}).refresh != pytest.approx(58.5, abs=0.01)
    assert current.mode_for(game, {"x_region": "fast"}).refresh == pytest.approx(58.5, abs=0.01)
    current.choices = {"x_region": "fast"}
    current._record(game, GameTiming(58.5, 240))
    assert current.timings[game.key].refresh == 55.5
    current.choices = {"x_region": "auto"}
    current._record(game, GameTiming(56.0, 240))
    assert current.timings[game.key].refresh == 56.0


@pytest.mark.usefixtures("home")
def test_a_full_disk_after_a_game_does_not_end_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def full(*_: object) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(paths, "write_atomic", full)
    monkeypatch.setattr(core_options, "_saved", lambda _: {"x": "1"})
    current = Session(FakeOutput())
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    current._record(replace(game, system=BY_FOLDER["nintendo_n64"]), GameTiming(60, 240))
    assert len(current.timings) == 1


def test_a_game_is_refused_with_a_reason(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = Session(FakeOutput())
    disc = current.library.games(BY_FOLDER["nec_pcecd"])[0]
    message = current.prepare(disc, lambda _: None)
    assert isinstance(message, str)
    assert "syscard3.pce" in message
    cartridge = current.library.games(BY_FOLDER["nintendo_nes"])[0]

    def fail(_name: str) -> Path:
        raise CoreError("no connection to the core server")

    monkeypatch.setattr(current.cores, "install", fail)
    said: list[str] = []
    message = current.prepare(cartridge, said.append)
    assert isinstance(message, str)
    assert "no connection" in message
    assert said == ["Downloading the fceumm core..."]
    (home / "library/roms/nintendo_nes/a.nes").unlink()
    assert current.prepare(cartridge, said.append) == "The game file is gone."


def test_no_library(home: Path) -> None:
    settings.save(Settings(library=str(home / "nowhere"), audio=settings.Audio.PC))
    with pytest.raises(SessionError, match="no roms folder"):
        Session(FakeOutput()).start()
    output = FakeOutput()
    Session(output).start(need_games=False)
    assert len(output.modes) == 1


class FakeDisplay:
    """GNOME, with a TV that offers one mode too many."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def state(self) -> object:
        return type("State", (), {"layout": ()})()

    def wait_for_tv(self) -> object:
        extra = type("Mode", (), {"id": "640x480@60", "width": 640, "height": 480, "refresh": 60})()
        return type("Tv", (), {"modes": (extra,)})()

    def show(self, *_: object) -> None:
        self.calls.append("show")

    def hide(self, *_: object) -> None:
        self.calls.append("hide")

    def lend(self, *_: object) -> None:
        self.calls.append("lend")


def test_a_foreign_mode_keeps_the_tv_off(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def helper(*arguments: str, data: bytes = b"") -> dict[str, object]:
        calls.append(f"helper {arguments[0]}{' with an EDID' if data else ''}")
        return {}

    monkeypatch.setattr(session, "run_helper", helper)
    output = TvOutput.__new__(TvOutput)
    output.display = FakeDisplay(calls)  # type: ignore[assignment]
    output.shown = None
    with pytest.raises(SessionError, match="640x480"):
        output.start([MODE], MODE)
    assert calls == ["helper unload", "helper load with an EDID", "hide", "helper unload"]


@pytest.mark.parametrize("extra", [True, False])
@pytest.mark.usefixtures("home")
def test_the_signal_check_says_whether_to_connect_the_tv(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, extra: bool
) -> None:
    calls: list[str] = []
    current = type("Mode", (), {"id": "2560x240@59.940"})()
    tv = type("Tv", (), {"current": current})()
    state = type("State", (), {"layout": (), "tv": lambda _: tv})()
    display = FakeDisplay(calls)
    monkeypatch.setattr(display, "state", lambda: state)
    monkeypatch.setattr(session, "Display", lambda: display)
    monkeypatch.setattr(session, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(session, "run_helper", lambda name, **_: calls.append(name))
    if not extra:
        monkeypatch.setattr(session, "unexpected_modes", lambda *_: [])
    assert session.check_signal() == int(extra)
    said = capsys.readouterr().out
    assert ("You can connect the TV" in said) is not extra
    assert ("Leave the TV unplugged" in said) is extra
    assert calls[-1] == "unload"


def test_lag_analysis() -> None:
    ms = 1_000_000
    pressed = [100 * ms, 300 * ms, 500 * ms]
    core = [[10, 1, 105 * ms], [14, 0, 160 * ms], [22, 1, 308 * ms], [40, 1, 505 * ms]]
    shown = [
        [10, 106 * ms, 112 * ms, 16_666_667, 8],
        [22, 309 * ms, 320 * ms, 16_666_667, 0],
        [40, 506 * ms, 0, 0, 0],
    ]
    result = lag.analyse(pressed, core, shown)
    assert result.lags == [12.0, 20.0]
    assert result.missed == 1
    assert result.median == 16.0


class FakeGame:
    """A game that writes one status and then runs until it is stopped."""

    status = "shown"
    returncode = 0
    # RetroArch's log.
    log = ""
    made: ClassVar[list[Launch]] = []
    placed: ClassVar[list[Area]] = []
    # The disc in the drive and the number of discs. None: no drive.
    drive: ClassVar[tuple[int, int] | None] = None

    def __init__(self, launch: Launch, _folder: Path) -> None:
        self.made.append(launch)
        self.launch = launch
        self.process = self
        self.stopped = self.first = False
        self.unmuted = 0
        # The cheat codes that were switched on while it ran.
        self.given: list[list[str]] = []

    def poll(self) -> int | None:
        return 0 if self.stopped else None

    def lease_status(self) -> str:
        return self.status

    def returned_tv(self) -> bool:
        return self.status == "returned"

    def cable_filter(self) -> str:
        return ""

    def timing(self) -> GameTiming | None:
        return GameTiming(60.0, 240)

    def log_text(self) -> str:
        return self.log

    def disc(self) -> tuple[int, int] | None:
        return self.drive

    def set_cheats(self, codes: list[str]) -> None:
        self.given.append(list(codes))

    def go_first(self) -> None:
        self.first = True

    def unmute(self) -> None:
        self.unmuted += 1

    def place(self, area: Area, _picture: Picture) -> None:
        self.placed.append(area)

    def stop(self, _timeout: float = 5) -> None:
        self.stopped = True


@pytest.mark.parametrize(
    ("status", "slow", "calls"),
    [
        ("shown", None, ["lend", "lent"]),
        (
            "failed: GNOME refused to lend the TV",
            "GNOME refused to lend the TV",
            ["lend", "lent", "show"],
        ),
    ],
)
def test_a_game_borrows_the_tv_or_says_why_not(
    home: Path, monkeypatch: pytest.MonkeyPatch, status: str, slow: str | None, calls: list[str]
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "status", status)
    monkeypatch.setattr(FakeGame, "made", [])
    output = FakeOutput()
    current = Session(output)
    current.start()
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    told: list[str] = []
    current.launch(PreparedCore(game), [], lambda: False, told.append)
    assert told == ([] if slow is None else [slow])
    assert home.exists()
    assert current.slow == slow
    assert [call.split()[0] for call in output.calls[1:]] == calls
    assert FakeGame.made[0].lease == {"TUBEPLAY_LEASE_CLOCK": "1"}
    assert (FakeGame.made[-1].lease is None) == (slow is not None)
    assert current.game is not None
    assert current.game.process.poll() is None
    assert vars(current.game)["first"]


@pytest.mark.usefixtures("home")
def test_a_dry_run_never_goes_to_the_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The desktop may be the player's own, with the real TV on it."""
    monkeypatch.setenv("TUBEPLAY_TEST_LEASE", "1")
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "status", "failed: the game did not appear on the TV")
    monkeypatch.setattr(FakeGame, "made", [])
    output = FakeOutput()
    current = Session(output)
    current.start()
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    with pytest.raises(SessionError, match="did not appear"):
        current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
    assert len(FakeGame.made) == 1
    assert not any(call.startswith("show") for call in output.calls)


def test_without_its_library_a_game_never_draws_directly(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RetroArch would then look for a display with the graphics driver's own code."""
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "made", [])
    (home / "tvlease.so").unlink()
    output = FakeOutput()
    current = Session(output)
    current.start()
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
    assert "lend" not in output.calls
    assert [launch.lease for launch in FakeGame.made] == [None]
    assert "install.sh" in str(current.slow)


def test_the_player_can_turn_the_direct_way_off(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "made", [])
    settings.save(replace(settings.load(), direct=False))
    output = FakeOutput()
    current = Session(output)
    current.start()
    told: list[str] = []
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    current.launch(PreparedCore(game), [], lambda: False, told.append)
    assert told == []
    assert home.exists()
    assert current.slow is None
    assert "lend" not in output.calls


def test_picture_settings_reach_a_running_game_once_they_settle(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(session, "ADJUST_SECONDS", 0.05)
    monkeypatch.setattr(FakeGame, "placed", [])
    current = Session(FakeOutput())
    current.start()
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
    assert home.exists()
    for lines in (1, 2, 3):
        settings.save(replace(settings.load(), area=PictureArea(shift_y=lines)))
        current.reload()
        current.adjust()
    assert FakeGame.placed == []
    time.sleep(0.06)
    current.adjust()
    current.adjust()
    assert [area.y for area in FakeGame.placed] == [3]


def test_a_filter_chosen_on_the_tv_reaches_the_running_game(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pictures: list[Filter] = []
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(
        FakeGame, "place", lambda _self, _area, shown: pictures.append(shown.filter)
    )
    assert home.exists()
    current = Session(FakeOutput())
    current.start()
    nes = BY_FOLDER["nintendo_nes"]
    current.choose_filter(nes, Filter.GENESIS_COMPOSITE)
    current.adjust()
    assert pictures == []  # No game runs.
    current.launch(PreparedCore(current.library.games(nes)[0]), [], lambda: False, lambda _: None)
    current.choose_filter(nes, Filter.NTSC_NOTCH_LOW)
    current.adjust()
    current.adjust()
    assert pictures == [Filter.NTSC_NOTCH_LOW]
    assert settings.load().filters == {}  # Only `keep` saves it.
    assert current.keep() is None
    assert settings.load().filters == {nes.folder: Filter.NTSC_NOTCH_LOW}
    current.choose_filter(nes, Filter.OFF)
    current.adjust()
    assert pictures[1:] == [Filter.OFF]
    assert current.settings.filters == {}


def test_a_handheld_scaler_chosen_on_the_tv_reaches_the_running_game(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    placed: list[Picture] = []
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "place", lambda _self, _area, shown: placed.append(shown))
    gba_dir = home / "library/roms/nintendo_gba"
    gba_dir.mkdir(parents=True, exist_ok=True)
    (gba_dir / "Advance.gba").write_bytes(b"gba")
    settings.save(
        Settings(
            library=str(home / "library"),
            gba_picture=Handheld.FULL,
            filters={"nintendo_gba": Filter.SNES_COMPOSITE},
        )
    )
    current = Session(FakeOutput())
    current.start()
    gba = current.library.games(BY_FOLDER["nintendo_gba"])[0]
    current.launch(PreparedCore(gba), [], lambda: False, lambda _: None)
    assert current.handheld_unscaled_reason(gba) == ""
    current.choose_scaler(Scaler.SHARP)
    current.adjust()
    current.choose_scaler(Scaler.FSR)
    current.adjust()
    assert [p.scaler for p in placed] == [Scaler.SHARP, Scaler.FSR]
    assert [p.filter for p in placed] == [Filter.SNES_COMPOSITE, Filter.OFF]
    assert settings.load().handheld_scaler is Scaler.BOX  # Only `keep` saves it.
    assert current.keep() is None
    assert settings.load().handheld_scaler is Scaler.FSR
    current.choose(gba_picture=Handheld.ORIGINAL)
    assert current.handheld_unscaled_reason(gba) == "Applies when shown full screen."
    current.choose(gba_picture=Handheld.FULL, area=PictureArea(height=180))
    assert current.handheld_unscaled_reason(gba) == "Picture height matches the handheld."


def test_a_game_gets_its_sound_when_the_tvs_output_is_back(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    assert home.exists()

    def looks(*there: bool, seconds: float = 60.0) -> list[int]:
        """Return how often the game was unmuted by the end of each look."""
        monkeypatch.setattr(session, "SILENT_SECONDS", seconds)
        current = Session(FakeOutput())
        current.start()
        seen = iter(there)
        current.audio.sink = "tv"
        monkeypatch.setattr(current.audio, "back", lambda: next(seen))
        game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
        current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
        running = current.game
        assert isinstance(running, FakeGame)
        assert running.launch.muted
        counts = []
        for _ in there:
            current.adjust()
            counts.append(running.unmuted)
        return counts

    # Its sound follows a moment later. RetroArch's command switches, so once only.
    assert looks(False, False, True, True, True) == [0, 0, 0, 1, 1]
    assert looks(True, False, True, True) == [0, 0, 0, 1]
    # A TV without sound: the game is heard on the PC then, as the player is told.
    assert looks(False, False, seconds=0.0) == [1, 1]


def test_sound_on_the_pc_is_never_held_back(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    assert home.exists()
    current = Session(FakeOutput())
    current.start()
    monkeypatch.setattr(current.audio, "back", lambda: pytest.fail("a look at the TV"))
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
    current.adjust()
    assert isinstance(current.game, FakeGame)
    assert not current.game.launch.muted


def test_the_signal_moves_once_the_player_settles(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "MOVE_SECONDS", 0.05)
    output = FakeOutput()
    current = Session(output)
    current.start()
    assert home.exists()
    assert not current.signal_moved()
    before = output.modes[0]
    settings.save(replace(settings.load(), signal=TvSignal(-19, -5)))
    current.reload()
    assert not current.signal_moved()
    time.sleep(0.06)
    assert current.signal_moved()
    current.move_signal()
    assert not current.signal_moved()
    assert output.calls == ["start", "move"]
    assert output.modes[0].v_front == before.v_front + 5


def test_the_50_hz_signal_moves_by_itself(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "MOVE_SECONDS", 0)
    settings.save(replace(settings.load(), limits=TvLimits(min_refresh=50)))
    output = FakeOutput()
    current = Session(output)
    current.start()
    assert home.exists()
    # No game of the Library runs at 50 Hz. The test pattern needs the mode.
    slow, menu = current.slow_mode, current.menu_mode
    assert slow is not None
    assert slow.slow
    assert slow in output.modes
    settings.save(replace(settings.load(), signal_50=TvSignal(0, 12)))
    current.reload()
    assert current.signal_moved()
    current.move_signal()
    assert not current.signal_moved()
    assert current.menu_mode == menu
    assert current.slow_mode is not None
    assert current.slow_mode.v_front == slow.v_front - 12
    current.show_slow(True)
    assert current.slow_shown
    current.show_slow(False)
    assert not current.slow_shown
    assert output.calls == ["start", "move", "show 50.00", "show 59.94"]


@pytest.mark.usefixtures("home")
def test_a_tv_without_50_hz_modes_keeps_the_test_pattern_at_60_hz() -> None:
    output = FakeOutput()
    current = Session(output)
    current.start()
    assert current.slow_mode is None
    current.show_slow(True)
    assert not current.slow_shown
    assert output.calls == ["start"]


def test_a_signal_chosen_on_the_tv_is_tried_before_it_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = FakeOutput()
    current = Session(output)
    current.start()
    assert home.exists()
    before = current.menu_mode
    assert before is not None
    current.choose(signal=TvSignal(0, -3))
    assert current.signal_moved()  # At once: a button said so.
    current.move_signal()
    assert current.menu_mode is not None
    assert current.menu_mode.v_front == before.v_front + 3
    assert settings.load().signal == TvSignal()
    assert current.keep() is None
    assert settings.load().signal == TvSignal(0, -3)

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(paths, "write_atomic", full)
    current.choose(signal=TvSignal())
    assert "could not be saved" in str(current.keep())
    assert settings.load().signal == TvSignal(0, -3)


@pytest.mark.usefixtures("home")
def test_the_session_keeps_what_the_pc_app_has_just_saved() -> None:
    """The PC app's message is still on its way when the player changes something."""
    playing = Session(FakeOutput())
    settings.save(replace(settings.load(), sharp=False))
    playing.choose(volume=85)
    assert playing.keep() is None
    assert (settings.load().sharp, settings.load().volume) == (False, 85)
    assert playing.settings == settings.load()
    # A later save does not bring back an older choice of its own either.
    settings.save(replace(settings.load(), volume=60))
    playing.choose(rumble=40)
    assert playing.keep() is None
    assert (settings.load().volume, settings.load().rumble) == (60, 40)


@pytest.mark.usefixtures("home")
@pytest.mark.xfail(
    raises=AssertionError,
    reason="Reading and replacing settings.json takes a millisecond, and has no lock. If "
    "anybody ever loses a setting to that: flock a file beside it in save_changes().",
)
def test_two_programs_can_save_in_the_same_millisecond(monkeypatch: pytest.MonkeyPatch) -> None:
    before, load = settings.load(), settings.load
    other = threading.Thread(
        target=lambda: settings.save_changes(before, replace(before, volume=85))
    )

    def slow_load() -> Settings:
        now = load()
        if threading.current_thread() is not other and other.ident is None:
            other.start()
            other.join(0.5)  # With a lock, it waits for its turn.
        return now

    monkeypatch.setattr(settings, "load", slow_load)
    settings.save_changes(before, replace(before, sharp=False))
    other.join()
    assert (load().volume, load().sharp) == (85, False)


def test_moving_the_signal_never_removes_the_modes_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the TV guard, that would let the dongle's PC modes through."""
    calls: list[str] = []
    monkeypatch.setattr(session, "HOTPLUG_SECONDS", 0)
    monkeypatch.setattr(session, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(session, "unexpected_modes", lambda *_: [])
    monkeypatch.setattr(session, "run_helper", lambda name, **_: calls.append(name))
    output = TvOutput.__new__(TvOutput)
    output.display = FakeDisplay(calls)  # type: ignore[assignment]
    output.layout, output.shown = (), MODE
    output.move([MODE], MODE)
    assert calls == ["hide", "load", "show"]


def test_the_sharp_way_reaches_every_kind_of_game(home: Path) -> None:
    library = Library(home / "library")
    game = library.games(BY_FOLDER["nintendo_nes"])[0]
    assert session.picture_for(Settings(), game, 230) == Picture(sharp=True)
    assert session.picture_for(Settings(sharp=False), game, 230) == Picture()
    handheld = replace(game, system=BY_FOLDER["nintendo_gba"])
    chosen = Settings(gba_picture=Handheld.STRETCHED)
    assert session.picture_for(chosen, handheld, 230) == Picture(1.0, 230, sharp=True)


def test_handheld_scalers_only_apply_when_upscaling(home: Path) -> None:
    game = Library(home / "library").games(BY_FOLDER["nintendo_nes"])[0]
    gba = replace(game, system=BY_FOLDER["nintendo_gba"])
    gb = replace(game, system=BY_FOLDER["nintendo_gb"])
    area = place_area(PictureArea(), 2560, 240)
    assert fsr_size(area, handheld_picture(Handheld.FULL, 240, 160, 240)) == (320, 213)
    assert fsr_size(area, handheld_picture(Handheld.STRETCHED, 240, 160, 240)) == (320, 240)
    assert fsr_size(area, handheld_picture(Handheld.FULL, 160, 144, 240)) == (267, 240)
    # Original size, 1:1 180-line full screen, and Super Game Boy borders stay Box.
    assert session.picture_for(Settings(handheld_scaler=Scaler.FSR), gba, 240).scaler is Scaler.BOX
    full_fsr = Settings(
        gba_picture=Handheld.FULL,
        handheld_scaler=Scaler.FSR,
        filters={"nintendo_gba": Filter.SNES_COMPOSITE},
    )
    assert session.picture_for(full_fsr, gba, 180).scaler is Scaler.BOX
    assert session.picture_for(full_fsr, gba, 180).filter is Filter.SNES_COMPOSITE
    fsr_pic = session.picture_for(full_fsr, gba, 240)
    assert fsr_pic.scaler is Scaler.FSR and fsr_pic.filter is Filter.OFF
    full_gb = Settings(
        gb_picture=Handheld.FULL,
        handheld_scaler=Scaler.SHARP,
        filters={"nintendo_gb": Filter.SNES_COMPOSITE},
    )
    sharp_pic = session.picture_for(full_gb, gb, 240)
    assert sharp_pic.scaler is Scaler.SHARP and sharp_pic.filter is Filter.SNES_COMPOSITE
    sgb = {"mgba_gb_model": "Super Game Boy", "mgba_sgb_borders": "ON"}
    assert session.picture_for(full_gb, gb, 240, sgb).scaler is Scaler.BOX
    assert (
        session.handheld_unscaled_reason(full_gb, gb.system, 240, sgb)
        == "Not available while filling the TV."
    )


def test_a_vertical_arcade_game_stands_upright(home: Path) -> None:
    """Three quarters as wide as it is tall, and never through an analog filter."""
    game = Library(home / "library").games(BY_FOLDER["nintendo_nes"])[0]
    upright = replace(game, system=BY_FOLDER["arcade_fbneo"], vertical=True)
    chosen = Settings(filters={"arcade_fbneo": Filter.GENESIS_COMPOSITE})
    picture = session.picture_for(chosen, upright, 240)
    assert picture == Picture(0.5625, sharp=True)
    area = place_area(PictureArea(), 2560, 240)
    assert capture_area(area, picture) == Area(560, 0, 1440, 240)
    assert session.picture_for(chosen, replace(upright, vertical=False), 240).filter is not (
        Filter.OFF
    )
    current = Session(FakeOutput())
    assert current.thumbnail_aspect(upright) == 3 / 4
    assert current.thumbnail_aspect(game) == 4 / 3


def test_the_shader_learns_the_width_of_a_core_that_can_draw_larger(home: Path) -> None:
    game = Library(home / "library").games(BY_FOLDER["nintendo_nes"])[0]
    n64 = replace(game, system=BY_FOLDER["nintendo_n64"])
    picture = session.picture_for(Settings(), n64, 240)
    assert picture == Picture(sharp=True, native_width=640)
    assert shader_parameters(place_area(PictureArea(), 2560, 240), picture)["TP_NATIVE_W"] == "640"


@pytest.mark.parametrize("confirmed", [True, False])
def test_the_layout_waits_unless_gnome_has_the_tv_back(
    monkeypatch: pytest.MonkeyPatch, *, confirmed: bool
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(time, "sleep", lambda seconds: calls.append(f"wait {seconds}"))
    output = TvOutput.__new__(TvOutput)
    output.display = FakeDisplay(calls)  # type: ignore[assignment]
    output.layout, output.shown = (), None
    output.show(MODE)
    assert calls == ["show", f"wait {session.SETTLE_SECONDS}"]
    calls.clear()
    output.lend()
    output.lent_to(lambda: confirmed)
    calls.clear()
    output.show(MODE)
    assert calls[:2] == (
        ["show", f"wait {session.SETTLE_SECONDS}"]
        if confirmed
        else [f"wait {session.HAND_BACK_SECONDS}", "show"]
    )
    assert not output.lent


def test_only_one_session_can_have_the_tv(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(session, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(session, "unexpected_modes", lambda *_: [])
    monkeypatch.setattr(session, "run_helper", lambda name, **_: calls.append(name))
    first, second = TvOutput.__new__(TvOutput), TvOutput.__new__(TvOutput)
    for output in (first, second):
        output.display = FakeDisplay(calls)  # type: ignore[assignment]
        output.layout, output.shown = (), None
    first.start([MODE], MODE)
    calls.clear()
    with pytest.raises(SessionError, match="another tubeplay session"):
        second.start([MODE], MODE)
    second.stop()
    assert calls == []
    first.stop()
    second.start([MODE], MODE)
    second.stop()


@pytest.mark.parametrize("folder", ["RETROARCH", "STAGE"])
@pytest.mark.parametrize(("ending", "waited"), [("returned", 1.0), ("shown", 10.0)])
def test_a_dead_session_leaves_the_tv_on_until_it_is_given_back(
    home: Path, monkeypatch: pytest.MonkeyPatch, ending: str, waited: float, folder: str
) -> None:
    """The program that holds the TV outlives the session, to end a hanging game."""
    clock = [0.0]
    unloaded: list[float] = []
    status = Path(getattr(paths, folder)) / "lease"
    status.parent.mkdir(parents=True)
    status.write_text("shown\n")

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        if clock[0] >= 1:
            status.write_text(ending)

    def gone(_group: int, _signal: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(os, "killpg", gone)
    monkeypatch.setattr(paths, "TV_LOCK", home / "lock")
    monkeypatch.setattr(session, "run_helper", lambda _: unloaded.append(clock[0]))
    with subprocess.Popen(["true"], start_new_session=True) as dead:
        session.clean_up(dead)
    assert unloaded == [pytest.approx(waited + session.HAND_BACK_SECONDS, abs=0.1)]


def test_a_dead_session_does_not_count_as_alive(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux keeps an ended program until somebody asks for its result."""
    monkeypatch.setattr(paths, "TV_LOCK", home / "lock")
    monkeypatch.setattr(session, "HAND_BACK_SECONDS", 0)
    monkeypatch.setattr(session, "run_helper", lambda _: {})
    dead = subprocess.Popen(["true"], start_new_session=True)
    os.waitid(os.P_PID, dead.pid, os.WEXITED | os.WNOWAIT)
    begun = time.monotonic()
    session.clean_up(dead)
    assert time.monotonic() - begun < 2


@pytest.mark.parametrize(
    ("chosen", "used", "warned"),
    [("speakers", "speakers", False), ("gone", None, True), ("", None, False)],
)
def test_sound_goes_to_the_chosen_output_of_the_pc(
    home: Path, monkeypatch: pytest.MonkeyPatch, chosen: str, used: str | None, *, warned: bool
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(session, "pc_sinks", lambda: {"speakers": "Speakers"})
    monkeypatch.setattr(FakeGame, "made", [])
    settings.save(replace(settings.load(), pc_sink=chosen))
    current = Session(FakeOutput())
    current.start()
    assert bool(current.warnings) == warned
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
    assert FakeGame.made[-1].audio_device == used
    assert home.exists()


@pytest.mark.usefixtures("home")
def test_a_game_starts_with_the_disc_it_was_closed_with(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "made", [])
    current = Session(FakeOutput())
    current.start()
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    kept = states.disc_path(current.library.states(game.system), game.name)

    def play(drive: tuple[int, int] | None) -> int:
        """Play the game and close it with this drive. Return the disc it started with."""
        monkeypatch.setattr(FakeGame, "drive", drive)
        current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
        assert current.finish(game) is None
        return FakeGame.made[-1].disc

    assert play(None) == 0
    assert not kept.exists()  # No drive, nothing to remember.
    assert play((1, 3)) == 0
    assert kept.read_text() == "1\n"
    assert play((0, 1)) == 1  # One disc: the file is left alone.
    assert play((0, 3)) == 1
    assert not kept.exists()
    assert play(None) == 0


def test_a_game_starts_with_the_cheats_that_were_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "RetroArch", FakeGame)
    monkeypatch.setattr(FakeGame, "made", [])
    for name in ("tvoverlay.so", "tvoverlay.json"):  # The in-game menu is there.
        (home / name).touch()
    (home / "library/roms/nintendo_nes/a.cht").write_text(
        'cheat0_desc = "Lives"\ncheat0_code = "AAAA"\n'
        'cheat1_desc = "Energy"\ncheat1_code = "BBBB+CCCC"\n'
    )
    current = Session(FakeOutput())
    current.start()
    game = current.library.games(BY_FOLDER["nintendo_nes"])[0]
    kept = cheats.record(current.library.states(game.system), game.name)

    def play() -> FakeGame:
        current.launch(PreparedCore(game), [], lambda: False, lambda _: None)
        assert isinstance(current.game, FakeGame)
        return current.game

    running = play()
    assert [cheat.name for cheat in current.cheats] == ["Lives", "Energy"]
    assert running.launch.cheats == ()
    assert running.launch.cheat_length == 255  # What the Nintendo core's parser takes.
    assert current.switch_cheats(game, {1}) is None
    assert running.given == [["BBBB+CCCC"]]
    assert kept.read_text() == "BBBB+CCCC\n"
    assert current.finish(game) is None
    assert current.switch_cheats(game, {0}) == "The game is not running"

    running = play()
    assert running.launch.cheats == ("BBBB+CCCC",)  # As the player left them.
    assert current.switch_cheats(game, {0, 1}) is None
    assert kept.read_text() == "AAAA\nBBBB+CCCC\n"
    with monkeypatch.context() as patch:
        patch.setattr(cheats, "MAX_ON", 8)
        assert current.switch_cheats(game, {0, 1}) == "Too many cheats are on"
        assert current.switch_cheats(game, {0}) is None
    assert running.given == [["AAAA", "BBBB+CCCC"], ["AAAA"]]
    # A cheat can stop a game. If the game fails, its cheats are off at the next start.
    monkeypatch.setattr(FakeGame, "returncode", 1)
    assert current.finish(game) == "The game stopped by itself.\n\nIts cheats are off now."
    assert not kept.exists()
    assert play().launch.cheats == ()
    assert current.finish(game) == "The game stopped by itself."
    monkeypatch.setattr(FakeGame, "returncode", 0)

    # An arcade game without its files runs a picture of the core's own. It
    # counts as not started, and that picture's timing is not the game's.
    arcade = current.library.games(BY_FOLDER["arcade_fbneo"])[0]
    lacking = "[libretro ERROR] [FBNeo] ROM at index 0 with name a.bin and CRC 0x1 is required\n"
    for log, fine in ((lacking, False), ("", True)):
        monkeypatch.setattr(FakeGame, "log", log)
        current.timings.pop(arcade.key, None)
        current.launch(PreparedCore(arcade), [], lambda: False, lambda _: None)
        problem = current.finish(arcade)
        assert (problem is None) == fine, problem
        assert fine or "a.bin" in str(problem)
        assert (arcade.key in current.timings) == fine

    # Without the in-game menu nobody could switch a cheat off: there are none.
    cheats.write_on(current.library.states(game.system), game.name, ["AAAA"])
    (home / "tvoverlay.so").unlink()
    assert play().launch.cheats == ()
    assert current.cheats == []
    assert current.finish(game) is None
    assert kept.read_text() == "AAAA\n"  # Left as it was.


@pytest.mark.usefixtures("home")
def test_the_player_sets_the_tvs_volume_and_mutes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    heard: list[float] = []
    monkeypatch.setattr(audio, "_set_volume", lambda _sink, volume: heard.append(volume))
    current = Session(FakeOutput())
    current.start()
    # The fixture plays through the PC: the TV has no volume to set.
    assert current.turn_volume(1) == current.mute() == session.NO_TV_SOUND
    assert (current.settings.volume, current.muted, heard) == (100, False, [])

    current.audio.sink = "tv"
    assert current.turn_volume(1) == "Volume 105%"
    assert current.turn_volume(-3) == "Volume 90%"
    assert heard == [1.05, 0.9]
    assert settings.load().volume == 100  # Not saved until `keep`.
    assert current.mute() == "Sound off"
    assert heard[-1] == 0
    current.choose(signal=TvSignal(3, 0))
    assert heard[-1] == 0  # Another setting does not bring the sound back.
    assert current.mute() == "Volume 90%"
    assert heard[-1] == 0.9
    # Turning the volume brings the sound back as well.
    current.mute()
    assert current.turn_volume(1) == "Volume 95%"
    assert (current.muted, heard[-1]) == (False, 0.95)
    assert current.keep() is None
    assert settings.load().volume == 95
    # It stops at the ends.
    for _ in range(30):
        current.turn_volume(1)
    assert current.turn_volume(1) == "Volume 150%"
    for _ in range(40):
        current.turn_volume(-1)
    assert current.turn_volume(-1) == "Volume 10%"
    # The window sets another volume: that is heard, also when the sound was off.
    assert current.keep() is None
    current.mute()
    settings.save(replace(settings.load(), direct=False))
    current.reload()
    assert (current.muted, heard[-1]) == (True, 0)
    settings.save(replace(settings.load(), volume=60))
    current.reload()
    assert (current.muted, heard[-1]) == (False, 0.6)


def test_stage_overscan_inset_centers_within_picture_area() -> None:
    from tubeplay.play.stage import StageSpec

    base = Area(0, 0, 2560, 240)
    assert stage_area(base, StageSpec(program=Path("/bin/true"), overscan=100)) == base
    assert stage_area(base, StageSpec(program=Path("/bin/true"), overscan=90)) == Area(
        128, 12, 2304, 216
    )


@pytest.mark.usefixtures("home")
@pytest.mark.parametrize("failing", ["awake", "game", "unlocked", "overlay", "audio"])
def test_session_stop_still_closes_the_game_and_switches_the_tv_off(
    monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    calls: list[str] = []

    def step(name: str) -> None:
        calls.append(name)
        if name == failing:
            raise PermissionError(13, "Permission denied")

    class FakeOverlay:
        def close(self) -> None:
            step("overlay")

    class FakeRunning:
        def stop(self) -> None:
            step("game")

    output = FakeOutput()
    current = Session(output)
    current.game = FakeRunning()  # type: ignore[assignment]
    current.overlay = FakeOverlay()  # type: ignore[assignment]
    monkeypatch.setattr(current.awake, "stop", lambda: step("awake"))
    monkeypatch.setattr(current.unlocked, "stop", lambda: step("unlocked"))
    monkeypatch.setattr(current.audio, "stop", lambda: step("audio"))
    monkeypatch.setattr(output, "stop", lambda: step("output"))

    with pytest.raises(PermissionError):
        current.stop()
    assert calls == ["awake", "game", "unlocked", "overlay", "audio", "output"]
    assert current.game is None
    assert current.overlay is None


def test_awake_stop_closes_input_before_killing_and_ignores_kill_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tubeplay.play import awake

    calls: list[str] = []

    class FakePipe:
        def close(self) -> None:
            calls.append("close")

    class CleanProcess:
        stdin = FakePipe()

        def wait(self, timeout: float | None = None) -> int:
            calls.append(f"wait:{timeout}")
            return 0

        def kill(self) -> None:
            calls.append("kill")

    helper = awake.Awake()
    helper.process = CleanProcess()  # type: ignore[assignment]
    helper.stop()
    assert calls == ["close", f"wait:{awake.STOP_SECONDS}"]
    assert helper.process is None

    # A hung helper falls back to kill, and a denied signal does not raise.
    calls.clear()
    monkeypatch.setattr(awake, "STOP_SECONDS", 0.01)

    class HungProcess:
        stdin = FakePipe()

        def wait(self, timeout: float | None = None) -> int:
            calls.append(f"wait:{timeout}")
            raise subprocess.TimeoutExpired("awake", timeout or 0)

        def kill(self) -> None:
            calls.append("kill")
            raise PermissionError(13, "Permission denied")

    helper.process = HungProcess()  # type: ignore[assignment]
    helper.stop()
    assert calls == ["close", "wait:0.01", "kill"]
    assert helper.process is None
