"""Taking over changes in tubeplay's own code. See tubeplay/screens/live.py."""

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_saver import Clock, make_app
from tubeplay.base import settings
from tubeplay.base.settings import Settings
from tubeplay.games.library import Game
from tubeplay.games.systems import BY_FOLDER
from tubeplay.screens import live, tv

ON = Settings(live_code=True)
GAME = Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game")


class Trial:
    """A Python that tries the new code, until the test says how that went."""

    def __init__(self) -> None:
        self.status: int | None = None
        self.killed = False

    def poll(self) -> int | None:
        return self.status

    def kill(self) -> None:
        self.killed = True

    def wait(self) -> None:
        """Do nothing."""


def test_new_code_is_taken_only_when_it_stands_still_and_runs(tmp_path: Path) -> None:
    clock, trials = Clock(), list[Trial]()
    file = tmp_path / "a.py"
    file.write_text("1")

    def attempt() -> Any:
        trials.append(Trial())
        return trials[-1]

    def after(seconds: float) -> live.Version | None:
        clock.now += seconds
        return code.ready()

    code = live.Code(tmp_path, live.version_of(tmp_path), clock, attempt)
    assert after(10) is None
    assert not trials
    file.write_text("two")
    assert after(1) is None
    file.write_text("three")  # Another edit, before the first has settled.
    assert after(1) is None
    assert not trials
    assert after(1) is None
    assert len(trials) == 1
    file.write_text("the fourth")  # And one during the trial.
    assert after(1) is None
    assert trials[0].killed
    assert after(1) is None
    trials[1].status = 1
    assert after(1) is None
    assert after(60) is None  # It fails, and is not tried again.
    assert len(trials) == 2
    file.write_text("the fifth one")
    after(1)
    after(1)
    trials[2].status = 0
    assert after(1) == live.version_of(tmp_path)
    assert code.ready() == live.version_of(tmp_path)


def test_an_edit_that_is_taken_back_is_no_news(tmp_path: Path) -> None:
    clock = Clock()
    file = tmp_path / "a.py"
    file.write_text("1")
    before = file.stat()
    code = live.Code(tmp_path, live.version_of(tmp_path), clock, lambda: pytest.fail("a trial"))
    file.write_text("22")
    clock.now += 1
    assert code.ready() is None
    file.write_text("1")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    for _ in range(4):
        clock.now += 1
        assert code.ready() is None


IN_A_COPY = """
from pathlib import Path
from tubeplay.screens import live, tv
from tubeplay.screens.browser import Action

FILE = Path("tubeplay/screens/ingame.py")

def edit(old, new):
    text = FILE.read_text()
    assert text.count(old) == 1, old
    FILE.write_text(text.replace(old, new))

app = tv.TvApp.__new__(tv.TvApp)
app._make_menu = lambda _: tv.InGameMenu("Game", "System", Path("x"), "Game", has_options=False)
app._fill_menu = lambda *_: None
first, menu = type(app), app._make_menu(None)
menu.act(Action.UP)
menu.act(Action.UP)

edit('("Relaunch", "")', '("Start Over", "")')
fresh = app._renew_menu(None, None, menu)
assert fresh is not menu
assert fresh.main_items[fresh.main_cursor][0] == "Start Over"
assert isinstance(app, tv.TvApp) and type(app) is not first
assert fresh.act(Action.UP) is None and fresh.act(Action.BACK).kind is tv.CommandKind.RESUME

second = type(app)
edit("items = self.main_items\\n        list_x", "items = self.no_such_items\\n        list_x")
assert app._renew_menu(None, None, fresh) is fresh
assert type(app) is second is tv.TvApp
assert len(fresh.render()) == 320 * 240 * 4
assert app._renew_menu(None, None, None) is None
print("done")
"""


def test_the_menu_of_a_running_game_takes_new_code_or_stays_as_it_is(tmp_path: Path) -> None:
    shutil.copytree(live.PACKAGE, tmp_path / "tubeplay", ignore=lambda *_: {"__pycache__"})
    done = subprocess.run(
        [sys.executable, "-c", IN_A_COPY], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert done.stdout == "done\n", done.stderr
    # The second edit does not run, and the log says why.
    assert "no_such_items" in done.stderr
    # The trial finds that, too, so that the menu would not even be asked to change.
    trial = [sys.executable, "-m", "tubeplay.screens.live"]
    assert subprocess.run(trial, cwd=tmp_path, capture_output=True, check=False).returncode
    assert subprocess.run(trial, cwd=live.PACKAGE.parent, check=False).returncode == 0


def test_the_game_list_makes_way_for_new_code_only_when_asked_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(chosen: Settings, *, new: bool = True, pattern: bool = False) -> str | None:
        app = make_app(tmp_path, Clock(), [])
        vars(app.session)["settings"] = chosen
        app.code = SimpleNamespace(ready=lambda: (("a", 1, 1),) if new else None)  # type: ignore[assignment]
        app.pattern = pattern
        monkeypatch.setattr(app, "draw", lambda: None)
        app.run()
        return app.again

    assert run(ON) == ""
    assert run(ON, new=False) is None
    assert run(Settings()) is None
    assert run(ON, pattern=True) is None  # The player is placing the signal.


def test_relaunch_takes_the_new_code_along(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def play(chosen: Settings) -> tuple[int, str | None]:
        app = make_app(tmp_path, Clock(), [])
        vars(app.session)["settings"] = chosen
        app.code = SimpleNamespace(ready=lambda: (("a", 1, 1),))  # type: ignore[assignment]
        ran: list[Game] = []

        def once(game: Game) -> None:
            ran.append(game)
            app.relaunch = len(ran) < 3

        monkeypatch.setattr(app, "_play_once", once)
        app.play(GAME)
        return len(ran), app.again

    assert play(ON) == (1, "nintendo_snes/Game.sfc")
    assert play(Settings()) == (3, None)


def test_a_new_session_can_start_with_a_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(tmp_path, Clock(), [])
    played: list[Game] = []
    app.session.library = SimpleNamespace(find={GAME.key: GAME}.get)  # type: ignore[assignment]
    monkeypatch.setattr(app, "draw", lambda: None)
    monkeypatch.setattr(app, "play", played.append)
    app.run(GAME.key)
    assert played == [GAME]
    app.stopping = False
    app.run("nintendo_snes/Gone.sfc")  # Straight to the game list.
    assert played == [GAME]


@pytest.fixture
def signals() -> Iterator[None]:
    kept = {name: signal.getsignal(name) for name in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    yield
    for name, handler in kept.items():
        signal.signal(name, handler)


@pytest.mark.usefixtures("signals")
def test_the_tv_is_off_before_a_new_session_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    def session(*, again: str | None, stop: bool = False, fails: bool = False) -> list[str]:
        did: list[str] = []

        class App:
            def __init__(self, *_: object, **__: object) -> None:
                self.again, self.stopping = again, stop

            def run(self, first: str) -> None:
                did.append(f"run {first}")

            def close(self) -> None:
                did.append("close")

        def switch_off() -> None:
            did.append("off")
            if fails:
                raise OSError("no answer")

        off = SimpleNamespace(start=lambda: None, stop=switch_off)
        monkeypatch.setattr(tv, "Session", lambda _: off)
        monkeypatch.setattr(tv, "TvApp", App)
        monkeypatch.setattr(tv, "load_window_library", lambda: None)
        monkeypatch.setattr(tv, "report", lambda state, **_: did.append(state))
        monkeypatch.setattr(live, "start_again", lambda first: did.append(f"again {first}"))
        tv.run_session()
        return did[1:]  # After "starting".

    monkeypatch.setenv(live.FIRST_GAME, "a/b")
    # The real `start_again` never returns, so nobody hears "stopped" then.
    assert session(again="c/d") == ["run a/b", "close", "off", "again c/d", "stopped"]
    assert live.FIRST_GAME not in os.environ  # Not once more, and not for the game.
    assert session(again=None) == ["run ", "close", "off", "stopped"]
    assert session(again="", stop=True) == ["run ", "close", "off", "stopped"]
    # With a TV that may still be on, nothing starts.
    assert session(again="", fails=True) == ["run ", "close", "off", "failed"]


def test_only_a_clear_yes_switches_it_on() -> None:
    assert settings.parse({"live_code": True}).live_code
    assert not settings.parse({"live_code": "yes"}).live_code
    assert not settings.parse({}).live_code
