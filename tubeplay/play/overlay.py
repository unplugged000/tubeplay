"""Shared memory channel to native/display/tvoverlay.c and native/libretro/coreoptions.c."""

import mmap
import os
import struct
from pathlib import Path

from tubeplay.crt.picture import Area, Picture, picture_dots

MAGIC = 0x54504F56  # "TPOV"
OVERLAY_W, OVERLAY_H = 320, 240
CAPTURE_W, CAPTURE_H = 160, 120
HEADER_SIZE = 64
MENU_BYTES = OVERLAY_W * OVERLAY_H * 4
CAPTURE_BYTES = CAPTURE_W * CAPTURE_H * 4
TOTAL_SIZE = HEADER_SIZE + MENU_BYTES + CAPTURE_BYTES

# Offsets of uint32 fields in struct overlay_shm.
_VISIBLE = 4
_GENERATION = 8
_MENU_RECT = 12  # x, y, w, h
_CAPTURE_REQ = 28
_CAPTURE_GEN = 32
_CAPTURE_RECT = 36  # x, y, w, h
_CORE_FRAMES = 52
_OPTIONS_GEN = 56
_DISC_WANTED = 60


def capture_area(area: Area, picture: Picture) -> Area:
    """Return the active game picture rectangle inside the swapchain."""
    width = max(1, min(area.width, picture_dots(area, picture)))
    height = area.height if picture.lines < 1 else min(area.height, picture.lines)
    x = area.x + (area.width - width) // 2
    y = area.y + (area.height - height) // 2
    return Area(max(0, x), max(0, y), max(1, width), max(1, height))


class Overlay:
    """Control the Vulkan overlay layer and read back game captures."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
        os.ftruncate(self._fd, TOTAL_SIZE)
        self._mem = mmap.mmap(self._fd, TOTAL_SIZE)
        self._write_u32(0, MAGIC)
        self._generation = 0
        self._capture_req = 0
        self._options_gen = 0
        self._closed = False

    def _write_u32(self, offset: int, value: int) -> None:
        struct.pack_into("<I", self._mem, offset, value & 0xFFFFFFFF)

    def _read_u32(self, offset: int) -> int:
        return int(struct.unpack_from("<I", self._mem, offset)[0])

    def set_rects(self, menu: Area, capture: Area | None = None) -> None:
        """Set where the 320x240 menu is drawn and where captures are cropped."""
        if self._closed:
            return
        cap = capture or menu
        struct.pack_into(
            "<4I",
            self._mem,
            _MENU_RECT,
            max(0, menu.x),
            max(0, menu.y),
            max(1, menu.width),
            max(1, menu.height),
        )
        struct.pack_into(
            "<4I",
            self._mem,
            _CAPTURE_RECT,
            max(0, cap.x),
            max(0, cap.y),
            max(1, cap.width),
            max(1, cap.height),
        )

    def show(self, rgba: bytes) -> None:
        """Upload a 320x240 RGBA frame and make the overlay visible."""
        if self._closed:
            return
        if len(rgba) != MENU_BYTES:
            raise ValueError(f"expected {MENU_BYTES} bytes, got {len(rgba)}")
        self._mem[HEADER_SIZE : HEADER_SIZE + MENU_BYTES] = rgba
        self._generation = (self._generation + 1) & 0xFFFFFFFF
        self._write_u32(_GENERATION, self._generation)
        self._write_u32(_VISIBLE, 1)

    def hide(self) -> None:
        """Hide the overlay so gameplay frames pass straight through."""
        if not self._closed:
            self._write_u32(_VISIBLE, 0)

    def request_capture(self) -> int:
        """Ask the Vulkan layer to capture the next presented game frame."""
        if self._closed:
            return self._capture_req
        self._capture_req = (self._capture_req + 1) & 0xFFFFFFFF
        if self._capture_req == 0:
            self._capture_req = 1
        self._write_u32(_CAPTURE_REQ, self._capture_req)
        return self._capture_req

    def capture_ready(self, token: int) -> bool:
        """Return whether the capture for `token` has finished."""
        return not self._closed and self._read_u32(_CAPTURE_GEN) == token

    def read_capture(self) -> bytes:
        """Return the latest 160x120 RGBA game capture."""
        if self._closed:
            return b""
        start = HEADER_SIZE + MENU_BYTES
        return bytes(self._mem[start : start + CAPTURE_BYTES])

    def core_frames(self) -> int:
        """Return how many frames the core has executed (via coreoptions.c)."""
        return 0 if self._closed else self._read_u32(_CORE_FRAMES)

    def bump_options(self) -> None:
        """Notify native/libretro/coreoptions.c that live core option choices changed."""
        if self._closed:
            return
        self._options_gen = (self._options_gen + 1) & 0xFFFFFFFF
        if self._options_gen == 0:
            self._options_gen = 1
        self._write_u32(_OPTIONS_GEN, self._options_gen)

    def want_disc(self, disc: int) -> None:
        """Ask native/libretro/coreoptions.c to put a disc in the drive, counted from 0.

        It does so when the game runs again.
        """
        if not self._closed:
            self._write_u32(_DISC_WANTED, disc + 1)

    def close(self) -> None:
        if self._closed:
            return
        self.hide()
        self._closed = True
        self._mem.close()
        os.close(self._fd)
