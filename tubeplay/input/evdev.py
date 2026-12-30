"""Read game controllers through Linux's event devices."""

import fcntl
import os
import select
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

EV_KEY, EV_ABS, EV_FF = 1, 3, 0x15
FF_GAIN = 0x60
KEY_MAX, ABS_MAX = 0x2FF, 0x3F
BTN_MISC, BTN_JOYSTICK, BTN_GAMEPAD = 0x100, 0x120, 0x130
KEY_UP, KEY_DOWN = 103, 108
ABS_MISC = 0x28
ABS_HAT0X, ABS_HAT3Y = 0x10, 0x17
_EVENT = struct.Struct("@llHHi")


def _read_ioctl(number: int, size: int) -> int:
    return 2 << 30 | size << 16 | ord("E") << 8 | number


def _bits(fd: int, kind: int, maximum: int) -> frozenset[int]:
    size = maximum // 8 + 1
    data = fcntl.ioctl(fd, _read_ioctl(0x20 + kind, size), bytes(size))
    return frozenset(i for i in range(maximum + 1) if data[i // 8] >> i % 8 & 1)


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0xA001 if crc & 1 else 0)
    return crc


@dataclass(frozen=True)
class Axis:
    """One axis with its range and its position when the device was opened."""

    value: int
    low: int
    high: int


@dataclass(frozen=True)
class Device:
    path: str
    name: str
    bus: int
    vendor: int
    product: int
    version: int
    keys: frozenset[int]
    axes: dict[int, Axis]

    @property
    def identity(self) -> str:
        """The same for every controller of one model in one connection mode."""
        return f"{self.bus:04x}:{self.vendor:04x}:{self.product:04x}:{self.version:04x}:{self.name}"

    @property
    def sdl_guid(self) -> bytes:
        """The number under which SDL knows this controller."""
        crc = _crc16(self.name.encode())
        if self.vendor:
            numbers = (self.bus, crc, self.vendor, 0, self.product, 0, self.version, 0)
            return struct.pack("<8H", *numbers)
        return struct.pack("<2H12s", self.bus, crc, self.name.encode()[:11])


@dataclass(frozen=True)
class Event:
    kind: int
    code: int
    value: int


def is_joystick(fd: int) -> bool | None:
    """Return what udev decided about an open device, or None before it has.

    RetroArch goes by the same mark. Keyboard and mouse tools such as ydotool
    make devices with every button there is, which are no controllers.
    """
    number = os.fstat(fd).st_rdev
    path = Path(f"/run/udev/data/c{os.major(number)}:{os.minor(number)}")
    try:
        return "E:ID_INPUT_JOYSTICK=1\n" in path.read_text(errors="replace")
    except OSError:
        return None


def read_device(fd: int, path: str) -> Device | None:
    """Describe an open device, or return None when it is not a game controller."""
    keys = _bits(fd, EV_KEY, KEY_MAX)
    # The first joystick or gamepad button, as in the kernel's joydev.
    if not keys & {BTN_JOYSTICK, BTN_GAMEPAD}:
        return None
    axes = {}
    for code in sorted(_bits(fd, EV_ABS, ABS_MAX)):
        data = fcntl.ioctl(fd, _read_ioctl(0x40 + code, 24), bytes(24))
        value, low, high, *_ = struct.unpack("@6i", data)
        axes[code] = Axis(value, low, high)
    ids = fcntl.ioctl(fd, _read_ioctl(0x02, 8), bytes(8))
    bus, vendor, product, version = struct.unpack("@4H", ids)
    raw_name = fcntl.ioctl(fd, _read_ioctl(0x06, 256), bytes(256)).split(b"\0")[0]
    name = raw_name.decode(errors="replace").strip()
    return Device(path, name, bus, vendor, product, version, keys, axes)


def open_device(path: str) -> Device | None:
    """Return the device when it is a game controller that we may read.

    This can wait for seconds on a Bluetooth controller. See pads.py.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        return read_device(fd, path)
    except OSError:
        return None
    finally:
        os.close(fd)


def controllers() -> list[Device]:
    """Return the connected game controllers."""
    paths = sorted(Path("/dev/input").glob("event*"), key=lambda p: int(p.name[5:]))
    return [device for path in paths if (device := open_device(str(path)))]


def limit_rumble(fd: int, percent: int) -> None:
    """Make every rumble of a controller weaker, whichever program asked for it.

    This acts at once, also on a rumble that is under way. It stays until the controller
    is disconnected. Linux ignores it for one that cannot rumble.
    """
    os.write(fd, _EVENT.pack(0, 0, EV_FF, FF_GAIN, percent * 0xFFFF // 100))


def events(fd: int) -> Iterator[Event]:
    """Yield the events of an open device. Raises OSError when it is gone."""
    while True:
        select.select([fd], [], [])
        try:
            data = os.read(fd, _EVENT.size * 64)
        except BlockingIOError:
            continue
        for _, _, kind, code, value in _EVENT.iter_unpack(data):
            if kind in (EV_KEY, EV_ABS):
                yield Event(kind, code, value)


def _present(codes: Iterator[int], present: frozenset[int]) -> list[int]:
    return [code for code in codes if code in present]


def sdl_buttons(device: Device) -> list[int]:
    """Return the key codes in SDL's button order."""
    order = (*range(BTN_JOYSTICK, KEY_MAX), *range(BTN_JOYSTICK))
    return _present(iter(order), device.keys)


def retroarch_buttons(device: Device) -> list[int]:
    """Return the key codes in the order of RetroArch's udev driver."""
    order = (
        *range(KEY_UP, KEY_DOWN + 1),
        *range(BTN_MISC, KEY_MAX),
        *range(KEY_UP),
        *range(KEY_DOWN + 1, BTN_MISC),
    )
    return _present(iter(order), device.keys)


def is_hat(code: int) -> bool:
    return ABS_HAT0X <= code <= ABS_HAT3Y


def sdl_axes(device: Device) -> list[int]:
    return [code for code in sorted(device.axes) if not is_hat(code)]


def retroarch_axes(device: Device) -> list[int]:
    axes = device.axes
    usable = (code for code in sorted(axes) if axes[code].high > axes[code].low)
    return [code for code in usable if code < ABS_MISC and not is_hat(code)]


def sdl_hats(device: Device) -> list[int]:
    """Return the numbers of the hats that the device has, in SDL's order."""
    return sorted({(code - ABS_HAT0X) // 2 for code in device.axes if is_hat(code)})
