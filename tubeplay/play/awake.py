"""Keep the NVIDIA card's clocks up during a session.

A small game leaves the card almost idle, so its driver slows it down. The PC's
4K desktop shares the card, and then one redraw of it can hold up a game's frame
for 5 ms. A CUDA context keeps the clocks up, but only for some 15 seconds unless it
has something to do. So it clears 4 KB of the card's memory every second, which
takes less than a millisecond. It costs 2 to 4 watts and needs no administrator
rights.

Measured on 22 December 2026 with real games, four runs of 24 seconds each and without
the TV. native/display/tvlease.c waits for the slowest of the last 128 frames. That time fell
from 5.5-7.9 to 2.4-3.9 ms in Super Nintendo games, and from 8.2-10.9 to 5.9-9.6 ms in
three demanding Nintendo 64 games. The share of late frames stayed the same.
"""

import contextlib
import ctypes
import ctypes.util
import select
import subprocess
import sys

from tubeplay.base import paths

SECONDS = 1.0
STOP_SECONDS = 2.0
SIZE = 4096


def _cuda_library() -> str | None:
    return ctypes.util.find_library("cuda")


def main() -> int:
    """Hold a context until the program that started this closes our input."""
    library = _cuda_library()
    if not library:
        return 0
    cuda = ctypes.CDLL(library)
    cuda.cuInit.argtypes, cuda.cuInit.restype = [ctypes.c_uint], ctypes.c_int
    cuda.cuDeviceGet.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_int]
    cuda.cuDeviceGet.restype = ctypes.c_int
    cuda.cuCtxCreate_v2.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint, ctypes.c_int]
    cuda.cuCtxCreate_v2.restype = ctypes.c_int
    cuda.cuMemAlloc_v2.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_size_t]
    cuda.cuMemAlloc_v2.restype = ctypes.c_int
    cuda.cuMemsetD8_v2.argtypes = [ctypes.c_uint64, ctypes.c_ubyte, ctypes.c_size_t]
    cuda.cuMemsetD8_v2.restype = ctypes.c_int

    device, context, memory = ctypes.c_int(), ctypes.c_void_p(), ctypes.c_uint64()
    failed = (
        cuda.cuInit(0)
        or cuda.cuDeviceGet(ctypes.byref(device), 0)
        or cuda.cuCtxCreate_v2(ctypes.byref(context), 0, device)
        or cuda.cuMemAlloc_v2(ctypes.byref(memory), SIZE)
    )
    # Nobody writes to our input, so it becomes readable only when it is closed.
    while not failed and not select.select([sys.stdin], [], [], SECONDS)[0]:
        failed = cuda.cuMemsetD8_v2(memory, 0, SIZE)
    if failed:
        print(f"The graphics card may slow down during games: error {failed}", file=sys.stderr)
        return 1
    return 0


class Awake:
    """A process of its own holds the context, so that it cannot harm a game."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        if self.process is not None or not _cuda_library():
            return
        with contextlib.suppress(OSError):  # Games run without it as well.
            self.process = subprocess.Popen(
                [sys.executable, "-m", "tubeplay", "awake"],
                cwd=paths.PROJECT,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
            )

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        if process.stdin is not None:
            with contextlib.suppress(OSError):
                process.stdin.close()
        with contextlib.suppress(OSError):
            try:
                process.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(STOP_SECONDS)
