"""Synchronized CRT vs main-monitor optical lag test for 240 fps video / camera capture.

Runs the `clock` pattern of `tubeplay_test_libretro.so` on the CRT through tubeplay's
real Session (direct DRM lease by default) while displaying the exact same shared
CLOCK_MONOTONIC stopwatch, 0-9 frame grid, and synchronized button-flash bar on the
main PC monitor.

Record both screens side by side at 240 fps (or with a fast-shutter photo):
  - Pause on the video frame where the CRT's top scanline flips to a new timestamp
    T_crt and read T_mon on the monitor:
        T_crt > T_mon  ->  CRT is AHEAD by (T_crt - T_mon) ms
        T_crt < T_mon  ->  CRT is BEHIND by (T_mon - T_crt) ms
  - On each white HIT ## flash, count 240 fps frames (4.17 ms each) between the
    two screens for a direct input-to-photon race.

Usage:
    PYTHONPATH=. /usr/bin/python3 -u tools/optical_lag.py [OPTIONS]

Examples:
    tools/optical_lag.py --fullscreen
    tools/optical_lag.py --desktop
    tools/optical_lag.py --pulse-ms 0
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import json
import os
import random
import shutil
import signal
import statistics
import struct
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from ctypes import POINTER, c_bool, c_char_p, c_int, c_void_p
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_BUTTON = 0x130  # BTN_SOUTH
_VIRTUAL_NAME = "tubeplay optical lag"
_VIRTUAL_IDS = (6, 0x1209, 0x7471, 1)
_SET_EVBIT, _SET_KEYBIT, _SET_ABSBIT = 0x40045564, 0x40045565, 0x40045567
_DEV_SETUP, _ABS_SETUP, _CREATE, _DESTROY = 0x405C5503, 0x401C5504, 0x5501, 0x5502
_EV_KEY, _EV_ABS = 1, 3
_EV_STRUCT = struct.Struct("@llHHi")
_KEY_ESCAPE = 27
_KEY_Q = ord("q")

# Identical 5x7 bitmap font to native/libretro/testcore.c.
_FONT: dict[str, tuple[int, ...]] = {
    "0": (0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E),
    "1": (0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "2": (0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F),
    "3": (0x1F, 0x02, 0x04, 0x06, 0x01, 0x11, 0x0E),
    "4": (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02),
    "5": (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    "6": (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E),
    "7": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    "8": (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E),
    "9": (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
    ".": (0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C),
    ":": (0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00),
    "A": (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "C": (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E),
    "F": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    "H": (0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "I": (0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "M": (0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11),
    "N": (0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11),
    "O": (0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "P": (0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10),
    "R": (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    "T": (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "W": (0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11),
    "Z": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F),
}

# Precomputed horizontal pixel runs per glyph: (col_start, row, width).
_GLYPH_RUNS: dict[str, tuple[tuple[int, int, int], ...]] = {}
for _ch, _rows in _FONT.items():
    _runs: list[tuple[int, int, int]] = []
    for _r, _mask in enumerate(_rows):
        _c = 0
        while _c < 5:
            if _mask & (1 << (4 - _c)):
                _start = _c
                while _c < 5 and (_mask & (1 << (4 - _c))):
                    _c += 1
                _runs.append((_start, _r, _c - _start))
            else:
                _c += 1
    _GLYPH_RUNS[_ch] = tuple(_runs)


class _VirtualButton:
    """A minimal uinput gamepad that sends synchronized pulses to both screens."""

    def __init__(self) -> None:
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        for kind in (_EV_KEY, _EV_ABS):
            fcntl.ioctl(self.fd, _SET_EVBIT, kind)
        for key in range(0x130, 0x13F):
            fcntl.ioctl(self.fd, _SET_KEYBIT, key)
        for axis in (0, 1):
            fcntl.ioctl(self.fd, _SET_ABSBIT, axis)
            setup = struct.pack("@H2x6i", axis, 0, -32768, 32767, 0, 0, 0)
            fcntl.ioctl(self.fd, _ABS_SETUP, setup)
        fcntl.ioctl(
            self.fd, _DEV_SETUP, struct.pack("@4H80sI", *_VIRTUAL_IDS, _VIRTUAL_NAME.encode(), 0)
        )
        fcntl.ioctl(self.fd, _CREATE)
        time.sleep(0.5)

    def set(self, value: int) -> int:
        report = _EV_STRUCT.pack(0, 0, _EV_KEY, _BUTTON, value)
        now = time.monotonic_ns()
        os.write(self.fd, report + _EV_STRUCT.pack(0, 0, 0, 0, 0))
        return now

    def close(self) -> None:
        with contextlib.suppress(OSError):
            fcntl.ioctl(self.fd, _DESTROY)
        with contextlib.suppress(OSError):
            os.close(self.fd)


class _EvdevWatcher:
    """Non-blocking reader of gamepad button events for the SDL monitor window."""

    def __init__(self, device_paths: Sequence[str]) -> None:
        self.fds: list[int] = []
        self.down: set[tuple[int, int]] = set()
        for path in device_paths:
            with contextlib.suppress(OSError):
                self.fds.append(os.open(path, os.O_RDONLY | os.O_NONBLOCK))

    def poll(self) -> bool:
        """Drain all queued evdev events and return whether any gamepad button is held."""
        for fd in list(self.fds):
            while True:
                try:
                    data = os.read(fd, _EV_STRUCT.size * 64)
                except BlockingIOError:
                    break
                except OSError:
                    self.fds.remove(fd)
                    with contextlib.suppress(OSError):
                        os.close(fd)
                    break
                if not data:
                    break
                for _, _, kind, code, value in _EV_STRUCT.iter_unpack(data):
                    if kind == _EV_KEY and 0x120 <= code <= 0x15F:
                        if value:
                            self.down.add((fd, code))
                        else:
                            self.down.discard((fd, code))
        return bool(self.down)

    def close(self) -> None:
        for fd in self.fds:
            with contextlib.suppress(OSError):
                os.close(fd)
        self.fds.clear()


@dataclass(frozen=True)
class PulseEvent:
    index: int
    press_ns: int


class _Pulser:
    """Fires periodic virtual-button flashes at varied phases of the 60 Hz frame."""

    def __init__(self, button: _VirtualButton, interval_ms: int, hold_ms: int = 120) -> None:
        self.button = button
        self.interval_s = interval_ms / 1000.0
        self.hold_s = hold_ms / 1000.0
        self.stop_event = threading.Event()
        self.events: list[PulseEvent] = []
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self._thread.join(timeout=1.0)
        with contextlib.suppress(OSError):
            self.button.set(0)

    def _run(self) -> None:
        rng = random.Random(7)  # noqa: S311 - spreads pulses across the 16.7 ms refresh
        if self.stop_event.wait(1.5):
            return
        index = 0
        while not self.stop_event.is_set():
            index += 1
            press_ns = self.button.set(1)
            self.events.append(PulseEvent(index, press_ns))
            if self.stop_event.wait(self.hold_s):
                self.button.set(0)
                return
            self.button.set(0)
            jitter = (rng.random() - 0.5) * 0.04
            gap = max(0.08, self.interval_s - self.hold_s + jitter)
            if self.stop_event.wait(gap):
                return


def _fmt_clock(ns: int, epoch_ns: int) -> str:
    elapsed_ms = max(0, (ns - epoch_ns) // 1_000_000)
    return f"{(elapsed_ms // 1000) % 100:02d}.{elapsed_ms % 1000:03d}"


def _setup_isolated_env(
    work: Path,
    source_home: Path,
    *,
    direct: bool,
    real_refresh: bool,
    dry: bool,
) -> Path:
    """Create isolated XDG dirs copying only the player's TV settings."""
    src_cfg = source_home / ".config" / "tubeplay"
    cfg_root = work / "config"
    data_root = work / "data"
    state_root = work / "state"
    lib_root = work / "library"
    for folder in (
        cfg_root / "tubeplay",
        data_root / "tubeplay",
        state_root / "tubeplay",
        lib_root / "roms",
        lib_root / "bios",
    ):
        folder.mkdir(parents=True, exist_ok=True)

    os.environ["XDG_CONFIG_HOME"] = str(cfg_root)
    os.environ["XDG_DATA_HOME"] = str(data_root)
    os.environ["XDG_STATE_HOME"] = str(state_root)

    raw_settings: dict[str, Any] = {}
    if (src_cfg / "settings.json").is_file():
        raw_settings = json.loads((src_cfg / "settings.json").read_text())
    raw_settings["library"] = str(lib_root)
    raw_settings["direct"] = direct
    raw_settings["real_refresh"] = real_refresh
    if dry:
        raw_settings["audio"] = "pc"
    (cfg_root / "tubeplay" / "settings.json").write_text(json.dumps(raw_settings, indent=2) + "\n")
    return state_root


def _check_real_tv_lock(source_home: Path) -> int:
    """Lock the player's real tv.lock so we never touch the TV while they are playing."""
    lock_path = source_home / ".local" / "state" / "tubeplay" / "tv.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SystemExit(
            f"another tubeplay session holds {lock_path}; stop it before running optical_lag.py"
        ) from None
    return fd


def _live_log_root(work: Path) -> Path:
    """Keep per-frame logs in tmpfs so disk flushes do not perturb frame pacing."""
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and Path(runtime).is_dir():
        try:
            return Path(tempfile.mkdtemp(prefix="tubeplay-optical-", dir=runtime))
        except OSError:
            pass
    logs = work / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs


def _append_text_rects(
    out: list[tuple[float, float, float, float]],
    x: float,
    y: float,
    scale: float,
    text: str,
) -> None:
    for i, ch in enumerate(text):
        runs = _GLYPH_RUNS.get(ch)
        if not runs:
            continue
        gx = x + i * 6.0 * scale
        for col, row, run_w in runs:
            out.append((gx + col * scale, y + row * scale, run_w * scale, scale))


def _append_outline_rects(
    out: list[tuple[float, float, float, float]],
    x: float,
    y: float,
    w: float,
    h: float,
    thick: float,
) -> None:
    out.append((x, y, w, thick))
    out.append((x, y + h - thick, w, thick))
    out.append((x, y, thick, h))
    out.append((x + w - thick, y, thick, h))


def _run_sdl_monitor(
    *,
    epoch_ns: int,
    watcher: _EvdevWatcher,
    fullscreen: bool,
    vsync: bool,
    seconds: float,
    stop_flag: threading.Event,
    crt_alive: Any,
    prefer_vulkan: bool,
) -> tuple[list[tuple[int, int, int]], float, int, str]:
    """Run the high-refresh SDL3 clock + flash window on the main PC monitor."""
    from tubeplay.base import sdl

    lib = sdl.load()
    lib.SDL_RenderFillRects.restype = c_bool
    lib.SDL_RenderFillRects.argtypes = [c_void_p, POINTER(sdl.FRect), c_int]
    lib.SDL_GetRendererName.restype = c_char_p
    lib.SDL_GetRendererName.argtypes = [c_void_p]

    sdl.check(lib, lib.SDL_Init(sdl.INIT_VIDEO))
    window: int | None = None
    renderer: int | None = None
    renderer_name = ""
    mon_edges: list[tuple[int, int, int]] = []
    frame = 0
    presses = 0
    held = False
    t_first_ns = 0
    t_last_ns = 0
    fps = 0.0
    fps_window_start = time.monotonic_ns()
    fps_window_frames = 0

    try:
        # Place on the tallest display (the main PC monitor, never the 240-line CRT).
        places = []
        for display_id in sdl.display_ids(lib):
            place = sdl.Rect()
            if lib.SDL_GetDisplayBounds(display_id, ctypes.byref(place)):
                places.append(place)
        main = max(places, key=lambda r: int(r.h), default=None)

        props = lib.SDL_CreateProperties()
        lib.SDL_SetStringProperty(props, b"SDL.window.create.title", b"tubeplay optical lag (MON)")
        lib.SDL_SetBooleanProperty(props, b"SDL.window.create.resizable", True)
        if fullscreen:
            lib.SDL_SetBooleanProperty(props, b"SDL.window.create.fullscreen", True)
            if main is not None:
                lib.SDL_SetNumberProperty(props, b"SDL.window.create.x", int(main.x))
                lib.SDL_SetNumberProperty(props, b"SDL.window.create.y", int(main.y))
                lib.SDL_SetNumberProperty(props, b"SDL.window.create.width", int(main.w))
                lib.SDL_SetNumberProperty(props, b"SDL.window.create.height", int(main.h))
        else:
            w, h = 1280, 960
            lib.SDL_SetNumberProperty(props, b"SDL.window.create.width", w)
            lib.SDL_SetNumberProperty(props, b"SDL.window.create.height", h)
            if main is not None:
                lib.SDL_SetNumberProperty(
                    props, b"SDL.window.create.x", int(main.x + max(0, (main.w - w) // 2))
                )
                lib.SDL_SetNumberProperty(
                    props, b"SDL.window.create.y", int(main.y + max(0, (main.h - h) // 2))
                )

        window = lib.SDL_CreateWindowWithProperties(props)
        sdl.check(lib, window)
        if prefer_vulkan:
            renderer = lib.SDL_CreateRenderer(window, b"vulkan")
        if not renderer:
            renderer = lib.SDL_CreateRenderer(window, None)
        sdl.check(lib, renderer)
        raw_name = lib.SDL_GetRendererName(renderer)
        renderer_name = raw_name.decode(errors="replace") if raw_name else "unknown"
        lib.SDL_SetRenderVSync(renderer, 1 if vsync else 0)
        if fullscreen:
            lib.SDL_HideCursor()
        lib.SDL_DisableScreenSaver()

        event = sdl.Event()
        win_w, win_h = c_int(), c_int()
        deadline = time.monotonic() + seconds if seconds > 0 else 0.0

        def draw_batch(
            rects: list[tuple[float, float, float, float]],
            rgba: tuple[int, int, int, int],
            scale: float,
            ox: float,
            oy: float,
        ) -> None:
            if not rects:
                return
            array_type = sdl.FRect * len(rects)
            buf = array_type(
                *(
                    sdl.FRect(ox + rx * scale, oy + ry * scale, rw * scale, rh * scale)
                    for rx, ry, rw, rh in rects
                )
            )
            lib.SDL_SetRenderDrawColor(renderer, *rgba)
            lib.SDL_RenderFillRects(renderer, buf, len(rects))

        while not stop_flag.is_set() and crt_alive():
            if deadline and time.monotonic() >= deadline:
                break
            while lib.SDL_PollEvent(ctypes.byref(event)):
                if event.type == sdl.QUIT or (
                    event.type == sdl.KEY_DOWN_EVENT and event.key.key in (_KEY_ESCAPE, _KEY_Q)
                ):
                    stop_flag.set()
            if stop_flag.is_set():
                break

            now_held = watcher.poll()
            now_ns = time.monotonic_ns()
            if not t_first_ns:
                t_first_ns = now_ns
            t_last_ns = now_ns

            if now_held != held:
                if now_held:
                    presses += 1
                held = now_held
                mon_edges.append((frame, int(held), now_ns))

            fps_window_frames += 1
            if now_ns - fps_window_start >= 500_000_000:
                fps = fps_window_frames * 1e9 / (now_ns - fps_window_start)
                fps_window_start = now_ns
                fps_window_frames = 0

            lib.SDL_GetWindowSizeInPixels(window, ctypes.byref(win_w), ctypes.byref(win_h))
            scale = min(max(1, win_w.value) / 320.0, max(1, win_h.value) / 240.0)
            ox = (win_w.value - 320.0 * scale) / 2.0
            oy = (win_h.value - 240.0 * scale) / 2.0

            yellow: list[tuple[float, float, float, float]] = []
            white: list[tuple[float, float, float, float]] = []
            cyan: list[tuple[float, float, float, float]] = []
            light_grey: list[tuple[float, float, float, float]] = []
            dim_grey: list[tuple[float, float, float, float]] = []
            black: list[tuple[float, float, float, float]] = []

            bar_x = 160.0 if (frame & 1) else 16.0
            yellow.append((bar_x, 18.0, 144.0, 2.0))
            yellow.append((bar_x, 220.0, 144.0, 2.0))

            _append_text_rects(white, 55.0, 24.0, 6.0, _fmt_clock(now_ns, epoch_ns))

            active = frame % 10
            for i in range(10):
                bx = 22.0 + i * 28.0
                if i == active:
                    cyan.append((bx, 74.0, 24.0, 30.0))
                    _append_text_rects(black, bx + 5.0, 79.0, 3.0, str(i))
                else:
                    _append_outline_rects(dim_grey, bx, 74.0, 24.0, 30.0, 1.0)
                    _append_text_rects(dim_grey, bx + 5.0, 79.0, 3.0, str(i))

            hz_tag = f"{fps:3.0f}HZ" if fps >= 1.0 else "MON  "
            info = f"{hz_tag} F:{frame % 10000:04d} P:{presses % 100:02d}"
            _append_text_rects(light_grey, 59.0, 112.0, 2.0, info)

            if held:
                white.append((22.0, 134.0, 276.0, 80.0))
                _append_text_rects(black, 72.0, 156.0, 5.0, f"HIT {presses % 100:02d}")
            else:
                _append_outline_rects(dim_grey, 22.0, 134.0, 276.0, 80.0, 2.0)
                _append_text_rects(dim_grey, 78.0, 160.0, 4.0, f"WAIT {presses % 100:02d}")

            lib.SDL_SetRenderDrawColor(renderer, 0, 0, 0, 255)
            lib.SDL_RenderClear(renderer)
            draw_batch(yellow, (255, 255, 0, 255), scale, ox, oy)
            draw_batch(dim_grey, (96, 96, 96, 255), scale, ox, oy)
            draw_batch(light_grey, (204, 204, 204, 255), scale, ox, oy)
            draw_batch(cyan, (0, 255, 255, 255), scale, ox, oy)
            draw_batch(white, (255, 255, 255, 255), scale, ox, oy)
            draw_batch(black, (0, 0, 0, 255), scale, ox, oy)
            lib.SDL_RenderPresent(renderer)
            frame += 1
    finally:
        if renderer:
            lib.SDL_DestroyRenderer(renderer)
        if window:
            lib.SDL_DestroyWindow(window)
        lib.SDL_Quit()

    avg_fps = (
        (frame - 1) * 1e9 / (t_last_ns - t_first_ns)
        if frame > 1 and t_last_ns > t_first_ns
        else 0.0
    )
    return mon_edges, avg_fps, frame, renderer_name


def _read_int_rows(path: Path) -> list[list[int]]:
    if not path.is_file():
        return []
    rows: list[list[int]] = []
    for line in path.read_text(errors="replace").splitlines():
        parts = line.split()
        if parts and all(part.lstrip("-").isdigit() for part in parts):
            rows.append([int(part) for part in parts])
    return rows


def _summarise_run(
    *,
    epoch_ns: int,
    pulses: list[PulseEvent],
    crt_core_log: Path,
    crt_present_log: Path,
    crt_pace_log: Path,
    mon_edges: list[tuple[int, int, int]],
    mon_renderer: str,
    mon_fps: float,
    mon_frames: int,
) -> None:
    crt_core = _read_int_rows(crt_core_log)
    crt_present = _read_int_rows(crt_present_log)
    pace_rows = _read_int_rows(crt_pace_log)

    print("\n=== Optical Lag Capture Summary ===", flush=True)
    print(
        f"  monitor (SDL3/{mon_renderer}): {mon_fps:.2f} fps ({mon_frames} frames)",
        flush=True,
    )

    # Map shown_ns -> late reason from pace.log so each pulse can be tagged.
    late_by_shown: dict[int, str] = {}
    if len(pace_rows) >= 2:
        total_gaps = len(pace_rows) - 1
        late = budget = margin = clock_slip = 0
        for prev, cur in pairwise(pace_rows):
            if len(prev) < 15 or len(cur) < 15:
                continue
            gap = cur[6] - prev[6]
            period = cur[7] or 1
            if gap > 1.5 * period:
                late += 1
                if cur[10]:
                    clock_slip += 1
                    late_by_shown[cur[6]] = "LATE:clock"
                elif cur[2] > period:
                    budget += 1
                    late_by_shown[cur[6]] = "LATE:budget"
                else:
                    margin += 1
                    late_by_shown[cur[6]] = "LATE:margin"
        span_s = (pace_rows[-1][6] - pace_rows[0][6]) / 1e9
        crt_fps = total_gaps / span_s if span_s > 0 else 0.0
        last = pace_rows[-1]
        print(
            f"  crt pace: {crt_fps:.3f} fps ({len(pace_rows)} frames)  "
            f"late={late} ({100.0 * late / total_gaps:.2f}%) "
            f"[budget={budget} margin={margin} clock={clock_slip}]  "
            f"tv_clock: steady={bool(last[8])} lead={last[11] / 1e6:.1f}ms "
            f"extra={last[12] / 1e6:.2f}ms faults={last[13]} moved={last[14]}",
            flush=True,
        )

    crt_shown_by_frame = {row[0]: row[2] for row in crt_present if len(row) == 5 and row[2]}
    crt_presses = [(row[2], row[0]) for row in crt_core if len(row) >= 3 and row[1] == 1]
    mon_presses = [(at, fr) for fr, state, at in mon_edges if state == 1]

    if pulses:
        sw_lags: list[float] = []
        print("\n  Pulse cross-reference (same SS.mmm clock as on screen):", flush=True)
        print(
            "  pulse   press     crt_core  crt_shown  sw_lag   mon_read  crt_frame  pace",
            flush=True,
        )
        for i, pulse in enumerate(pulses):
            end = pulses[i + 1].press_ns if i + 1 < len(pulses) else pulse.press_ns + 500_000_000
            crt_match = next(
                ((at, fr) for at, fr in crt_presses if pulse.press_ns <= at < end), None
            )
            mon_match = next(
                ((at, fr) for at, fr in mon_presses if pulse.press_ns <= at < end), None
            )
            if crt_match is not None:
                c_at, c_fr = crt_match
                shown = crt_shown_by_frame.get(c_fr, 0)
                lag_s = f"{(shown - pulse.press_ns) / 1e6:5.1f}ms" if shown else "   n/a "
                if shown:
                    sw_lags.append((shown - pulse.press_ns) / 1e6)
                c_core_s = _fmt_clock(c_at, epoch_ns)
                c_shown_s = _fmt_clock(shown, epoch_ns) if shown else "  n/a "
                c_fr_s = f"{c_fr % 10000:04d}"
                pace_tag = late_by_shown.get(shown, "ok") if shown else "?"
            else:
                c_core_s = c_shown_s = "  n/a "
                lag_s = "   n/a "
                c_fr_s = " n/a"
                pace_tag = "missed"
            m_read_s = _fmt_clock(mon_match[0], epoch_ns) if mon_match is not None else "  n/a "
            print(
                f"  P:{pulse.index % 100:02d}    {_fmt_clock(pulse.press_ns, epoch_ns)}    "
                f"{c_core_s}    {c_shown_s}     {lag_s}  {m_read_s}    {c_fr_s}       {pace_tag}",
                flush=True,
            )
        if sw_lags:
            s_lags = sorted(sw_lags)
            p95 = s_lags[min(len(s_lags) - 1, int(len(s_lags) * 0.95))]
            print(
                f"\n  CRT software lag (button -> tvlease shown): "
                f"median {statistics.median(sw_lags):.1f} ms, "
                f"min {s_lags[0]:.1f} ms, p95 {p95:.1f} ms, max {s_lags[-1]:.1f} ms "
                f"({len(sw_lags)}/{len(pulses)} matched)",
                flush=True,
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Synchronized CRT vs main-monitor optical lag test for 240 fps video capture."
    )
    parser.add_argument(
        "--source-home",
        type=Path,
        default=Path.home(),
        help="Home directory containing .config/tubeplay/settings.json (default: $HOME)",
    )
    parser.add_argument(
        "--fullscreen", action="store_true", help="Open main monitor window fullscreen"
    )
    parser.add_argument(
        "--pulse-ms",
        type=int,
        default=700,
        help="Automatic virtual gamepad flash interval in ms; 0 = manual real gamepad only (700)",
    )
    parser.add_argument(
        "--desktop", action="store_true", help="Run CRT through GNOME instead of lease"
    )
    parser.add_argument(
        "--driver-reports", action="store_true", help="Disable tvlease real_refresh clock model"
    )
    parser.add_argument(
        "--run-ahead", action="store_true", help="Enable 1 preemptive frame on RetroArch"
    )
    parser.add_argument(
        "--no-vsync", action="store_true", help="Disable VSync on SDL monitor window"
    )
    parser.add_argument(
        "--seconds",
        type=float,
        default=0.0,
        help="Auto-stop after N seconds; 0 = run until Esc/Q/window close/Ctrl+C (0)",
    )
    parser.add_argument(
        "--dry", action="store_true", help="Software clock only (never touches real TV)"
    )
    parser.add_argument("--keep", action="store_true", help="Keep temp directory with raw logs")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="tubeplay-optical-"))
    live_logs = _live_log_root(work)
    tv_lock_fd: int | None = None
    virtual_pad: _VirtualButton | None = None
    pulser: _Pulser | None = None
    watcher: _EvdevWatcher | None = None
    stop_flag = threading.Event()

    def request_stop(*_: object) -> None:
        stop_flag.set()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, request_stop)

    try:
        _setup_isolated_env(
            work,
            args.source_home.expanduser(),
            direct=not args.desktop,
            real_refresh=not args.driver_reports,
            dry=args.dry,
        )
        if args.dry:
            os.environ["TUBEPLAY_SIMULATED"] = "1"
            os.environ["TUBEPLAY_TEST_LEASE"] = "1"
        else:
            tv_lock_fd = _check_real_tv_lock(args.source_home.expanduser())

        # Import tubeplay after isolated XDG_* paths are set.
        from tubeplay.base import paths
        from tubeplay.crt.connectors import configured_driver, vulkan_driver_select
        from tubeplay.crt.picture import Picture, place_area
        from tubeplay.input import controllers, evdev
        from tubeplay.play.retroarch import Launch
        from tubeplay.play.session import Session, SessionError

        gpu_env: dict[str, str] = {}
        if not args.dry:
            gpu_env.update(vulkan_driver_select())
            if configured_driver() == "nvidia":
                gpu_env["__NV_PRIME_RENDER_OFFLOAD"] = "1"
                gpu_env["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"

        core_path = paths.NATIVE / "tubeplay_test_libretro.so"
        if not core_path.is_file():
            raise SystemExit(f"missing {core_path}; run `make` first")

        if args.pulse_ms > 0:
            try:
                virtual_pad = _VirtualButton()
            except OSError as error:
                raise SystemExit(
                    f"cannot open /dev/uinput ({error}); rerun with --pulse-ms 0 for a real gamepad"
                ) from None

        devices = evdev.controllers()
        autoconfig = work / "autoconfig"
        profiles = [(d, controllers.standard_layout(d)) for d in devices]
        controllers.write_profiles(autoconfig, profiles)

        epoch_ns = time.monotonic_ns()
        crt_core_log = live_logs / "crt_core.log"
        crt_present_log = live_logs / "crt_present.log"
        crt_pace_log = live_logs / "crt_pace.log"

        session = Session()
        session.start(need_games=False)
        mon_edges: list[tuple[int, int, int]] = []
        mon_fps = 0.0
        mon_frames = 0
        mon_renderer = ""
        try:
            mode = session.menu_mode
            if mode is None:
                raise SessionError("the session has not started")

            env_keys = (
                "TUBEPLAY_TEST",
                "TUBEPLAY_CLOCK_EPOCH",
                "TUBEPLAY_CLOCK_LABEL",
                "TUBEPLAY_TEST_LOG",
                "TUBEPLAY_PRESENT_LOG",
                "TUBEPLAY_PACE_LOG",
            )
            os.environ["TUBEPLAY_TEST"] = f"320x240@{mode.refresh:.6f}:clock"
            os.environ["TUBEPLAY_CLOCK_EPOCH"] = str(epoch_ns)
            os.environ["TUBEPLAY_CLOCK_LABEL"] = "CRT"
            os.environ["TUBEPLAY_TEST_LOG"] = str(crt_core_log)
            os.environ["TUBEPLAY_PRESENT_LOG"] = str(crt_present_log)
            os.environ["TUBEPLAY_PACE_LOG"] = str(crt_pace_log)
            try:
                crt_folder = work / "crt"
                crt_folder.mkdir(parents=True, exist_ok=True)
                shutil.copytree(autoconfig, crt_folder / "autoconfig", dirs_exist_ok=True)
                launch = Launch(
                    core=core_path,
                    content=None,
                    mode=mode,
                    area=place_area(session.settings.area, mode.width, mode.lines),
                    picture=Picture(),
                    monitor=0,
                    saves=crt_folder / "saves",
                    states=crt_folder / "states",
                    bios=crt_folder,
                    audio_device=session.audio.sink,
                    run_ahead=args.run_ahead,
                )
                session.run(launch, crt_folder, stop_flag.is_set, direct=not args.desktop)
                if not args.desktop and session.slow:
                    raise SessionError(session.slow)
                game = session.game
                if game is None:
                    raise SessionError("the test core did not start on the CRT")
            finally:
                for key in env_keys:
                    os.environ.pop(key, None)

            where = "desktop" if args.desktop else ("dry-clock" if args.dry else "direct-lease")
            print(
                f"CRT running ({where}, {mode.width}x{mode.lines}@{mode.refresh:.3f} Hz). "
                "Press Esc/Q in monitor window or Ctrl+C to finish.",
                flush=True,
            )

            try:
                if virtual_pad is not None and args.pulse_ms > 0:
                    pulser = _Pulser(virtual_pad, args.pulse_ms)
                    pulser.start()

                for key, val in gpu_env.items():
                    os.environ.setdefault(key, val)
                watcher = _EvdevWatcher([d.path for d in devices])
                mon_edges, mon_fps, mon_frames, mon_renderer = _run_sdl_monitor(
                    epoch_ns=epoch_ns,
                    watcher=watcher,
                    fullscreen=args.fullscreen,
                    vsync=not args.no_vsync,
                    seconds=args.seconds,
                    stop_flag=stop_flag,
                    crt_alive=lambda: game.process.poll() is None,
                    prefer_vulkan=not args.dry,
                )
            finally:
                if pulser is not None:
                    pulser.stop()
                if watcher is not None:
                    watcher.close()
                game.stop()
                session.game = None
        finally:
            session.stop()

        _summarise_run(
            epoch_ns=epoch_ns,
            pulses=pulser.events if pulser is not None else [],
            crt_core_log=crt_core_log,
            crt_present_log=crt_present_log,
            crt_pace_log=crt_pace_log,
            mon_edges=mon_edges,
            mon_renderer=mon_renderer,
            mon_fps=mon_fps,
            mon_frames=mon_frames,
        )
        if args.keep:
            print(f"\nKept logs in: {live_logs} (work: {work})", flush=True)
        return 0
    finally:
        if virtual_pad is not None:
            virtual_pad.close()
        if tv_lock_fd is not None:
            os.close(tv_lock_fd)
        if not args.keep:
            shutil.rmtree(live_logs, ignore_errors=True)
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
