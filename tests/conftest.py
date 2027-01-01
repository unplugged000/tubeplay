"""What holds for every test."""

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

from tubeplay.base import paths
from tubeplay.crt import connectors
from tubeplay.play import awake


def _leave_the_desktop() -> None:
    """Give GTK a display of its own, and take the player's desktop away.

    GTK looks for its display as soon as it is imported, so this runs first.
    Broadway is GTK's display for web browsers. No browser connects to it.
    """
    runtime = tempfile.mkdtemp(prefix="tubeplay-tests-")
    atexit.register(shutil.rmtree, runtime, ignore_errors=True)
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        os.environ.pop(name, None)
    os.environ |= {
        "XDG_RUNTIME_DIR": runtime,
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/no-bus",
        "GSETTINGS_BACKEND": "memory",
        "GTK_A11Y": "none",
        "GTK_IM_MODULE": "",
        "GDK_BACKEND": "broadway",
        "BROADWAY_DISPLAY": ":7",
    }
    server = shutil.which("gtk4-broadwayd")
    if server is None:
        return  # The tests of the window skip themselves.
    # It ends with this program, even when that is killed.
    command = ["setpriv", "--pdeathsig", "KILL", server, "--unixsocket", f"{runtime}/web", ":7"]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    atexit.register(process.kill)
    deadline = time.monotonic() + 5
    while not (Path(runtime) / "broadway8.socket").exists() and time.monotonic() < deadline:
        time.sleep(0.01)


_leave_the_desktop()


def _spare_the_real_tv(event: str, arguments: tuple[object, ...]) -> None:
    """Refuse to start the installed helper, which switches the real TV on and off.

    Replacing it in each test was not enough: a thread that outlived its test
    called the real one, and took the TV away from a game. Nothing can undo an
    audit hook, and it holds for every thread.
    """
    if event == "subprocess.Popen" and "/usr/local/libexec/" in repr(arguments[:2]):
        raise PermissionError("a test tried to use the real TV helper")


sys.addaudithook(_spare_the_real_tv)


@pytest.fixture(autouse=True)
def no_lost_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Fail when a callback raises.

    GTK prints an error from a callback and goes on. The callback may never be
    called again, so the window looks alive but no longer follows the session.
    """
    # A session of the player's own must not disturb the tests, nor they it.
    monkeypatch.setattr(paths, "TV_LOCK", tmp_path / "tv.lock")
    # Nor do the player's own files belong in a test.
    for name in ("SETTINGS", "LISTS", "TIMINGS"):
        monkeypatch.setattr(paths, name, tmp_path / "own" / f"{name.lower()}.json")
    monkeypatch.setattr(paths, "CHEATS", tmp_path / "no cheats")
    monkeypatch.setattr(paths, "RECOMPS", tmp_path / "recomps")
    monkeypatch.setattr(paths, "PORTMASTER", tmp_path / "portmaster")
    monkeypatch.setattr(paths, "STAGE", tmp_path / "stage")
    # No test needs the graphics card or the host's /etc and /sys layout.
    monkeypatch.setattr(awake, "_cuda_library", lambda: None)
    monkeypatch.setattr(connectors, "ROOT", tmp_path / "system")
    lost: list[str] = []

    def note(kind: type[BaseException], error: BaseException, trace: TracebackType | None) -> None:
        lost.append("".join(traceback.format_exception(kind, error, trace)))

    monkeypatch.setattr(sys, "excepthook", note)
    yield
    assert not lost, "\n".join(lost)


# What the audit hook below looks at, while a test wants it to.
watching: list[Callable[[str], None]] = []


def _audit(event: str, arguments: tuple[object, ...]) -> None:
    if not watching or threading.current_thread() is not threading.main_thread():
        return
    if event in ("time.sleep", "socket.connect") or (
        event == "open" and str(arguments[0]).startswith(("/dev/input", "/dev/hidraw"))
    ):
        watching[-1](f"{event} {arguments}")


sys.addaudithook(_audit)


@pytest.fixture
def window_never_waits(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail when the main thread, which draws the window, does something slow.

    Slow means: sleep, connect, open a controller, or wait for a program. On a
    fast computer such a call can pass unnoticed, so this does not measure time.
    """
    found: list[str] = []

    def note(what: str) -> None:
        found.append(what + "\n" + "".join(traceback.format_stack(limit=8)[:-1]))

    for name in ("communicate", "wait"):
        real = getattr(subprocess.Popen, name)

        def checked(
            self: subprocess.Popen[bytes], *arguments: Any, _real: Any = real, **options: Any
        ) -> Any:
            if threading.current_thread() is threading.main_thread():
                note(f"waiting for {self.args!r}")
            return _real(self, *arguments, **options)

        monkeypatch.setattr(subprocess.Popen, name, checked)
    watching.append(note)
    yield
    watching.pop()
    assert not found, "\n".join(found)
