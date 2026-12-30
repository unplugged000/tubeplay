"""The PC app's listener for the session. It must never wait for a line."""

import itertools
import subprocess
import sys
import time
from typing import Any

import pytest

pytest.importorskip("gi")

from gi.repository import GLib

from tubeplay.screens import setup

# Like a session: a few lines at once, a long silence, then the last ones.
TALK = """
import sys, time
print('{"state": "starting"}\\\\n{"state": "browsing"}', flush=True)
time.sleep(0.4)
print('{"state": "playing"}', flush=True)
time.sleep(0.6)
sys.stdout.write('{"state": "brow')
sys.stdout.flush()
time.sleep(0.3)
print('sing"}\\\\n{"state": "stopped"}', flush=True)
"""


def test_no_session_ever_holds_up_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    real = subprocess.Popen

    def talk(_command: list[str], **options: Any) -> subprocess.Popen[bytes]:
        return real([sys.executable, "-c", TALK.replace("\\\\n", "\\n")], **options)

    monkeypatch.setattr(subprocess, "Popen", talk)
    loop = GLib.MainLoop()
    beats = [time.monotonic()]
    states: list[list[str]] = []

    def beat() -> bool:
        beats.append(time.monotonic())
        return True

    def changed(status: dict[str, Any]) -> None:
        states[-1].append(status["state"])
        if status["state"] == "ended":
            if len(states) == 3:
                loop.quit()
            else:
                states.append([])
                GLib.idle_add(start)

    process = setup.SessionProcess(changed)

    def start() -> bool:
        process.start()
        return False

    states.append([])
    timer = GLib.timeout_add(10, beat)
    guard = GLib.timeout_add_seconds(12, loop.quit)
    start()
    loop.run()
    GLib.source_remove(timer)
    GLib.source_remove(guard)
    expected = ["starting", "browsing", "playing", "browsing", "stopped", "stopped", "ended"]
    longest = max(b - a for a, b in itertools.pairwise(beats))
    assert states == [expected] * 3
    assert longest < 0.1
