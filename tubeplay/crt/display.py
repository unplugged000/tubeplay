"""Turn the TV on and off and set its mode, through GNOME's display service."""

import contextlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from gi.repository import Gio, GLib

from tubeplay.base.timing import CrtMode
from tubeplay.crt.edid import MONITOR_NAME

_NAME = "org.gnome.Mutter.DisplayConfig"
_PATH = "/org/gnome/Mutter/DisplayConfig"
_COLOR_NAME = "org.gnome.Mutter.ColorManager"
_COLOR_PATH = "/org/gnome/Mutter/ColorManager"
_CALIBRATION = "org.gnome.Mutter.ColorManager.Calibration"
_TEMPORARY = 1
_LOGICAL_LAYOUT = 1
_PHYSICAL_LAYOUT = 2
_SAME_REFRESH = 0.05
_COLOR_WAIT = 2.0


class DisplayError(Exception):
    """The TV could not be set up, with a message for the player."""


@dataclass(frozen=True)
class MonitorMode:
    id: str
    width: int
    height: int
    refresh: float


@dataclass(frozen=True)
class Monitor:
    connector: str
    product: str
    modes: tuple[MonitorMode, ...]
    current: MonitorMode | None
    vendor: str = ""
    serial: str = ""


@dataclass(frozen=True)
class Placed:
    """One logical monitor: a place on the desktop and what is shown there."""

    x: int
    y: int
    scale: float
    transform: int
    primary: bool
    connectors: tuple[str, ...]


@dataclass(frozen=True)
class State:
    serial: int
    monitors: dict[str, Monitor]
    layout: tuple[Placed, ...]
    logical_sizes: bool

    def tv(self) -> Monitor | None:
        """Return the monitor that announces itself with our EDID."""
        return next((m for m in self.monitors.values() if m.product == MONITOR_NAME), None)

    def size(self, place: Placed) -> tuple[int, int]:
        """Return a logical monitor's size on the desktop."""
        shown = (self.monitors.get(connector) for connector in place.connectors)
        mode = next((monitor.current for monitor in shown if monitor and monitor.current), None)
        if mode is None:
            return 0, 0
        width, height = mode.width, mode.height
        if place.transform % 2:
            width, height = height, width
        if self.logical_sizes:
            return round(width / place.scale), round(height / place.scale)
        return width, height


def parse_state(data: Any) -> State:
    """Convert the reply of GetCurrentState."""
    serial, monitors, logical, properties = data
    found = {}
    for (connector, vendor, product, number), modes, _ in monitors:
        parsed = tuple(MonitorMode(mode[0], mode[1], mode[2], mode[3]) for mode in modes)
        current = [
            mode for mode, raw in zip(parsed, modes, strict=True) if raw[6].get("is-current")
        ]
        found[connector] = Monitor(
            connector, product, parsed, current[0] if current else None, vendor, number
        )
    layout = tuple(
        Placed(x, y, scale, transform, primary, tuple(monitor[0] for monitor in shown))
        for x, y, scale, transform, primary, shown, _ in logical
    )
    return State(serial, found, layout, properties.get("layout-mode", 1) == _LOGICAL_LAYOUT)


def far_corner(state: State, layout: Sequence[Placed]) -> tuple[int, int]:
    """Return a place for the TV that the mouse will not wander into.

    GNOME wants monitors to touch. The TV shares a single line with the
    rightmost monitor, at that monitor's lower right corner.
    """
    corners = []
    for place in layout:
        width, height = state.size(place)
        corners.append((place.x + width, place.y + height))
    if not corners:
        return 0, 0
    right, bottom = max(corners)
    return right, max(0, bottom - 1)


def _matches(offered: MonitorMode, mode: CrtMode) -> bool:
    same_size = (offered.width, offered.height) == (mode.width, mode.lines)
    return same_size and abs(offered.refresh - mode.refresh) <= _SAME_REFRESH


def find_mode(tv: Monitor, mode: CrtMode) -> MonitorMode:
    """Return GNOME's entry for a CRT mode."""
    offered = [candidate for candidate in tv.modes if _matches(candidate, mode)]
    if not offered:
        raise DisplayError(
            f"the TV output does not offer {mode.lines} lines at {mode.refresh:.2f} Hz"
        )
    return min(offered, key=lambda candidate: abs(candidate.refresh - mode.refresh))


def unexpected_modes(tv: Monitor, wanted: Sequence[CrtMode]) -> list[MonitorMode]:
    """Return the modes on offer that we did not ask for."""
    return [offered for offered in tv.modes if not any(_matches(offered, m) for m in wanted)]


def other_monitors(state: State, layout: Sequence[Placed]) -> list[Placed]:
    """Return the player's layout, or the current one if a monitor has gone."""
    tv = state.tv()
    name = tv.connector if tv else ""
    wanted = [place for place in layout if name not in place.connectors]
    if wanted and all(state.size(place) != (0, 0) for place in wanted):
        return wanted
    return [place for place in state.layout if name not in place.connectors]


class Display:
    """GNOME's display service."""

    def __init__(self) -> None:
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self._calibration: str | None = None

    def _call(self, method: str, arguments: Any = None) -> Any:
        try:
            return self.bus.call_sync(
                _NAME, _PATH, _NAME, method, arguments, None, Gio.DBusCallFlags.NONE, 10_000, None
            )
        except GLib.Error as error:
            raise DisplayError(f"GNOME refused the display change: {error.message}") from error

    def _pause_night_light(self, connector: str) -> None:
        """Leave Night Light off on the TV output while it is on the desktop.

        GNOME's Night Light applies to every monitor. Opening a calibration
        session on the TV's connector holds its white point at neutral 6500 K
        and ignores Night Light updates on it, while leaving other monitors
        alone. Only call this while the TV is active on the desktop.
        """
        if self._calibration is not None:
            return
        deadline = time.monotonic() + _COLOR_WAIT
        while True:
            try:
                reply = self.bus.call_sync(
                    _COLOR_NAME,
                    _COLOR_PATH,
                    _COLOR_NAME,
                    "CalibrateMonitor",
                    GLib.Variant("(s)", (connector,)),
                    None,
                    Gio.DBusCallFlags.NONE,
                    10_000,
                    None,
                )
            except GLib.Error as error:
                if "Device is not ready" in error.message and time.monotonic() < deadline:
                    time.sleep(0.1)
                    continue
                return
            self._calibration = str(reply.unpack()[0])
            return

    def _resume_night_light(self) -> None:
        """Close the TV output's calibration session, if one is open.

        Call this after the TV has left the desktop so GNOME does not flash
        Night Light onto the TV before it goes off or is lent to a game.
        """
        path, self._calibration = self._calibration, None
        if path is None:
            return
        with contextlib.suppress(GLib.Error):
            self.bus.call_sync(
                _COLOR_NAME,
                path,
                _CALIBRATION,
                "Stop",
                None,
                None,
                Gio.DBusCallFlags.NONE,
                10_000,
                None,
            )

    def state(self) -> State:
        return parse_state(self._call("GetCurrentState").unpack())

    def wait_for_tv(self, timeout: float = 10.0) -> Monitor:
        deadline = time.monotonic() + timeout
        while (tv := self.state().tv()) is None:
            if time.monotonic() > deadline:
                raise DisplayError("GNOME did not notice the TV output")
            time.sleep(0.2)
        return tv

    def _change(self, change: Callable[[State], None], attempts: int = 3) -> None:
        """Make a change. Try again when the monitors changed in the meantime.

        GNOME refuses a layout that was made from an older list of monitors.
        """
        state = self.state()
        for left in reversed(range(attempts)):
            try:
                change(state)
            except DisplayError:
                before, state = state, self.state()
                if state.serial == before.serial or not left:
                    raise
            else:
                return

    def show(self, layout: Sequence[Placed], mode: CrtMode) -> None:
        """Show a CRT mode on the TV, with the other monitors laid out as given."""
        connector = ""

        def change(state: State) -> None:
            nonlocal connector
            tv = state.tv()
            if tv is None:
                raise DisplayError("the TV output is gone")
            others = other_monitors(state, layout)
            x, y = far_corner(state, others)
            place = Placed(x, y, 1.0, 0, not others, (tv.connector,))
            self.apply(state, [*others, place], {tv.connector: find_mode(tv, mode).id})
            connector = tv.connector

        self._change(change)
        self._pause_night_light(connector)

    def hide(self, layout: Sequence[Placed]) -> None:
        """Take the TV out of the desktop."""

        def change(state: State) -> None:
            others = other_monitors(state, layout)
            if state.tv() is not None and others:
                self.apply(state, others, {})

        try:
            self._change(change)
        finally:
            self._resume_night_light()

    def lend(self, layout: Sequence[Placed]) -> None:
        """Take the TV out of the desktop, and let a game borrow it."""

        def change(state: State) -> None:
            tv = state.tv()
            others = other_monitors(state, layout)
            if tv is None or not others:
                raise DisplayError(
                    "the TV output is gone" if tv is None else "the TV is the only screen"
                )
            self.apply(state, others, {}, lent=tv)

        self._change(change)
        self._resume_night_light()

    def apply(
        self,
        state: State,
        layout: Sequence[Placed],
        modes: dict[str, str],
        lent: Monitor | None = None,
    ) -> None:
        logical = []
        for place in layout:
            shown: list[tuple[str, str, dict[str, Any]]] = []
            for connector in place.connectors:
                current = state.monitors[connector].current
                mode = modes.get(connector) or (current.id if current else "")
                shown.append((connector, mode, {}))
            logical.append((place.x, place.y, place.scale, place.transform, place.primary, shown))
        layout_mode = _LOGICAL_LAYOUT if state.logical_sizes else _PHYSICAL_LAYOUT
        properties = {"layout-mode": GLib.Variant("u", layout_mode)}
        if lent is not None:
            names = (lent.connector, lent.vendor, lent.product, lent.serial)
            properties["monitors-for-lease"] = GLib.Variant("a(ssss)", [names])
        arguments = GLib.Variant(
            "(uua(iiduba(ssa{sv}))a{sv})", (state.serial, _TEMPORARY, logical, properties)
        )
        self._call("ApplyMonitorsConfig", arguments)
