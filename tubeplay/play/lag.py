"""Measure input lag: from a button press reaching Linux to the frame on screen.

A virtual gamepad presses a button at random moments. The test core draws a small
square in the same frame that it reads the press. Nobody has to see it: the
kernel or the compositor reports when that frame's scanout began. The controller's own delay and a
real game's own delay are not part of the result.
"""

import fcntl
import os
import random
import statistics
import struct
import time
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path

from tubeplay.base import paths
from tubeplay.base.settings import PictureArea
from tubeplay.crt.picture import Picture, place_area
from tubeplay.input import controllers, evdev
from tubeplay.play.retroarch import Launch
from tubeplay.play.session import Session, SessionError

TARGET_MS = 16.7  # The least is about 8: a press waits half a frame on average.
PRESSES = 60
SETTLE_FRAMES = 150  # Before the first press.
VARIANTS = (("directly on the TV", True), ("through the desktop", False))
_BUTTON = 0x130
_NAME = "tubeplay lag meter"
_IDS = (6, 0x1209, 0x7470, 1)  # A virtual bus, and a vendor number for hobby projects.
_SET_EVBIT, _SET_KEYBIT, _SET_ABSBIT = 0x40045564, 0x40045565, 0x40045567
_DEV_SETUP, _ABS_SETUP, _CREATE, _DESTROY = 0x405C5503, 0x401C5504, 0x5501, 0x5502


@dataclass(frozen=True)
class Result:
    """The lag of each press, in milliseconds, and how frames were shown."""

    lags: list[float]
    late: float  # The share of frames that stayed away for a refresh or more.
    refresh_ms: float
    missed: int
    timing: str = ""  # What native/display/tvlease.c last said about its clock.

    @property
    def median(self) -> float:
        return statistics.median(self.lags)

    @property
    def worst(self) -> float:
        return sorted(self.lags)[int(len(self.lags) * 0.95)]


class _Button:
    """A gamepad with buttons and one stick, made with uinput."""

    def __init__(self) -> None:
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        for kind in (evdev.EV_KEY, evdev.EV_ABS):
            fcntl.ioctl(self.fd, _SET_EVBIT, kind)
        for key in range(0x130, 0x13F):
            fcntl.ioctl(self.fd, _SET_KEYBIT, key)
        for axis in (0, 1):
            fcntl.ioctl(self.fd, _SET_ABSBIT, axis)
            setup = struct.pack("@H2x6i", axis, 0, -32768, 32767, 0, 0, 0)
            fcntl.ioctl(self.fd, _ABS_SETUP, setup)
        fcntl.ioctl(self.fd, _DEV_SETUP, struct.pack("@4H80sI", *_IDS, _NAME.encode(), 0))
        fcntl.ioctl(self.fd, _CREATE)
        time.sleep(0.5)  # Give udev time to open the device to us.

    def set(self, value: int) -> int:
        """Press or let go. Return the time in nanoseconds."""
        report = struct.pack("@llHHi", 0, 0, evdev.EV_KEY, _BUTTON, value)
        now = time.monotonic_ns()
        os.write(self.fd, report + struct.pack("@llHHi", 0, 0, 0, 0, 0))
        return now

    def close(self) -> None:
        fcntl.ioctl(self.fd, _DESTROY)
        os.close(self.fd)


def _rows(path: Path) -> list[list[int]]:
    rows = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if all(part.lstrip("-").isdigit() for part in parts):
            rows.append([int(part) for part in parts])
    return rows


def analyse(pressed: list[int], core: list[list[int]], shown: list[list[int]]) -> Result:
    """Match each press with the frame that answered it."""
    answers = [(at, frame) for frame, held, at in core if held]
    frames = {row[0]: row[2] for row in shown if len(row) == 5 and row[2]}
    lags = []
    for index, press in enumerate(pressed):
        end = pressed[index + 1] if index + 1 < len(pressed) else press + 1_000_000_000
        frame = next((frame for at, frame in answers if press <= at < end), None)
        if frame is not None and frame in frames:
            lags.append((frames[frame] - press) / 1e6)
    rows = [row for row in shown if len(row) == 5 and row[2]]
    refresh = statistics.median(row[3] for row in rows) / 1e6 if rows else 0.0
    gaps = [(b[2] - a[2]) / 1e6 for a, b in pairwise(rows[SETTLE_FRAMES:])]
    late = sum(gap > 1.5 * refresh for gap in gaps) / len(gaps) if gaps else 0.0
    return Result(lags, late, refresh, len(pressed) - len(lags))


def _press_at_random(button: _Button, count: int) -> list[int]:
    chance = random.Random(7)  # noqa: S311 - only spreads the presses over the frame
    pressed = []
    for _ in range(count):
        pressed.append(button.set(1))
        time.sleep(0.06)
        button.set(0)
        time.sleep(0.08 + chance.random() * 0.05)
    return pressed


def measure(session: Session, *, direct: bool) -> Result:
    """Run the test core on the TV and measure one way to draw."""
    mode = session.menu_mode
    if mode is None:
        raise SessionError("the session has not started")
    folder = paths.STATE / "lag" / ("direct" if direct else "desktop")
    folder.mkdir(parents=True, exist_ok=True)
    core_log, present_log = folder / "core.log", folder / "present.log"
    button = _Button()
    os.environ["TUBEPLAY_TEST"] = f"320x240@{mode.refresh:.6f}:mark"
    os.environ["TUBEPLAY_TEST_LOG"] = str(core_log)
    os.environ["TUBEPLAY_PRESENT_LOG"] = str(present_log)
    try:
        for path in (core_log, present_log):
            path.unlink(missing_ok=True)
        device = next((d for d in evdev.controllers() if d.name == _NAME), None)
        if device is None:
            raise SessionError("the virtual gamepad did not appear")
        profile = [(device, controllers.standard_layout(device))]
        controllers.write_profiles(folder / "autoconfig", profile)
        launch = Launch(
            core=paths.NATIVE / "tubeplay_test_libretro.so",
            content=None,
            mode=mode,
            area=place_area(PictureArea(), mode.width, mode.lines),
            picture=Picture(),
            monitor=0,
            saves=folder / "saves",
            states=folder / "states",
            bios=folder,
            audio_device=session.audio.sink,
        )
        session.run(launch, folder, lambda: False, direct=direct)
        game = session.game
        if direct and session.slow:
            raise SessionError(session.slow)
        if game is None:
            raise SessionError("the test core did not start")
        try:
            time.sleep(3)
            if game.process.poll() is not None:
                raise SessionError("the test core did not start")
            pressed = _press_at_random(button, PRESSES)
            time.sleep(0.2)
        finally:
            game.stop()
            session.game = None
        result = analyse(pressed, _rows(core_log), _rows(present_log))
        notes = [line[2:] for line in present_log.read_text().splitlines() if line[:2] == "# "]
        return replace(result, timing=notes[-1] if notes else "")
    except FileNotFoundError as error:
        raise SessionError("no frames were reported") from error
    finally:
        button.close()
        for name in ("TUBEPLAY_TEST", "TUBEPLAY_TEST_LOG", "TUBEPLAY_PRESENT_LOG"):
            os.environ.pop(name, None)


def main() -> int:
    """Start the TV, measure each configuration, and print the results."""
    session = Session()
    try:
        session.start(need_games=False)
    except SessionError as error:
        print(error)
        return 1
    try:
        for name, direct in VARIANTS:
            try:
                result = measure(session, direct=direct)
            except SessionError as error:
                print(f"{name}: not measured, {error}", flush=True)
                continue
            if len(result.lags) < PRESSES // 2:
                print(f"{name}: only {len(result.lags)} of {PRESSES} presses were matched")
                continue
            verdict = "within one frame" if result.median <= TARGET_MS else "over one frame"
            print(
                f"{name}: median {result.median:.1f} ms ({verdict}), "
                f"95% under {result.worst:.1f} ms, refresh {result.refresh_ms:.2f} ms, "
                f"{result.late:.1%} of frames late, {result.missed} missed"
                + (f", {result.timing}" if result.timing else ""),
                flush=True,
            )
    except SessionError as error:
        print(error)
        return 1
    finally:
        session.stop()
    if session.simulated:
        print("This was the simulated TV. These numbers say nothing about the real one.")
    return 0
