"""A stand-in for everything around a session, in which any single step can fail.

The session, the TV browser's loop and the calls to GNOME are the real code.
Below them, this world plays the administrator helper, GNOME, PipeWire,
RetroArch, SDL, the controllers, the disk and the clock. It counts each time the
program turns to one of them. A test runs the same evening once for every step,
and lets that step fail. See test_faults.py.
"""

import contextlib
import json
import signal
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from gi.repository import Gio, GLib

from tubeplay.base import paths, sdl, settings
from tubeplay.base.timing import CrtMode, GameTiming, TvLimits, TvSignal
from tubeplay.crt import audio, display, outputs
from tubeplay.crt.edid import MONITOR_NAME, build_edid
from tubeplay.crt.picture import Area, Picture
from tubeplay.games.cores import Cores
from tubeplay.input.pads import Pad
from tubeplay.play import session
from tubeplay.play.retroarch import Launch
from tubeplay.screens import tuner, tv
from tubeplay.screens.window import Action

# What can go wrong at each kind of step.
FAULTS = {
    "helper": ("refuses", "hangs"),
    "sound": ("refuses", "hangs", "missing"),
    "gnome": ("refuses",),
    "monitors": ("refuses",),
    "game": ("missing", "no lease", "silent", "exits early", "lost", "holder killed"),
    "place": ("disk full",),
    "disk": ("disk full",),
    "window": ("refuses",),
    "core": ("disk full",),
    "wait": (),
}
# What can happen at every step.
ALWAYS = ("stop", "terminate", "unplug", "hotplug")
MANY_STEPS = 3000


class Stuck(BaseException):
    """The session goes on for ever."""


@dataclass
class World:
    """The TV, the desktop and the player during one session."""

    fail_at: int = -1
    fault: str = ""
    steps: list[str] = field(default_factory=list)
    now: float = 1000.0
    # The TV output.
    tv_on: bool = False
    unplugged: bool = False
    modes: list[CrtMode] = field(default_factory=list)
    # The modes that the desktop showed on the TV, one after the other.
    shown: list[CrtMode] = field(default_factory=list)
    # GNOME.
    serial: int = 1
    in_desktop: bool = False
    calibrating: bool = False
    unlocked: bool = False  # The PC does not lock by itself.
    # PipeWire.
    profile: int = 1
    knows_tv: bool = False  # The sound card goes on naming the TV when that is off again.
    # The program.
    game: Game | None = None
    games: list[Game] = field(default_factory=list)
    windows: int = 0
    reports: list[dict[str, object]] = field(default_factory=list)
    # Settings that the session saved by itself, and the volumes the TV's sound got.
    told: list[settings.Settings] = field(default_factory=list)
    volumes: list[float] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    script: list[Action | Callable[[], None]] = field(default_factory=list)
    harm: list[str] = field(default_factory=list)
    crash: BaseException | None = None  # What escaped from the program.

    def step(self, kind: str) -> str:
        """Count a step. Return what goes wrong there, or nothing."""
        self.steps.append(kind)
        if len(self.steps) > MANY_STEPS:
            raise Stuck
        if len(self.steps) - 1 != self.fail_at:
            return ""
        match self.fault:
            case "stop":
                self.commands.append("stop")
            case "terminate":
                signal.raise_signal(signal.SIGTERM)
            case "unplug":
                self.unplugged, self.in_desktop = True, False
                self.serial += 1
            case "hotplug":  # Another monitor came or went.
                self.serial += 1
            case fault:
                return fault
        return ""

    # --- The clock ---

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        self.now += 0.0001
        return self.now

    # --- Programs ---

    def run(self, command: Sequence[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        """Stand in for subprocess.run."""
        fault = self.step("sound")
        if fault == "hangs":
            raise subprocess.TimeoutExpired(command, 10)
        if fault == "missing":
            raise FileNotFoundError(command[0])
        if fault:
            if options.get("check"):
                raise subprocess.CalledProcessError(1, command)
            empty: Any = "" if options.get("text") else b""
            return subprocess.CompletedProcess(command, 1, empty, empty)
        text = self._sound(command)
        return subprocess.CompletedProcess(
            command, 0, text if options.get("text") else text.encode(), b""
        )

    def switch(self, *, on: bool) -> bool:
        """Do what the administrator helper does. Return whether the TV is as it was asked."""
        self._disturb(f"the output goes {'on' if on else 'off'}")
        self.serial += 1
        self.in_desktop = False
        self.calibrating = False
        self.tv_on = on and not self.unplugged
        if self.tv_on:
            self.knows_tv, self.profile = True, 7  # WirePlumber can choose it by itself.
        return self.tv_on == on

    def _sound(self, command: Sequence[str]) -> str:
        if command[1:2] == ["set-profile"]:
            self.profile = int(command[3])
        if command[1:2] == ["set-volume"]:
            self.volumes.append(float(command[3]))
        if command[0] != "pw-dump":
            return "Volume: 0.40"
        card = {
            "EnumProfile": [{"index": 1, "name": "off"}, {"index": 7, "name": "hdmi-stereo"}],
            "EnumRoute": [{"info": [1, MONITOR_NAME], "profiles": [7]}] if self.knows_tv else [],
            "Profile": [{"index": self.profile}],
        }
        sink = {"media.class": "Audio/Sink", "device.id": 40, "node.name": "tv"}
        items: list[object] = [{"id": 40, "info": {"params": card}}]
        if self.profile == 7:
            items.append({"id": 50, "info": {"props": sink}})
        return json.dumps(items)

    # --- GNOME ---

    def call_sync(self, *arguments: Any) -> Any:
        """Stand in for the connection to GNOME's display service."""
        method, details = arguments[3], arguments[4]
        if self.step("gnome"):
            raise GLib.Error("no")
        if method == "Inhibit":
            self.unlocked = True
            return GLib.Variant("(u)", (7,))
        if method == "Uninhibit":
            if details.unpack() != (7,):
                self.harm.append("gave back a promise that GNOME did not make")
            self.unlocked = False
            return None
        if method == "GetCurrentState":
            return self
        if method == "CalibrateMonitor":
            (connector,) = details.unpack()
            if connector != "TV" or not self._present():
                raise GLib.Error(f"Unknown monitor connector '{connector}'")
            if not self.in_desktop:
                self.harm.append("calibrated an inactive TV")
            if self.calibrating:
                raise GLib.Error("Device is already being calibrated")
            self.calibrating = True
            return GLib.Variant("(o)", ("/org/gnome/Mutter/ColorManager/Calibration/u1",))
        if method == "Stop":
            self.calibrating = False
            return None
        serial, _, logical, properties = details.unpack()
        if serial != self.serial:
            raise GLib.Error("The requested configuration is based on stale information")
        self._disturb("a new layout")
        shown = [name for *_, monitors in logical for name, _, _ in monitors]
        offered = {"PC", "TV"} if self._present() else {"PC"}
        if not set(shown) <= offered or "PC" not in shown:
            raise GLib.Error("Invalid configuration")
        if properties.get("monitors-for-lease") and (not self._present() or "TV" in shown):
            raise GLib.Error("Invalid lease")
        self.in_desktop = "TV" in shown
        self.shown += [
            self.modes[int(mode.removeprefix("tv"))]
            for *_, monitors in logical
            for name, mode, _ in monitors
            if name == "TV"
        ]
        self.serial += 1
        return None

    def _present(self) -> bool:
        return self.tv_on and not self.unplugged

    def unpack(self) -> object:
        """Return the reply of GetCurrentState."""
        size = ("2560x1440@60", 2560, 1440, 60.0, 1.0, [1.0], {"is-current": True})
        monitors: list[object] = [(("PC", "A", "Screen", "1"), [size], {})]
        logical: list[object] = [(0, 0, 1.0, 0, True, [("PC", "A", "Screen", "1")], {})]
        if self._present():
            modes = [
                (f"tv{i}", m.width, m.lines, m.refresh, 1.0, [1.0], {"is-current": i == 0})
                for i, m in enumerate(self.modes)
            ]
            monitors.append((("TV", "T", MONITOR_NAME, "2"), modes, {}))
        if self.in_desktop:
            logical.append((2560, 1439, 1.0, 0, False, [("TV", "T", MONITOR_NAME, "2")], {}))
        return self.serial, monitors, logical, {"layout-mode": 1}

    def monitor_models(self) -> list[str]:
        if self.step("monitors"):
            raise ConnectionError("the compositor closed the connection")
        return ["A Screen", *([f"T {MONITOR_NAME}"] if self.in_desktop else [])]

    def _disturb(self, what: str) -> None:
        """Note a change under a game that has the TV, which can crash GNOME."""
        game = self.game
        if game is None or game.launch.lease is None or game.fault == "no lease":
            return
        if game.alive:
            self.harm.append(f"{what} while a game had the TV")
        elif not game.returned_tv() and self.now < game.ended + session.HAND_BACK_SECONDS:
            self.harm.append(f"{what} before GNOME could notice that the TV came back")

    # --- The disk ---

    def write_atomic(self, path: Path, text: str) -> None:
        if self.step("disk"):
            raise OSError(28, "No space left on device")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    # --- The end ---

    def problems(self) -> list[str]:
        """Return what the session left behind."""
        found = [*self.harm, *([repr(self.crash)] if self.crash else [])]
        last = self.reports[-1] if self.reports else {}
        warned = "still be on" in str(last.get("message"))
        if self.tv_on and not (warned and self.fail_at >= 0 and self.steps[self.fail_at]):
            found.append("the TV is still on")
        if any(game.alive for game in self.games):
            found.append("a game is still running")
        if last.get("state") not in ("stopped", "failed"):
            found.append(f"the PC app last heard {last}")
        if self.unlocked and self.steps[self.fail_at] != "gnome":
            found.append("the PC does not lock any more")
        if self.profile != 1 and self.steps[self.fail_at] != "sound":
            found.append("the sound card kept the TV's profile")
        return found


class Held:
    """The TV output. tests/test_held.py has the real one."""

    file = 42

    def __init__(self, world: World) -> None:
        session.helper_command("hold")  # It names what is missing.
        self.world, self.gone = world, False
        self._ask(on=False)

    def _ask(self, *, on: bool) -> None:
        fault = self.world.step("helper")
        if fault == "hangs":
            if on:
                self.world.switch(on=True)  # It may still have done its work.
            raise session.SessionError(session.NO_ANSWER)
        if fault or not self.world.switch(on=on):
            self.world.switch(on=False)  # Before it says why.
            self.gone = True
            raise session.SessionError("nothing is connected")

    def load(self, _edid: bytes) -> None:
        self._ask(on=True)

    def release(self) -> str:
        if not self.gone:
            try:
                self._ask(on=False)
            except session.SessionError as error:
                return str(error)
        return ""


class Keeper:
    """Gives the sound card its settings back. tests/test_outputs.py has the real one."""

    def __init__(self, world: World, route: audio.Route) -> None:
        self.world, self.route, self.stdin, self.level = world, route, self, ""

    def write(self, line: bytes) -> None:
        self.level = line.decode()

    def communicate(self, timeout: float) -> None:  # noqa: ARG002 - its name is needed
        back = [["set-volume", *self.level.split()]] if self.level else []
        for command in (*back, ["set-profile", str(self.route.device), str(self.route.previous)]):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self.world.run(["wpctl", *command])


class Game:
    """RetroArch, which quits by itself after a while."""

    def __init__(self, world: World, launch: Launch) -> None:
        self.fault = world.step("game")
        if self.fault == "missing":
            raise FileNotFoundError("retroarch")
        if world.game is not None and world.game.alive:
            world.harm.append("two games at once")
        self.world, self.launch, self.process, self.pid = world, launch, self, 0
        self.returncode: int | None = 1 if self.fault == "exits early" else None
        # Nobody asks a game on the desktop whether it has the TV.
        self.silent = self.fault == "silent" and launch.lease is not None
        self.looks = 0
        self.muted = launch.muted
        self.ended = world.now
        world.game = self
        world.games.append(self)

    @property
    def alive(self) -> bool:
        return self.returncode is None

    def poll(self) -> int | None:
        self.looks += 1
        if self.alive and self.looks > 40 and not self.silent:
            self._end()
        return self.returncode

    def lease_status(self) -> str:
        if self.world.unplugged or (self.fault == "lost" and self.looks > 10):
            return "failed: the TV was taken away during the game"
        return {"no lease": "failed: GNOME refused", "silent": ""}.get(self.fault, "shown")

    def cable_filter(self) -> str:
        return ""

    def place(self, _area: Area, _picture: Picture) -> None:
        if self.world.step("place"):
            raise OSError(28, "No space left on device")

    def stop(self, _timeout: float = 5) -> None:
        if self.alive:
            self._end()

    def unmute(self) -> None:
        self.muted = False

    def go_first(self) -> None:
        """Do nothing."""

    def _end(self) -> None:
        self.returncode, self.ended = 0, self.world.now

    def returned_tv(self) -> bool:
        return not self.alive and self.fault != "holder killed"

    def timing(self) -> GameTiming | None:
        """Report another rate the second time, so that the third start needs a new mode."""
        count = len(self.world.games)
        refresh = 60.0 if count == 1 else 59.5
        return None if self.fault == "exits early" else GameTiming(refresh, 224 + count)

    def log_text(self) -> str:
        return ""

    def disc(self) -> tuple[int, int] | None:
        return None


class Window:
    """A window of the TV browser. The real one finds no TV when it is not there."""

    def __init__(self, world: World, *, windowed: bool) -> None:
        assert not windowed
        if world.step("window") or not world.in_desktop:
            raise sdl.SDLError("the TV is not among the monitors")
        self.world = world
        world.windows += 1

    def close(self) -> None:
        self.world.windows -= 1

    def size(self) -> tuple[int, int]:
        return 2560, 240

    def show(self, *_: object) -> None:
        """Do nothing."""


class Inputs:
    """The player, who follows a script while the TV browser is on the screen."""

    held: Action | None = None
    window_changed = False
    lost_pad = touched = on_setting = False

    def __init__(self, world: World) -> None:
        self.world, self.client = world, self
        self.pads: list[Pad] = []

    def rumble(self, percent: int) -> None:
        if not percent:
            self.world.harm.append("no rumble, and no menu was open")

    def wait(self, seconds: float) -> tuple[list[Action], bool]:
        world = self.world
        if not seconds:
            return [], False  # Waiting for a thread, as often as that takes.
        world.step("wait")
        world.now += seconds
        busy = world.game is not None and world.game.alive
        if busy or not world.reports or world.reports[-1]["state"] != "browsing" or seconds < 0.1:
            return [], False
        if not world.script:
            world.commands.append("stop")
            return [], False
        following = world.script.pop(0)
        if isinstance(following, Action):
            return [following], False
        following()
        return [], False

    def reload(self) -> None:
        """Do nothing."""

    def forget(self) -> None:
        """Do nothing."""

    def close(self) -> None:
        """Do nothing."""


class Commands:
    def __init__(self, world: World, *, follow: bool) -> None:
        assert follow
        self.world = world

    def read(self) -> list[str]:
        commands, self.world.commands = self.world.commands, []
        return commands


def evening(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    fail_at: int = -1,
    fault: str = "",
    *,
    installed: bool = True,
    unplug: bool = False,
) -> World:
    """Run a whole session, and return what happened.

    A game, a new signal, the test pattern in a 50 Hz mode with a new signal
    for those, two more games, a signal placed on the TV and kept, one that
    is tried there and gets no answer, and the end.

    With `unplug`, the TV's cable comes out instead, while the game list is open.
    """
    world = World(fail_at, fault)

    def change(**changes: Any) -> Callable[[], None]:
        def apply() -> None:
            # As the PC app does it, whose disk never fails here.
            new = paths.SETTINGS.with_suffix(".new")
            new.write_text(json.dumps(asdict(replace(settings.load(), **changes))))
            new.replace(paths.SETTINGS)
            world.commands.append("reload")

        return apply

    def pause() -> None:
        world.now += 2

    def say(command: str) -> Callable[[], None]:
        return lambda: world.commands.append(command)

    def much_later() -> None:
        world.now += 2 * tuner.KEEP_SECONDS

    world.script = [
        # Settings and Audio: a little louder, and the sound off and on again.
        *(Action.UP, Action.UP, Action.CONFIRM, Action.DOWN, Action.CONFIRM),
        *(Action.PAGE_DOWN, Action.DOWN, Action.CONFIRM, Action.CONFIRM),
        # Back to the list of systems, and a game of the only one.
        *(Action.BACK, Action.BACK, Action.UP, Action.CONFIRM, Action.CONFIRM),
        *(change(signal=TvSignal(-19, -5)), pause, change(direct=False)),
        *(say("pattern on 50"), change(signal_50=TvSignal(4, 12)), pause),
        *(say("pattern off"), pause),
        *(Action.CONFIRM, Action.CONFIRM),
        # The signal screen: a look at the 50 Hz signal, then the other one a
        # line down and kept, then a step to the right that nobody confirms.
        # It is the first entry of Settings.
        *(Action.BACK, Action.DOWN, Action.CONFIRM, Action.CONFIRM),
        *(Action.FAVORITE, Action.FAVORITE),
        *(Action.DOWN, Action.CONFIRM, pause, Action.CONFIRM),
        *(Action.PAGE_DOWN, Action.CONFIRM, pause, much_later, pause, Action.BACK),
    ]

    def pull() -> None:
        world.unplugged, world.in_desktop = True, False
        world.serial += 1

    if unplug:
        world.script = [Action.DOWN, pull, *[pause] * 10]

    def edid(modes: Sequence[CrtMode]) -> bytes:
        world.modes = list(modes)
        return build_edid(modes)

    def core(*_: object) -> Path:
        if world.step("core"):
            raise OSError(28, "No space left on device")
        return Path("core.so")

    # Slow enough for a 50 Hz mode.
    limits = TvLimits(min_refresh=50.0)
    chosen = settings.Settings(library=str(home / "library"), limits=limits)
    monkeypatch.delenv("TUBEPLAY_SIMULATED", raising=False)
    kept = (
        "SETTINGS",
        "CONTROLLERS",
        "CORES",
        "LISTS",
        "TIMINGS",
        "RETROARCH",
        "CORE_OPTIONS",
        "UNPACKED",
        "RECOMPS",
        "STAGE",
    )
    for name in kept:
        monkeypatch.setattr(paths, name, home / name.lower())
    for path in (paths.TIMINGS, paths.LISTS):
        path.unlink(missing_ok=True)
    monkeypatch.setattr(paths, "NATIVE", home)
    for name in ("tvborrow", "tvlease.so", "tvlease.json", "tvoverlay.so", "tvoverlay.json"):
        (home / name).touch()
    # Written directly: `settings.save` would go through the disk of the evening before.
    paths.SETTINGS.write_text(json.dumps(asdict(chosen)))
    helper = home / "helper"
    if installed:
        helper.write_bytes((paths.PROJECT / "tubeplay/crt/helper.py").read_bytes())
    monkeypatch.setattr(session, "HELPER", str(helper))
    monkeypatch.setattr(session, "Held", lambda: Held(world))
    for module in (session, tv, audio, display):
        monkeypatch.setattr(module, "time", world)
    monkeypatch.setattr(subprocess, "run", world.run)
    monkeypatch.setattr(audio, "_keep", lambda route: Keeper(world, route))
    monkeypatch.setattr(Gio, "bus_get_sync", lambda _: world)
    monkeypatch.setattr(outputs, "monitor_models", world.monitor_models)
    monkeypatch.setattr(session, "build_edid", edid)
    monkeypatch.setattr(session, "RetroArch", lambda launch, _folder: Game(world, launch))
    monkeypatch.setattr(Cores, "installed", lambda *_: True)
    monkeypatch.setattr(Cores, "verify", core)
    monkeypatch.setattr(paths, "write_atomic", world.write_atomic)
    monkeypatch.setattr(tv, "load_window_library", lambda: None)
    monkeypatch.setattr(sdl, "load", lambda: None)
    monkeypatch.setattr(tv, "Window", lambda _, *, windowed: Window(world, windowed=windowed))
    monkeypatch.setattr(tv, "Inputs", lambda _: Inputs(world))
    monkeypatch.setattr(tv, "Commands", lambda *, follow: Commands(world, follow=follow))
    monkeypatch.setattr(
        tv, "report", lambda state, **details: world.reports.append({"state": state, **details})
    )
    # The PC app reads the file when it hears of this.
    monkeypatch.setattr(tv, "report_settings", lambda: world.told.append(settings.load()))
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        tv.run_session(follow=True)
    except (Exception, KeyboardInterrupt, Stuck) as error:
        world.crash = error
    finally:
        signal.signal(signal.SIGTERM, before[0])
        signal.signal(signal.SIGINT, before[1])
    return world
