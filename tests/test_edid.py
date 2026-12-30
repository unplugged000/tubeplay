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
    with pytest.raises(ValueError, match="at least one"):
        build_edid([])
    slow = CrtMode(2560, 100, 200, 300, 240, 2, 3, 17, 24_990_000)
    with pytest.raises(ValueError, match="at least 25 MHz"):
        build_edid([slow])


def test_detailed_timing_packs_all_high_bits_and_refuses_overflow() -> None:
    # Exercise the upper bit fields of every timing counter (h_front/h_sync >= 256,
    # v_front/v_sync >= 16, v_blank >= 256) and verify exact round-trip decoding.
    mode = CrtMode(2560, 300, 270, 400, 240, 20, 18, 250, 55_000_000)
    raw = detailed_timing(mode)
    assert int.from_bytes(raw[0:2], "little") * 10_000 == mode.pixel_clock
    assert (raw[2] | (raw[4] >> 4) << 8) == mode.width
    assert (raw[3] | (raw[4] & 0xF) << 8) == mode.h_total - mode.width
    assert (raw[5] | (raw[7] >> 4) << 8) == mode.lines
    assert (raw[6] | (raw[7] & 0xF) << 8) == mode.v_total - mode.lines
    assert (raw[8] | ((raw[11] >> 6) & 0x3) << 8) == mode.h_front
    assert (raw[9] | ((raw[11] >> 4) & 0x3) << 8) == mode.h_sync
    assert ((raw[10] >> 4) | ((raw[11] >> 2) & 0x3) << 4) == mode.v_front
    assert ((raw[10] & 0xF) | (raw[11] & 0x3) << 4) == mode.v_sync
    assert raw[17] == 0x18  # Progressive, separate negative syncs.
    # Range descriptor brackets the actual min/max refresh rates.
    edid = build_edid([make_mode(GameTiming(55.0, 240)), make_mode(GameTiming(60.0988, 240))])
    range_desc = edid[90:108]
    assert range_desc[5] == 55
    assert range_desc[6] == 61
    # Zero or overflowing fields are refused.
    for bad in (
        CrtMode(0, 100, 200, 300, 240, 2, 3, 17, 50_000_000),
        CrtMode(4096, 100, 200, 300, 240, 2, 3, 17, 50_000_000),
        CrtMode(2560, 1024, 200, 300, 240, 2, 3, 17, 50_000_000),
        CrtMode(2560, 100, 200, 300, 240, 64, 3, 17, 50_000_000),
    ):
        with pytest.raises(ValueError, match="does not fit"):
            detailed_timing(bad)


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
    # Even a video data block whose first payload byte is 0x00 must not mimic an extended VCDB.
    edid = bytearray(build_edid(MODES[:4]))
    edid[BLOCK + 4 : BLOCK + 8] = bytes([0x43, 0, 2, 3])
    with pytest.raises(helper.HelperError, match="unexpected data block"):
        helper.check_edid(_fix_checksum(edid, 1))


def test_helper_refuses_out_of_range_rates_and_malformed_blocks() -> None:
    # Low horizontal rate (< 15 kHz) and out-of-range vertical rates (< 40 Hz, > 80 Hz).
    too_slow_h = CrtMode(2560, 100, 200, 300, 240, 2, 3, 17, 45_000_000)  # ~14.24 kHz
    too_slow_v = CrtMode(2560, 100, 200, 300, 240, 20, 3, 250, 49_700_000)  # 15.73 kHz, ~30.6 Hz
    too_fast_v = CrtMode(2560, 100, 200, 300, 160, 2, 3, 15, 49_700_000)  # 15.73 kHz, ~87.4 Hz
    for bad_mode, match in ((too_slow_h, "kHz"), (too_slow_v, "Hz"), (too_fast_v, "Hz")):
        edid = bytearray(build_edid(MODES[:2]))
        edid[54:72] = detailed_timing(bad_mode)
        with pytest.raises(helper.HelperError, match=match):
            helper.check_edid(_fix_checksum(edid))

    # Zero-blanking descriptor (clock != 0 so it enters _check_timing, with h_blank = 0).
    edid = bytearray(build_edid(MODES[:2]))
    zero_blank = bytearray(detailed_timing(MODES[0]))
    zero_blank[3] = 0
    zero_blank[4] &= 0xF0
    edid[54:72] = zero_blank
    with pytest.raises(helper.HelperError, match="zero-blanking"):
        helper.check_edid(_fix_checksum(edid))

    # Missing preferred mode (unused descriptor in slot 0, valid mode in slot 1).
    edid = bytearray(build_edid(MODES[:2]))
    edid[54:72] = bytes([0, 0, 0, 0x10]) + bytes(14)
    with pytest.raises(helper.HelperError, match="no preferred mode"):
        helper.check_edid(_fix_checksum(edid))

    # Non-CTA extension tag and bad CTA revision.
    edid = bytearray(build_edid(MODES[:4]))
    edid[BLOCK] = 0x70
    with pytest.raises(helper.HelperError, match="unexpected extension"):
        helper.check_edid(_fix_checksum(edid, 1))
    edid = bytearray(build_edid(MODES[:4]))
    edid[BLOCK + 1] = 2
    with pytest.raises(helper.HelperError, match="malformed extension"):
        helper.check_edid(_fix_checksum(edid, 1))

    # Non-HDMI vendor block with length 5 (OUI mismatch) and wrong-length HDMI block.
    edid = bytearray(build_edid(MODES[:4]))
    hdmi_at = BLOCK + 4 + 4 + 4  # After audio (4) and speakers (4) blocks.
    edid[hdmi_at + 1] = 0x04  # Corrupt HDMI OUI while keeping length == 5.
    with pytest.raises(helper.HelperError, match="unexpected vendor block"):
        helper.check_edid(_fix_checksum(edid, 1))

    # Non-zero trailing byte after CTA descriptors (allow_text=False).
    edid = bytearray(build_edid(MODES[:2]))
    edid[BLOCK + edid[BLOCK + 2] + 5] = 0xFF
    with pytest.raises(helper.HelperError, match="unexpected data"):
        helper.check_edid(_fix_checksum(edid, 1))

    # Oversized EDID (> MAX_EDID) with valid block count and valid checksums.
    full = bytearray(build_edid(MODES))
    ext = full[BLOCK : 2 * BLOCK]
    full[126] = MAX_BLOCKS  # 17 blocks total (1 base + 16 extensions = 2176 bytes).
    oversized = _fix_checksum(full, 0) + bytes(ext)
    with pytest.raises(helper.HelperError, match="wrong size"):
        helper.check_edid(oversized)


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
