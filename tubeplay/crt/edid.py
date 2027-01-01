"""Build the EDID that offers tubeplay's CRT modes to the NVIDIA driver."""

from collections.abc import Sequence

from tubeplay.base.timing import CrtMode

MONITOR_NAME = "TUBEPLAY CRT"
MONITOR_VENDOR = "TUB"
BLOCK = 128
MAX_BLOCKS = 16  # nvidia-drm takes no more.
BASE_MODES = 2
DTD = 18
# A 4:3 tube, in millimetres.
SIZE_MM = (400, 300)
MIN_PIXEL_CLOCK = 25_000_000


def _checksum(block: bytearray) -> bytes:
    block[127] = -sum(block[:127]) % 256
    return bytes(block)


def detailed_timing(mode: CrtMode) -> bytes:
    """Encode a mode as an 18-byte detailed timing descriptor."""
    h_blank = mode.h_total - mode.width
    v_blank = mode.v_total - mode.lines
    fields = (
        (mode.pixel_clock // 10_000, 0xFFFF),
        (mode.width, 0xFFF),
        (h_blank, 0xFFF),
        (mode.lines, 0xFFF),
        (v_blank, 0xFFF),
        (mode.h_front, 0x3FF),
        (mode.h_sync, 0x3FF),
        (mode.v_front, 0x3F),
        (mode.v_sync, 0x3F),
    )
    if any(not 0 < value <= limit for value, limit in fields):
        raise ValueError(f"mode does not fit a detailed timing: {mode}")
    clock = mode.pixel_clock // 10_000
    width_mm, height_mm = SIZE_MM
    return bytes(
        [
            clock & 0xFF,
            clock >> 8,
            mode.width & 0xFF,
            h_blank & 0xFF,
            (mode.width >> 8) << 4 | h_blank >> 8,
            mode.lines & 0xFF,
            v_blank & 0xFF,
            (mode.lines >> 8) << 4 | v_blank >> 8,
            mode.h_front & 0xFF,
            mode.h_sync & 0xFF,
            (mode.v_front & 0xF) << 4 | mode.v_sync & 0xF,
            (mode.h_front >> 8) << 6
            | (mode.h_sync >> 8) << 4
            | (mode.v_front >> 4) << 2
            | mode.v_sync >> 4,
            width_mm & 0xFF,
            height_mm & 0xFF,
            (width_mm >> 8) << 4 | height_mm >> 8,
            0,
            0,
            0x18,  # Progressive, separate syncs, both negative.
        ]
    )


def _descriptor(tag: int, payload: bytes) -> bytes:
    return bytes([0, 0, 0, tag, 0]) + payload


def _name_descriptor() -> bytes:
    return _descriptor(0xFC, (MONITOR_NAME + "\n").encode("ascii").ljust(13, b" ")[:13])


def _range_descriptor(modes: Sequence[CrtMode]) -> bytes:
    clock = max(mode.pixel_clock for mode in modes)
    rates = [mode.refresh for mode in modes]
    return _descriptor(
        0xFD,
        bytes([int(min(rates)), int(max(rates)) + 1, 15, 17, -(-clock // 10_000_000), 0x01])
        + b"\n"
        + b" " * 6,
    )


def _base_block(modes: Sequence[CrtMode], everything: Sequence[CrtMode], extensions: int) -> bytes:
    block = bytearray(BLOCK)
    block[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    vendor = 0
    for letter in MONITOR_VENDOR:
        vendor = vendor << 5 | ord(letter) - 64
    block[8:10] = vendor.to_bytes(2, "big")
    block[10:12] = (0x15C0).to_bytes(2, "little")
    block[16], block[17] = 1, 36  # Week 1 of 2026.
    block[18], block[19] = 1, 4
    block[20] = 0xA2  # Digital, 8 bits per colour, HDMI.
    block[21], block[22] = SIZE_MM[0] // 10, SIZE_MM[1] // 10
    block[23] = 120  # Gamma 2.2.
    block[24] = 0x06  # sRGB; the first detailed timing is the preferred one.
    # sRGB primaries and the D65 white point.
    block[25:35] = bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])
    block[38:54] = b"\x01\x01" * 8  # No standard timings.
    timings = [detailed_timing(mode) for mode in modes]
    while len(timings) < BASE_MODES:
        timings.append(_descriptor(0x10, bytes(13)))
    block[54:126] = b"".join(timings) + _range_descriptor(everything) + _name_descriptor()
    block[126] = extensions
    return _checksum(block)


# The data blocks of the first extension: two-channel PCM audio at 32, 44.1 and
# 48 kHz, front speakers, the identifier that marks the output as HDMI, and the
# capability block that calls the RGB range selectable.
#
# The dongle's converter expects full-range RGB. The NVIDIA driver sends that
# by its own default, and nothing can ask it for limited range from Wayland.
# The base block offers RGB only, so the driver cannot choose YCbCr, which is
# always limited. With the capability block the driver also labels the signal
# as full range. Without it the label says "default", which leaves the choice
# to the receiver. See nvChooseColorRangeEvo() in NVIDIA's open kernel modules.
_AUDIO = bytes([0x23, 0x09, 0x07, 0x07])
_SPEAKERS = bytes([0x83, 0x01, 0x00, 0x00])
_HDMI = bytes([0x65, 0x03, 0x0C, 0x00, 0x10, 0x00])
_CAPABILITY = bytes([0xE2, 0x00, 0x4A])
_DATA_BLOCKS = _AUDIO + _SPEAKERS + _HDMI + _CAPABILITY


def _cta_block(modes: Sequence[CrtMode], data_blocks: bytes) -> bytes:
    block = bytearray(BLOCK)
    timings_at = 4 + len(data_blocks)
    block[0:4] = bytes([0x02, 0x03, timings_at, 0xC0])  # Underscan, basic audio.
    block[4:timings_at] = data_blocks
    timings = b"".join(detailed_timing(mode) for mode in modes)
    block[timings_at : timings_at + len(timings)] = timings
    return _checksum(block)


def _per_extension(data_blocks: bytes) -> int:
    return (BLOCK - 5 - len(data_blocks)) // DTD


CAPACITY = BASE_MODES + _per_extension(_DATA_BLOCKS) + (MAX_BLOCKS - 2) * _per_extension(b"")


def build_edid(modes: Sequence[CrtMode]) -> bytes:
    """Return an EDID that lists exactly these modes. The first is preferred."""
    if not modes:
        raise ValueError("an EDID needs at least one mode")
    if len(modes) > CAPACITY:
        raise ValueError(f"an EDID holds at most {CAPACITY} modes, not {len(modes)}")
    slow = [mode for mode in modes if mode.pixel_clock < MIN_PIXEL_CLOCK]
    if slow:
        raise ValueError(f"HDMI needs a pixel clock of at least 25 MHz: {slow[0]}")
    base, rest = modes[:BASE_MODES], modes[BASE_MODES:]
    first = _per_extension(_DATA_BLOCKS)
    extensions = [_cta_block(rest[:first], _DATA_BLOCKS)]
    rest = rest[first:]
    size = _per_extension(b"")
    extensions += [_cta_block(rest[i : i + size], b"") for i in range(0, len(rest), size)]
    return _base_block(base, modes, len(extensions)) + b"".join(extensions)
