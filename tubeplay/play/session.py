"""A session: the TV is on, and shows the TV browser or a game."""

import contextlib
import json
import os
import select
import signal
import subprocess
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from tubeplay.base import paths, settings
from tubeplay.base.settings import Audio, Filter, Handheld, Scaler, Settings
from tubeplay.base.timing import (
    CrtMode,
    GameTiming,
    TvSignal,
    is_better,
    nearest_mode,
    plan_modes,
    slow_timing,
)
from tubeplay.crt import outputs
from tubeplay.crt.audio import TvAudio, pc_sinks, send_streams
from tubeplay.crt.display import Display, DisplayError, Placed, unexpected_modes
from tubeplay.crt.edid import CAPACITY, MONITOR_NAME, build_edid
from tubeplay.crt.picture import UPRIGHT_SHARE, Area, Picture, handheld_picture, place_area
from tubeplay.games import cheats, core_options, gopher64, portmaster, recomps, records, states
from tubeplay.games.archives import ArchiveError
from tubeplay.games.cores import CoreError, Cores
from tubeplay.games.library import Game, Library, all_timings, game_timing
from tubeplay.games.originals import Found
from tubeplay.games.systems import EMULATORS, PORTS, RECOMPS, System
from tubeplay.input import controllers
from tubeplay.input.pads import Pad
from tubeplay.play import failures
from tubeplay.play.awake import Awake
from tubeplay.play.overlay import Overlay, capture_area
from tubeplay.play.retroarch import HOLD, Launch, RetroArch
from tubeplay.play.stage import Stage, StageLaunch, StageSpec
from tubeplay.play.unlocked import Unlocked

HELPER = "/usr/local/libexec/tubeplay-helper"
HELPER_SECONDS = 30.0
NO_ANSWER = "the administrator helper did not answer"
MENU_TIMING = GameTiming(59.94, 240)
# GNOME and the dock rebuild themselves after the TV's mode changed.
SETTLE_SECONDS = 0.5
# native/display/tvborrow.c normally confirms that GNOME has the TV back. If it was killed,
# GNOME needs time to notice before the layout changes. Otherwise it can crash.
# See docs/adr/0005.
HAND_BACK_SECONDS = 2.0
# Several clicks on + or - reach a running game as one change.
ADJUST_SECONDS = 0.25
# How long a game stays silent at most while the TV's sound output is away. It was
# back 0.3 seconds after the game started. See `_give_sound`.
SILENT_SECONDS = 3.0
MOVE_SECONDS = 1.0
HOTPLUG_SECONDS = 1.0
# A large game loads before its first picture.
LEASE_SECONDS = 25.0
# How long to look for the sound of a recomp that went to another output, and how often.
# Twilight Princess always opens the PC's own output first.
STREAM_SECONDS, STREAM_EVERY = 20.0, 0.25
Say = Callable[[str], None]


class SessionError(Exception):
    """The session cannot start or go on, with a message for the player."""


@dataclass(frozen=True)
class PreparedCore:
    """A RetroArch game prepared to launch."""

    game: Game


@dataclass(frozen=True)
class PreparedStage:
    """A recomp or port prepared to launch on the stage."""

    game: Game
    spec: StageSpec


@dataclass(frozen=True)
class PreparedEmulator:
    """A second emulator prepared to launch on the stage."""

    game: Game
    place: recomps.Place


type Prepared = PreparedCore | PreparedStage | PreparedEmulator


def stage_area(base: Area, spec: StageSpec) -> Area:
    """Apply a stage game's overscan inset inside the player's TV picture area.

    A game with cropped borders gets wider instead, and its sides leave the area. Its
    height stays, so that each of its lines is still one of the TV's.
    """
    width = round(base.width * spec.overscan / 100 * 240 / (240 - 2 * spec.crop))
    height = round(base.height * spec.overscan / 100)
    return Area(
        x=base.x + (base.width - width) // 2,
        y=base.y + (base.height - height) // 2,
        width=width,
        height=height,
    )


def helper_problem() -> str:
    """Return why the administrator helper cannot be used, or nothing."""
    try:
        installed = Path(HELPER).read_bytes()
    except OSError:
        return "tubeplay is not installed yet. Run ./install.sh first"
    if installed != (paths.PROJECT / "tubeplay/crt/helper.py").read_bytes():
        return "tubeplay has a new administrator helper. Run ./install.sh again"
    return ""


def helper_command(*arguments: str) -> list[str]:
    """Return how to run the administrator helper, which needs no password for these."""
    if problem := helper_problem():
        raise SessionError(problem)
    if os.environ.get("TUBEPLAY_SIMULATED") and arguments != ("status",):
        raise SessionError("a simulated session must not touch the real TV")
    return ["sudo", "-n", HELPER, *arguments]


def run_helper(*arguments: str) -> dict[str, object]:
    command = helper_command(*arguments)
    try:
        result = subprocess.run(command, capture_output=True, timeout=HELPER_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        raise SessionError(NO_ANSWER) from error
    if result.returncode:
        raise SessionError(_last_line(result.stderr) or "the administrator helper failed")
    parsed = json.loads(result.stdout or b"{}")
    return parsed if isinstance(parsed, dict) else {}


def _last_line(said: bytes) -> str:
    return (said.decode(errors="replace").strip().splitlines() or [""])[-1]


class Held:
    """The TV output, for one session at a time.

    The administrator helper waits at the other end of `file`, and switches the output off
    when the last copy of it is closed, however that happens: see `hold` in crt/helper.py.
    """

    def __init__(self) -> None:
        pipe = subprocess.PIPE
        command = helper_command("hold")
        self.helper = subprocess.Popen(command, stdin=pipe, stdout=pipe, stderr=pipe, bufsize=0)
        assert self.helper.stdin is not None  # noqa: S101
        self.file = self.helper.stdin.fileno()
        self._wait()

    def _wait(self) -> None:
        """Wait until the helper has done what it was told."""
        assert self.helper.stdout is not None  # noqa: S101
        if not select.select([self.helper.stdout], [], [], HELPER_SECONDS)[0]:
            raise SessionError(NO_ANSWER)
        if not self.helper.stdout.readline():
            raise SessionError(self.release() or "the administrator helper failed")

    def load(self, edid: bytes) -> None:
        """Switch the output on with these modes. Old ones go in the same step."""
        assert self.helper.stdin is not None  # noqa: S101
        with contextlib.suppress(BrokenPipeError):  # It has said why.
            self.helper.stdin.write(edid.hex().encode() + b"\n")
        self._wait()

    def release(self) -> str:
        """Switch the output off. Return what went wrong, if anything. Once is enough."""
        if self.helper.returncode is not None:
            return ""
        try:
            _, said = self.helper.communicate(b"off\n", HELPER_SECONDS)
        except subprocess.TimeoutExpired:
            return NO_ANSWER
        return _last_line(said) if self.helper.returncode else ""


def clean_up(dead: subprocess.Popen[bytes]) -> None:
    """Finish for a session that died: close its game, and see that the TV is off.

    `dead` started a process group of its own. A game that has the TV is not in it: that
    one ends by itself, and the TV stays on until GNOME has it back. See `Held`.
    """
    for insist in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + 5  # RetroArch writes the save when it is asked to end.
        # No process is left, or only the helper, which belongs to the administrator.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(dead.pid, insist)
            while time.monotonic() < deadline:
                time.sleep(0.05)
                dead.poll()  # Until somebody asks for its result, it counts as alive.
                os.killpg(dead.pid, 0)
    run_helper("unload")  # It waits for the other one.


class Output(Protocol):
    """The TV output, or something that stands in for it."""

    def start(self, modes: list[CrtMode], first: CrtMode) -> None: ...
    def show(self, mode: CrtMode) -> None: ...
    def move(self, modes: list[CrtMode], first: CrtMode) -> None: ...
    def lend(self) -> dict[str, str]: ...
    def lent_to(self, returned: Callable[[], bool]) -> None: ...
    def stop(self) -> None: ...
    def position(self) -> int: ...


class TvOutput:
    """The real TV output."""

    def __init__(self) -> None:
        self.display = Display()
        self.layout: tuple[Placed, ...] = ()
        self.held: Held | None = None
        self.shown: CrtMode | None = None
        self.lent = False
        # Says whether GNOME confirmed that it has the TV back.
        self.returned: Callable[[], bool] = lambda: False

    def start(self, modes: list[CrtMode], first: CrtMode) -> None:
        self.held = Held()
        try:
            self.layout = self.display.state().layout  # The TV is off, so it is not in it.
        except DisplayError as error:
            self.stop()
            raise SessionError(str(error)) from error
        self._load(modes, first)

    def move(self, modes: list[CrtMode], first: CrtMode) -> None:
        """Replace the modes. The TV goes dark for a moment.

        The helper replaces them in one step. Removing the old ones first would
        let the dongle's own PC modes through when the TV guard is off.
        """
        self.shown = None
        self._take_back()
        with contextlib.suppress(DisplayError):
            self.display.hide(self.layout)
        self._load(modes, first, wait=HOTPLUG_SECONDS)

    def _take_back(self) -> None:
        """Let GNOME finish with a game that had the TV. That game has ended."""
        if self.lent and not self.returned():
            time.sleep(HAND_BACK_SECONDS)
        self.lent = False

    def _load(self, modes: list[CrtMode], first: CrtMode, wait: float = 0) -> None:
        assert self.held is not None  # noqa: S101
        ordered = [first, *(mode for mode in modes if mode != first)]
        try:
            self.held.load(build_edid(ordered))
            time.sleep(wait)  # Until then, GNOME may still answer with the old modes.
            extra = unexpected_modes(self.display.wait_for_tv(), ordered)
            if extra:
                raise SessionError(f"the driver added a mode of its own: {extra[0].id}")
            self.show(first)
        except DisplayError as error:
            self.stop()
            raise SessionError(str(error)) from error
        except BaseException:
            self.stop()
            raise

    def show(self, mode: CrtMode) -> None:
        if mode != self.shown:
            self._take_back()
            self.display.show(self.layout, mode)
            self.shown = mode
            time.sleep(SETTLE_SECONDS)

    def lend(self) -> dict[str, str]:
        """Let a game borrow the TV. Return the environment it needs for that."""
        self.shown = None
        self._take_back()
        self.display.lend(self.layout)
        self.lent, self.returned = True, lambda: False
        time.sleep(SETTLE_SECONDS)
        assert self.held is not None  # noqa: S101
        return {HOLD: str(self.held.file)}

    def lent_to(self, returned: Callable[[], bool]) -> None:
        self.returned = returned

    def stop(self) -> None:
        held, self.held = self.held, None
        if held is None:
            return  # The TV is off, or another session has it.
        self.shown = None
        try:
            self._take_back()
            with contextlib.suppress(DisplayError):
                self.display.hide(self.layout)
        finally:
            problem = held.release()
        if problem:
            raise SessionError(problem)

    def position(self) -> int:
        for position, model in enumerate(outputs.monitor_models()):
            if MONITOR_NAME in model:
                return position
        raise SessionError("the TV is not among the monitors")


class SimulatedOutput:
    """The second monitor of tools/simtv.py.

    It has a single mode. Moving it up and down makes GNOME rebuild its
    monitors, just as a new mode does.
    """

    def __init__(self) -> None:
        self.shown: CrtMode | None = None
        self.moved = False
        self.step = 0

    def start(self, modes: list[CrtMode], first: CrtMode) -> None:
        build_edid([first, *(mode for mode in modes if mode != first)])
        self.shown = first

    def move(self, modes: list[CrtMode], first: CrtMode) -> None:
        self.start(modes, first)

    def show(self, mode: CrtMode) -> None:
        if mode == self.shown:
            return
        self.shown, self.moved = mode, not self.moved
        display = Display()
        state = display.state()
        connector = next(m.connector for m in state.monitors.values() if m.modes[0].height == 240)
        # Down from the top of the desktop, or up from the corner of a large
        # monitor. GNOME wants the monitors to go on touching.
        here = next(place.y for place in state.layout if connector in place.connectors)
        self.step = self.step or (-100 if here >= 100 else 100)
        change = self.step if self.moved else -self.step
        layout = [
            replace(place, y=place.y + change) if connector in place.connectors else place
            for place in state.layout
        ]
        display.apply(state, layout, {})
        time.sleep(SETTLE_SECONDS)

    def lend(self) -> dict[str, str]:
        """Virtual monitors cannot be lent. A test can ask for a dry run instead."""
        card = os.environ.get("TUBEPLAY_TEST_LEASE")
        if not card:
            raise SessionError("the simulated TV cannot be lent")
        return {"TUBEPLAY_LEASE_DRY": card}

    def lent_to(self, returned: Callable[[], bool]) -> None:
        """Do nothing: a dry run borrows nothing."""

    def stop(self) -> None:
        """Do nothing: the monitor belongs to the simulator."""

    def position(self) -> int:
        return 1


def _handheld_mode(chosen: Settings, system: System) -> Handheld:
    return chosen.gba_picture if system.folder == "nintendo_gba" else chosen.gb_picture


def handheld_unscaled_reason(
    chosen: Settings,
    system: System,
    area_lines: int,
    choices: Mapping[str, str] | None = None,
) -> str:
    """Return why a handheld is not upscaled vertically, or empty if it is."""
    screen = system.screen
    if screen is None:
        return "Not a handheld."
    if core_options.fills_tv(system, choices or {}):
        return "Not available while filling the TV."
    mode = _handheld_mode(chosen, system)
    if mode is Handheld.ORIGINAL:
        return "Applies when shown full screen."
    if handheld_picture(mode, *screen, area_lines).lines <= screen[1]:
        return "Picture height matches the handheld."
    return ""


def picture_for(
    chosen: Settings, game: Game, area_lines: int, choices: Mapping[str, str] | None = None
) -> Picture:
    """Return the picture the player chose for a game's system."""
    system, screen = game.system, game.system.screen
    if game.vertical:
        # As many lines as fit, chosen by data/crt.slang. No analog filter: it
        # works along the game's own lines, and those stand on end here.
        return Picture(UPRIGHT_SHARE, sharp=chosen.sharp)
    analog = chosen.filters.get(system.folder, Filter.OFF)
    # Never two filters at once. And a picture in a higher resolution has no pixels
    # of the game to filter.
    if system.native_width or core_options.cable_filter_on(system, choices or {}):
        analog = Filter.OFF
    if screen is None or core_options.fills_tv(system, choices or {}):
        return Picture(sharp=chosen.sharp, native_width=system.native_width, filter=analog)
    mode = _handheld_mode(chosen, system)
    picture = handheld_picture(mode, *screen, area_lines)
    unscaled = handheld_unscaled_reason(chosen, system, area_lines, choices)
    scaler = Scaler.BOX if unscaled else chosen.handheld_scaler
    if scaler is Scaler.FSR:
        # FSR resamples game pixels directly to TV height, so there are no raw
        # game pixels left for an analog filter.
        analog = Filter.OFF
    return replace(picture, sharp=chosen.sharp, filter=analog, scaler=scaler)


class Settled[T]:
    """Tells whether a value has stayed as it is for a while."""

    def __init__(self, seconds: float, value: T) -> None:
        self.seconds, self.value, self.since = seconds, value, -seconds

    def __call__(self, value: T) -> bool:
        now = time.monotonic()
        if value != self.value:
            self.value, self.since = value, now
        return now - self.since >= self.seconds


class Session:
    """Start and stop the TV, and run games on it."""

    def __init__(self, output: Output | None = None) -> None:
        self.library = Library(Path(self.settings.library).expanduser())
        self.cores = Cores()
        self.simulated = bool(os.environ.get("TUBEPLAY_SIMULATED"))
        self.output: Output = output or (SimulatedOutput() if self.simulated else TvOutput())
        self.audio = TvAudio()
        # Until when the game that has just started may stay silent, and whether the
        # TV's output was there at the last look.
        self.silent_until: float | None = None
        self.output_back = False
        self.awake = Awake()
        self.unlocked = Unlocked()
        self.pc_sink: str | None = None
        self.modes: list[CrtMode] = []
        self.menu_mode: CrtMode | None = None
        # A 50 Hz mode for the test pattern, if the TV limits allow one, and
        # whether the TV browser is in it now.
        self.slow_mode: CrtMode | None = None
        self.slow_shown = False
        self.game: RetroArch | Stage | None = None
        # Until when to look for the sound of a recomp, and when to look next.
        self.stream_until = self.stream_look = 0.0
        self.overlay: Overlay | None = None
        # A signal that the player tries on the TV, by the name of its setting.
        self.trial: dict[str, Any] = {}
        # The one that the TV has, and whether the player still changes it in the PC app.
        self.signals = self._signals()
        self._signal_settled = Settled(MOVE_SECONDS, self.signals)
        self.playing: Game | None = None
        # The cheats of the game that runs, and the codes of those that are on.
        self.cheats: list[cheats.Cheat] = []
        self.cheats_on: list[str] = []
        self.core_title = ""
        # Its core options, as they were at the start. Only a cable filter is kept current.
        self.choices: dict[str, str] = {}
        # Where that game's picture is, and whether the player still changes that.
        self.placed: tuple[Area, Picture] | None = None
        self._picture_settled = Settled[object](ADJUST_SECONDS, None)
        self.warnings: list[str] = []
        # Why the last game had to run the slower way, or None.
        self.slow: str | None = None
        # The volume at which the player switched the TV's sound off. See `mute`.
        self.muted_at: int | None = None

    @property
    def settings(self) -> Settings:
        """Return the player's settings as they are now."""
        return settings.load()

    def handheld_unscaled_reason(self, game: Game) -> str:
        """Return why a running handheld game is not upscaled vertically, or empty if it is."""
        if game.vertical:
            return "Not available for vertical games."
        if self.game is None:
            return "No game is running."
        mode = self.game.launch.mode
        area = place_area(self.settings.area, mode.width, mode.lines)
        return handheld_unscaled_reason(self.settings, game.system, area.height, self.choices)

    def in_emulator(self, game: Game) -> Game:
        """Return a game with the emulator that the player chose for its system."""
        if not self.settings.emulators.get(game.system.folder):
            return game
        return replace(game, system=EMULATORS[game.system.folder][1])

    @property
    def muted(self) -> bool:
        """Whether the TV's sound is off. Whoever changes the volume wants to hear something."""
        return self.muted_at == self.settings.volume

    def mute(self) -> None:
        """Switch the TV's sound off, or on again. It lasts until Stop at most."""
        self.muted_at = None if self.muted else self.settings.volume

    def _follow_volume(self) -> None:
        if not self.muted:
            self.muted_at = None  # Coming back to that volume later must not mute it again.
        self.audio.set_volume(0 if self.muted else self.settings.volume)

    def _signals(self) -> tuple[TvSignal, TvSignal | None]:
        chosen = replace(self.settings, **self.trial)
        return chosen.signal, chosen.signal_50

    def signal_moved(self) -> bool:
        """Return whether the TV should get another signal position now."""
        wanted = self._signals()
        # A button on the TV said so, or the player has stopped clicking in the PC app.
        settled = self._signal_settled(wanted) or bool(self.trial)
        return settled and wanted != self.signals

    def move_signal(self) -> None:
        """Send the signal from its new position, with the modes that the Library needs now.

        No window may be on the TV.
        """
        self.audio.stop()
        menu_mode = self._plan()
        self.output.move(self.modes, menu_mode)
        self.slow_shown = False
        self._start_audio()

    def show_slow(self, slow: bool) -> None:
        """Put the TV browser into a 50 Hz mode, for its test pattern, or back.

        No window may be on the TV.
        """
        mode = self.slow_mode if slow else self.menu_mode
        if mode is not None:
            self.output.show(mode)
            self.slow_shown = slow

    def cable_filter_on(self) -> bool:
        """Return whether the core of the running game imitates a video cable."""
        playing = self.playing
        return playing is not None and core_options.cable_filter_on(playing.system, self.choices)

    def _hear_cable_filter(self) -> bool:
        """Take in a cable filter that went on or off in the game's own menu."""
        if self.game is None or self.playing is None:
            return False
        before = self.cable_filter_on()
        for option in self.playing.system.offered:
            if option.cable and (value := self.game.cable_filter()) in option.values:
                self.choices[option.key] = value
        return self.cable_filter_on() != before

    def adjust(self) -> bool:
        """Bring the sound and the running game to what the settings say now.

        Return whether the core's own cable filter went on or off.
        """
        self._follow_volume()
        self._give_sound()
        if isinstance(self.game, Stage):
            self.game.tick()
            self._send_sound(self.game)
        heard = self._hear_cable_filter()
        self._place(at_once=heard)
        return heard

    def _give_sound(self) -> None:
        """Unmute a game that has just started, once its sound goes to the TV.

        The TV's signal stops for a moment when a game borrows the TV, and its sound
        output goes away with it. PipeWire then plays the game on the PC. It must
        not wait for the output instead: RetroArch would not draw its first picture
        before, and the TV's signal only comes back with that.
        """
        if self.silent_until is None or self.game is None:
            return
        before, self.output_back = self.output_back, self.audio.back(self.settings.volume)
        # The sound follows a moment after the output, so the second look counts.
        if (before and self.output_back) or time.monotonic() >= self.silent_until:
            self.silent_until = None
            sink = self.audio.sink
            if sink is None:
                self.warnings = ["No sound output on the TV. Sound stays on the PC."]
            elif sink != self.game.launch.audio_device and not isinstance(self.game, Stage):
                # RetroArch opened the PC's output. `_send_sound` does this for a recomp.
                with contextlib.suppress(ProcessLookupError):
                    send_streams(os.getpgid(self.game.process.pid), sink)
            self.game.unmute()

    def _send_sound(self, game: Stage) -> None:
        """Send a recomp's sound to the output it belongs to, wherever it opened it.

        Not every version of SDL takes the wanted output from its environment.
        """
        now = time.monotonic()
        sink = self.audio.sink or self.pc_sink
        if sink is None or game.paused or not self.stream_look <= now < self.stream_until:
            return
        self.stream_look = now + STREAM_EVERY
        process = game.game_process
        if process is not None and send_streams(process, sink):
            self.stream_until = 0.0

    def show_choice(self) -> None:
        """Let the player hear and see at once what they have just chosen on the TV."""
        self._follow_volume()
        self._place(at_once=True)

    def _place(self, *, at_once: bool) -> None:
        """Show changed picture settings in the running game, `at_once` or once they settle."""
        if self.game is None or self.playing is None:
            return
        mode = self.game.launch.mode
        area = place_area(self.settings.area, mode.width, mode.lines)
        picture = picture_for(self.settings, self.playing, area.height, self.choices)
        settled = self._picture_settled((area, picture)) or at_once
        if not settled or self.placed == (area, picture):
            return
        self.placed = area, picture
        game_area = (
            stage_area(area, self.game.launch.spec) if isinstance(self.game, Stage) else area
        )
        self.game.place(game_area, picture)
        if self.overlay is not None:
            self.overlay.set_rects(area, capture_area(area, picture))

    def start(self, *, need_games: bool = True, sound: bool = True) -> None:
        """Switch the TV on in the TV browser's mode."""
        if self.library.root == settings.DEFAULT_LIBRARY:
            self.library.create_folders()
        if need_games and not (self.library.root / "roms").is_dir():
            raise SessionError(f"there is no roms folder in {self.library.root}")
        menu_mode = self._plan()
        try:
            if sound and self._wants_sound:
                self.audio.look()
            self.output.start(self.modes, menu_mode)
            self.awake.start()
            self.unlocked.start()
            if sound:
                self._start_audio()  # If it is not there, a game looks again.
            chosen = self.settings.pc_sink
            if self.settings.audio is Audio.PC and chosen and not self.simulated:
                self.pc_sink = chosen if chosen in pc_sinks() else None
                if self.pc_sink is None:
                    self.warnings.append(
                        "The chosen sound output is not connected. Sound uses the PC's default."
                    )
        except BaseException:
            self.stop()
            raise

    def _modes_wanted(self) -> list[CrtMode]:
        """Return the modes for the Library and the TV, as both are now."""
        chosen = self.settings
        slow = slow_timing(chosen.limits)
        wanted = [MENU_TIMING, *all_timings(self.library, records.TIMINGS.now())]
        # Also without a 50 Hz game in the Library: the test pattern needs the mode.
        wanted += [slow] if slow else []
        return plan_modes(wanted, chosen.limits, chosen.width, CAPACITY, *self._signals())

    def _plan(self) -> CrtMode:
        """Choose the modes for the Library and the TV. Return the TV browser's mode."""
        slow = slow_timing(self.settings.limits)
        self.modes, self.signals = self._modes_wanted(), self._signals()
        menu_mode = nearest_mode(self.modes, MENU_TIMING)
        self.menu_mode = menu_mode
        mode = nearest_mode(self.modes, slow) if slow else None
        self.slow_mode = mode if mode is not None and mode.slow else None
        return menu_mode

    @property
    def _wants_sound(self) -> bool:
        return self.settings.audio is Audio.TV and not self.simulated

    def _start_audio(self) -> None:
        """Open the TV's sound output if it is wanted."""
        if self._wants_sound:
            self.audio.start(self.settings.volume)

    def _close_overlay(self) -> None:
        overlay, self.overlay = self.overlay, None
        if overlay is not None:
            overlay.close()

    def stop(self) -> None:
        """Close the game, so that it saves, and switch the TV off."""
        running, self.game = self.game, None
        with contextlib.ExitStack() as clean:
            clean.callback(self.output.stop)
            clean.callback(self.audio.stop)
            clean.callback(self._close_overlay)
            clean.callback(self.unlocked.stop)
            if running is not None:
                clean.callback(running.stop)
            clean.callback(self.awake.stop)

    def abandon(self) -> None:
        """Close a game that went wrong, and bring the TV browser's mode back."""
        running, self.game = self.game, None
        if running is not None:
            running.stop()
        self._close_overlay()
        if self.menu_mode is not None:
            self.output.show(self.menu_mode)
            self.slow_shown = False

    def prepare(self, game: Game, say: Say) -> Prepared | str:
        """Get a game ready. Return a launch handle, or a message for the player."""
        if game.system is RECOMPS:
            return self._prepare_recomp(game, say)
        if game.system is PORTS:
            return self._prepare_port(game)
        if not self.library.path(game).is_file():
            return "The game file is gone."
        if game.system.emulator:
            return self._prepare_gopher64(game, say)
        missing = self.library.missing_bios(game.system)
        if missing:
            return f"This system needs a BIOS file.\n\nAdd bios/{missing}\nto the Library."
        name = game.system.core
        try:
            if not self.cores.installed(name):
                say(f"Downloading the {name} core...")
                self.cores.install(name)
            self.cores.verify(name)
        except (CoreError, OSError) as error:
            return f"The core is not ready.\n\n{error}."
        try:
            self.library.unpack(game)
        except (ArchiveError, OSError) as error:
            return f"The game could not be unpacked.\n\n{error}."
        return PreparedCore(game)

    def _prepare_recomp(self, game: Game, say: Say) -> PreparedStage | str:
        recomp, found = recomps.BY_KEY[game.name], self.library.originals.get(game.name)
        if found is None or not found.path.is_file():
            return f"The original game is gone.\n\n{recomps.advice(self.library.root, recomp)}."
        try:
            saves = self.library.saves(RECOMPS) / recomp.key
            place = recomps.prepare(recomp, found, saves, say)
            spec = StageSpec.from_recomp(recomp, place)
        except (recomps.RecompError, OSError) as error:
            return f"The game is not ready.\n\n{error}."
        return PreparedStage(game, spec)

    def _prepare_gopher64(self, game: Game, say: Say) -> PreparedEmulator | str:
        try:
            self.library.unpack(game)
            found, saves = Found(self.library.content(game)), self.library.saves(game.system)
            place = recomps.prepare(gopher64.PROGRAM, found, saves, say)
        except (ArchiveError, recomps.RecompError, OSError) as error:
            return f"The game is not ready.\n\n{error}."
        return PreparedEmulator(game, place)

    def _gopher64_spec(self, game: Game, place: recomps.Place, pads: list[Pad]) -> StageSpec:
        """Write gopher64's settings for this start, and return what the stage needs."""
        changes = controllers.Store.load().systems.get(game.system.folder, {})
        devices = [pad.device.path for pad in pads]
        recomp = gopher64.adapter(place.original, self.choices, changes, devices)
        recomps.write_settings(recomp, place.data)
        spec = StageSpec.from_recomp(recomp, place)
        return replace(
            spec,
            reset=gopher64.RESET,
            crop=gopher64.crop(self.choices),
            late=gopher64.pak(self.choices),
        )

    def _prepare_port(self, game: Game) -> PreparedStage | str:
        try:
            saves = self.library.saves(PORTS) / game.name
            script = self.library.path(game)
            ready = portmaster.prepare(script, self.library.root, saves)
            spec = StageSpec.from_port(script, *ready)
        except (portmaster.PortError, OSError) as error:
            return f"The port is not ready.\n\n{error}."
        return PreparedStage(game, spec)

    def recorded(self, game: Game) -> GameTiming | None:
        """Return the timing that the game's core reported. It holds in no other emulator."""
        return None if game.system.emulator else records.TIMINGS.now().get(game.key)

    def timing_of(self, game: Game, choices: Mapping[str, str] | None = None) -> GameTiming:
        """Return the rate and the lines that a game gets, inside the TV's limits."""
        timing = game_timing(game, self.recorded(game))
        rate = core_options.stated_rate(game.system, choices or {})
        if rate is not None:
            timing = replace(timing, refresh=rate)
        return self.settings.limits.clamp(timing)

    def mode_for(self, game: Game, choices: Mapping[str, str] | None = None) -> CrtMode:
        return nearest_mode(self.modes, self.timing_of(game, choices))

    def _mode_to_play(self, game: Game, choices: Mapping[str, str] | None = None) -> CrtMode:
        """Return the game's mode. No window may be on the TV.

        The TV may have no good one yet: the game is new in the Library, or its core has
        told another rate since Start. Then the TV goes dark for a moment to get it.
        """
        now, timing = self.mode_for(game, choices), self.timing_of(game, choices)
        if is_better(nearest_mode(self._modes_wanted(), timing), now, timing):
            self.move_signal()
        return self.mode_for(game, choices)

    def thumbnail_aspect(self, game: Game) -> float:
        """Return the display aspect ratio for a game's save state screenshot."""
        if game.vertical:
            return 3 / 4
        screen = game.system.screen
        if screen is None or core_options.fills_tv(game.system, self.choices):
            return 4 / 3
        mode = _handheld_mode(self.settings, game.system)
        return 4 / 3 if mode is Handheld.STRETCHED else screen[0] / screen[1]

    def _open_overlay(self, area: Area, picture: Picture) -> Path | None:
        self._close_overlay()
        if not all((paths.NATIVE / name).is_file() for name in ("tvoverlay.so", "tvoverlay.json")):
            return None
        try:
            overlay = Overlay(paths.RETROARCH / "overlay.bin")
        except OSError:
            return None
        overlay.set_rects(area, capture_area(area, picture))
        self.overlay = overlay
        return overlay.path

    def launch(
        self, prepared: Prepared, pads: list[Pad], stopping: Callable[[], bool], tell_slow: Say
    ) -> None:
        """Switch to the game's mode and start it."""
        game = prepared.game
        self.playing = game
        match prepared:
            case PreparedStage(spec=spec):
                self.core_title = ""
                self.choices = {}
                self._launch_on_stage(game, spec, pads, stopping, tell_slow)
                return
            case PreparedEmulator(place=place):
                self.core_title = game.system.emulator
                self.choices = core_options.active(game, self.core_title)
                spec = self._gopher64_spec(game, place, pads)
                self._launch_on_stage(game, spec, pads, stopping, tell_slow)
                return
            case PreparedCore():
                pass
        core_title = self.cores.title(game.system.core)
        self.core_title = core_title
        self.choices = core_options.active(game, core_title)
        mode = self._mode_to_play(game, self.choices)
        area = place_area(self.settings.area, mode.width, mode.lines)
        picture = picture_for(self.settings, game, area.height, self.choices)
        self.placed = area, picture
        overlay_path = self._open_overlay(area, picture)
        if overlay_path is not None and game.system.offered:
            saved, _ = core_options.saved_map(game, core_title)
            with contextlib.suppress(OSError):
                core_options.write_live_choices(paths.RETROARCH / "live-choices.txt", saved)
        changes = controllers.Store.load().systems.get(game.system.folder, {})
        controllers.write_profiles(
            paths.RETROARCH / "autoconfig",
            [(pad.device, pad.mapping) for pad in pads],
            menu_toggle=overlay_path is None,
        )
        launch = Launch(
            core=self.cores.path(game.system.core),
            content=self.library.content(game),
            mode=mode,
            area=area,
            picture=picture,
            monitor=0,
            saves=self.library.saves(game.system),
            states=self.library.states(game.system),
            bios=self.library.bios,
            audio_device=self.audio.sink or self.pc_sink,
            muted=self._wants_sound,
            run_ahead=self.settings.run_ahead and game.system.run_ahead,
            options=game.system.options,
            offered=game.system.offered,
            choices=core_options.choices_file(game.system),
            remap=controllers.remap_lines(changes),
            core_title=core_title,
            overlay=overlay_path,
            disc=states.read_disc(self.library.states(game.system), game.name),
            cheats=self._cheats_for(game, menu=overlay_path is not None),
            cheat_length=cheats.longest(game.system.core),
        )
        self.run(launch, paths.RETROARCH, stopping, tell_slow, direct=self.settings.direct)
        self.silent_until = time.monotonic() + SILENT_SECONDS if launch.muted else None
        self.output_back = False

    def _launch_on_stage(
        self,
        game: Game,
        spec: StageSpec,
        pads: list[Pad],
        stopping: Callable[[], bool],
        tell_slow: Say,
    ) -> None:
        self.cheats, self.cheats_on = [], []
        mode = self._mode_to_play(game)
        area = place_area(self.settings.area, mode.width, mode.lines)
        picture = picture_for(self.settings, game, area.height)
        self.placed = area, picture
        launch = StageLaunch(
            spec=spec,
            mode=mode,
            area=stage_area(area, spec),
            picture=picture,
            pads=[(pad.device, pad.mapping) for pad in pads],
            audio_device=self.audio.sink or self.pc_sink,
            muted=self._wants_sound,
            overlay=self._open_overlay(area, picture),
        )
        self.run(launch, paths.STAGE, stopping, tell_slow, direct=self.settings.direct)
        now = time.monotonic()
        self.silent_until = now + SILENT_SECONDS if launch.muted else None
        self.output_back = False
        self.stream_until, self.stream_look = now + STREAM_SECONDS, 0.0

    @staticmethod
    def _begin(launch: Launch | StageLaunch, folder: Path) -> RetroArch | Stage:
        return (
            Stage(launch, folder) if isinstance(launch, StageLaunch) else RetroArch(launch, folder)
        )

    def run(
        self,
        launch: Launch | StageLaunch,
        folder: Path,
        stopping: Callable[[], bool],
        tell_slow: Say = lambda _: None,
        *,
        direct: bool,
    ) -> None:
        """Start a game on the borrowed TV, or through the desktop if that fails.

        `stopping` is called while this waits. It says whether to give up.
        `tell_slow` gets the reason before a game starts the slower way.
        """
        self.slow = None
        if direct:
            self.slow = self._run_direct(launch, folder, stopping)
            if self.slow is None:
                if self.game is not None:
                    self.game.go_first()
                return
        if os.environ.get("TUBEPLAY_TEST_LEASE"):
            # The desktop may be the player's own. This would move the real TV on it.
            raise SessionError(self.slow or "a dry run does not go through the desktop")
        self.output.show(launch.mode)
        if self.slow is not None:
            tell_slow(self.slow)
        if not stopping():
            self.game = self._begin(replace(launch, monitor=self.output.position()), folder)
            self.game.go_first()

    def _run_direct(
        self, launch: Launch | StageLaunch, folder: Path, stopping: Callable[[], bool]
    ) -> str | None:
        """Return None when the game has the TV, or the reason why it has not."""
        if not all(
            (paths.NATIVE / name).is_file() for name in ("tvborrow", "tvlease.so", "tvlease.json")
        ):
            # Without the library, RetroArch would look for a display by itself.
            return "the library for it is missing. Run ./install.sh again"
        try:
            lease = self.output.lend()
        except (DisplayError, SessionError) as error:
            return str(error)
        lease = {**lease, "TUBEPLAY_LEASE_CLOCK": str(int(self.settings.real_refresh))}
        self.game = game = self._begin(replace(launch, lease=lease), folder)
        self.output.lent_to(game.returned_tv)
        deadline = time.monotonic() + LEASE_SECONDS
        while time.monotonic() < deadline:
            status = game.lease_status()
            if status == "shown":
                return None
            if status.startswith("failed: "):
                break
            if stopping() or game.process.poll() is not None:
                return None  # Stopped, or the game itself is broken. The TV is not to blame.
            time.sleep(0.02)
        else:
            status = "failed: the game did not appear on the TV"
        game.stop(2)
        self.game = None
        return status.removeprefix("failed: ")

    def lost_tv(self) -> bool:
        """Return whether the TV was taken away from a game that had it."""
        return self.game is not None and self.game.lease_status().startswith("failed: ")

    def _record(self, game: Game, timing: GameTiming | None) -> None:
        """Remember what the game left behind. A full disk must not end the session."""
        # A rate that came from a core option says nothing about the game itself.
        stated = core_options.stated_rate(game.system, self.choices) is not None
        if timing is not None and not stated:
            with contextlib.suppress(OSError):  # The core reports it again next time.
                records.TIMINGS.change(lambda timings: timings | {game.key: timing})
        with contextlib.suppress(OSError):  # The defaults are only tidied away.
            core_options.forget_defaults(game.system)

    def _cheats_for(self, game: Game, *, menu: bool) -> tuple[str, ...]:
        """Find the game's cheats. Return the codes that are on, as the player left them.

        Without the in-game menu nobody could switch a cheat off, so there are none.
        """
        self.cheats = cheats.for_game(self.library, game) if menu else []
        on = cheats.read_on(self.library.states(game.system), game.name) if self.cheats else ()
        self.cheats_on = [cheat.code for cheat in self.cheats if cheat.code in on]
        if cheats.too_many(game.system.core, self.cheats_on):
            self.cheats_on = []
        return tuple(self.cheats_on)

    def switch_cheats(self, game: Game, chosen: Collection[int]) -> str | None:
        """Switch these cheats of the running game on, and its others off.

        `chosen` counts in `self.cheats`. Return a message if that fails. The
        wrapper core must then be told: see `Overlay.bump_options`.
        """
        codes = [cheat.code for at, cheat in enumerate(self.cheats) if at in chosen]
        if cheats.too_many(game.system.core, codes):
            return "Too many cheats are on"
        if self.game is None or isinstance(self.game, Stage):
            return "The game is not running"
        try:
            self.game.set_cheats(codes)
        except OSError:
            return "The cheats could not be switched"
        self.cheats_on = codes
        # The next time starts with the same cheats.
        with contextlib.suppress(OSError):
            cheats.write_on(self.library.states(game.system), game.name, codes)
        return None

    def _back_to_browser(self) -> None:
        """Bring the TV browser's mode back after a game."""
        if self._signals() != self.signals:
            self.move_signal()
        elif self.menu_mode is not None:
            self.output.show(self.menu_mode)
            self.slow_shown = False

    def finish(self, game: Game) -> str | None:
        """Tidy up after a game. Return a message if it did not run. See failures.py."""
        running, self.game = self.game, None
        self._close_overlay()
        if running is None:
            return None
        if isinstance(running, Stage):
            if game.system is RECOMPS:
                recomp = recomps.BY_KEY[game.name]
                with contextlib.suppress(OSError):  # The next start tries again.
                    recomps.share_files(recomp, self.library.saves(RECOMPS) / recomp.key)
            self._back_to_browser()
            return running.problem()
        timing = running.timing()
        problem = failures.explain(
            running.log_text(),
            game,
            running.launch.content,
            running.process.returncode,
            started=timing is not None,
        )
        # An arcade game without its files reports a picture that is not the game's.
        ran = timing is not None and not running.process.returncode
        self._record(game, None if ran and problem else timing)
        drive = running.disc()
        if drive is not None and drive[1] > 1:
            # The next time starts with the disc that is in the drive now.
            with contextlib.suppress(OSError):
                states.write_disc(self.library.states(game.system), game.name, drive[0])
        self._back_to_browser()
        if problem is not None and self.cheats_on:
            # A cheat can stop a game. With it on at every start, nobody
            # would reach the menu that switches it off.
            with contextlib.suppress(OSError):
                cheats.write_on(self.library.states(game.system), game.name, [])
            problem += "\n\nIts cheats are off now."
        return problem


def check_signal() -> int:
    """Switch the TV output on, list its modes, switch it off again, and give a verdict.

    Run this with the dongle connected and the TV unplugged. Starting a session is
    the check: the helper refuses a mode outside the 15 kHz window, and the session
    refuses an output that offers any mode of the driver's own.
    """
    session = Session()
    try:
        session.start(need_games=False, sound=False)
    except SessionError as error:
        print(f"The signal is not ready: {error}")
        print("Leave the TV unplugged. Step 2 of docs/hardware-check.md says what to do.")
        return 1
    try:
        for mode in session.modes:
            print(
                f"{mode.width}x{mode.lines} at {mode.refresh:.3f} Hz, "
                f"line rate {mode.h_freq / 1000:.3f} kHz"
            )
        if isinstance(session.output, TvOutput):
            tv = session.output.display.state().tv()
            shown = tv.current.id if tv and tv.current else "nothing"
            print(f"GNOME offers these {len(session.modes)} modes and no others. It shows {shown}.")
    finally:
        session.stop()
    print("The TV output is off again.")
    # Nothing here can see what the dongle makes of it.
    print("The PC's signal is right for a CRT TV. You can connect the TV.")
    return 0
