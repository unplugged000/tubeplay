"""The real PC app, on a display that nobody sees. See conftest.py.

The session is a small program that says what a real one would say.
"""

import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("gi")

from gi.repository import Adw, Gdk, Gio, GLib

from tests import conftest
from tests.test_controllers import XPAD, XPAD_SDL
from tests.test_recomps import cartridge
from tubeplay.base import paths, settings
from tubeplay.base.settings import SAVER_MINUTES, Filter
from tubeplay.base.timing import TvLimits, TvSignal
from tubeplay.games import cheats, core_options, portmaster, recomps
from tubeplay.games.systems import BY_FOLDER, SYSTEMS
from tubeplay.input import evdev
from tubeplay.input.controllers import from_sdl
from tubeplay.input.pads import Pad
from tubeplay.play import onpc, session
from tubeplay.screens import setup

if Gdk.Display.get_default() is None:
    pytest.skip("gtk4-broadwayd is not installed", allow_module_level=True)

pytestmark = pytest.mark.usefixtures("window_never_waits")

# Says its lines, then does as it is told.
SESSION = """
import json, os, signal, subprocess, sys, time
for line in json.loads(sys.argv[1]):
    print(json.dumps(line), flush=True)
if sys.argv[2] == "crash":
    game = subprocess.Popen(["sleep", "60"])
    open(sys.argv[3], "w").write(str(game.pid))
    os.kill(os.getpid(), signal.SIGKILL)
for line in sys.stdin:
    with open(sys.argv[3] + ".heard", "a") as heard:
        heard.write(line)
    if line.strip() == "stop":
        break
print('{"state": "stopped"}', flush=True)
"""


class Player:
    """Runs the window, and looks at it now and then."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.helper: list[str] = []
        self.lines: list[dict[str, Any]] = [{"state": "starting"}, {"state": "browsing"}]
        self.ending = "stop"
        self.application = setup.Application()
        self.application.set_flags(Gio.ApplicationFlags.NON_UNIQUE)
        self.application.register()
        self.application.activate()
        window = self.application.get_active_window()
        assert isinstance(window, setup.Window)
        self.window = window

    def heard(self) -> list[str]:
        """Return what the session was told so far."""
        path = self.home / "game.heard"
        return path.read_text().splitlines() if path.exists() else []

    def until(self, ready: Callable[[], bool], seconds: float = 8) -> None:
        deadline = time.monotonic() + seconds
        while not ready():
            assert time.monotonic() < deadline, self.window.session.state
            timer = GLib.timeout_add(20, lambda: True)
            GLib.MainContext.default().iteration(True)
            GLib.source_remove(timer)


@pytest.fixture
def player(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Player]:
    for name in ("SETTINGS", "CONTROLLERS", "STATE", "RETROARCH", "CORE_OPTIONS"):
        monkeypatch.setattr(paths, name, tmp_path / name.lower())
    (tmp_path / "library/roms").mkdir(parents=True)
    settings.save(settings.Settings(library=str(tmp_path / "library")))
    real = subprocess.Popen
    playing: list[Player] = []

    def start(command: list[str], **options: Any) -> subprocess.Popen[bytes]:
        if "session" in command:
            told = playing[0]
            says = [json.dumps(told.lines), told.ending, str(tmp_path / "game")]
            command = [sys.executable, "-c", SESSION, *says]
        elif "pads" in command:
            command = ["sleep", "60"]
        return real(command, **options)

    def helper(*arguments: str, **_: object) -> dict[str, object]:
        if playing:
            playing[0].helper.append(arguments[0])
        return {"pci": "x", "connector": "y", "guard": True}

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(setup, "run_helper", helper)
    monkeypatch.setattr(session, "run_helper", helper)
    monkeypatch.setattr(session, "HAND_BACK_SECONDS", 0.1)
    made = Player(tmp_path)
    playing.append(made)
    yield made
    made.window.client.close()
    if made.window.session.watch:
        # Otherwise the window cleans up after its session later, when nothing
        # stands in for the real helper any more.
        GLib.source_remove(made.window.session.watch)
        made.window.session.watch = 0
    if made.window.session.process is not None:
        made.window.session.process.kill()
    made.window.destroy()


def test_the_guard_notices_slow_calls() -> None:
    """The window froze twice before there was a guard. It opened controllers itself."""
    seen: list[str] = []
    conftest.watching.append(seen.append)
    try:
        evdev.open_device("/dev/input/no-such-controller")
        time.sleep(0)
    finally:
        conftest.watching.pop()
    assert [what.split()[0] for what in seen] == ["open", "time.sleep"]


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def test_start_and_stop(player: Player) -> None:
    window = player.window
    window._start_or_stop()
    player.until(lambda: window.session.state == "browsing")
    assert window.headline.get_label() == "On the TV"
    assert window.button.get_label() == "Stop"
    window._start_or_stop()
    player.until(lambda: not window.session.running)
    assert window.headline.get_label() == "Stopped"
    assert window.button.get_label() == "Start"
    assert "unload" not in player.helper


def test_closing_the_window_stops_the_session_first(player: Player) -> None:
    window = player.window
    window._start_or_stop()
    player.until(lambda: window.session.state == "browsing")
    window.close()
    assert window.session.running
    player.until(lambda: not window.session.running)
    player.until(lambda: not window.get_mapped())
    assert window.session.state == "stopped"


def test_a_session_that_dies_leaves_no_game_and_no_tv_on(player: Player) -> None:
    window = player.window
    player.ending = "crash"
    window._start_or_stop()
    try:
        player.until(lambda: window.session.state == "failed" and not window.session.running)
        pid = int((player.home / "game").read_text())
        assert not alive(pid)
        assert player.helper[-1] == "unload"
        assert "The TV is off" in window.detail.get_label()
        assert window.button.get_label() == "Start"
    finally:
        pid = int((player.home / "game").read_text())
        if alive(pid):
            os.kill(pid, signal.SIGKILL)


def test_a_name_that_is_not_text_does_not_end_the_news(player: Player) -> None:
    """A lone surrogate stands for a byte that is not UTF-8. GTK refuses it."""
    window = player.window
    player.lines[1:1] = [{"state": "playing", "game": "Pok\udce9mon"}]
    seen: list[object] = []
    real = sys.excepthook
    sys.excepthook = lambda *error: seen.append(error[1])
    try:
        window._start_or_stop()
        player.until(lambda: window.headline.get_label() == "On the TV")
    finally:
        sys.excepthook = real
    assert [type(error) for error in seen] == [UnicodeEncodeError]


def test_a_new_signal_during_a_game_says_that_it_waits(player: Player) -> None:
    window = player.window
    player.lines.append({"state": "playing", "game": "A game"})
    window._start_or_stop()
    player.until(lambda: window.session.state == "playing")
    window.signal_rows["y"].set_value(-5)
    assert settings.load().signal.y == -5
    assert window.waiting_banner.get_revealed()


def test_50_hz_games_have_a_signal_position_of_their_own(player: Player) -> None:
    window = player.window
    rows = window.signal_rows
    rows["y"].set_value(-5)
    window.signal_kind.set_selected(1)
    # It follows the other position until it is moved, and the TV has no such mode.
    assert rows["y"].get_value() == -5
    assert settings.load().signal_50 is None
    assert not rows["y"].get_sensitive()
    window._update(replace(window.settings, limits=TvLimits(min_refresh=50)))
    window._check_signal_kind()
    assert rows["y"].get_sensitive()
    rows["y"].set_value(20)  # More than a 60 Hz mode has room for.
    rows["x"].set_value(9)
    assert settings.load().signal_50 == TvSignal(9, 20)
    assert settings.load().signal == TvSignal(0, -5)
    window.signal_kind.set_selected(0)
    assert [rows[name].get_value() for name in ("x", "y")] == [0, -5]
    rows["y"].set_value(20)
    assert settings.load().signal == TvSignal(0, 1)
    assert settings.load().signal_50 == TvSignal(9, 20)
    window.signal_kind.set_selected(1)
    assert [rows[name].get_value() for name in ("x", "y")] == [9, 20]


def change_on_the_tv(player: Player, **changes: Any) -> None:
    """Do what the session does: save, and then say so."""
    settings.save(replace(settings.load(), **changes))
    player.lines.append({"settings": "changed"})


def test_a_signal_placed_on_the_tv_reaches_the_window(player: Player) -> None:
    """The session has saved it. The window must not save its own older one later."""
    window = player.window
    change_on_the_tv(player, signal=TvSignal(-18, -4, 97), signal_50=TvSignal(3, 20))
    window._start_or_stop()
    player.until(lambda: window.settings.signal == TvSignal(-18, -4, 97))
    rows = window.signal_rows
    assert [rows[name].get_value() for name in ("x", "y", "width")] == [-18, -4, 97]
    assert window.session.state == "browsing"
    window.signal_kind.set_selected(1)
    assert [rows[name].get_value() for name in ("x", "y", "width")] == [3, 20, 100]
    assert player.heard() == []  # Nothing to reload: the session knows.
    # Another setting is saved together with what the TV chose.
    window._update(replace(window.settings, sharp=False))
    assert settings.load().signal == TvSignal(-18, -4, 97)
    assert settings.load().signal_50 == TvSignal(3, 20)


def test_the_window_keeps_what_the_session_has_just_saved(player: Player) -> None:
    """The session's message is still on its way when somebody uses the window."""
    window = player.window
    settings.save(replace(settings.load(), volume=85))
    window._update(replace(window.settings, sharp=False))
    assert (settings.load().volume, settings.load().sharp) == (85, False)


def test_a_filter_chosen_on_the_tv_shows_in_the_window(player: Player) -> None:
    window = player.window
    change_on_the_tv(player, filters={"sega_smd": Filter.GENESIS_COMPOSITE})
    window._start_or_stop()
    player.until(lambda: window.settings.filters == {"sega_smd": Filter.GENESIS_COMPOSITE})
    # The page shows the Mega Drive's filter when it opens.
    assert window.filter_row.get_selected() == list(Filter).index(Filter.GENESIS_COMPOSITE)
    assert player.heard() == []  # Nothing to reload: the session knows.


def test_a_handheld_scaler_chosen_on_the_tv_shows_in_the_window(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = player.window
    pending: list[Callable[[Any], None]] = []
    monkeypatch.setattr(setup, "_dispatch", lambda _work, deliver: pending.append(deliver))
    window._update(replace(window.settings, gba_picture=settings.Handheld.FULL))
    choose(window, "nintendo_gba")
    assert len(pending) == 1  # Background cable-filter check queued while still on Box.
    change_on_the_tv(player, handheld_scaler=settings.Scaler.FSR)
    window._start_or_stop()
    player.until(lambda: window.settings.handheld_scaler is settings.Scaler.FSR)
    assert window.scaler_row.get_selected() == list(settings.Scaler).index(settings.Scaler.FSR)
    assert window.scaler_row.get_subtitle() == settings.SCALER_CHOICES[settings.Scaler.FSR][1]
    assert player.heard() == []  # Nothing to reload: the session knows.
    assert not window.filter_row.get_sensitive()
    assert window.filter_row.get_subtitle() == "Not available with Edge-adaptive (FSR)"
    # A stale cable-filter callback from before FSR is cancelled by _Latest generation tracking.
    pending[0](False)
    assert not window.filter_row.get_sensitive()
    assert window.filter_row.get_subtitle() == "Not available with Edge-adaptive (FSR)"


def test_a_color_scheme_chosen_on_the_tv_stays_chosen(player: Player) -> None:
    """The window has no row for it, and must not save its own older one later."""
    window = player.window
    change_on_the_tv(player, scheme=settings.Scheme.MEGA_DRIVE)
    window._start_or_stop()
    player.until(lambda: window.settings.scheme is settings.Scheme.MEGA_DRIVE)
    window._update(replace(window.settings, sharp=False))
    assert settings.load().scheme is settings.Scheme.MEGA_DRIVE


def test_the_test_pattern_follows_the_kind_of_game(player: Player) -> None:
    window = player.window
    window._start_or_stop()
    player.until(lambda: window.session.state == "browsing")
    window.pattern.set_active(True)
    window.signal_kind.set_selected(1)
    window.signal_kind.set_selected(0)
    window.pattern.set_active(False)
    said = ["pattern on", "pattern on 50", "pattern on", "pattern off"]
    player.until(lambda: player.heard() == said)


def test_two_new_controllers_are_mapped_one_after_the_other(player: Player) -> None:
    window = player.window
    known = Pad(1, XPAD, from_sdl(XPAD_SDL, XPAD), custom=False)
    first = Pad(2, replace(XPAD, name="First"), {}, custom=False)
    second = Pad(3, replace(XPAD, name="Second"), {}, custom=False)
    player.until(window.get_mapped)
    window.client.pads = [known, first]
    window._show_pads()
    window.client.pads = [known, first, second]
    window._show_pads()
    dialog = window.mapping_dialog
    assert dialog is not None
    assert dialog.pad is first
    dialog.force_close()
    player.until(lambda: window.mapping_dialog is not None and window.mapping_dialog.pad is second)


def test_settings_that_cannot_take_effect_say_why(player: Player) -> None:
    window = player.window
    player.lines.append({"state": "playing", "game": "A game"})
    assert all(row.get_sensitive() and not row.get_tooltip_text() for row in window.locked)
    window._start_or_stop()
    player.until(lambda: window.session.state == "playing")
    for row in (*window.locked, *window.next_game):
        assert not row.get_sensitive()
        assert "to change this" in str(row.get_tooltip_text())
    window._start_or_stop()
    player.until(lambda: not window.session.running)
    for row in (*window.locked, *window.next_game):
        assert row.get_sensitive()
        assert not row.get_tooltip_text()


def test_the_buttons_of_a_running_game_cannot_be_changed(player: Player) -> None:
    window = player.window
    folders = [system.folder for system in SYSTEMS]

    def rows() -> list[Adw.ComboRow]:
        return window.change_rows  # A new set for each system.

    assert window.system_row.get_selected() == folders.index("nintendo_n64")
    assert all(row.get_sensitive() for row in rows())
    playing = {"state": "playing", "game": "A", "system": "sega_smd", "cable": False}
    player.lines += [{"state": "starting game", "game": "A"}, playing]
    window._start_or_stop()
    player.until(lambda: window.session.state == "playing")
    # The page shows the system of the game. That game has its buttons already.
    assert window.system_row.get_selected() == folders.index("sega_smd")
    assert not any(row.get_sensitive() for row in rows())
    assert "Close the game" in str(rows()[0].get_tooltip_text())
    # Another system is free, and stays chosen when the session reports again.
    window.system_row.set_selected(folders.index("nintendo_snes"))
    assert all(row.get_sensitive() and not row.get_tooltip_text() for row in rows())
    window._show_status(playing)
    assert window.system_row.get_selected() == folders.index("nintendo_snes")
    window.system_row.set_selected(folders.index("sega_smd"))
    assert not any(row.get_sensitive() for row in rows())
    # Before the session names the system, the game may be of any.
    window.session.state, window.playing_system = "starting game", None
    window._show_status({"state": "starting game", "game": "B"})
    window.system_row.set_selected(folders.index("nintendo_snes"))
    assert not any(row.get_sensitive() for row in rows())
    window._start_or_stop()
    player.until(lambda: not window.session.running)
    assert all(row.get_sensitive() and not row.get_tooltip_text() for row in rows())


def choose(window: setup.Window, folder: str) -> None:
    folders = [system.folder for system in SYSTEMS]
    window.filter_system.set_selected(folders.index(folder))


def test_each_system_keeps_its_own_filter(player: Player) -> None:
    window, row = player.window, player.window.filter_row
    row.set_selected(list(Filter).index(Filter.GENESIS_NOTCH_LOW))
    choose(window, "nintendo_snes")
    assert row.get_selected() == 0
    row.set_selected(list(Filter).index(Filter.SNES_COMPOSITE))
    wanted = {"sega_smd": Filter.GENESIS_NOTCH_LOW, "nintendo_snes": Filter.SNES_COMPOSITE}
    assert settings.load().filters == wanted
    choose(window, "nintendo_n64")
    assert not row.get_sensitive()
    assert "higher resolution" in (row.get_tooltip_text() or "")
    assert settings.load().filters == wanted
    choose(window, "sega_smd")
    player.until(row.get_sensitive)
    assert row.get_subtitle() == settings.FILTER_CHOICES[Filter.GENESIS_NOTCH_LOW][1]
    row.set_selected(0)
    assert settings.load().filters == {"nintendo_snes": Filter.SNES_COMPOSITE}


def test_the_window_says_when_the_core_filters_the_picture(player: Player) -> None:
    window, row = player.window, player.window.filter_row
    path = core_options.choices_file(BY_FOLDER["nintendo_snes"])
    path.parent.mkdir(parents=True)
    path.write_text('snes9x_blargg = "composite"\n')
    choose(window, "nintendo_snes")
    player.until(lambda: not row.get_sensitive())
    assert row.get_subtitle() == settings.CORE_FILTER_ON
    # During a game, the session knows better than the file.
    playing = {"state": "playing", "game": "A", "system": "nintendo_snes"}
    player.lines += [{**playing, "cable": False}]
    window._start_or_stop()
    player.until(lambda: window.session.state == "playing")
    assert row.get_sensitive()
    window._show_status({**playing, "cable": True})
    assert not row.get_sensitive()
    choose(window, "sega_smd")
    player.until(row.get_sensitive)


def test_a_sound_output_that_is_away_stays_chosen(player: Player) -> None:
    window = player.window
    window._show_sinks({"a": "Speakers", "b": "Headset"})
    window.pc_sink.set_selected(2)
    assert settings.load().pc_sink == "b"
    window._show_sinks({"a": "Speakers"})
    assert settings.load().pc_sink == "b"
    assert "not connected" in window.sink_labels[window.pc_sink.get_selected()]
    window._show_sinks({"a": "Speakers", "b": "Headset"})
    assert window.sink_labels[window.pc_sink.get_selected()] == "Headset"
    window.pc_sink.set_selected(0)
    assert settings.load().pc_sink == ""


def test_the_screen_saver_time_is_kept(player: Player) -> None:
    row = player.window.saver_row
    assert SAVER_MINUTES[row.get_selected()] == 5
    row.set_selected(SAVER_MINUTES.index(15))
    assert settings.load().screen_saver == 15
    row.set_selected(0)
    assert settings.load().screen_saver == 0


def test_the_cheat_database_is_downloaded_from_the_window(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = player.window
    player.until(window.cheats_button.get_sensitive)
    assert window.cheats_button.get_label() == "Download"
    assert window.cheats_row.get_subtitle() == "Not downloaded"
    said: list[str] = []
    monkeypatch.setattr(window, "toast", said.append)
    answers: list[int | cheats.CheatError] = [
        cheats.CheatError("no connection to the core server"),
        15386,
    ]

    def download() -> int:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        paths.CHEATS.mkdir(parents=True)
        (paths.CHEATS / "about.json").write_text('{"files": 15386, "day": "2026-12-23"}')
        return answer

    monkeypatch.setattr(cheats, "download", download)
    window.cheats_button.emit("clicked")
    assert not window.cheats_button.get_sensitive()  # One download at a time.
    player.until(window.cheats_button.get_sensitive)
    assert said == ["The cheats could not be downloaded: no connection to the core server"]
    assert window.cheats_button.get_label() == "Download"
    window.cheats_button.emit("clicked")
    player.until(window.cheats_button.get_sensitive)
    assert len(said) == 1
    assert window.cheats_button.get_label() == "Update"
    shown = window.cheats_row.get_subtitle() or ""
    assert shown == "15,386 cheat files, 2026-12-23"


def test_the_window_says_which_recomps_can_run(player: Player) -> None:
    window = player.window
    every = len(recomps.RECOMPS)
    player.until(lambda: window.recomps_row.get_subtitle() == f"0 of {every} can run")
    row = window.outlooks["super-mario-64"]
    assert row.get_subtitle() == "Add Super Mario 64 (USA) to roms/nintendo_n64"
    folder = Path(window.settings.library) / "roms/nintendo_n64"
    folder.mkdir()
    (folder / "mario.z64").write_bytes(cartridge("NSME"))
    window._show_library()
    player.until(lambda: window.recomps_row.get_subtitle() == f"1 of {every} can run")
    assert row.get_subtitle() == "Ready. The first start downloads 18 MB"


def test_a_recomps_own_settings_open_on_the_pc(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = player.window
    change = window.recomp_settings["super-mario-64"]
    assert not change.get_visible()
    monkeypatch.setattr(recomps, "installed", lambda _: True)
    folder = Path(window.settings.library) / "roms/nintendo_n64"
    folder.mkdir()
    (folder / "mario.z64").write_bytes(cartridge("NSME"))
    window._show_library()
    player.until(change.get_visible)
    assert not window.recomp_settings["twilight-princess"].get_visible()  # No original.
    said: list[str] = []
    monkeypatch.setattr(window, "toast", said.append)
    closed = threading.Event()
    played: list[tuple[str, Path]] = []

    def play(recomp: recomps.Recomp, _: object, saves: Path) -> None:
        played.append((recomp.key, saves))
        closed.wait(8)
        raise recomps.RecompError("it stopped by itself")

    monkeypatch.setattr(onpc, "play", play)
    change.emit("clicked")
    change.emit("clicked")
    # While it is open, the TV cannot start: both would write the same saves.
    assert not change.get_sensitive()
    assert not window.button.get_sensitive()
    assert window.button.get_tooltip_text() == "Close Super Mario 64 first"
    closed.set()
    player.until(window.button.get_sensitive)
    assert change.get_sensitive()
    assert played == [
        ("super-mario-64", Path(window.settings.library) / "saves/recomps/super-mario-64")
    ]
    assert said == [
        "Press Escape in the game for its settings",
        "Super Mario 64 did not open: it stopped by itself",
    ]
    # And the other way round.
    window._start_or_stop()
    player.until(lambda: window.session.state == "browsing")
    assert not change.get_sensitive()
    assert window.button.get_sensitive()


def test_portmaster_row_and_dialog_browse_install_remove(
    player: Player, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window = player.window
    player.until(lambda: window.ports_row.get_subtitle() == "None installed yet")

    archive = tmp_path / "demo.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("Demo.sh", "#!/bin/sh\necho hi\n")
        bundle.writestr("demo/data.txt", "ok")
    raw = archive.read_bytes()
    catalog = {
        "ports": {
            "demo.zip": {
                "name": "demo.zip",
                "items": ["Demo.sh", "demo"],
                "attr": {
                    "title": "Demo Port",
                    "desc": "A playable demo port.",
                    "inst": "",
                    "arch": ["x86_64"],
                    "rtr": True,
                },
                "source": {
                    "repo": "main",
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/demo.zip",
                    "md5": hashlib.md5(raw).hexdigest(),  # noqa: S324
                    "size": len(raw),
                },
            }
        }
    }
    paths.PORTMASTER.mkdir(parents=True, exist_ok=True)
    (paths.PORTMASTER / "catalog.json").write_text(json.dumps(catalog))

    def fake_download(
        url: str,
        target: Path,
        say: Any = None,
        *,
        max_bytes: int = 0,
        expected_size: int = 0,
        sha256: str = "",
        md5: str = "",
    ) -> Path:
        del url, say, max_bytes, expected_size, sha256
        assert md5 == hashlib.md5(raw).hexdigest()  # noqa: S324
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return target

    monkeypatch.setattr(portmaster, "_download", fake_download)

    dialog = setup.PortMasterDialog(
        Path(window.settings.library), window._show_library, window.toast
    )
    dialog.present(window)
    player.until(lambda: dialog.status.get_label() == "1 of 1 x86_64 ports")

    # Typing in search filters in memory without touching disk again.
    real_is_installed = portmaster.is_installed
    disk_calls = 0

    def spy_installed(entry: portmaster.PortEntry, root: Path) -> bool:
        nonlocal disk_calls
        disk_calls += 1
        return real_is_installed(entry, root)

    monkeypatch.setattr(portmaster, "is_installed", spy_installed)
    dialog.search.set_text("NoMatch")
    player.until(lambda: dialog.status.get_label() == "0 of 1 x86_64 ports")
    dialog.search.set_text("Demo")
    player.until(lambda: dialog.status.get_label() == "1 of 1 x86_64 ports")
    assert disk_calls == 0

    monkeypatch.setattr(portmaster, "is_installed", real_is_installed)

    demo_entry = next(e for e in dialog.entries if e.key == "demo")
    dialog._install(demo_entry)
    player.until(lambda: "demo" in dialog.installed)
    player.until(lambda: window.ports_row.get_subtitle() == "1 installed")
    assert (Path(window.settings.library) / "roms/ports/Demo.sh").is_file()

    dialog._remove(demo_entry)
    player.until(lambda: "demo" not in dialog.installed)
    player.until(lambda: window.ports_row.get_subtitle() == "None installed yet")
    assert not (Path(window.settings.library) / "roms/ports/Demo.sh").exists()
    dialog.close()


def test_portmaster_needs_files_flow(
    player: Player, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    window = player.window
    player.until(lambda: window.ports_row.get_subtitle() == "None installed yet")

    archive = tmp_path / "gravity.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("Gravity Circuit.sh", "#!/bin/sh\necho hi\n")
        bundle.writestr("gravitycircuit/gamedata/README.txt", "drop exe here")
    raw = archive.read_bytes()
    catalog = {
        "ports": {
            "free.zip": {
                "name": "free.zip",
                "items": ["Free.sh", "free"],
                "attr": {
                    "title": "Free Port",
                    "desc": "Ready to play.",
                    "inst": "",
                    "arch": ["x86_64"],
                    "rtr": True,
                },
                "source": {
                    "repo": "main",
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/free.zip",
                    "md5": "abc",
                    "size": 10,
                },
            },
            "gravitycircuit.zip": {
                "name": "gravitycircuit.zip",
                "items": ["Gravity Circuit.sh", "gravitycircuit"],
                "attr": {
                    "title": "Gravity Circuit",
                    "desc": "Action platformer.",
                    "inst": "Drop GravityCircuit.exe into /roms/ports/gravitycircuit/gamedata",
                    "arch": ["x86_64"],
                    "rtr": False,
                },
                "source": {
                    "repo": "main",
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/gravity.zip",
                    "md5": hashlib.md5(raw).hexdigest(),  # noqa: S324
                    "size": len(raw),
                },
            },
        }
    }
    paths.PORTMASTER.mkdir(parents=True, exist_ok=True)
    (paths.PORTMASTER / "catalog.json").write_text(json.dumps(catalog))

    def fake_download(
        _url: str,
        target: Path,
        _say: Any = None,
        **_kwargs: Any,
    ) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)

    monkeypatch.setattr(portmaster, "_download", fake_download)

    dialog = setup.PortMasterDialog(
        Path(window.settings.library), window._show_library, window.toast
    )
    dialog.present(window)
    player.until(lambda: dialog.status.get_label() == "2 of 2 x86_64 ports")

    # Filter to "Needs game files" (index 2).
    dialog.kind.set_selected(2)
    player.until(lambda: dialog.status.get_label() == "1 of 2 x86_64 ports")

    entry = next(e for e in dialog.entries if e.key == "gravitycircuit")
    dialog._install(entry)
    player.until(lambda: "gravitycircuit" in dialog.installed)
    player.until(lambda: window.ports_row.get_subtitle() == "1 installed · needs game files")
    assert dialog.states["gravitycircuit"] is portmaster.FilesState.MISSING
    assert "gravitycircuit" in dialog.expanded
    expected_dir = (Path(window.settings.library) / "roms/ports/gravitycircuit/gamedata").resolve()
    assert dialog.open_dirs["gravitycircuit"] == expected_dir

    # Place the game file and refresh local state (as happens when returning from file manager).
    (expected_dir / "GravityCircuit.exe").write_bytes(b"game")
    dialog._refresh_local()
    player.until(lambda: dialog.states.get("gravitycircuit") is portmaster.FilesState.PRESENT)
    player.until(lambda: window.ports_row.get_subtitle() == "1 installed")
    first = dialog.listbox.get_first_child()
    assert isinstance(first, Adw.ExpanderRow)
    assert first.get_subtitle() == "Files found · roms/ports/gravitycircuit/gamedata"
    dialog.close()


def test_a_volume_set_on_the_tv_reaches_the_window(player: Player) -> None:
    window = player.window
    assert window.volume.get_value() == 100
    # Only the setting, without a state: the session goes on with what it did.
    change_on_the_tv(player, volume=85)
    window._start_or_stop()
    player.until(lambda: window.settings.volume == 85)
    assert window.volume.get_value() == 85
    assert window.session.state == "browsing"
    assert window.headline.get_label() == "On the TV"
    assert player.heard() == []  # Nothing to reload: the session knows.
    window._update(replace(window.settings, sharp=False))
    assert settings.load().volume == 85


def test_rapid_filter_and_guard_changes_never_apply_stale_results(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = player.window
    dispatched: list[tuple[Callable[[], Any], Callable[[Any], None]]] = []
    monkeypatch.setattr(
        setup, "_dispatch", lambda work, deliver: dispatched.append((work, deliver))
    )

    # Switching SNES -> SMD -> SNES drops the earlier SNES check even if it returns last.
    choose(window, "nintendo_snes")
    first_snes = dispatched.pop()[1]
    choose(window, "sega_smd")
    dispatched.pop()
    choose(window, "nintendo_snes")
    second_snes = dispatched.pop()[1]
    second_snes(False)
    assert window.filter_row.get_sensitive()
    first_snes(True)
    assert window.filter_row.get_sensitive()

    # Rapid TV guard toggles serialize and coalesce bursts so the helper ends in the final state.
    seen_guards: list[str] = []

    def fake_helper(*args: str) -> dict[str, object]:
        seen_guards.append(args[1])
        return {}

    monkeypatch.setattr(setup, "run_helper", fake_helper)
    window.guard.set_active(False)
    window._guard_changed(window.guard, None)
    window.guard.set_active(True)
    window._guard_changed(window.guard, None)
    window.guard.set_active(False)
    window._guard_changed(window.guard, None)
    assert len(dispatched) == 1
    while dispatched:
        work, deliver = dispatched.pop(0)
        deliver(work())
    assert seen_guards == ["off", "off"]


def test_portmaster_stale_refresh_cannot_clobber_install_or_closed_dialog(
    player: Player, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = player.window

    def make_port(key: str, title: str, script: str) -> dict[str, object]:
        return {
            "name": f"{key}.zip",
            "items": [script, key],
            "attr": {
                "title": title,
                "desc": title,
                "inst": "",
                "arch": ["x86_64"],
                "rtr": True,
            },
            "source": {
                "repo": "main",
                "url": f"https://github.com/PortsMaster/PortMaster-New/releases/download/1/{key}.zip",
                "md5": "abc",
                "size": 10,
            },
        }

    catalog = {
        "ports": {
            "alpha.zip": make_port("alpha", "Alpha Port", "Alpha.sh"),
            "beta.zip": make_port("beta", "Beta Port", "Beta.sh"),
        }
    }
    paths.PORTMASTER.mkdir(parents=True, exist_ok=True)
    (paths.PORTMASTER / "catalog.json").write_text(json.dumps(catalog))
    # The window's own count of the games would be one more job to dispatch, now and then.
    dialog = setup.PortMasterDialog(Path(window.settings.library), lambda: None, window.toast)
    dialog.present(window)
    player.until(lambda: dialog.status.get_label() == "2 of 2 x86_64 ports")

    dispatched: list[tuple[Callable[[], Any], Callable[[Any], None]]] = []
    monkeypatch.setattr(
        setup, "_dispatch", lambda work, deliver: dispatched.append((work, deliver))
    )
    alpha, beta = sorted(dialog.entries, key=lambda entry: entry.key)

    # A focus refresh starts before install, then install finishes first; stale refresh is dropped.
    dialog._refresh_local()
    stale_work, stale_deliver = dispatched.pop(0)
    stale_local = stale_work()
    assert stale_local == ({}, {})

    def fake_install(entry: portmaster.PortEntry, root: Path) -> None:
        (root / "roms/ports").mkdir(parents=True, exist_ok=True)
        (root / "roms/ports" / entry.items[0]).write_text("#!/bin/sh\n")

    monkeypatch.setattr(portmaster, "install_port", fake_install)

    # Concurrent installs commute even when the earlier worker delivers second, and neither
    # cancels an explicit catalog refresh running at the same time.
    dialog._load(refresh=False)
    load_work, load_deliver = dispatched.pop(0)
    fetched_entries = load_work()

    dialog._install(alpha)
    alpha_work, alpha_deliver = dispatched.pop(0)
    dialog._install(beta)
    beta_work, beta_deliver = dispatched.pop(0)

    beta_result = beta_work()
    alpha_result = alpha_work()
    alpha_deliver(alpha_result)
    beta_deliver(beta_result)
    assert dialog.installed == frozenset({"alpha", "beta"})

    stale_deliver(stale_local)
    assert dialog.installed == frozenset({"alpha", "beta"})

    # The explicit catalog refresh delivers fresh entries, starts a local scan, and if another
    # port change lands mid-scan it re-scans rather than dropping the catalog update.
    load_deliver(fetched_entries)
    assert len(dispatched) == 1
    stale_catalog_scan = dispatched.pop(0)[1]
    monkeypatch.setattr(
        portmaster,
        "uninstall_port",
        lambda entry, root: (root / "roms/ports" / entry.items[0]).unlink(missing_ok=True),
    )
    dialog._remove(beta)
    remove_work, remove_deliver = dispatched.pop(0)
    remove_deliver(remove_work())
    assert dialog.installed == frozenset({"alpha"})
    assert len(dispatched) == 1  # Re-scheduled catalog local scan after port change.
    rescan_work, rescan_deliver = dispatched.pop(0)
    stale_catalog_scan(({}, {}))  # Superseded scan is ignored.
    rescan_deliver(rescan_work())
    assert dialog.installed == frozenset({"alpha"})

    # A local scan failure during catalog load surfaces the error instead of hanging on Loading.
    dialog._load(refresh=False)
    load_deliver_err = dispatched.pop(0)[1]
    load_deliver_err(fetched_entries)
    dispatched.pop(0)[1](OSError("disk error"))
    assert "disk error" in dialog.status.get_label()

    # Closing the dialog mid-install still fires main-window toast & on_changed, while dropping
    # catalog loads and ignoring post-close refreshes.
    toasts: list[str] = []
    changed_calls = 0

    def on_changed() -> None:
        nonlocal changed_calls
        changed_calls += 1

    dialog.toast = toasts.append
    dialog.on_changed = on_changed
    dialog._load(refresh=False)
    closed_load_deliver = dispatched.pop(0)[1]
    dialog._install(beta)
    mid_close_work, mid_close_deliver = dispatched.pop(0)
    dialog.close()
    closed_load_deliver(fetched_entries)
    dialog._load(refresh=False)
    dialog._refresh_local()
    assert dispatched == []
    mid_close_deliver(mid_close_work())
    assert toasts == ["Installed Beta Port"]
    assert changed_calls == 1
    assert dialog.installed == frozenset({"alpha"})  # Closed dialog widgets stay untouched.

    # Parent window destroy also triggers PortMasterDialog cleanup and suppresses Window.toast.
    second = setup.PortMasterDialog(
        Path(window.settings.library), window._show_library, window.toast
    )
    second.present(window)
    second_load_deliver = dispatched.pop(0)[1]
    window.destroy()
    assert second._closed
    second_load_deliver(fetched_entries)
    window.toast("ignored after destroy")
    assert dispatched == []
