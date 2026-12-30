import shutil
import subprocess
from pathlib import Path

import pytest

from tubeplay.base.timing import CrtMode, GameTiming, make_mode
from tubeplay.crt import helper
from tubeplay.crt.edid import BLOCK, CAPACITY, MAX_BLOCKS, build_edid, detailed_timing

MODES = [make_mode(GameTiming(55 + i * 0.05, 240)) for i in range(CAPACITY)]


@pytest.mark.parametrize("count", [1, 2, 3, 8, 30, CAPACITY])
def test_helper_accepts_every_edid_we_build(count: int) -> None:
    edid = build_edid(MODES[:count])
    assert len(edid) <= MAX_BLOCKS * BLOCK
    assert helper.check_edid(edid) == count


def test_too_many_modes_are_refused() -> None:
    with pytest.raises(ValueError, match="at most"):
        build_edid([*MODES, MODES[0]])


def test_the_edid_leaves_the_driver_full_range_rgb() -> None:
    """The dongle's converter expects it. See docs/design.md, "RGB range"."""
    edid = build_edid(MODES[:4])
    assert edid[24] & 0x18 == 0  # The base block offers RGB only.
    extension = edid[BLOCK : 2 * BLOCK]
    assert extension[3] & 0x30 == 0  # And so does the extension: no YCbCr.
    at, capability = 4, None
    while at < extension[2]:
        tag, length = extension[at] >> 5, extension[at] & 0x1F
        if tag == 7 and extension[at + 1] == 0:
            capability = extension[at + 2]
        at += 1 + length
    assert capability is not None
    assert capability & 0x40  # The RGB range is selectable, so the driver names it.


def _fix_checksum(edid: bytearray, block: int = 0) -> bytes:
    end = (block + 1) * BLOCK - 1
    edid[end] = -sum(edid[end - 127 : end]) % 256
    return bytes(edid)


VGA = CrtMode(640, 16, 96, 48, 480, 10, 2, 33, 25_170_000)


@pytest.mark.parametrize("position", [54, 72])
def test_helper_refuses_a_31_khz_mode(position: int) -> None:
    edid = bytearray(build_edid(MODES[:4]))
    edid[position : position + 18] = detailed_timing(VGA)
    with pytest.raises(helper.HelperError, match=r"31\.\d+ kHz"):
        helper.check_edid(_fix_checksum(edid))


def test_helper_refuses_a_31_khz_mode_in_an_extension() -> None:
    edid = bytearray(build_edid(MODES[:4]))
    at = BLOCK + edid[BLOCK + 2]
    edid[at : at + 18] = detailed_timing(VGA)
    with pytest.raises(helper.HelperError, match="kHz"):
        helper.check_edid(_fix_checksum(edid, 1))


@pytest.mark.parametrize(
    ("position", "value", "message"),
    [
        (35, 0x20, "standard modes"),  # An established timing: 640x480.
        (38, 0x81, "standard modes"),
        (24, 0x07, "any refresh rate"),
        (54 + 17, 0x98, "interlaced"),
        (90 + 10, 0x04, "unexpected descriptor"),  # Range limits with a formula.
        (126, 5, "block count"),
    ],
)
def test_helper_refuses_other_ways_to_offer_modes(position: int, value: int, message: str) -> None:
    edid = bytearray(build_edid(MODES[:4]))
    edid[position] = value
    with pytest.raises(helper.HelperError, match=message):
        helper.check_edid(_fix_checksum(edid))


def test_helper_refuses_modes_by_number() -> None:
    edid = bytearray(build_edid(MODES[:4]))
    edid[BLOCK + 4 : BLOCK + 8] = bytes([0x43, 1, 2, 3])  # A video data block.
    with pytest.raises(helper.HelperError, match="unexpected data block"):
        helper.check_edid(_fix_checksum(edid, 1))


def test_helper_refuses_damaged_data() -> None:
    edid = build_edid(MODES[:4])
    for bad in (b"", edid[:-1], edid[:-1] + bytes([edid[-1] ^ 1]), b"x" * 128, edid * 9):
        with pytest.raises(helper.HelperError):
            helper.check_edid(bad)


@pytest.mark.skipif(shutil.which("edid-decode") is None, reason="edid-decode is not installed")
def test_edid_decode_agrees(tmp_path: Path) -> None:
    path = tmp_path / "edid.bin"
    path.write_bytes(build_edid(MODES))
    result = subprocess.run(
        ["edid-decode", "--check", str(path)], capture_output=True, text=True, check=False
    )
    assert result.stdout.count("DTD") == CAPACITY
    failures = result.stdout.partition("Failures:")[2]
    problems = [line.strip() for line in failures.splitlines() if line.startswith("  ")]
    # 640x480 is left out on purpose: it is a 31 kHz mode.
    expected = (
        "Required 640x480p60 timings are missing",
        "The HDMI Specification requires",
        "Missing VCDB",
        "Vendor-Specific Data Block (HDMI)",
    )
    assert [p for p in problems if not p.startswith(expected)] == []
