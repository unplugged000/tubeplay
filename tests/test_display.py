"""Calls to GNOME's display and color services."""

import time
from typing import Any

import pytest

pytest.importorskip("gi")

from gi.repository import Gio, GLib

from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt import display
from tubeplay.crt.edid import MONITOR_NAME

MODE = make_mode(GameTiming(60, 240))
OTHER_MODE = make_mode(GameTiming(55, 240))


class FakeBus:
    """Stand in for the session bus."""

    def __init__(self, *, not_ready: int = 0, color_error: str = "", stop_error: str = "") -> None:
        self.calls: list[tuple[str, str, object]] = []
        self.not_ready = not_ready
        self.color_error = color_error
        self.stop_error = stop_error
        self.serial = 1
        self.sessions = 0

    def call_sync(self, *arguments: Any) -> Any:
        path, method, details = arguments[1], arguments[3], arguments[4]
        if method == "GetCurrentState":
            return self
        if method == "ApplyMonitorsConfig":
            self.calls.append((method, path, None))
            self.serial += 1
            return None
        if method == "CalibrateMonitor":
            (connector,) = details.unpack()
            self.calls.append((method, path, connector))
            if self.not_ready > 0:
                self.not_ready -= 1
                raise GLib.Error("Device is not ready")
            if self.color_error:
                raise GLib.Error(self.color_error)
            self.sessions += 1
            return GLib.Variant(
                "(o)", (f"/org/gnome/Mutter/ColorManager/Calibration/u{self.sessions}",)
            )
        if method == "Stop":
            self.calls.append((method, path, None))
            if self.stop_error:
                raise GLib.Error(self.stop_error)
            return None
        raise AssertionError(f"unexpected call {method}")

    def unpack(self) -> object:
        pc = ("1920x1080@60", 1920, 1080, 60.0, 1.0, [1.0], {"is-current": True})
        tv_modes = [
            (
                f"tv{i}",
                mode.width,
                mode.lines,
                mode.refresh,
                1.0,
                [1.0],
                {"is-current": i == 0},
            )
            for i, mode in enumerate((MODE, OTHER_MODE))
        ]
        monitors: list[object] = [
            (("DP-1", "A", "Screen", "1"), [pc], {}),
            (("HDMI-1", "T", MONITOR_NAME, "2"), tv_modes, {}),
        ]
        logical: list[object] = [(0, 0, 1.0, 0, True, [("DP-1", "A", "Screen", "1")], {})]
        return self.serial, monitors, logical, {"layout-mode": 1}


def make_display(monkeypatch: pytest.MonkeyPatch, bus: FakeBus) -> display.Display:
    clock = [0.0]
    monkeypatch.setattr(Gio, "bus_get_sync", lambda _: bus)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return display.Display()


def test_night_light_is_paused_only_while_the_tv_is_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus()
    service = make_display(monkeypatch, bus)
    layout = service.state().layout

    service.show(layout, MODE)
    service.show(layout, OTHER_MODE)
    service.lend(layout)
    service.show(layout, MODE)
    service.hide(layout)

    c1 = "/org/gnome/Mutter/ColorManager/Calibration/u1"
    c2 = "/org/gnome/Mutter/ColorManager/Calibration/u2"
    assert bus.calls == [
        ("ApplyMonitorsConfig", "/org/gnome/Mutter/DisplayConfig", None),
        ("CalibrateMonitor", "/org/gnome/Mutter/ColorManager", "HDMI-1"),
        ("ApplyMonitorsConfig", "/org/gnome/Mutter/DisplayConfig", None),
        ("ApplyMonitorsConfig", "/org/gnome/Mutter/DisplayConfig", None),
        ("Stop", c1, None),
        ("ApplyMonitorsConfig", "/org/gnome/Mutter/DisplayConfig", None),
        ("CalibrateMonitor", "/org/gnome/Mutter/ColorManager", "HDMI-1"),
        ("ApplyMonitorsConfig", "/org/gnome/Mutter/DisplayConfig", None),
        ("Stop", c2, None),
    ]


def test_night_light_waits_until_color_device_is_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus(not_ready=2)
    service = make_display(monkeypatch, bus)
    layout = service.state().layout

    service.show(layout, MODE)
    service.hide(layout)

    calibrations = [call for call in bus.calls if call[0] == "CalibrateMonitor"]
    stops = [call for call in bus.calls if call[0] == "Stop"]
    assert len(calibrations) == 3
    assert stops == [("Stop", "/org/gnome/Mutter/ColorManager/Calibration/u1", None)]


def test_night_light_errors_do_not_break_show_or_hide(monkeypatch: pytest.MonkeyPatch) -> None:
    bus = FakeBus(color_error="Device cannot be calibrated")
    service = make_display(monkeypatch, bus)
    layout = service.state().layout

    service.show(layout, MODE)
    service.hide(layout)
    assert [call[0] for call in bus.calls] == [
        "ApplyMonitorsConfig",
        "CalibrateMonitor",
        "ApplyMonitorsConfig",
    ]

    bus = FakeBus(stop_error="Object does not exist")
    service = make_display(monkeypatch, bus)
    service.show(layout, MODE)
    service.hide(layout)
    service.show(layout, MODE)
    assert [call[0] for call in bus.calls] == [
        "ApplyMonitorsConfig",
        "CalibrateMonitor",
        "ApplyMonitorsConfig",
        "Stop",
        "ApplyMonitorsConfig",
        "CalibrateMonitor",
    ]
