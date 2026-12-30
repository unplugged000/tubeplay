import fcntl
import os
import signal
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from tests import virtual_pad
from tests.virtual_pad import XPAD_AXES, XPAD_KEYS, VirtualPad
from tubeplay.input import evdev
from tubeplay.input.controllers import (
    Capture,
    Control,
    Store,
    from_sdl,
    remap_lines,
    standard_layout,
    to_retroarch,
    to_sdl,
    write_profiles,
)
from tubeplay.input.evdev import EV_ABS, EV_KEY, Axis, Device, Event
from tubeplay.input.pads import Pad, PadClient, Tracker

XPAD = Device(
    path="/dev/input/event0",
    name='8BitDo, "Ultimate"',
    bus=3,
    vendor=0x2DC8,
    product=0x3106,
    version=1,
    keys=frozenset(XPAD_KEYS),
    axes={code: Axis(*values) for code, values in XPAD_AXES.items()},
)
XPAD_SDL = (
    "030000005e0400008e02000010010000,Xbox 360,a:b0,b:b1,x:b2,y:b3,back:b6,start:b7,guide:b8,"
    "leftshoulder:b4,rightshoulder:b5,leftstick:b9,rightstick:b10,leftx:a0,lefty:a1,rightx:a3,"
    "righty:a4,lefttrigger:a2,righttrigger:a5,dpup:h0.1,dpdown:h0.4,dpleft:h0.8,dpright:h0.2,"
    "platform:Linux,"
)


def test_sdl_mapping_survives_a_round_trip() -> None:
    mapping = from_sdl(XPAD_SDL, XPAD)
    assert len(mapping) == 21
    text = to_sdl("g", XPAD.name, mapping, XPAD)
    assert from_sdl(text, XPAD) == mapping
    assert set(text.split(",")[2:-2]) == set(XPAD_SDL.split(",")[2:-2])


def test_retroarch_profile_for_an_xpad() -> None:
    profile = to_retroarch(from_sdl(XPAD_SDL, XPAD), XPAD)
    assert profile["input_menu_toggle_btn"] == "8"
    assert profile["input_b_btn"] == "0"
    assert profile["input_a_btn"] == "1"
    assert profile["input_up_btn"] == "h0up"
    assert profile["input_right_btn"] == "h0right"
    assert profile["input_l2_axis"] == "+2"
    assert profile["input_r_y_plus_axis"] == "+4"
    assert profile["input_device"] == "8BitDo, Ultimate"


def test_a_controllers_name_cannot_add_lines_to_its_profile(tmp_path: Path) -> None:
    named = replace(XPAD, name='Pad"\ninput_b_btn = "9"\r\x00')
    write_profiles(tmp_path, [(named, from_sdl(XPAD_SDL, XPAD))])
    lines = (tmp_path / "udev/tubeplay-0.cfg").read_text().splitlines()
    assert lines[1] == 'input_device = "Padinput_b_btn = 9"'
    assert [line for line in lines if line.startswith("input_b_btn")] == ['input_b_btn = "0"']
    assert all(line.count('"') == 2 for line in lines)


def test_keyboard_like_keys_are_numbered_differently() -> None:
    """RetroArch counts arrow keys first. SDL counts them last."""
    keys = frozenset({evdev.KEY_UP, 158, 0x130, 0x131})
    device = Device("", "pad", 3, 1, 1, 1, keys, {})
    assert evdev.sdl_buttons(device) == [0x130, 0x131, evdev.KEY_UP, 158]
    assert evdev.retroarch_buttons(device) == [evdev.KEY_UP, 0x130, 0x131, 158]


def test_capture_waits_for_release_and_ignores_other_controls() -> None:
    capture = Capture(XPAD)
    assert capture.feed(Event(EV_KEY, 0x130, 1), "a") is None
    assert capture.feed(Event(EV_KEY, 0x131, 1), "a") is None
    assert capture.feed(Event(EV_KEY, 0x131, 0), "a") is None
    assert capture.feed(Event(EV_KEY, 0x130, 0), "a") == Control(EV_KEY, 0x130)


@pytest.mark.parametrize(
    ("code", "value", "role", "expected"),
    [
        (17, -1, "dpup", Control(EV_ABS, 17, -1)),
        (2, 255, "lefttrigger", Control(EV_ABS, 2, 0)),
        (0, 32000, "leftx", Control(EV_ABS, 0, 0)),
        (1, -32000, "lefty", Control(EV_ABS, 1, 0, inverted=True)),
        (1, 32000, "dpdown", Control(EV_ABS, 1, 1)),
    ],
)
def test_capture_of_axes(code: int, value: int, role: str, expected: Control) -> None:
    capture = Capture(XPAD)
    assert capture.feed(Event(EV_ABS, code, value // 20), role) is None
    assert capture.feed(Event(EV_ABS, code, value), role) is None
    assert capture.feed(Event(EV_ABS, code, 0), role) == expected


def test_store_round_trip_and_damage(tmp_path: Path) -> None:
    path = tmp_path / "controllers.json"
    store = Store({"pad": from_sdl(XPAD_SDL, XPAD)}, {"nintendo_n64": {"y": "rightup"}})
    store.save(path)
    assert Store.load(path) == store
    path.write_text('{"mappings": {"pad": {"a": [1, "x"], "zz": 3}}, "systems": {}}')
    assert Store.load(path) == Store()
    path.write_text("not json")
    assert Store.load(path) == Store()


def test_remaps_use_retroarch_numbers() -> None:
    assert remap_lines({"y": "rightup", "a": "nonsense"}, players=1) == {
        "input_player1_btn_x": "23"
    }


def test_profiles_replace_only_our_own(tmp_path: Path) -> None:
    (tmp_path / "udev").mkdir()
    (tmp_path / "udev" / "other.cfg").touch()
    (tmp_path / "udev" / "tubeplay-7.cfg").touch()
    write_profiles(tmp_path, [(XPAD, from_sdl(XPAD_SDL, XPAD))])
    names = sorted(path.name for path in (tmp_path / "udev").iterdir())
    assert names == ["other.cfg", "tubeplay-0.cfg"]


def wait_until(client: PadClient, ready: Callable[[], bool], seconds: float = 6) -> float:
    """Read from the client until something is true. Return the seconds it took."""
    start = time.monotonic()
    while not ready():
        assert time.monotonic() - start < seconds
        client.read()
        time.sleep(0.01)
    return time.monotonic() - start


def ours(client: PadClient) -> list[Pad]:
    return [p for p in client.pads if (p.device.vendor, p.device.version) == (0x045E, 0x0110)]


@pytest.fixture
def real_devices() -> None:
    if not os.access("/dev/uinput", os.W_OK):
        pytest.skip("no access to /dev/uinput")
    try:
        virtual_pad.refuse_while_somebody_plays()
    except virtual_pad.SomebodyPlaysError as error:
        pytest.skip(str(error))


@pytest.mark.usefixtures("real_devices")
def test_the_rumble_of_a_real_device_is_limited_until_the_end() -> None:
    client = PadClient()
    try:
        with VirtualPad() as pad:
            wait_until(client, lambda: bool(ours(client)))
            assert pad.limits() == []  # Nobody has asked for one, such as the PC app.
            told: list[int] = []

            def heard(*limits: int) -> bool:
                told.extend(pad.limits())
                return told == list(limits)

            client.rumble(40)
            wait_until(client, lambda: heard(0xFFFF * 40 // 100))
            client.rumble(0)
            wait_until(client, lambda: heard(0xFFFF * 40 // 100, 0))
            told.clear()
            with VirtualPad(ids=(3, 0x045E, 0x028E, 0x0111)) as late:
                # One that comes later gets the same limit.
                late_told: list[int] = []

                def late_heard() -> bool:
                    late_told.extend(late.limits())
                    return late_told == [0]

                wait_until(client, late_heard)
            # Other programs get the whole strength back.
            client.close()
            wait_until(client, lambda: heard(0xFFFF))
            assert client.process.wait(2) == 0
    finally:
        client.close()


@pytest.mark.usefixtures("real_devices")
def test_the_controller_process_follows_a_real_device() -> None:
    client = PadClient()
    try:
        wait_until(client, lambda: client.pads != [] or client.alive)
        assert ours(client) == []
        with VirtualPad() as pad:
            assert wait_until(client, lambda: bool(ours(client))) < 2
            wait_until(client, lambda: ours(client)[0].settled)
            assert ours(client)[0].mapping == from_sdl(XPAD_SDL, XPAD)
            pad.tap(0x13C)
            time.sleep(0.1)
            _, events = client.read()
            assert Event(EV_KEY, 0x13C, 1) in [event for _, event in events]
        assert wait_until(client, lambda: not ours(client)) < 2
    finally:
        client.close()


def test_a_stuck_controller_process_never_holds_up_its_listener() -> None:
    client = PadClient()
    try:
        client.process.send_signal(signal.SIGSTOP)
        start = time.monotonic()
        for _ in range(100):
            client.read()
            client.reload()
        assert time.monotonic() - start < 0.2
    finally:
        client.close()


def test_sdl_guid_of_a_bluetooth_8bitdo_pro_2() -> None:
    device = replace(
        XPAD, name="8BitDo Pro 2", bus=5, vendor=0x045E, product=0x02E0, version=0x0903
    )
    assert device.sdl_guid.hex() == "050095ac5e040000e002000003090000"


def test_standard_layout_matches_sdl_for_an_xpad() -> None:
    assert standard_layout(XPAD) == from_sdl(XPAD_SDL, XPAD)
    joystick = replace(XPAD, keys=frozenset(range(0x120, 0x12C)))
    assert standard_layout(joystick) == {}


def test_tracker_presses_once_and_ignores_a_shaking_hand() -> None:
    pad = Pad(1, XPAD, from_sdl(XPAD_SDL, XPAD), custom=False)
    tracker = Tracker()

    def feed(code: int, value: int) -> list[tuple[str, bool]]:
        return tracker.feed(pad, Event(EV_ABS, code, value))

    assert feed(1, 30000) == [("lefty+", True)]
    assert feed(1, 15000) == []
    assert feed(1, 2000) == [("lefty+", False)]
    assert feed(1, -30000) == [("lefty-", True)]
    assert feed(17, -1) == [("dpup", True)]
    assert feed(17, 0) == [("dpup", False)]
    assert feed(2, 255) == [("lefttrigger", True)]


def test_capture_when_a_stick_first_reports_zero() -> None:
    """Over Bluetooth, axes read zero until the controller sends something."""
    axes = {code: Axis(0, 0, 65535) for code in (0, 1)}
    capture = Capture(replace(XPAD, axes=axes))
    assert capture.feed(Event(EV_ABS, 0, 32768), "leftx") is None
    assert capture.pending is None
    capture.feed(Event(EV_ABS, 0, 65535), "leftx")
    assert capture.feed(Event(EV_ABS, 0, 32768), "leftx") == Control(EV_ABS, 0)


def test_a_virtual_gamepad_stays_away_from_a_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(virtual_pad, "TV_LOCK", tmp_path / "tv.lock")
    virtual_pad.refuse_while_somebody_plays()
    with (tmp_path / "tv.lock").open("w") as lock:
        virtual_pad.refuse_while_somebody_plays()
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(virtual_pad.SomebodyPlaysError):
            VirtualPad()
