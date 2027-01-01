"""Run a recomp on its private screen, through native/stage/tvstage.c.

`Stage` answers to the session as `RetroArch` does. What a recomp has no notion of,
such as discs, it answers with nothing.
"""

import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from tubeplay.base import paths
from tubeplay.base.timing import CrtMode, GameTiming
from tubeplay.crt.connectors import vulkan_driver_select
from tubeplay.crt.picture import Area, Picture
from tubeplay.games import recomps
from tubeplay.games.recomps import TV_REFRESH, Place, QuickSave, Recomp, Step
from tubeplay.input.controllers import Layout, to_sdl
from tubeplay.input.evdev import Device
from tubeplay.play.priority import raise_priority
from tubeplay.play.retroarch import GIVE_BACK_SECONDS, holding, read_status

# How long the stage needs to end a game: see QUIT_MS in native/stage/tvstage.c.
STOP_SECONDS = 5.0
# How long a game may take to write its save state. The largest has 64 MB and takes 1 to 3.
SAVE_SECONDS = 6.0
# A state that has not grown for this long is complete.
WRITE_SECONDS = 0.1
# After this long without a picture, the TV says that something may be wrong.
SLOW_SECONDS = 40.0
# A game makes its files from the original in a few seconds. After this long, the
# answers to its questions are given again.
RETRY_SECONDS = 12.0
# A recomp's pictures take less even times than an emulator's. Replayed from recordings of
# real games, twice the time to spare saved one to two pictures a minute, for half a
# millisecond of input lag.
MARGIN_MS = "2"
STARTING = "Starting..."
FIRST_START = "Getting ready for the first time. This takes a moment."
VERY_SLOW = "Still starting. The menu button leads out of here."

_GAME = re.compile(r"^\[stage\] the game is process (\d+)$", re.MULTILINE)
_FAILED = re.compile(r"^\[stage\] failed: (.+)$", re.MULTILINE)
_MISSING_LIB = re.compile(
    r"error while loading shared libraries:\s+([^\s:]+):\s+"
    r"(?:cannot open shared object file|wrong ELF class)"
)
_LIBRARY_PACKAGES = {
    "libSDL2-2.0.so.0": "libsdl2-2.0-0",
    "libSDL2_image-2.0.so.0": "libsdl2-image-2.0-0",
    "libSDL2_mixer-2.0.so.0": "libsdl2-mixer-2.0-0",
    "libSDL2_net-2.0.so.0": "libsdl2-net-2.0-0",
    "libSDL2_ttf-2.0.so.0": "libsdl2-ttf-2.0-0",
    "libGL.so.1": "libgl1 (or libgl1:i386 for 32-bit games)",
    "libopenal.so.1": "libopenal1 (or libopenal1:i386 for 32-bit games)",
}
_FIRST_PICTURE = "[stage] first picture"


@dataclass(frozen=True)
class StageSpec:
    """Resolved command, environment, and stage settings for one recomp or port."""

    program: Path
    arguments: tuple[str, ...] = ()
    folder: str = "."
    environment: Mapping[str, str] = field(default_factory=dict)
    quit: str = "term"
    hidden: tuple[str, ...] = ("back", "guide")
    refresh: float = TV_REFRESH
    capture: str = "vulkan"
    overscan: int = 100
    screen: tuple[int, int] = (2560, 1920)
    data: Path | None = None
    made: str = ""
    first_steps: tuple[Step, ...] = ()
    steps: tuple[Step, ...] = ()
    then: tuple[Step, ...] = ()
    thread: str = ""
    settles: float = 0.0
    quick_save: QuickSave | None = None
    # The key that resets the console, if the program is an emulator.
    reset: str = ""
    # Lines of 240 to crop at the top and at the bottom, and as much at the sides.
    crop: int = 0
    # Something to do once the game has run for a while, when the player sees it already.
    late: Step | None = None

    @classmethod
    def from_recomp(cls, recomp: Recomp, place: Place) -> StageSpec:
        """Resolve a recomp adapter and its prepared Place into a StageSpec."""
        quick = recomp.quick_save
        return cls(
            program=place.program,
            arguments=tuple(place.fill(arg, recomp) for arg in recomp.arguments),
            folder=place.fill(recomp.folder, recomp),
            environment=recomps.environment(recomp, place),
            quit=recomp.quit,
            hidden=recomp.hidden,
            refresh=recomp.refresh,
            capture=recomp.capture,
            overscan=recomp.overscan,
            screen=recomp.screen,
            data=place.data,
            made=recomp.made,
            first_steps=recomp.first_steps,
            steps=recomp.steps,
            then=recomp.then,
            thread=recomp.thread,
            settles=recomp.settles,
            quick_save=quick and replace(quick, file=place.fill(quick.file, recomp)),
        )

    @classmethod
    def from_port(cls, script: Path, data: Path, environment: Mapping[str, str]) -> StageSpec:
        """Return the StageSpec of a PortMaster `.sh` script that `portmaster.prepare` got ready."""
        return cls(
            program=Path("/bin/bash"),
            arguments=(str(script.resolve()),),
            folder=str(script.parent.resolve()),
            environment=environment,
            quit="close",
            hidden=("guide",),
            capture="auto",
            screen=(1280, 960),  # Text of a fixed size is larger here.
            data=data,
        )

    def needs_first_start(self) -> bool:
        return bool(self.made) and self.data is not None and not (self.data / self.made).is_file()


@dataclass(frozen=True)
class StageLaunch:
    """Everything the stage needs to run one recomp or port."""

    spec: StageSpec
    mode: CrtMode
    area: Area
    picture: Picture
    pads: Sequence[tuple[Device, Layout]] = ()
    monitor: int = 0  # Position in `outputs.monitor_models()`.
    audio_device: str | None = None
    # Wait with the start of the game until `unmute`. The TV shows black until then.
    muted: bool = False
    # Draw directly on the borrowed TV, with this environment. None: on the desktop.
    lease: Mapping[str, str] | None = None
    # Shared memory file for tubeplay's in-game menu.
    overlay: Path | None = None


def _picture_area(area: Area) -> str:
    return f"{area.x},{area.y},{area.width},{area.height}"


def write_secret(path: Path) -> None:
    """Write the key to the private screen, in the format of an X authority file."""
    name, wild = b"MIT-MAGIC-COOKIE-1", 0xFFFF
    text = struct.pack(">HHHH", wild, 0, 0, len(name)) + name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    file = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(file, "wb") as secret:
        secret.write(text + struct.pack(">H", 16) + secrets.token_bytes(16))


def controller_lines(target: Recomp | StageSpec, pads: Sequence[tuple[Device, Layout]]) -> str:
    """Return the player's controllers for SDL, without the buttons a game must not see."""
    lines = []
    for device, layout in pads:
        # SDL 2 and 3 put a checksum of the name into the number. Zero fits any.
        number = device.sdl_guid[:2] + b"\0\0" + device.sdl_guid[4:]
        seen = {role: control for role, control in layout.items() if role not in target.hidden}
        if seen:
            lines.append(to_sdl(number.hex(), device.name, seen, device))
    return "\n".join(dict.fromkeys(lines))


class Stage:
    """One running recomp."""

    def __init__(self, launch: StageLaunch, folder: Path | None = None) -> None:
        folder = folder or paths.STAGE
        folder.mkdir(parents=True, exist_ok=True)
        self.launch, self.folder = launch, folder
        self.log = folder / "stage.log"
        self.lease = folder / "lease"
        self.lease.unlink(missing_ok=True)
        # The files of the core options in a running game. No program here follows them:
        # it takes the player's choices when it starts.
        self.live_options = folder / "live-options.txt"
        self.live_choices = folder / "live-choices.txt"
        secret = folder / "authority"
        write_secret(secret)
        spec = launch.spec
        command: list[str | Path] = [
            paths.NATIVE / "tvstage",
            spec.program,
            *spec.arguments,
        ]
        layers: list[str] = []
        if launch.overlay is not None:
            layers.append("VK_LAYER_TUBEPLAY_overlay")
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or folder)
        width, height = spec.screen
        chosen = {
            "TUBEPLAY_STAGE": str(runtime / f"tubeplay-stage-{os.getpid()}"),
            "TUBEPLAY_STAGE_SIZE": f"{width}x{height}",
            "TUBEPLAY_STAGE_AREA": _picture_area(launch.area),
            "TUBEPLAY_STAGE_QUIT": spec.quit,
            "TUBEPLAY_STAGE_LAYERS": "VK_LAYER_TUBEPLAY_frames",
            "XAUTHORITY": str(secret),
            "VK_ADD_LAYER_PATH": str(paths.NATIVE),
        }
        if launch.lease is None:
            chosen["TUBEPLAY_OUTPUT"] = str(launch.monitor)
        else:
            mode = launch.mode
            # This program holds the TV, and gives it back however the game ends.
            command.insert(0, paths.NATIVE / "tvborrow")
            layers.append("VK_LAYER_TUBEPLAY_lease")
            chosen |= {
                "TUBEPLAY_LEASE_MODE": f"{mode.width}x{mode.lines}@{mode.refresh:.4f}",
                "TUBEPLAY_LEASE_STATUS": str(self.lease),
                "TUBEPLAY_LEASE_MARGIN": MARGIN_MS,
                **launch.lease,
            }
        chosen["VK_INSTANCE_LAYERS"] = ":".join(layers)
        if spec.refresh != TV_REFRESH:
            chosen["TUBEPLAY_STAGE_REFRESH"] = str(launch.mode.refresh)
        if spec.capture != "vulkan":
            chosen["TUBEPLAY_STAGE_CAPTURE"] = spec.capture
        if launch.overlay is not None:
            chosen["TUBEPLAY_OVERLAY"] = str(launch.overlay)
        environment = {
            name: value for name, value in os.environ.items() if not name.startswith("SDL_")
        }
        with self.log.open("wb") as log:
            self.process = subprocess.Popen(
                command,
                cwd=spec.folder,
                env=environment
                | vulkan_driver_select()
                | self._sound()
                | dict(spec.environment)
                | {"SDL_GAMECONTROLLERCONFIG": controller_lines(spec, launch.pads)}
                | chosen,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=log,
                # In a group of its own, no signal for the session's group kills tvborrow.
                process_group=0,
                pass_fds=holding(launch.lease),
            )
        self.asked = False  # tubeplay told it to end.
        self.begun = False  # The game itself was started.
        self.paused = False
        self.first = spec.needs_first_start()
        self._steps: list[Step] = [*(spec.first_steps if self.first else ()), *spec.steps]
        self._late = spec.late
        # Seconds that the game has run since the start, and since the last step.
        self._ran = self._since = 0.0
        self._looked = time.monotonic()
        self._seen = False  # The game has drawn a picture.
        self._ready = False
        if not launch.muted:
            self.command("start")
            self.begun = True

    def _sound(self) -> dict[str, str]:
        if os.environ.get("TUBEPLAY_SIMULATED"):  # See tools/simtv.py.
            nowhere = "/nonexistent"  # Not every game uses SDL for its sound.
            return {
                **{"SDL_AUDIODRIVER": "dummy", "SDL_AUDIO_DRIVER": "dummy"},
                **{"PULSE_SERVER": f"unix:{nowhere}", "PIPEWIRE_REMOTE": nowhere},
                "ALSA_CONFIG_PATH": "/dev/null",
                "ALSOFT_DRIVERS": "null",
            }
        # Not PipeWire's own driver: a game that is paused would hold up every
        # other sound on the same output. PipeWire's PulseAudio server does not wait.
        sound = {"SDL_AUDIODRIVER": "pulseaudio", "SDL_AUDIO_DRIVER": "pulseaudio"}
        if self.launch.audio_device:
            sound["PULSE_SINK"] = self.launch.audio_device
            # The same for a game that goes through ALSA, and so through PipeWire itself.
            sound["PIPEWIRE_NODE"] = self.launch.audio_device
        return sound

    def command(self, text: str) -> None:
        """Send one command. See native/stage/tvstage.c."""
        if self.process.stdin is None or self.process.poll() is not None:
            return
        try:
            self.process.stdin.write(text.encode() + b"\n")
            self.process.stdin.flush()
        except BrokenPipeError:
            pass

    # --- While it runs ---

    def tick(self) -> None:
        """Go on with the way through the launcher. The session calls this all the time."""
        now = time.monotonic()
        passed, self._looked = now - self._looked, now
        if self.paused or not self.begun:
            return
        self._ran += passed
        if self._late is not None and self._ran >= self._late.after:
            self.command(self._late.command)
            self._late = None
        if self._ready:
            return
        if not self._seen:
            self._seen = _FIRST_PICTURE in self.log_text()
            return
        self._since += passed
        if self._steps:
            if self._since >= self._steps[0].after:
                self.command(self._steps.pop(0).command)
                self._since = 0.0
            return
        spec = self.launch.spec
        if self.first:
            if not spec.needs_first_start():
                self.first = False
                self._steps = [*spec.then]
                self._since = 0.0
            elif self._since > RETRY_SECONDS:
                # It has made no file. Perhaps it did not take the answers.
                self._steps = [*spec.first_steps]
                self._since = 0.0
            return
        if spec.thread and not self._has_thread(spec.thread):
            self._steps = [*spec.steps[-1:]]
            return
        self._ready = self._since >= spec.settles

    def _has_thread(self, name: str) -> bool:
        """Return whether the game has a thread whose name starts like this."""
        pid = self.game_process
        if pid is None:
            return False
        for path in Path(f"/proc/{pid}/task").glob("*/comm"):
            try:
                if path.read_text(errors="replace").startswith(name):
                    return True
            except OSError:
                continue  # It has just ended.
        return False

    def curtain(self) -> str | None:
        """Return what the TV says instead of the game's picture, or None for the picture."""
        if self._ready:
            return None
        if self._ran > SLOW_SECONDS:
            return VERY_SLOW
        return FIRST_START if self.first else STARTING

    @property
    def game_process(self) -> int | None:
        """Return the number of the game's process. It is also that of its group."""
        found = _GAME.search(self.log_text())
        return int(found[1]) if found else None

    def unmute(self) -> None:
        """Start a game that waited for the TV's sound output."""
        if not self.begun:
            self.begun = True
            self.command("start")

    def pause(self) -> None:
        self.paused = True
        self.command("pause")

    def resume(self, *, reset: bool = False) -> None:
        """Let a paused game run again, from its start with `reset`."""
        self.paused = False
        self.command("resume")
        if reset:
            self.command(f"key {self.launch.spec.reset}")

    def _quick_save(self) -> tuple[QuickSave, Path]:
        quick = self.launch.spec.quick_save
        assert quick is not None  # noqa: S101 - the menu offers no slots without.
        return quick, Path(quick.file)

    def save_state(self, target: Path) -> bool:
        """Save the paused game's state as `target`. Return whether that worked.

        The game writes its one quick save itself, and has to run for that moment.
        """
        quick, file = self._quick_save()
        file.unlink(missing_ok=True)
        self.resume()
        self.command(f"hold {quick.save}")
        deadline = time.monotonic() + SAVE_SECONDS
        size = 0
        while time.monotonic() < deadline:
            time.sleep(WRITE_SECONDS)
            before, size = size, file.stat().st_size if file.is_file() else 0
            if size and size == before:
                break
        saved = size > 0
        self.pause()
        if saved:
            paths.copy_atomic(file, target)
            file.unlink(missing_ok=True)
        return saved

    def load_state(self, source: Path) -> None:
        """Load a state into the running game, as its quick save. It can miss the key."""
        quick, file = self._quick_save()
        self._late = None  # The state brings what this would do, such as a pak.
        shutil.copyfile(source, file)
        self.command(f"hold {quick.load}")

    def place(self, area: Area, picture: Picture) -> None:
        """Move or resize the picture of the running game."""
        if (area, picture) != (self.launch.area, self.launch.picture):
            self.launch = replace(self.launch, area=area, picture=picture)
            self.command(f"area {_picture_area(area)}")

    def disc(self) -> tuple[int, int] | None:
        return None

    def cable_filter(self) -> str:
        return ""

    def timing(self) -> GameTiming | None:
        """Return nothing: the game follows the TV, and not the other way round."""
        return None

    def go_first(self) -> None:
        """Let the stage go before other programs. A late picture costs input lag."""
        stage = self.process.pid
        if self.launch.lease is not None:  # native/display/tvborrow.c runs it.
            try:
                children = Path(f"/proc/{stage}/task/{stage}/children").read_text().split()
            except OSError:
                return
            if not children:
                return
            stage = int(children[0])
        raise_priority(stage)

    # --- The end ---

    def stop(self, timeout: float = STOP_SECONDS) -> None:
        """Ask the game to end, and insist if needed.

        The stage ends the game by force after a while, and then itself. Nothing here
        may kill `tvborrow`: that could crash GNOME. See docs/adr/0005.
        """
        self.asked = True
        self.command("quit")
        try:
            self.process.wait(max(timeout, STOP_SECONDS))
            return
        except subprocess.TimeoutExpired:
            self.process.terminate()
        try:
            self.process.wait(GIVE_BACK_SECONDS)
        except subprocess.TimeoutExpired:
            if self.launch.lease is None:
                self.process.kill()
                self.process.wait()

    def lease_status(self) -> str:
        """Return "shown", "failed: " and the reason, "returned", or nothing so far."""
        return read_status(self.lease.parent)

    def returned_tv(self) -> bool:
        """Return whether GNOME confirmed that it has the TV back."""
        return self.lease_status() == "returned"

    def log_text(self) -> str:
        """Return what the stage and the game have said so far."""
        try:
            return self.log.read_text(errors="replace")
        except OSError:
            return ""

    def problem(self) -> str | None:
        """Return why the game did not run, in words for the TV, or None if it did."""
        code = self.process.returncode
        if self.asked or not code:
            return None
        log = self.log_text()
        started = _FIRST_PICTURE in log
        text = "The game stopped by itself." if started else "The game did not start."
        if missing := _MISSING_LIB.findall(log):
            lib = missing[-1]
            hint = _LIBRARY_PACKAGES.get(lib)
            detail = (
                f"Missing library {lib} (install {hint})." if hint else f"Missing library {lib}."
            )
            return f"{text}\n\n{detail}"
        if failed := _FAILED.findall(log):
            return f"{text}\n\n{failed[-1][:150]}"
        if code > 128 and code - 128 in signal.valid_signals():
            return "The game crashed." if started else "The game crashed while starting."
        said = [
            line for line in log.splitlines() if line.strip() and not line.startswith("[stage]")
        ]
        return f"{text}\n\n{said[-1].strip()[:150] if said else ''}".rstrip()
