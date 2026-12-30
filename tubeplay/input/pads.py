"""Watch the game controllers from a process of its own.

Opening, reading or closing a Bluetooth controller can wait for seconds until
the controller answers. The PC app and the TV browser must never wait, so
they do not touch controllers at all. They start `python3 -m tubeplay pads` and
listen to its messages through a `PadClient`.

Inside that process each controller has a thread and is opened once, so that a
controller that does not answer holds up nobody else.
"""

import contextlib
import ctypes
import json
import os
import select
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from typing import Any

from tubeplay.base import paths, sdl
from tubeplay.base.lines import LineReader, write_line
from tubeplay.input import evdev
from tubeplay.input.controllers import (
    STICKS,
    Layout,
    Store,
    amount,
    from_sdl,
    restore,
    standard_layout,
    store_layout,
)
from tubeplay.input.evdev import EV_ABS, Axis, Device, Event

SCAN_EVERY = 0.25
UDEV_WAIT = 5.0
LAST_WORDS = 0.5
PRESSED, RELEASED = 0.5, 0.35
_AXIS_STEPS = 24


@dataclass(frozen=True)
class Pad:
    """A connected controller and its mapping, which is empty when unknown."""

    number: int
    device: Device
    mapping: Layout
    custom: bool
    # False until SDL's list of controllers has been read. A mapping may follow.
    settled: bool = True


def _pack(pad: Pad) -> dict[str, Any]:
    device = asdict(pad.device) | {"keys": sorted(pad.device.keys)}
    return {
        "number": pad.number,
        "device": device,
        "mapping": store_layout(pad.mapping),
        "custom": pad.custom,
        "settled": pad.settled,
    }


def _unpack(data: dict[str, Any]) -> Pad:
    raw = data["device"]
    axes = {int(code): Axis(**axis) for code, axis in raw["axes"].items()}
    device = Device(**{**raw, "keys": frozenset(raw["keys"]), "axes": axes})
    return Pad(data["number"], device, restore(data["mapping"]), data["custom"], data["settled"])


# --- The process -------------------------------------------------------------


class _KnownControllers:
    """SDL's list of controller layouts. SDL gets to see the devices only once."""

    def __init__(self) -> None:
        self.library: Any = None
        self.lock = threading.Lock()

    def load(self) -> None:
        library = sdl.load()
        if library.SDL_Init(sdl.INIT_GAMEPAD):
            with self.lock:
                self.library = library

    def layout(self, device: Device) -> Layout:
        with self.lock:
            if self.library is None:
                return {}
            guid = sdl.GUID((ctypes.c_uint8 * 16)(*device.sdl_guid))
            text = sdl.take_text(self.library, self.library.SDL_GetGamepadMappingForGUID(guid))
        return from_sdl(text, device)


class Service:
    """Follow the controllers and report on standard output."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.known = _KnownControllers()
        self.settled = False
        self.store = Store.load()
        self.devices: dict[int, Device] = {}
        self.files: dict[int, int] = {}
        self.seen: dict[str, int] = {}
        self.next_number = 0
        # The limit for the controllers' rumble in percent, once somebody has set one.
        self.strength: int | None = None

    def _write(self, message: dict[str, Any]) -> None:
        """Write one line. The caller holds the lock."""
        try:
            os.write(1, json.dumps(message, separators=(",", ":")).encode() + b"\n")
        except OSError:
            os._exit(0)  # Nobody listens any more.

    def _report(self) -> None:
        """Send the whole list. The caller holds the lock."""
        pads = [self._pad(number, device) for number, device in self.devices.items()]
        self._write({"pads": [_pack(pad) for pad in pads]})

    def _pad(self, number: int, device: Device) -> Pad:
        custom = self.store.mappings.get(device.identity)
        mapping = custom or self.known.layout(device) or standard_layout(device)
        return Pad(number, device, mapping, bool(custom), self.settled)

    def _learn(self) -> None:
        self.known.load()
        with self.lock:
            self.settled = True
            self._report()

    def _open(self, path: str) -> int | None:
        """Open a device. A new one belongs to root until udev has seen it."""
        deadline = time.monotonic() + UDEV_WAIT
        while True:
            for way in (os.O_RDWR, os.O_RDONLY):  # Only the rumble needs writing.
                try:
                    return os.open(path, way | os.O_NONBLOCK)
                except PermissionError:
                    continue
                except OSError:
                    return None
            if time.monotonic() > deadline:
                return None
            time.sleep(0.1)

    def _limit(self, file: int) -> None:
        """Give one controller the limit that holds now."""
        with contextlib.suppress(OSError):  # It is gone, or may only be read.
            if self.strength is not None:
                evdev.limit_rumble(file, self.strength)

    def _limit_all(self, percent: int) -> list[threading.Thread]:
        """Limit the rumble of all controllers. The caller holds the lock.

        Writing can wait for a controller, too. Each gets a thread and a file of its own.
        """
        self.strength = percent

        def work(file: int) -> None:
            self._limit(file)
            os.close(file)

        workers = [
            threading.Thread(target=work, args=(os.dup(file),), daemon=True)
            for file in self.files.values()
        ]
        for worker in workers:
            worker.start()
        return workers

    def _follow(self, path: str) -> None:
        """Report one device until it goes away. Runs in a thread of its own."""
        fd = self._open(path)
        if fd is None:
            return
        number = None
        try:
            deadline = time.monotonic() + UDEV_WAIT
            while (joystick := evdev.is_joystick(fd)) is None and time.monotonic() < deadline:
                time.sleep(0.05)
            device = evdev.read_device(fd, path) if joystick is not False else None
            if device is None:
                return
            with self.lock:
                number, self.next_number = self.next_number, self.next_number + 1
                self.devices[number], self.files[number] = device, fd
                self._report()
            self._limit(fd)
            for event in _worth_reporting(device, evdev.events(fd)):
                with self.lock:
                    self._write({"event": [number, event.kind, event.code, event.value]})
        except OSError:
            pass  # It was switched off or unplugged.
        finally:
            if number is not None:
                with self.lock:
                    del self.devices[number], self.files[number]
                    self._report()
            os.close(fd)

    def _scan(self) -> None:
        """Start following new devices. This looks at names only."""
        found = {}
        try:
            entries = list(os.scandir("/dev/input"))
        except OSError:
            entries = []
        for entry in entries:
            if entry.name.startswith("event"):
                # A device that comes back under its old name has a new number.
                found[entry.path] = entry.inode()
        for path, identity in found.items():
            if self.seen.get(path) != identity:
                threading.Thread(target=self._follow, args=(path,), daemon=True).start()
        self.seen = found

    def run(self) -> None:
        with self.lock:
            self._report()
        threading.Thread(target=self._learn, daemon=True).start()
        pending = ""
        while True:
            self._scan()
            if not select.select([0], [], [], SCAN_EVERY)[0]:
                continue
            chunk = os.read(0, 4096).decode(errors="replace")
            if not chunk:
                self._end()
            pending += chunk
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                self._obey(line)

    def _obey(self, line: str) -> None:
        with self.lock:
            if line.startswith("rumble "):
                try:
                    percent = max(0, min(100, int(line.removeprefix("rumble "))))
                except ValueError:
                    return
                self._limit_all(percent)
            elif line:  # "reload"
                self.store = Store.load()
                self._report()

    def _end(self) -> None:
        """Give the controllers their full rumble back for other programs, and end."""
        with self.lock:
            workers = self._limit_all(100) if self.strength is not None else []
        deadline = time.monotonic() + LAST_WORDS
        for worker in workers:
            worker.join(max(0.0, deadline - time.monotonic()))
        # Do not wait for a controller that may take seconds to close.
        os._exit(0)


def _worth_reporting(device: Device, events: Iterator[Event]) -> Iterator[Event]:
    """Leave out the tremble of sticks, which can be hundreds of events a second."""
    steps: dict[int, int] = {}
    for event in events:
        if event.kind == EV_ABS:
            axis = device.axes.get(event.code)
            if axis is None:
                continue
            step = (event.value - axis.low) * _AXIS_STEPS // max(1, axis.high - axis.low)
            if steps.get(event.code) == step:
                continue
            steps[event.code] = step
        yield event


def main() -> int:
    Service().run()
    return 0


# --- The listener ------------------------------------------------------------


class PadClient:
    """The connected controllers and their events. No call here ever waits."""

    def __init__(self) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tubeplay", "pads"],
            cwd=paths.PROJECT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        assert self.process.stdout is not None  # noqa: S101
        assert self.process.stdin is not None  # noqa: S101
        self._reader = LineReader(self.process.stdout.fileno())
        self._commands = self.process.stdin.fileno()
        os.set_blocking(self._commands, False)
        self.pads: list[Pad] = []

    @property
    def fd(self) -> int:
        return self._reader.fd

    @property
    def alive(self) -> bool:
        return self._reader.open

    def read(self) -> tuple[bool, list[tuple[Pad, Event]]]:
        """Return whether the list of controllers changed, and the new events."""
        changed, events = False, []
        for line in self._reader.read():
            message = json.loads(line)
            if "pads" in message:
                self.pads = [_unpack(pad) for pad in message["pads"]]
                changed = True
            else:
                number, kind, code, value = message["event"]
                pad = next((pad for pad in self.pads if pad.number == number), None)
                if pad is not None:
                    events.append((pad, Event(kind, code, value)))
        return changed, events

    def reload(self) -> None:
        """Use the player's mappings again after they changed."""
        write_line(self._commands, "reload")

    def rumble(self, percent: int) -> None:
        """Limit the rumble of all controllers, for every program. See evdev.limit_rumble()."""
        write_line(self._commands, f"rumble {percent}")

    def close(self) -> None:
        """Let the process end. It takes the limit for the rumble away before."""
        self._reader.open = False
        assert self.process.stdin is not None  # noqa: S101
        assert self.process.stdout is not None  # noqa: S101
        with contextlib.suppress(OSError):
            self.process.stdin.close()
        with contextlib.suppress(OSError):
            self.process.stdout.close()


@dataclass
class Tracker:
    """Turn events into roles that are pressed or let go.

    A stick has two roles for each axis, for example `leftx+` and `leftx-`.
    """

    pressed: set[tuple[int, str]] = field(default_factory=set)

    def feed(self, pad: Pad, event: Event) -> list[tuple[str, bool]]:
        changes = []
        for role, control in pad.mapping.items():
            if (control.kind, control.code) != (event.kind, event.code):
                continue
            level = amount(role, control, pad.device, event.value)
            sides = (
                ((f"{role}+", level), (f"{role}-", -level)) if role in STICKS else ((role, level),)
            )
            for name, value in sides:
                key = (pad.number, name)
                before = key in self.pressed
                # Let go only well below the point of pressing, so that a
                # shaking hand counts once.
                now = value > (RELEASED if before else PRESSED)
                if now != before:
                    (self.pressed.add if now else self.pressed.discard)(key)
                    changes.append((name, now))
        return changes
