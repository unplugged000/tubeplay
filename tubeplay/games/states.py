"""Save state slots, their screenshot thumbnails, and the disc in the drive."""

import struct
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

SLOTS = 10


@dataclass(frozen=True)
class SlotInfo:
    """One numbered save state slot for a game."""

    slot: int
    state: Path
    screenshot: Path
    exists: bool
    modified: float | None
    has_screenshot: bool


def state_path(states_dir: Path, game_name: str, slot: int) -> Path:
    """Return RetroArch's path for one save state slot."""
    suffix = "" if slot == 0 else str(slot)
    return states_dir / f"{game_name}.state{suffix}"


def screenshot_path(states_dir: Path, game_name: str, slot: int) -> Path:
    """Return the PNG thumbnail path paired with a save state slot."""
    path = state_path(states_dir, game_name, slot)
    return path.with_name(path.name + ".png")


def list_slots(states_dir: Path, game_name: str) -> list[SlotInfo]:
    """Return the status of all save state slots for a game."""
    result: list[SlotInfo] = []
    for slot in range(SLOTS):
        state = state_path(states_dir, game_name, slot)
        shot = screenshot_path(states_dir, game_name, slot)
        try:
            modified: float | None = state.stat().st_mtime
            exists = True
        except OSError:
            modified = None
            exists = False
        result.append(
            SlotInfo(
                slot=slot,
                state=state,
                screenshot=shot,
                exists=exists,
                modified=modified,
                has_screenshot=exists and shot.is_file(),
            )
        )
    return result


def disc_path(states_dir: Path, game_name: str) -> Path:
    """Return the file that keeps which disc a game had in its drive."""
    return states_dir / f"{game_name}.disc"


def read_disc(states_dir: Path, game_name: str) -> int:
    """Return the disc a game was closed with, counted from 0."""
    try:
        return max(0, int(disc_path(states_dir, game_name).read_text()))
    except OSError, ValueError:
        return 0


def write_disc(states_dir: Path, game_name: str, disc: int) -> None:
    """Keep which disc a game has in its drive. The first one needs no file."""
    path = disc_path(states_dir, game_name)
    if disc < 1:
        path.unlink(missing_ok=True)
    elif read_disc(states_dir, game_name) != disc:
        states_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{disc}\n")


def delete_slot(states_dir: Path, game_name: str, slot: int) -> None:
    """Remove a save state slot and its screenshot."""
    state_path(states_dir, game_name, slot).unlink(missing_ok=True)
    screenshot_path(states_dir, game_name, slot).unlink(missing_ok=True)


def format_short_time(timestamp: float | None) -> str:
    """Format a modification time for the compact slot list (12 chars)."""
    if timestamp is None:
        return "Empty"
    return datetime.fromtimestamp(timestamp).strftime("%b %d %H:%M")


def format_full_time(timestamp: float | None) -> str:
    """Format a modification time for the detail area."""
    if timestamp is None:
        return ""
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def encode_png(width: int, height: int, rgba: bytes) -> bytes:
    """Encode an RGBA8888 buffer as an opaque RGB PNG."""
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # Filter type: None.
        row = rgba[y * stride : (y + 1) * stride]
        for x in range(0, stride, 4):
            raw.extend(row[x : x + 3])
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def write_png(path: Path, width: int, height: int, rgba: bytes) -> None:
    """Write a PNG atomically, so a crash never leaves a half-written image."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_bytes(encode_png(width, height, rgba))
    temporary.replace(path)


def fit_size(
    src_w: int, src_h: int, max_w: int, max_h: int, aspect: float | None
) -> tuple[int, int]:
    """Return dimensions fitting inside (max_w, max_h) with the wanted aspect ratio."""
    ratio = aspect if aspect is not None and aspect > 0 else src_w / max(1, src_h)
    if max_w / max_h >= ratio:
        height = max_h
        width = max(1, min(max_w, round(height * ratio)))
    else:
        width = max_w
        height = max(1, min(max_h, round(width / ratio)))
    return width, height


def scale_rgba(
    src_w: int, src_h: int, rgba: bytes, dst_w: int, dst_h: int
) -> tuple[int, int, bytes]:
    """Scale an RGBA8888 buffer with nearest-neighbour sampling."""
    if src_w == dst_w and src_h == dst_h:
        return dst_w, dst_h, rgba
    out = bytearray(dst_w * dst_h * 4)
    src_stride = src_w * 4
    xs = [(x * src_w) // dst_w * 4 for x in range(dst_w)]
    for y in range(dst_h):
        sy = (y * src_h) // dst_h
        row = rgba[sy * src_stride : (sy + 1) * src_stride]
        base = y * dst_w * 4
        for dx, sx in enumerate(xs):
            pos = base + dx * 4
            out[pos : pos + 4] = row[sx : sx + 4]
    return dst_w, dst_h, bytes(out)


def _pixbuf_module() -> Any:
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    return GdkPixbuf


def load_thumbnail(
    path: Path, max_w: int, max_h: int, *, aspect: float | None = None
) -> tuple[int, int, bytes] | None:
    """Load a PNG thumbnail and scale it to fit inside (max_w, max_h) as RGBA8888."""
    if not path.is_file():
        return None
    try:
        gdk_pixbuf = _pixbuf_module()
        pixbuf = gdk_pixbuf.Pixbuf.new_from_file(str(path))
    except Exception:
        return None
    if pixbuf is None:
        return None
    src_w, src_h = int(pixbuf.get_width()), int(pixbuf.get_height())
    if src_w <= 0 or src_h <= 0:
        return None
    dst_w, dst_h = fit_size(src_w, src_h, max_w, max_h, aspect)
    scaled = pixbuf.scale_simple(dst_w, dst_h, gdk_pixbuf.InterpType.BILINEAR)
    if scaled is None:
        return None
    if not scaled.get_has_alpha():
        scaled = scaled.add_alpha(False, 0, 0, 0)
    if scaled is None:
        return None
    stride = int(scaled.get_rowstride())
    pixels: bytes = scaled.get_pixels()
    row_bytes = dst_w * 4
    if stride == row_bytes:
        return dst_w, dst_h, pixels[: dst_h * row_bytes]
    packed = bytearray(dst_h * row_bytes)
    for y in range(dst_h):
        packed[y * row_bytes : (y + 1) * row_bytes] = pixels[y * stride : y * stride + row_bytes]
    return dst_w, dst_h, bytes(packed)
