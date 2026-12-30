"""Walk through the PC app on the simulated desktop.

    python3 tools/simtv.py -- python3 tools/setup_check.py LIBRARY OUTPUT

It shows each page, maps a gamepad that nobody knows, starts a session, shows
the test pattern with a changed picture area, and stops. When XDG_CONFIG_HOME,
XDG_DATA_HOME or XDG_STATE_HOME are not set, it points them into OUTPUT/home so
your own settings stay untouched.
"""

import itertools
import json
import os
import signal
import sys
import threading
import time
import traceback
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

# Set XDG_* before importing tubeplay so paths.py resolves every derived path into OUTPUT/home.
if __name__ == "__main__" and len(sys.argv) >= 3:
    _home = Path(sys.argv[2]).resolve() / "home"
    for _var, _sub in (
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
    ):
        if not os.environ.get(_var):
            os.environ[_var] = str(_home / _sub)

from gi.repository import GLib  # noqa: E402

from tests.virtual_pad import HAT, STICK, VirtualPad  # noqa: E402
from tools.simtv import screenshot  # noqa: E402
from tubeplay.base import paths, settings  # noqa: E402
from tubeplay.base.timing import TvSignal  # noqa: E402
from tubeplay.input.controllers import ROLES, Store  # noqa: E402
from tubeplay.screens import setup  # noqa: E402

KEYS = tuple(range(0x120, 0x12C))
AXES = {0: STICK, 1: STICK, 2: STICK, 5: STICK, 16: HAT, 17: HAT}
# What the pad's owner uses for each role; None is skipped.
CONTROLS: dict[str, tuple[str, int, int] | None] = {
    "dpup": ("axis", 17, -1),
    "dpdown": ("axis", 17, 1),
    "dpleft": ("axis", 16, -1),
    "dpright": ("axis", 16, 1),
    "leftx": ("axis", 0, 30000),
    "lefty": ("axis", 1, 30000),
    "rightx": ("axis", 2, 30000),
    "righty": ("axis", 5, 30000),
    "guide": None,
}


class Check:
    def __init__(self, output: Path) -> None:
        self.output = output
        self.application = setup.Application()
        self.pad = VirtualPad("Mystery Arcade Stick", (3, 0x1234, 0x5678, 1), KEYS, AXES)
        self.steps = self.walk()
        self.application.connect("activate", lambda _: GLib.timeout_add(700, self.advance))
        self.failed = ""
        sys.excepthook = self.lost

    def lost(self, kind: type[BaseException], error: BaseException, trace: Any) -> None:
        """GTK prints an error from a callback and goes on. Here it counts."""
        traceback.print_exception(kind, error, trace)
        self.failed = repr(error)

    def advance(self) -> bool:
        try:
            delay = next(self.steps)
        except StopIteration:
            self.application.quit()
            return False
        except Exception as error:
            self.failed = repr(error)
            self.application.quit()
            return False
        GLib.timeout_add(int(delay * 1000), self.advance)
        return False

    @property
    def window(self) -> setup.Window:
        window = self.application.get_active_window()
        assert isinstance(window, setup.Window)  # noqa: S101
        return window

    def shot(self, name: str) -> None:
        # The call goes to the shell, which does not need this program's help.
        screenshot(self.output / f"{name}.png")

    def stay_responsive(self, window: setup.Window) -> Iterator[float]:
        """Freeze the controller process and count games; measure the window's pauses."""
        beats = [time.monotonic()]

        def beat() -> bool:
            beats.append(time.monotonic())
            return bool(beats)

        timer = GLib.timeout_add(10, beat)
        main_thread = threading.get_ident()

        def watch() -> None:
            """Say what the window was doing during a pause."""
            while len(beats) and not stopped.wait(0.02):
                late = time.monotonic() - beats[-1]
                if late > 0.1:
                    stack = traceback.format_stack(sys._current_frames()[main_thread])
                    print(f"paused {late:.2f} s in:\n{''.join(stack[-3:])}", flush=True)

        stopped = threading.Event()
        threading.Thread(target=watch, daemon=True).start()
        window.client.process.send_signal(signal.SIGSTOP)
        window._save_store()
        window._show_library()
        yield 1.5
        window.client.process.send_signal(signal.SIGCONT)
        plugged: list[VirtualPad] = []
        started = time.monotonic()
        plug = threading.Thread(target=lambda: plugged.append(VirtualPad("Second pad")))
        plug.start()
        while not any(row.pad.device.name == "Second pad" for row in window.pad_rows):
            assert time.monotonic() - started < 3, "the new controller did not show up"  # noqa: S101
            yield 0.02
        appeared = time.monotonic() - started
        while plug.is_alive():
            yield 0.02
        plugged[0].close()
        while any(row.pad.device.name == "Second pad" for row in window.pad_rows):
            assert time.monotonic() - started < 5, "the controller did not go away"  # noqa: S101
            yield 0.02
        stopped.set()
        GLib.source_remove(timer)
        longest = max(b - a for a, b in itertools.pairwise(beats))
        assert longest < 0.25, f"the window paused for {longest:.2f} s"  # noqa: S101
        print(
            f"ok  longest pause {longest * 1000:.0f} ms with the controller process frozen; "
            f"a new controller showed up in {appeared:.1f} s",
            flush=True,
        )

    def start_again(self, window: setup.Window) -> Iterator[float]:
        """Start and stop twice more; the window must not pause for a session."""
        beats = [time.monotonic()]

        def beat() -> bool:
            beats.append(time.monotonic())
            return True

        timer = GLib.timeout_add(10, beat)
        for _ in range(2):
            window._start_or_stop()
            deadline = time.monotonic() + 8
            while window.session.state != "browsing":
                assert time.monotonic() < deadline, "the session did not start again"  # noqa: S101
                yield 0.05
            yield 1
            window._start_or_stop()
            while window.session.running:
                assert time.monotonic() < deadline, "the session did not stop again"  # noqa: S101
                yield 0.05
        GLib.source_remove(timer)
        longest = max(b - a for a, b in itertools.pairwise(beats))
        assert longest < 0.25, f"a later session held the window up for {longest:.2f} s"  # noqa: S101
        print(f"ok  two more sessions, longest pause {longest * 1000:.0f} ms", flush=True)

    def walk(self) -> Iterator[float]:
        """Yield the seconds to wait before each next step."""
        window = self.window
        dialog = window.get_visible_dialog()
        assert isinstance(dialog, setup.MappingDialog), "the mapping screen did not open"  # noqa: S101
        yield 0.6
        self.shot("mapping")
        keys = iter(KEYS)
        for role, _ in ROLES:
            control = CONTROLS.get(role, ("key", 0, 0))
            if control is None:
                dialog._skip()
            elif control[0] == "axis":
                self.pad.send(3, control[1], control[2])
                yield 0.03
                self.pad.send(3, control[1], 0)
            else:
                key = next(keys)
                self.pad.send(1, key, 1)
                yield 0.03
                self.pad.send(1, key, 0)
            yield 0.03
        yield 0.5
        saved = Store.load().mappings
        assert len(saved) == 1, "the mapping was not saved"  # noqa: S101
        mapping = next(iter(saved.values()))
        wanted = {role for role, _ in ROLES if CONTROLS.get(role, True)}
        assert set(mapping) == wanted, f"wrong roles: {wanted ^ set(mapping)}"  # noqa: S101
        print("ok  mapped an unknown gamepad", flush=True)
        self.pad.send(1, KEYS[0], 1)
        yield 0.3
        self.shot("controllers")
        self.pad.send(1, KEYS[0], 0)
        for page in ("picture", "tv", "play"):
            window.stack.set_visible_child_name(page)
            window.games_row.set_expanded(page == "play")
            yield 0.6
            self.shot(page)
        window.games_row.set_expanded(False)
        window.recomps_row.set_expanded(True)
        yield 0.6
        self.shot("recomps")
        window.recomps_row.set_expanded(False)
        yield from self.stay_responsive(window)
        window._start_or_stop()
        deadline = time.monotonic() + 8
        while window.session.state != "browsing":
            assert time.monotonic() < deadline, f"stuck at {window.session.state}"  # noqa: S101
            yield 0.1
        yield 0.6
        self.shot("session")
        window.pattern.set_active(True)
        window._update(
            replace(
                window.settings,
                area=settings.PictureArea(shift_x=20, shift_y=4, width=90, height=220),
            )
        )
        yield 0.6
        self.shot("pattern")
        window._update(replace(window.settings, signal=TvSignal(-10, -4, 95)))
        yield 2.5
        assert window.session.state == "browsing", window.session.state  # noqa: S101
        self.shot("moved")
        window.session.state = "playing"
        window._signal_changed(window.signal_rows["y"], None, "y")
        assert window.waiting_banner.get_revealed(), "no word that the signal waits"  # noqa: S101
        window.session.state = "browsing"
        window._show_status()
        assert not window.waiting_banner.get_revealed(), "the signal notice stayed"  # noqa: S101
        print("ok  moved the signal, and said when it has to wait", flush=True)
        window._session_changed({"state": "playing", "game": "A game", "slow": "a test"})
        yield 0.5
        assert window.slow_banner.get_revealed(), "the notice is missing"  # noqa: S101
        self.shot("slow")
        window._session_changed({"state": "browsing", "slow": None})
        assert not window.slow_banner.get_revealed(), "the notice stayed"  # noqa: S101
        print("ok  said that a game does not run the best way", flush=True)
        window._start_or_stop()
        deadline = time.monotonic() + 8
        while window.session.running:
            assert time.monotonic() < deadline, "the session did not stop"  # noqa: S101
            yield 0.1
        assert window.session.state == "stopped", window.session.state  # noqa: S101
        print("ok  started, showed the pattern, and stopped", flush=True)
        yield from self.start_again(window)


def main() -> None:
    library, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(paths.SETTINGS, json.dumps({"library": str(library)}))
    paths.CONTROLLERS.unlink(missing_ok=True)
    check = Check(output)
    try:
        check.application.run([])
    finally:
        check.pad.close()
    if check.failed:
        raise SystemExit(f"BAD {check.failed}")


if __name__ == "__main__":
    main()
