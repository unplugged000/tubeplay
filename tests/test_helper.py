import io
import json
import signal
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path

import pytest

from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt import helper
from tubeplay.crt.edid import build_edid

PCI = "0000:01:00.0"
EDID = build_edid([make_mode(GameTiming(60, 240))])


def connector(root: Path) -> Path:
    return root / f"sys/bus/pci/devices/{PCI}/drm/card1/card1-HDMI-A-1"


def status(root: Path) -> str:
    return (connector(root) / "status").read_text()


def setting(root: Path) -> str:
    return (root / "sys/module/drm/parameters/edid_firmware").read_text().strip("\0\n")


def firmware(root: Path) -> Path:
    return root / "lib/firmware/edid/tubeplay.bin"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Stand-in files for one graphics card with an HDMI output."""
    connector(tmp_path).mkdir(parents=True)
    (connector(tmp_path) / "status").write_text("connected")
    parameter = tmp_path / "sys/module/drm/parameters/edid_firmware"
    parameter.parent.mkdir(parents=True)
    parameter.write_text("\n")
    helper.run(["configure", PCI, "HDMI-A-1"], tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def signals() -> Iterator[None]:
    """`hold` ignores some. Every program that later tests start would do so, too."""
    names = signal.SIGTERM, signal.SIGINT, signal.SIGHUP
    before = [signal.getsignal(name) for name in names]
    yield
    for name, handler in zip(names, before, strict=True):
        signal.signal(name, handler)


@pytest.fixture
def connects(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the stand-in output report a connected TV after `detect`."""
    states: list[str] = []

    def switch(output: helper.Output, state: str) -> None:
        states.append(state)
        (output.sysfs / "status").write_text("connected" if state == "detect" else state)

    monkeypatch.setattr(helper.Output, "switch", switch)
    return states


def test_configure_leaves_the_output_off(root: Path) -> None:
    assert status(root) == "off"


def test_load_then_unload(root: Path, connects: list[str]) -> None:
    assert helper.load(helper.Output(root), EDID) == {"modes": 1}
    assert connects == ["off", "detect"]
    assert setting(root) == "HDMI-A-1:edid/tubeplay.bin"
    assert firmware(root).read_bytes() == EDID
    # Loading again succeeds when the firmware directory already exists.
    assert helper.load(helper.Output(root), EDID) == {"modes": 1}
    helper.run(["unload"], root)
    assert status(root) == "off"
    # The kernel expects a NUL byte to clear edid_firmware; an empty write is rejected.
    assert (root / "sys/module/drm/parameters/edid_firmware").read_text() == "\0"
    assert not firmware(root).exists()


def test_somebody_elses_override_is_left_alone(root: Path, connects: list[str]) -> None:
    (root / "sys/module/drm/parameters/edid_firmware").write_text("DP-1:edid/other.bin\n")
    with pytest.raises(helper.HelperError, match="another EDID"):
        helper.load(helper.Output(root), EDID)
    assert setting(root) == "DP-1:edid/other.bin"
    assert connects[-1] == "off"


def test_a_bad_edid_changes_nothing(root: Path, connects: list[str]) -> None:
    with pytest.raises(helper.HelperError):
        helper.load(helper.Output(root), b"\0" * 128)
    assert connects == []
    assert setting(root) == ""


def test_no_tv_connected_cleans_up(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "CONNECT_SECONDS", 0.0)
    with pytest.raises(helper.HelperError, match="nothing is connected"):
        helper.load(helper.Output(root), EDID)
    assert status(root) == "off"
    assert setting(root) == ""


def test_guard_off_frees_the_port(root: Path) -> None:
    helper.run(["guard", "off"], root)
    assert status(root) == "detect"
    helper.run(["boot"], root)
    assert status(root) == "detect"
    helper.run(["guard", "on"], root)
    assert status(root) == "off"


def test_boot_applies_the_guard(root: Path) -> None:
    (connector(root) / "status").write_text("connected")
    helper.run(["boot"], root)
    assert status(root) == "off"


@pytest.mark.parametrize(
    ("pci", "name"), [("../../x", "HDMI-A-1"), (PCI, "../eDP-1"), (PCI, "eDP-1")]
)
def test_names_cannot_escape(root: Path, pci: str, name: str) -> None:
    with pytest.raises(helper.HelperError, match="malformed"):
        helper.run(["configure", pci, name], root)
    assert json.loads((root / "etc/tubeplay/output.json").read_text())["pci"] == PCI


def test_reconfiguring_same_port_never_drops_the_guard(root: Path, connects: list[str]) -> None:
    helper.run(["configure", PCI, "HDMI-A-1", "on"], root)
    assert "detect" not in connects
    assert status(root) == "off"


def test_reconfiguring_after_gpu_swap_succeeds(root: Path) -> None:
    # Previous PCI device disappeared; configuring a new PCI device still works.
    new_pci = "0000:03:00.0"
    new_conn = root / f"sys/bus/pci/devices/{new_pci}/drm/card2/card2-HDMI-A-1"
    new_conn.mkdir(parents=True)
    (new_conn / "status").write_text("connected")
    (root / "etc/tubeplay/output.json").write_text(
        json.dumps({"pci": "0000:09:00.0", "connector": "HDMI-A-1", "guard": True}) + "\n"
    )
    helper.run(["configure", new_pci, "HDMI-A-1", "on"], root)
    assert (new_conn / "status").read_text() == "off"
    assert json.loads((root / "etc/tubeplay/output.json").read_text())["pci"] == new_pci


def test_removing_edid_preserves_other_outputs_override(root: Path) -> None:
    (root / "sys/module/drm/parameters/edid_firmware").write_text(
        "DP-1:edid/other.bin,HDMI-A-1:edid/tubeplay.bin\n"
    )
    helper.run(["unload"], root)
    assert setting(root) == "DP-1:edid/other.bin"


def orders(*edids: bytes, end: bytes = b"off\n") -> io.BytesIO:
    return io.BytesIO(b"".join(edid.hex().encode() + b"\n" for edid in edids) + end)


def test_a_session_holds_the_output_until_it_says_off(
    root: Path, connects: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    connects.clear()
    assert helper.run(["hold"], root, orders(EDID, EDID)) == {}
    # It begins with an output that is off, whatever was there before.
    assert connects == ["off", "off", "detect", "off", "detect", "off"]
    assert setting(root) == ""
    assert not firmware(root).exists()
    assert capsys.readouterr().out.splitlines() == ["{}", *['{"modes": 1}'] * 2]


def test_the_output_goes_off_when_nobody_holds_it_any_more(
    root: Path, connects: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[tuple[float, str]] = []
    monkeypatch.setattr(time, "sleep", lambda seconds: waited.append((seconds, status(root))))
    helper.run(["hold"], root, orders(EDID, end=b""))
    # GNOME needs a moment to notice that a game gave the TV back. It is still on then.
    assert waited == [(helper.HAND_BACK_SECONDS, "connected")]
    assert connects[-1] == status(root) == "off"


@pytest.mark.parametrize(
    "wrong",
    [b"\xff\n", b"no EDID\n", b"\n", (EDID + bytes(helper.MAX_EDID)).hex().encode() + b"\n"],
)
def test_a_wrong_order_switches_the_output_off(
    root: Path, connects: list[str], wrong: bytes
) -> None:
    with pytest.raises(helper.HelperError, match="EDID"):
        helper.run(["hold"], root, orders(EDID, end=wrong))
    assert connects[-1] == status(root) == "off"
    assert setting(root) == ""


def test_an_order_can_be_as_long_as_the_largest_edid(root: Path, connects: list[str]) -> None:
    for size, why in ((helper.MAX_EDID, "not an EDID"), (helper.MAX_EDID + 1, "wrong size")):
        with pytest.raises(helper.HelperError, match=why):
            helper.run(["hold"], root, orders(bytes(size)))
    assert "detect" not in connects


def test_only_unload_waits_for_the_game_of_a_dead_session(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: dict[str, float] = {}
    real = helper._alone

    def alone(where: Path, seconds: float) -> AbstractContextManager[None]:
        waits[command[0]] = seconds
        return real(where, seconds)

    monkeypatch.setattr(helper, "_alone", alone)
    for command in (["hold"], ["unload"], ["guard", "on"], ["boot"]):
        helper.run(command, root, orders())
    assert waits.pop("unload") == helper.UNLOAD_SECONDS
    assert set(waits.values()) == {helper.LOCK_SECONDS}


def test_run_answers_status_at_any_time_and_rejects_unknown(
    root: Path, connects: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LOCK_SECONDS", "UNLOAD_SECONDS"):
        monkeypatch.setattr(helper, name, 0.1)
    with helper._alone(root, 0):
        connects.clear()
        about = {"pci": PCI, "connector": "HDMI-A-1", "guard": True, "state": "off"}
        assert helper.run(["status"], root) == about
        # Nothing changes the output under a session.
        for command in (["hold"], ["unload"], ["guard", "off"], ["configure", PCI, "DP-1"]):
            with pytest.raises(helper.HelperError, match="another tubeplay session"):
                helper.run(command, root)
        assert connects == []
    for command in (["unknown"], ["load"], []):
        with pytest.raises(helper.HelperError, match="unknown command"):
            helper.run(command, root)


def test_reconfiguring_different_port_releases_the_old_port(root: Path) -> None:
    other = root / f"sys/bus/pci/devices/{PCI}/drm/card1/card1-DP-1"
    other.mkdir(parents=True)
    (other / "status").write_text("connected")
    helper.run(["configure", PCI, "DP-1", "on"], root)
    assert status(root) == "detect"  # Old port released from the TV guard.
    assert (other / "status").read_text() == "off"


def test_load_and_boot_retry_until_the_driver_is_ready(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    checks = 0
    real_state = helper.Output.state

    def delayed_connect(_self: helper.Output) -> str:
        nonlocal checks
        checks += 1
        return "connected" if checks >= 2 else "disconnected"

    monkeypatch.setattr(helper.Output, "state", delayed_connect)
    assert helper.load(helper.Output(root), EDID) == {"modes": 1}
    assert checks == 2
    monkeypatch.setattr(helper.Output, "state", real_state)

    attempts = 0
    real_switch = helper.Output.switch

    def flaky_switch(self: helper.Output, value: str) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("driver still loading")
        real_switch(self, value)

    monkeypatch.setattr(helper.Output, "switch", flaky_switch)
    (connector(root) / "status").write_text("connected")
    helper.run(["boot"], root)
    assert attempts == 2
    assert status(root) == "off"

    # Missing kernel edid_firmware parameter is refused cleanly.
    (root / "sys/module/drm/parameters/edid_firmware").unlink()
    with pytest.raises(helper.HelperError, match="no way to override"):
        helper.Output(root).write_edid(EDID)
