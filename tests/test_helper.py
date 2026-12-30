import json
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
    helper.run(["unload"], root)
    assert status(root) == "off"
    assert setting(root) == ""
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
