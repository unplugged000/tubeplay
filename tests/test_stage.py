"""How tubeplay drives native/stage/tvstage.c, with a stand-in for that program."""

import os
import stat
import struct
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_controllers import XPAD, XPAD_SDL
from tests.test_recomps import card, recomp_for
from tubeplay.base import paths
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt.picture import Area, Picture
from tubeplay.games import recomps
from tubeplay.games.recomps import Place, QuickSave, Recomp, Step
from tubeplay.input.controllers import from_sdl
from tubeplay.play import stage
from tubeplay.play.stage import Stage, StageLaunch, StageSpec, controller_lines, write_secret
from tubeplay.screens.ingame import InGameMenu, MenuSetting

# It writes down what it is given. `exit N` ends it like a game that ends by itself.
STAND_IN = """#!/bin/sh
env > {out}/environment
printf '%s\\n' "$0" "$@" > {out}/arguments
pwd > {out}/folder
while read -r line; do
    echo "$line" >> {out}/commands
    case "$line" in
    quit) exit 0 ;;
    "hold F5") echo "a state" > {data}/new && mv {data}/new {data}/states/quick.save ;;
    "exit "*) exit "${{line#exit }}" ;;
    esac
done
"""

type Start = Callable[..., Stage]


@pytest.fixture
def out(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def start(
    out: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., Stage]]:
    native = tmp_path / "native"
    native.mkdir()
    for name in ("tvstage", "tvborrow"):
        (native / name).write_text(STAND_IN.format(out=out, data=tmp_path / "data"))
        (native / name).chmod(0o755)
    monkeypatch.setattr(paths, "NATIVE", native)
    for name in ("TUBEPLAY_SIMULATED", "TUBEPLAY_OUTPUT"):  # The TV browser sets these.
        monkeypatch.delenv(name, raising=False)
    running = []

    def begin(recomp: Recomp, **options: object) -> Stage:
        data = tmp_path / "data"
        data.mkdir(exist_ok=True)
        spec = StageSpec.from_recomp(
            replace(recomp, folder="{data}"),
            Place(tmp_path / "game", data, tmp_path / "rom"),
        )
        launch = StageLaunch(
            spec=spec,
            mode=make_mode(GameTiming(60, 240)),
            area=Area(100, 8, 2300, 224),
            picture=Picture(),
        )
        made = Stage(replace(launch, **options), tmp_path / "stage")  # type: ignore[arg-type]
        running.append(made)
        return made

    yield begin
    for made in running:
        made.process.kill()
        made.process.wait()


def lines_of(path: Path, count: int = 1) -> list[str]:
    """Return the lines of a file that the stand-in writes, once there are enough."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        found = path.read_text().splitlines() if path.exists() else []
        if len(found) >= count:
            return found
        time.sleep(0.005)
    raise AssertionError(f"{path.name} has too few lines")


def say(game: Stage, *lines: str) -> None:
    with game.log.open("a") as log:
        log.write("".join(f"{line}\n" for line in lines))


def later(game: Stage, seconds: float) -> None:
    """Let the stage see that time has passed."""
    game._looked -= seconds
    game.tick()


def given(out: Path) -> dict[str, str]:
    lines_of(out / "commands")  # The environment is complete before the first command.
    pairs = (line.partition("=") for line in (out / "environment").read_text().splitlines())
    return {name: value for name, _, value in pairs}


# --- What the program gets ---------------------------------------------------


def test_a_launch_on_the_desktop(start: Start, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SDL_VIDEODRIVER", "wayland")
    monkeypatch.setenv("SDL_SOMETHING", "of the desktop")
    recomp = replace(recomp_for(b""), arguments=("--rom", "{original}"), screen=(1280, 960))
    start(recomp, monitor=1, audio_device="the-tv")
    made = given(out)
    assert lines_of(out / "arguments") == [
        str(paths.NATIVE / "tvstage"),
        str(out / "game"),
        "--rom",
        str(out / "rom"),
    ]
    assert lines_of(out / "folder") == [str(out / "data")]
    assert made["TUBEPLAY_STAGE_SIZE"] == "1280x960"
    assert made["TUBEPLAY_STAGE_AREA"] == "100,8,2300,224"
    assert made["TUBEPLAY_OUTPUT"] == "1"
    assert made["PULSE_SINK"] == made["PIPEWIRE_NODE"] == "the-tv"
    assert made["SDL_VIDEODRIVER"] == "x11"
    assert "SDL_SOMETHING" not in made
    assert "TUBEPLAY_LEASE_MODE" not in made
    assert lines_of(out / "commands") == ["start"]


def test_a_game_that_is_not_made_for_60_hz_is_told_the_rate(start: Start, out: Path) -> None:
    game = start(replace(recomp_for(b""), refresh=57.524))
    assert float(given(out)["TUBEPLAY_STAGE_REFRESH"]) == game.launch.mode.refresh


def test_a_launch_on_the_borrowed_tv(start: Start, out: Path) -> None:
    overlay = out / "overlay"
    start(recomp_for(b""), lease={"TUBEPLAY_LEASE_CONNECTOR": "HDMI-1"}, overlay=overlay)
    made = given(out)
    program, stage_program, *_ = lines_of(out / "arguments")
    assert program == str(paths.NATIVE / "tvborrow")
    assert stage_program == str(paths.NATIVE / "tvstage")
    # The menu is drawn before the picture goes to the TV.
    assert made["VK_INSTANCE_LAYERS"] == "VK_LAYER_TUBEPLAY_overlay:VK_LAYER_TUBEPLAY_lease"
    assert made["TUBEPLAY_LEASE_MODE"].startswith("2560x240@")
    assert made["TUBEPLAY_LEASE_MARGIN"] == "2"
    assert "TUBEPLAY_STAGE_REFRESH" not in made
    assert made["TUBEPLAY_LEASE_CONNECTOR"] == "HDMI-1"
    assert made["TUBEPLAY_OVERLAY"] == str(overlay)
    assert "TUBEPLAY_OUTPUT" not in made


def test_a_muted_game_waits_for_the_sound_output(start: Start, out: Path) -> None:
    game = start(recomp_for(b""), muted=True)
    say(game, "[stage] first picture")
    later(game, 100)
    assert game.curtain() == stage.STARTING
    assert not (out / "commands").exists()
    game.unmute()
    game.unmute()
    game.pause()
    assert lines_of(out / "commands", 2) == ["start", "pause"]


def test_only_the_player_can_read_the_key_to_the_screen(tmp_path: Path) -> None:
    path = tmp_path / "deep/authority"
    write_secret(path)
    first = path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    # The format of an X authority file: any address, any screen, one key of 16 bytes.
    assert struct.unpack_from(">HHHH", first) == (0xFFFF, 0, 0, 18)
    assert first[8:26] == b"MIT-MAGIC-COOKIE-1"
    assert len(first) == 8 + 18 + 2 + 16
    write_secret(path)
    assert path.read_bytes() != first


def test_the_game_does_not_see_the_menu_buttons() -> None:
    layout = from_sdl(XPAD_SDL, XPAD)
    lines = controller_lines(recomp_for(b""), [(XPAD, layout), (XPAD, layout)])
    assert "\n" not in lines  # Two of one model need one line.
    names = {part.partition(":")[0] for part in lines.split(",")[2:]}
    assert {"a", "start", "leftx"} <= names
    assert not {"back", "guide"} & names
    # SDL 2 and 3 name the controller differently here. Zero fits both.
    assert lines[4:8] == "0000"
    assert controller_lines(recomp_for(b""), [(XPAD, {})]) == ""


# --- The way through a launcher ----------------------------------------------


def test_the_curtain_goes_up_when_the_game_has_a_picture(start: Start) -> None:
    game = start(replace(recomp_for(b""), settles=2.0))
    assert game.curtain() == stage.STARTING
    later(game, 5)
    assert game.curtain() == stage.STARTING
    say(game, "[stage] first picture")
    later(game, 0)
    later(game, 1)
    assert game.curtain() == stage.STARTING
    later(game, 1.5)
    assert game.curtain() is None


def test_a_slow_game_says_how_to_leave(start: Start) -> None:
    game = start(recomp_for(b""))
    later(game, stage.SLOW_SECONDS + 1)
    assert game.curtain() == stage.VERY_SLOW


@pytest.mark.xfail(
    raises=AssertionError,
    reason="The World Is Not Enough compiles for tens of seconds at its first start, and the "
    "TV can say that something may be wrong. To do: a longer SLOW_SECONDS for a first start.",
)
def test_a_long_first_start_does_not_look_like_a_fault(start: Start) -> None:
    game = start(replace(recomp_for(b""), made="made.bin"))
    later(game, 60)
    assert game.curtain() == stage.FIRST_START


def test_the_steps_come_in_turn_and_not_during_a_pause(start: Start, out: Path) -> None:
    steps = (Step(1.0, "key Return"), Step(2.0, "click 1,2"))
    game = start(replace(recomp_for(b""), steps=steps))
    say(game, "[stage] first picture")
    later(game, 0)
    later(game, 1.1)
    later(game, 1.1)
    game.pause()
    later(game, 60)
    game.resume()
    assert lines_of(out / "commands", 4) == ["start", "key Return", "pause", "resume"]
    later(game, 1)
    later(game, 0)
    assert lines_of(out / "commands", 5)[-1] == "click 1,2"
    assert game.curtain() is None


def test_the_first_start_waits_for_the_games_files(start: Start, out: Path) -> None:
    recomp = replace(recomp_for(b""), made="made.bin", first_steps=(Step(1.0, "click 5,5"),))
    game = start(recomp)
    assert game.curtain() == stage.FIRST_START
    say(game, "[stage] first picture")
    later(game, 0)
    later(game, 1.1)
    later(game, 5)
    assert lines_of(out / "commands", 2) == ["start", "click 5,5"]
    # It made nothing, so it is told again.
    later(game, stage.RETRY_SECONDS)
    later(game, 1.1)
    assert lines_of(out / "commands", 3) == ["start", "click 5,5", "click 5,5"]
    (out / "data/made.bin").touch()
    later(game, 0.1)
    later(game, 0.1)
    assert game.curtain() is None
    # The next start asks nothing.
    game.stop()
    (out / "commands").unlink()
    again = start(recomp)
    say(again, "[stage] first picture")
    later(again, 0)
    later(again, 2)
    assert again.curtain() is None
    assert lines_of(out / "commands") == ["start"]


def test_the_way_out_of_a_launcher_comes_after_the_games_files(start: Start, out: Path) -> None:
    recomp = replace(recomp_for(b""), made="made.bin", then=(Step(3.0, "key Return"),))
    game = start(recomp)
    say(game, "[stage] first picture")
    later(game, 0)
    later(game, 5)
    assert game.curtain() == stage.FIRST_START
    (out / "data/made.bin").touch()
    later(game, 0.1)
    later(game, 1)
    assert lines_of(out / "commands") == ["start"]
    later(game, 2.1)
    assert lines_of(out / "commands", 2) == ["start", "key Return"]
    later(game, 0.1)
    assert game.curtain() is None


def test_the_last_step_is_repeated_until_the_game_itself_runs(start: Start, out: Path) -> None:
    recomp = replace(recomp_for(b""), steps=(Step(1.0, "key Return"),), thread="pytest-game")
    game = start(recomp)
    say(game, f"[stage] the game is process {os.getpid()}", "[stage] first picture")
    assert game.game_process == os.getpid()
    later(game, 0)
    for _ in range(3):
        later(game, 1.1)
        later(game, 0)
    assert lines_of(out / "commands", 4) == ["start", *["key Return"] * 3]
    assert game.curtain() == stage.STARTING
    own = Path("/proc/self/task") / str(os.getpid()) / "comm"
    name = own.read_text()
    own.write_text("pytest-game 1")
    try:
        later(game, 1.1)
        later(game, 0)
        assert game.curtain() is None
    finally:
        own.write_text(name)


# --- During the game and after it --------------------------------------------


def test_only_a_new_place_moves_the_picture(start: Start, out: Path) -> None:
    game = start(recomp_for(b""))
    game.place(game.launch.area, game.launch.picture)
    game.place(Area(1, 2, 3, 4), game.launch.picture)
    assert lines_of(out / "commands", 2) == ["start", "area 1,2,3,4"]


def test_stopping_is_no_problem(start: Start) -> None:
    game = start(recomp_for(b""))
    say(game, "[stage] failed: something")
    game.stop()
    assert game.process.returncode == 0
    assert game.problem() is None
    game.command("start")  # Nobody listens any more, and nothing happens.


@pytest.mark.parametrize(
    ("code", "lines", "problem"),
    [
        (0, (), None),
        (1, (), "The game did not start."),
        (1, ("no ROM",), "The game did not start.\n\nno ROM"),
        (139, ("[stage] first picture", "x"), "The game crashed."),
        (139, ("x",), "The game crashed while starting."),
        (
            1,
            ("[stage] failed: the graphics card stopped", "last words"),
            "The game did not start.\n\nthe graphics card stopped",
        ),
        (
            127,
            (
                "./game: error while loading shared libraries: "
                "libSDL2_mixer-2.0.so.0: cannot open shared object file: No such file or directory",
            ),
            "The game did not start.\n\nMissing library libSDL2_mixer-2.0.so.0 "
            "(install libsdl2-mixer-2.0-0).",
        ),
        (
            127,
            (
                "./runner: error while loading shared libraries: "
                "libGL.so.1: wrong ELF class: ELFCLASS64",
            ),
            "The game did not start.\n\nMissing library libGL.so.1 "
            "(install libgl1 (or libgl1:i386 for 32-bit games)).",
        ),
        (
            127,
            (
                "./game: error while loading shared libraries: "
                "libfoo.so.1: cannot open shared object file",
            ),
            "The game did not start.\n\nMissing library libfoo.so.1.",
        ),
    ],
)
def test_why_a_game_ended(
    start: Start, code: int, lines: tuple[str, ...], problem: str | None
) -> None:
    game = start(recomp_for(b""))
    say(game, *lines)
    game.command(f"exit {code}")
    game.process.wait(5)
    assert game.problem() == problem


# --- tubeplay's own menu -----------------------------------------------------


@pytest.mark.parametrize("has_states", [False, True])
def test_the_menu_of_a_recomp(tmp_path: Path, has_states: bool) -> None:
    menu = InGameMenu(
        *("A Game", "Recomps", tmp_path, "a-game"),
        has_options=False,
        has_states=has_states,
        has_reset=False,
    )
    menu.set_settings([MenuSetting("sound", "Sound", "On")])
    # Not the game's own settings: a controller does not get through them safely.
    assert [title for title, _ in menu.main_items] == [
        "Resume",
        *(("Save State", "Load State") if has_states else ()),
        *("Settings", "Relaunch", "Close Game"),
    ]


# --- Save states -------------------------------------------------------------

QUICK = QuickSave("{data}/states/quick.save", save="F5", load="F9")


def test_a_state_is_the_games_quick_save(start: Start, out: Path, tmp_path: Path) -> None:
    game = start(replace(recomp_for(b""), quick_save=QUICK))
    game.pause()
    quick, slot = tmp_path / "data/states/quick.save", tmp_path / "library/a-game.state3"
    quick.parent.mkdir()
    quick.write_text("an old one")
    assert game.save_state(slot)
    assert slot.read_text() == "a state\n"
    assert game.paused

    game.resume()
    slot.write_text("from the slot")
    game.load_state(slot)
    assert quick.read_text() == "from the slot"
    assert slot.exists()
    assert lines_of(out / "commands", 7) == [
        *("start", "pause", "resume", "hold F5", "pause", "resume", "hold F9"),
    ]


@pytest.mark.xfail(
    raises=AssertionError,
    reason="The first state removes a quick save that the player made in the game's window on "
    "the PC, and so does a loaded one. To do: put it aside, and back afterwards.",
)
def test_the_players_own_quick_save_survives(start: Start, tmp_path: Path) -> None:
    game = start(replace(recomp_for(b""), quick_save=QUICK))
    quick = tmp_path / "data/states/quick.save"
    quick.parent.mkdir()
    quick.write_text("the player's own")
    game.pause()
    assert game.save_state(tmp_path / "slot")
    assert quick.exists() and quick.read_text() == "the player's own"


def test_a_state_is_complete_when_it_grows_no_more(
    start: Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An emulator that writes slowly must not be stopped in the middle of it."""
    game = start(replace(recomp_for(b""), quick_save=QUICK))
    quick = tmp_path / "data/states/quick.save"
    quick.parent.mkdir()
    sizes = [b"", b"a", b"a st", b"a state", b"a state", b"too late"]

    def wait(_: float) -> None:
        quick.write_bytes(sizes.pop(0))

    monkeypatch.setattr(game, "command", lambda _: None)
    monkeypatch.setattr(time, "sleep", wait)
    assert game.save_state(tmp_path / "slot")
    assert (tmp_path / "slot").read_bytes() == b"a state"


def test_an_emulators_reset_and_what_it_does_late(start: Start, out: Path) -> None:
    game = start(recomp_for(b""))
    spec = replace(game.launch.spec, reset="F12")
    game.launch = replace(game.launch, spec=spec)
    game._late = Step(10.0, "key comma")
    game.tick()
    game._ran = 9.0
    later(game, 0.5)
    game.pause()
    later(game, 5)  # The game does not run.
    game.resume(reset=True)
    later(game, 2)
    later(game, 20)
    assert lines_of(out / "commands", 5) == ["start", "pause", "resume", "key F12", "key comma"]


def test_a_loaded_state_brings_its_own_pak(start: Start, out: Path, tmp_path: Path) -> None:
    """The key is for the next pak. It would take the state's Rumble Pak out again."""
    game = start(replace(recomp_for(b""), quick_save=QUICK))
    (tmp_path / "data/states").mkdir()
    (tmp_path / "slot").touch()
    game._late = Step(10.0, "key comma")
    later(game, 4)
    game.load_state(tmp_path / "slot")
    later(game, 20)
    game.command("key Return")
    assert lines_of(out / "commands", 3) == ["start", "hold F9", "key Return"]


def test_a_game_that_saves_nothing(
    start: Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stage, "SAVE_SECONDS", 0.05)
    game = start(replace(recomp_for(b""), quick_save=replace(QUICK, save="F1")))
    game.pause()
    assert not game.save_state(tmp_path / "slot")
    assert game.paused


def test_a_3ds_game_keeps_its_state_under_its_number(tmp_path: Path) -> None:
    game = tmp_path / "game.3ds"
    game.write_bytes(card())
    place = Place(tmp_path / "program", tmp_path / "data", game)
    quick = StageSpec.from_recomp(recomps.UPRISING, place).quick_save
    assert quick is not None
    assert quick.file == f"{tmp_path}/data/states/0004000000030100/1.state"
