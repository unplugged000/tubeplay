"""The display layout, the sound route and the list of outputs."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tubeplay.base.timing import CrtMode, GameTiming, make_mode
from tubeplay.crt import audio
from tubeplay.crt.connectors import configured_driver, connectors, vulkan_driver_select
from tubeplay.crt.display import (
    DisplayError,
    Placed,
    far_corner,
    find_mode,
    other_monitors,
    parse_state,
    unexpected_modes,
)
from tubeplay.crt.edid import MONITOR_NAME

NES = make_mode(GameTiming(60.0988, 240))
ARCADE = make_mode(GameTiming(59.1856, 240))


def raw_mode(width: int, height: int, refresh: float, *, current: bool = False) -> Any:
    details = {"is-current": True} if current else {}
    return (f"{width}x{height}@{refresh:.3f}", width, height, refresh, 1.0, [1.0], details)


def crt(mode: CrtMode, *, current: bool = False) -> Any:
    return raw_mode(mode.width, mode.lines, mode.refresh, current=current)


def reply(*, tv: bool = True, extra: tuple[Any, ...] = (), layout: Any = None) -> Any:
    laptop: Any = (("eDP-1", "MON", "Panel", "0"), [raw_mode(2560, 1600, 60.0, current=True)], {})
    television: Any = (
        ("HDMI-1", "TUB", MONITOR_NAME, "1"),
        [crt(NES, current=True), crt(ARCADE), *extra],
        {},
    )
    monitors = [laptop, television] if tv else [laptop]
    placed = layout or [(0, 0, 1.6666666, 0, True, [("eDP-1", "MON", "Panel", "0")], {})]
    return (7, monitors, placed, {"layout-mode": 1})


def test_the_tv_goes_to_the_far_corner() -> None:
    state = parse_state(reply())
    tv = state.tv()
    assert tv is not None
    assert tv.connector == "HDMI-1"
    assert far_corner(state, state.layout) == (1536, 959)


def test_modes_are_found_by_refresh_rate() -> None:
    tv = parse_state(reply()).tv()
    assert tv is not None
    assert find_mode(tv, ARCADE).refresh == pytest.approx(ARCADE.refresh)
    with pytest.raises(DisplayError, match=r"55\.00 Hz"):
        find_mode(tv, make_mode(GameTiming(55, 240)))


def test_a_mode_of_the_drivers_own_is_noticed() -> None:
    state = parse_state(reply(extra=(raw_mode(640, 480, 59.94),)))
    tv = state.tv()
    assert tv is not None
    assert [mode.id for mode in unexpected_modes(tv, [NES, ARCADE])] == ["640x480@59.940"]
    clean = parse_state(reply()).tv()
    assert clean is not None
    assert unexpected_modes(clean, [NES, ARCADE]) == []


def test_the_players_layout_is_kept_unless_a_monitor_left() -> None:
    before = parse_state(reply(tv=False)).layout
    gone = Placed(1536, 0, 1.0, 0, False, ("DP-2",))
    state = parse_state(reply())
    assert other_monitors(state, before) == list(before)
    assert other_monitors(state, [*before, gone]) == list(state.layout)


def sound_card(details: list[Any], available: str = "yes") -> dict[str, Any]:
    profiles = [
        {"index": 0, "name": "off"},
        {"index": 1, "name": "output:hdmi-stereo"},
        {"index": 5, "name": "output:hdmi-surround"},
    ]
    route = {"info": details, "available": available, "profiles": [5, 1], "devices": [7, 8]}
    parameters = {"EnumRoute": [route], "EnumProfile": profiles, "Profile": [{"index": 0}]}
    return {"id": 80, "info": {"params": parameters, "props": {"media.class": "Audio/Device"}}}


def sound_output(number: int, name: str, port: int, card: int = 80) -> dict[str, Any]:
    properties = {"media.class": "Audio/Sink", "device.id": card, "node.name": name}
    return {"id": number, "info": {"props": properties | {"card.profile.device": port}}}


def test_sound_goes_to_the_port_named_like_our_edid() -> None:
    other = sound_card([2, "device.product.name", "PC Monitor"])
    ours = sound_card([2, "device.product.name", MONITOR_NAME])
    assert audio.find_route([{"id": 1}, other]) is None
    assert audio.find_route([other, ours]) == audio.Route(80, 1, 0, (7, 8))
    assert audio.find_route([sound_card([2, "x", MONITOR_NAME], "no")]) is None


def test_a_profile_that_came_with_the_tv_is_not_given_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """WirePlumber can choose the TV's profile by itself as soon as the TV appears."""
    ours = sound_card([2, "device.product.name", MONITOR_NAME])
    now = ours["info"]["params"]["Profile"][0]
    given: list[audio.Route] = []
    monkeypatch.setattr(audio, "_dump", lambda: [ours, sound_output(91, "tv", 7)])
    monkeypatch.setattr(audio, "_wpctl", lambda *_: "Volume: 0.40")
    monkeypatch.setattr(audio, "_keep", given.append)
    monkeypatch.setattr("time.sleep", lambda _: None)
    sound = audio.TvAudio()
    sound.look()
    now["index"] = 1
    assert sound.start(100)
    assert [(route.profile, route.previous) for route in given] == [(1, 0)]


def test_a_card_can_notice_the_tv_late(monkeypatch: pytest.MonkeyPatch) -> None:
    """On NVIDIA that can take until the first game borrows the TV."""
    ours = sound_card([2, "device.product.name", MONITOR_NAME])
    deaf = {"id": ours["id"], "info": {"params": ours["info"]["params"] | {"EnumRoute": []}}}
    there: list[Any] = [deaf]
    told: list[tuple[str, ...]] = []

    def wpctl(*said: str) -> str:
        told.append(said)
        return "Volume: 0.40"

    monkeypatch.setattr(audio, "_dump", lambda: there)
    monkeypatch.setattr(audio, "_wpctl", wpctl)
    monkeypatch.setattr(audio, "_keep", lambda _route: None)
    monkeypatch.setattr("time.sleep", lambda _: None)
    sound = audio.TvAudio()
    sound.look()
    assert not sound.start(100, timeout=0.01)
    assert not sound.back(100)
    assert told == []
    there[:] = [ours, sound_output(91, "tv", 7)]
    assert sound.back(70)
    assert (sound.sink, told[-1]) == ("tv", ("set-volume", "91", "0.70"))


def test_the_sink_of_a_sound_card() -> None:
    route = audio.Route(80, 1, 0, (7, 8))
    tv, monitor = sound_output(91, "tv", 7), sound_output(90, "monitor", 4)
    assert audio.find_sink([monitor, tv], route) == (91, "tv")
    assert audio.find_sink([monitor], route) is None
    assert audio.find_sink([sound_output(92, "headset", 7, card=81)], route) is None
    assert audio.find_sink([{"info": None}], route) is None


def test_the_sound_waits_for_the_tvs_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Right after the switch, the card still offers the output of the PC's monitor."""
    card = sound_card([2, "device.product.name", MONITOR_NAME])
    tv, monitor = sound_output(91, "tv", 7), sound_output(90, "monitor", 4)
    dumps = iter([[monitor, card], [monitor, card], [card], [card, tv]])
    monkeypatch.setattr(audio, "_dump", lambda: next(dumps))
    monkeypatch.setattr(audio, "_wpctl", lambda *_: "Volume: 0.40")
    monkeypatch.setattr("time.sleep", lambda _: None)
    sound = audio.TvAudio()
    assert sound.start(100)
    assert (sound.sink, sound.sink_id) == ("tv", 91)


# A session with the TV's sound. wpctl and pw-dump are stand-ins.
SESSION = """
import sys, time
from tests.test_outputs import sound_card, sound_output
from tubeplay.crt import audio
from tubeplay.crt.edid import MONITOR_NAME
card = sound_card([2, "device.product.name", MONITOR_NAME])
found = [card, sound_output(91, "tv", 7)]
audio._dump = lambda: found
tv = audio.TvAudio()
tv.set_volume(50)  # Nothing to set before the output is open.
assert tv.start(100)
tv.set_volume(120)
if sys.argv[1] == "another output":
    found[1] = sound_output(95, "tv", 7)  # After a game that had borrowed the TV.
    assert tv.back(120) and tv.back(120)
if sys.argv[1] == "stop":
    tv.stop()
print("on", flush=True)
time.sleep(60)
"""


@pytest.mark.parametrize("end", ["stop", "kill", "another output", "kill the group"])
def test_the_sound_card_gets_its_settings_back(tmp_path: Path, end: str) -> None:
    """Also from a session that was killed, and cannot do anything itself any more."""
    said = tmp_path / "said"
    (tmp_path / "wpctl").write_text(f'#!/bin/sh\necho "$*" >> {said}\necho "Volume: 0.40"\n')
    (tmp_path / "wpctl").chmod(0o755)
    session = subprocess.Popen(
        [sys.executable, "-c", SESSION, end],
        env=os.environ | {"PATH": f"{tmp_path}:/usr/bin:/bin"},
        stdout=subprocess.PIPE,
        process_group=0,
    )
    assert session.stdout is not None
    assert session.stdout.readline() == b"on\n"
    before = ["set-profile 80 1", "get-volume 91", "set-volume 91 1.00", "set-volume 91 1.20"]
    after = [f"set-volume {95 if end == 'another output' else 91} 0.40", "set-profile 80 0"]
    if end != "stop":
        assert said.read_text().splitlines() == before
    if end == "kill the group":  # As the PC app does for a session that died.
        os.killpg(session.pid, signal.SIGTERM)
    os.killpg(session.pid, signal.SIGKILL)
    session.communicate()
    deadline = time.monotonic() + 5
    while len(said.read_text().splitlines()) < 6 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)  # Nothing comes twice.
    assert said.read_text().splitlines() == [*before, *after]


def test_outputs_put_nvidia_hdmi_first(tmp_path: Path) -> None:
    for card, pci, driver in (
        ("card0", "0000:01:00.0", "nvidia"),
        ("card1", "0000:00:02.0", "i915"),
    ):
        device = tmp_path / "devices" / pci
        device.mkdir(parents=True)
        (tmp_path / "drivers" / driver).mkdir(parents=True)
        (device / "driver").symlink_to(tmp_path / "drivers" / driver)
        (tmp_path / "drm" / card).mkdir(parents=True)
        (tmp_path / "drm" / card / "device").symlink_to(device)
    # Virtual / non-PCI DRM cards are skipped cleanly.
    virtual = tmp_path / "platform/vkms"
    virtual.mkdir(parents=True)
    (tmp_path / "drm/card2").mkdir(parents=True)
    (tmp_path / "drm/card2/device").symlink_to(virtual)
    for name in (
        "card0-DP-2",
        "card0-HDMI-A-1",
        "card0-eDP-2",
        "card1-DP-1",
        "card1-eDP-1",
        "card2-HDMI-A-2",
    ):
        (tmp_path / "drm" / name).mkdir()
    found = connectors(tmp_path / "drm")
    assert [(c.pci, c.name) for c in found] == [
        ("0000:01:00.0", "HDMI-A-1"),
        ("0000:01:00.0", "DP-2"),
        ("0000:00:02.0", "DP-1"),
    ]
    assert found[0].label == "HDMI-1 (nvidia)"


@pytest.mark.parametrize(
    ("cards", "configured_pci", "expected_driver", "expected_env"),
    [
        (
            (("card0", "0000:01:00.0", "nvidia", "HDMI-A-1"),),
            "0000:01:00.0",
            "nvidia",
            {"VK_LOADER_DRIVERS_SELECT": "*nvidia*"},
        ),
        (
            (("card0", "0000:03:00.0", "amdgpu", "HDMI-A-1"),),
            "0000:03:00.0",
            "amdgpu",
            {"VK_LOADER_DRIVERS_SELECT": "*radeon*"},
        ),
        (
            (("card0", "0000:00:02.0", "i915", "HDMI-A-1"),),
            "0000:00:02.0",
            "i915",
            {"VK_LOADER_DRIVERS_SELECT": "*intel*"},
        ),
        (
            (("card0", "0000:00:02.0", "xe", "HDMI-A-1"),),
            "0000:00:02.0",
            "xe",
            {"VK_LOADER_DRIVERS_SELECT": "*intel*"},
        ),
        (
            (("card0", "0000:04:00.0", "nouveau", "HDMI-A-1"),),
            "0000:04:00.0",
            "nouveau",
            {},
        ),
        (
            (
                ("card0", "0000:01:00.0", "nvidia", "HDMI-A-1"),
                ("card1", "0000:00:02.0", "i915", "DP-1"),
            ),
            None,
            None,
            {"VK_LOADER_DRIVERS_SELECT": "*nvidia*"},
        ),
        (
            (
                ("card0", "0000:03:00.0", "amdgpu", "HDMI-A-1"),
                ("card1", "0000:00:02.0", "i915", "DP-1"),
            ),
            None,
            None,
            {},
        ),
        (
            (("card0", "0000:01:00.0", "nvidia", "HDMI-A-1"),),
            "not-a-pci",
            None,
            {},
        ),
    ],
)
def test_vulkan_driver_select(
    tmp_path: Path,
    cards: tuple[tuple[str, str, str, str], ...],
    configured_pci: str | None,
    expected_driver: str | None,
    expected_env: dict[str, str],
) -> None:
    for card, pci, driver, output in cards:
        device = tmp_path / "sys/bus/pci/devices" / pci
        device.mkdir(parents=True, exist_ok=True)
        driver_dir = tmp_path / "sys/bus/pci/drivers" / driver
        driver_dir.mkdir(parents=True, exist_ok=True)
        (device / "driver").symlink_to(driver_dir)
        drm_card = tmp_path / "sys/class/drm" / card
        drm_card.mkdir(parents=True, exist_ok=True)
        (drm_card / "device").symlink_to(device)
        (tmp_path / "sys/class/drm" / f"{card}-{output}").mkdir()
    if configured_pci is not None:
        config = tmp_path / "etc/tubeplay/output.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            f'{{"pci": "{configured_pci}", "connector": "HDMI-A-1", "guard": true}}\n'
        )
    assert configured_driver(tmp_path) == expected_driver
    assert vulkan_driver_select(tmp_path) == expected_env


def test_the_sound_outputs_of_the_pc() -> None:
    def item(kind: str, name: str, description: str | None) -> dict[str, Any]:
        properties = {"media.class": kind, "node.name": name, "node.description": description}
        return {"info": {"props": properties}}

    items = [
        item("Audio/Sink", "usb", "headset"),
        item("Audio/Source", "mic", "Microphone"),
        item("Audio/Sink", "pci", "Built-in"),
        item("Audio/Sink", "plain", None),
        {"info": None},
    ]
    found = audio.pc_sinks(items)
    assert list(found.items()) == [("pci", "Built-in"), ("usb", "headset"), ("plain", "plain")]
