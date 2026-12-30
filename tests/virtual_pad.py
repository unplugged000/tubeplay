"""A virtual gamepad made with uinput, for tests that need a real device.

Every program on the computer sees it, also a game that somebody plays on the TV.
So it refuses to work while a session has the TV.
"""

import fcntl
import os
import re
import struct
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Self

from tubeplay.input.evdev import EV_ABS, EV_FF, EV_KEY, FF_GAIN

_SET_EVBIT, _SET_KEYBIT, _SET_ABSBIT = 0x40045564, 0x40045565, 0x40045567
_SET_FFBIT, _FF_RUMBLE = 0x4004556B, 0x50
_EVENT = struct.Struct("@llHHi")
_DEV_SETUP, _ABS_SETUP = 0x405C5503, 0x401C5504
_CREATE, _DESTROY = 0x5501, 0x5502

STICK = (0, -32768, 32767)
TRIGGER = (0, 0, 255)
HAT = (0, -1, 1)
# The layout of the kernel's xpad driver, which 8BitDo's X-input mode uses.
XPAD_KEYS = (0x130, 0x131, 0x133, 0x134, 0x136, 0x137, 0x13A, 0x13B, 0x13C, 0x13D, 0x13E)
XPAD_AXES = {0: STICK, 1: STICK, 2: TRIGGER, 3: STICK, 4: STICK, 5: TRIGGER, 16: HAT, 17: HAT}


# The player's own session holds this, wherever a test keeps its files.
TV_LOCK = Path.home() / ".local/state/tubeplay/tv.lock"


class SomebodyPlaysError(RuntimeError):
    """A real session has the TV."""


def refuse_while_somebody_plays() -> None:
    """Look at the lock without taking it: that could stop a session from starting."""
    try:
        file = TV_LOCK.stat().st_ino
    except FileNotFoundError:
        return
    if re.search(rf"FLOCK .* WRITE .*:{file} ", Path("/proc/locks").read_text()):
        raise SomebodyPlaysError("a session has the TV, and its game would see this pad")


class VirtualPad:
    def __init__(
        self,
        name: str = "Microsoft X-Box 360 pad",
        ids: tuple[int, int, int, int] = (3, 0x045E, 0x028E, 0x0110),
        keys: Sequence[int] = XPAD_KEYS,
        axes: Mapping[int, tuple[int, int, int]] = XPAD_AXES,
    ) -> None:
        refuse_while_somebody_plays()
        self.fd = os.open("/dev/uinput", os.O_RDWR | os.O_NONBLOCK)
        for kind in (EV_KEY, EV_ABS, EV_FF):
            fcntl.ioctl(self.fd, _SET_EVBIT, kind)
        for effect in (_FF_RUMBLE, FF_GAIN):
            fcntl.ioctl(self.fd, _SET_FFBIT, effect)
        for key in keys:
            fcntl.ioctl(self.fd, _SET_KEYBIT, key)
        for code, (value, low, high) in axes.items():
            fcntl.ioctl(self.fd, _SET_ABSBIT, code)
            setup = struct.pack("@H2x6i", code, value, low, high, 0, 0, 0)
            fcntl.ioctl(self.fd, _ABS_SETUP, setup)
        fcntl.ioctl(self.fd, _DEV_SETUP, struct.pack("@4H80sI", *ids, name.encode(), 16))
        fcntl.ioctl(self.fd, _CREATE)
        time.sleep(0.4)  # Give udev time to open the device to us.

    def send(self, kind: int, code: int, value: int) -> None:
        refuse_while_somebody_plays()
        now = struct.pack("@ll", 0, 0)
        os.write(self.fd, now + struct.pack("@HHi", kind, code, value))
        os.write(self.fd, now + struct.pack("@HHi", 0, 0, 0))

    def limits(self) -> list[int]:
        """Return the limits for the rumble that arrived since the last call. 0xFFFF is none."""
        try:
            data = os.read(self.fd, _EVENT.size * 64)
        except BlockingIOError:
            return []
        told = _EVENT.iter_unpack(data)
        return [value for *_, kind, code, value in told if (kind, code) == (EV_FF, FF_GAIN)]

    def tap(self, key: int, seconds: float = 0.08) -> None:
        self.send(EV_KEY, key, 1)
        time.sleep(seconds)
        self.send(EV_KEY, key, 0)
        time.sleep(seconds)

    def push(self, axis: int, value: int, seconds: float = 0.08) -> None:
        self.send(EV_ABS, axis, value)
        time.sleep(seconds)
        self.send(EV_ABS, axis, 0)
        time.sleep(seconds)

    def close(self) -> None:
        fcntl.ioctl(self.fd, _DESTROY)
        os.close(self.fd)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()
