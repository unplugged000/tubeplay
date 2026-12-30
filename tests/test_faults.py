"""One evening with the TV, again and again, with something wrong at every step.

Whatever fails, the session must end by itself, with the TV off, no game left
running, and a last word for the PC app. See world.py.
"""

import signal
import sys
from pathlib import Path
from unittest.mock import ANY

import pytest

pytest.importorskip("gi")

from tests.world import ALWAYS, FAULTS, evening
from tubeplay import __main__
from tubeplay.base import settings
from tubeplay.base.timing import TvSignal
from tubeplay.play import lag, session

EVERY = sorted({fault for faults in FAULTS.values() for fault in faults} | set(ALWAYS))


def steps_of(monkeypatch: pytest.MonkeyPatch, home: Path) -> list[str]:
    """Return the steps of a good evening. A broken one would test nothing."""
    world = evening(monkeypatch, home)
    assert world.problems() == []
    assert len(world.games) == 3
    return world.steps


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "library/roms/nintendo_nes/a.nes"
    path.parent.mkdir(parents=True)
    path.touch()
    return tmp_path


def test_a_good_evening(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = evening(monkeypatch, home)
    assert world.problems() == []
    assert not world.calibrating
    states = [report["state"] for report in world.reports]
    game = ["starting game", "playing", "browsing"]
    # The last news from the game list is the signal that the player kept on the TV.
    assert states == ["starting", "browsing", *game * 3, "browsing", "stopped"]
    assert [game.launch.lease is not None for game in world.games] == [True, False, False]
    # Each started without sound, and got it once the TV's output was there.
    assert all(game.launch.muted and not game.muted for game in world.games)
    # The test pattern went to a 50 Hz mode, which then got a signal of its own:
    # 12 lines down, where it had followed the 60 Hz one to 5 lines up.
    slow = [mode for mode in world.shown if mode.slow]
    assert [round(mode.refresh) for mode in slow] == [50, 50, 50]
    assert slow[2] == slow[1]  # The signal screen showed the same one.
    assert slow[0].v_front - slow[1].v_front == 5 + 12
    # The game list came back at 60 Hz, with its signal where it was.
    before = world.shown[world.shown.index(slow[0]) - 1]
    assert not before.slow
    # On the TV, the player moved the signal a line down and kept it. A step
    # to the right got no answer: the TV went back, and nothing was saved.
    kept, tried, back = world.shown[-3:]
    assert kept.v_front == before.v_front - 1
    assert tried.h_front < kept.h_front
    assert back == kept
    assert settings.load().signal == TvSignal(-19, -4)
    told = [report["settings"] for report in world.reports if "settings" in report]
    assert told == [{"signal": {"x": -19, "y": -4, "width": 100}, "signal_50": ANY}]
    # Before the first game, the player made the TV louder with the controller,
    # and switched the sound off and on. The volume was saved when the game began.
    assert world.volumes[:4] == [1.0, 1.05, 0.0, 1.05]
    assert world.told == [{"volume": 105}]
    assert settings.load().volume == 105
    assert world.volumes[-1] == 0.4  # What the sound card had before the session.


@pytest.mark.parametrize("fault", EVERY)
def test_any_step_can_fail(home: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    steps = steps_of(monkeypatch, home)
    wrong = []
    for number, kind in enumerate(steps):
        if fault not in (*FAULTS[kind], *ALWAYS):
            continue
        where = f"step {number}, {kind} {fault}, after {steps[max(0, number - 3) : number]}"
        world = evening(monkeypatch, home, number, fault)
        wrong += [f"{where}: {problem}" for problem in world.problems()]
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(
    ("kind", "fault"),
    [
        (kind, fault)
        for kind in ("game", "place", "core", "disk", "sound")
        for fault in FAULTS[kind]
    ],
)
def test_a_small_failure_does_not_end_the_session(
    home: Path, monkeypatch: pytest.MonkeyPatch, kind: str, fault: str
) -> None:
    steps = steps_of(monkeypatch, home)
    for number in (number for number, name in enumerate(steps) if name == kind):
        world = evening(monkeypatch, home, number, fault)
        assert world.reports[-1]["state"] == "stopped", world.reports


def test_another_monitor_may_come_or_go_at_any_time(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GNOME refuses a layout that was made from an older list of monitors."""
    for number in range(len(steps_of(monkeypatch, home))):
        world = evening(monkeypatch, home, number, "hotplug")
        assert world.reports[-1]["state"] == "stopped", world.reports
        assert all(report.get("problem") is None for report in world.reports)


def test_the_game_list_does_not_move_to_the_pc(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """GNOME puts a window on another monitor when its own has gone."""
    world = evening(monkeypatch, home, unplug=True)
    assert world.reports[-1] == {"state": "failed", "message": "The TV output was disconnected"}
    assert len(world.script) > 5  # It did not take long.
    assert world.problems() == []


def test_a_missing_helper_is_named(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing was switched on, so there is no TV to warn about."""
    world = evening(monkeypatch, home, installed=False)
    assert world.reports[-1]["state"] == "failed"
    assert str(world.reports[-1]["message"]).startswith("tubeplay is not installed yet")


@pytest.mark.parametrize("command", ["signal", "lag"])
@pytest.mark.parametrize("name", [signal.SIGTERM, signal.SIGHUP])
def test_a_closed_terminal_lets_a_command_clean_up(
    monkeypatch: pytest.MonkeyPatch, command: str, name: signal.Signals
) -> None:
    cleaned = []

    def work() -> int:
        try:
            signal.raise_signal(name)
        finally:
            cleaned.append(command)
        return 0

    monkeypatch.setattr(session, "check_signal", work)
    monkeypatch.setattr(lag, "main", work)
    monkeypatch.setattr(sys, "argv", ["tubeplay", command])
    before = signal.signal(name, signal.default_int_handler)
    try:
        with pytest.raises(SystemExit):
            __main__.main()
    finally:
        signal.signal(name, before)
    assert cleaned == [command]
