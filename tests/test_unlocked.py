from typing import Any

import pytest

pytest.importorskip("gi")

from gi.repository import Gio, GLib

from tubeplay.play.unlocked import Unlocked


class FakeGnome:
    def __init__(self) -> None:
        self.asked: list[tuple[str, tuple[Any, ...]]] = []
        self.broken = False

    def call_sync(self, *arguments: Any) -> GLib.Variant | None:
        method, details = arguments[3], arguments[4]
        if self.broken:
            raise GLib.Error("nobody is there")
        self.asked.append((method, details.unpack()))
        return GLib.Variant("(u)", (41 + len(self.asked),)) if method == "Inhibit" else None


@pytest.fixture
def gnome(monkeypatch: pytest.MonkeyPatch) -> FakeGnome:
    made = FakeGnome()
    monkeypatch.setattr(Gio, "bus_get_sync", lambda _: made)
    return made


def test_gnome_is_asked_once_and_released(gnome: FakeGnome) -> None:
    unlocked = Unlocked()
    unlocked.stop()
    unlocked.start()
    unlocked.start()
    unlocked.stop()
    unlocked.stop()
    # 4 is for falling asleep, and 8 for the lock.
    wish = ("tubeplay", 0, "Games are running on the TV", 4 | 8)
    assert gnome.asked == [("Inhibit", wish), ("Uninhibit", (42,))]


def test_the_connection_stays_open(gnome: FakeGnome) -> None:
    """GNOME forgets the promise when the connection closes, which happens unheld."""
    unlocked = Unlocked()
    unlocked.start()
    assert unlocked.bus is gnome  # type: ignore[comparison-overlap]


def test_a_session_runs_without_the_promise(
    gnome: FakeGnome, capsys: pytest.CaptureFixture[str]
) -> None:
    unlocked = Unlocked()
    gnome.broken = True
    unlocked.start()
    assert "may lock during a game" in capsys.readouterr().err
    unlocked.stop()
    gnome.broken = False
    unlocked.start()
    gnome.broken = True
    unlocked.stop()
    assert "until tubeplay ends" in capsys.readouterr().err
    assert unlocked.promise is None
