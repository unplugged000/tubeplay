"""Try every offered value of a system's core options in a game.

    python3 tools/core_check.py SYSTEM GAME [--bios FOLDER] [--cores FOLDER]

It needs no TV and no window. Each value runs twice behind coreoptions.so: once
chosen before the start, and once chosen halfway. It checks that

- the core has the value, and the game runs to the end both times;
- an option that waits for the next start changes nothing during the game;
- an option that works at once does not make RetroArch rebuild its video
  driver, which can lose a borrowed TV;
- an option that changes the refresh rate gives the rate that systems.py says.

"same" means that the picture and the sound of this game did not change. The
option can still matter in another scene. The Nintendo 64 core cannot run this
way, because it draws with Vulkan.
"""

import argparse
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from tubeplay.games import core_options  # noqa: E402
from tubeplay.games.cores import Cores  # noqa: E402
from tubeplay.games.option_lists import Option  # noqa: E402
from tubeplay.games.systems import BY_FOLDER, System  # noqa: E402

GET_CAN_DUPE, GET_SYSTEM_DIRECTORY, SET_PIXEL_FORMAT, GET_VARIABLE = 3, 9, 10, 15
GET_VARIABLE_UPDATE, GET_LOG_INTERFACE, GET_SAVE_DIRECTORY = 17, 27, 31
SET_SYSTEM_AV_INFO, SET_CORE_OPTIONS_V2 = 32, 67
START, RIGHT, BUTTONS = 3, 7, (0, 8, 1)  # B, A, Y
WORKERS = 5


class Variable(ctypes.Structure):
    _fields_ = (("key", ctypes.c_char_p), ("value", ctypes.c_char_p))


class Definition(ctypes.Structure):
    _fields_ = (
        ("texts", ctypes.c_char_p * 6),
        ("values", Variable * 128),  # A value and its label.
        ("default", ctypes.c_char_p),
    )


class Announced(ctypes.Structure):
    _fields_ = (("groups", ctypes.c_void_p), ("definitions", ctypes.POINTER(Definition)))


class GameInfo(ctypes.Structure):
    _fields_ = (
        ("path", ctypes.c_char_p),
        ("data", ctypes.c_void_p),
        ("size", ctypes.c_size_t),
        ("meta", ctypes.c_char_p),
    )


class CoreInfo(ctypes.Structure):
    _fields_ = (
        ("texts", ctypes.c_char_p * 3),
        ("needs_path", ctypes.c_bool),
        ("block_extract", ctypes.c_bool),
    )


class AvInfo(ctypes.Structure):
    _fields_ = (
        ("size", ctypes.c_uint * 4),  # Width, height, and the largest of both.
        ("aspect", ctypes.c_float),
        ("rate", ctypes.c_double),
        ("sample_rate", ctypes.c_double),
    )


class Frontend:
    """RetroArch, as far as a core that draws without a GPU needs it."""

    def __init__(self, library: Path, bios: Path, saves: Path, chosen: dict[str, str]) -> None:
        self.chosen, self.changed = chosen, False
        self.folders = {GET_SYSTEM_DIRECTORY: bios, GET_SAVE_DIRECTORY: saves}
        self.offered: dict[bytes, tuple[bytes, list[bytes]]] = {}
        self.pressed: set[int] = set()
        self.sizes: list[tuple[int, int]] = []
        self.rebuilds = 0
        self.pixel = 2
        self.hash = hashlib.sha256()
        self.frame = b""
        self.kept: list[Any] = []
        self.largest: tuple[int, int] | None = None
        function, uint, pointer = ctypes.CFUNCTYPE, ctypes.c_uint, ctypes.c_void_p
        size, short = ctypes.c_size_t, ctypes.c_int16
        self.calls = {
            "environment": function(ctypes.c_bool, uint, pointer)(self.environment),
            "video_refresh": function(None, pointer, uint, uint, size)(self.video),
            "audio_sample": function(None, short, short)(lambda *_: None),
            "audio_sample_batch": function(size, pointer, size)(self.audio),
            "input_poll": function(None)(lambda: None),
            "input_state": function(short, uint, uint, uint, uint)(self.input),
        }
        self.log = function(None, ctypes.c_int, ctypes.c_char_p)(lambda *_: None)
        self.core = ctypes.CDLL(str(library))
        for name, call in self.calls.items():
            getattr(self.core, f"retro_set_{name}")(call)
        self.core.retro_init()

    def environment(self, command: int, data: int) -> bool:
        command &= 0xFFFF
        if command == SET_CORE_OPTIONS_V2:
            self.offered = {}
            for entry in Announced.from_address(data).definitions:
                if not entry.texts[0]:
                    break
                values = [value.key for value in entry.values if value.key]
                self.offered[entry.texts[0]] = (entry.default, values)
        elif command == GET_VARIABLE:
            asked = Variable.from_address(data)
            default, values = self.offered.get(asked.key, (None, []))
            wanted = self.chosen.get(asked.key.decode(), "").encode()
            asked.value = wanted if wanted in values else default
        elif command == GET_VARIABLE_UPDATE:
            ctypes.c_bool.from_address(data).value = self.changed
            self.changed = False
        elif command in self.folders:
            text = ctypes.c_char_p(str(self.folders[command]).encode())
            self.kept.append(text)
            ctypes.c_char_p.from_address(data).value = text.value
        elif command == GET_LOG_INTERFACE:
            ctypes.c_void_p.from_address(data).value = ctypes.cast(self.log, ctypes.c_void_p).value
        elif command == GET_CAN_DUPE:
            ctypes.c_bool.from_address(data).value = True
        elif command == SET_PIXEL_FORMAT:
            self.pixel = 4 if ctypes.c_int.from_address(data).value == 1 else 2
        elif command == SET_SYSTEM_AV_INFO:
            size = AvInfo.from_address(data).size
            self.rebuilds += (size[2], size[3]) != self.largest
            self.largest = size[2], size[3]
        else:
            return False
        return True

    def video(self, data: int | None, width: int, height: int, pitch: int) -> None:
        if data and (not self.sizes or self.sizes[-1] != (width, height)):
            self.sizes.append((width, height))
        if data:
            rows = (data + row * pitch for row in range(height))
            self.frame = b"".join(ctypes.string_at(row, width * self.pixel) for row in rows)
        self.hash.update(self.frame)  # Without data, the last picture is shown again.

    def audio(self, data: int, frames: int) -> int:
        self.hash.update(ctypes.string_at(data, frames * 4))
        return frames

    def input(self, port: int, device: int, _index: int, button: int) -> int:
        return int(port == 0 and device & 0xFF == 1 and button in self.pressed)

    def info(self) -> AvInfo:
        info = AvInfo()
        self.core.retro_get_system_av_info(ctypes.byref(info))
        self.largest = info.size[2], info.size[3]
        return info

    def load(self, path: Path) -> None:
        about = CoreInfo()
        self.core.retro_get_system_info(ctypes.byref(about))
        data = b"" if about.needs_path else path.read_bytes()
        self.kept.append(data)
        text = ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p).value if data else None
        self.core.retro_load_game.restype = ctypes.c_bool
        if not self.core.retro_load_game(
            ctypes.byref(GameInfo(str(path).encode(), text, len(data), None))
        ):
            raise SystemExit("the core refused the game")
        self.core.retro_set_controller_port_device(0, 1)

    def play(self, start: int, end: int) -> str:
        """Run frames with some buttons pressed. Return what came out of them."""
        self.hash = hashlib.sha256()
        for frame in range(start, end):
            self.pressed = {START} if frame % 150 < 6 and frame % 1200 < 700 else {RIGHT}
            if frame % 40 < 5:
                self.pressed.add(BUTTONS[frame // 40 % 3])
            self.core.retro_run()
        return self.hash.hexdigest()


def job(system: System, task: dict[str, Any]) -> None:
    """Run one game once, and print what happened as JSON."""
    folder = Path(task["folder"])
    entries = folder / "offered.txt"
    entries.write_text(core_options.entries(system.options, system.offered))
    os.environ |= {"TUBEPLAY_CORE": task["core"], "TUBEPLAY_CORE_OPTIONS": str(entries)}
    os.chdir(folder)
    chosen, half = dict(task["chosen"]), task["frames"] // 2
    game = Frontend(ROOT / "build/coreoptions.so", Path(task["bios"]), folder, chosen)
    game.load(Path(task["game"]))
    info = game.info()
    before = game.rebuilds
    first = game.play(0, half)
    chosen |= task["later"]
    game.changed = bool(task["later"])
    second = game.play(half, task["frames"])
    result = {
        "rate": info.rate,
        "sizes": game.sizes[-3:],
        "halves": [first, second],
        "rebuilds": game.rebuilds - before,
        "offered": {k.decode(): [v.decode() for v in vs] for k, (_, vs) in game.offered.items()},
    }
    print("\n" + json.dumps(result), flush=True)
    os._exit(0)  # Some cores crash while they are closed.


class Checker:
    def __init__(self, options: argparse.Namespace) -> None:
        self.system = BY_FOLDER[options.system]
        cores = Cores(options.cores) if options.cores else Cores()
        self.common = {
            "core": str(cores.path(self.system.core).resolve()),
            "game": str(options.game.resolve()),
            "bios": str(options.bios.resolve()),
            "frames": options.frames,
        }
        self.base: dict[str, Any] = {}

    def run(self, chosen: Mapping[str, str], later: Mapping[str, str]) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="core-check-") as folder:
            task = self.common | {"folder": folder, "chosen": chosen, "later": later}
            command = [sys.executable, __file__, "--job", self.system.folder, json.dumps(task)]
            try:
                done = subprocess.run(command, capture_output=True, timeout=300, check=False)
            except subprocess.TimeoutExpired:
                return {"failed": "it hangs"}
        last = done.stdout.decode(errors="replace").strip().rpartition("\n")[2]
        if done.returncode or not last.startswith("{"):
            reason = done.stderr.decode(errors="replace").strip().rpartition("\n")[2]
            return {"failed": f"exit {done.returncode} {reason}".strip()}
        result: dict[str, Any] = json.loads(last)
        return result

    def check(self, option: Option, value: str) -> tuple[bool, str]:
        """Try one value. Return whether all is well, and what happened."""
        name = f"{option.label} = {option.values.get(value, value)}"
        start = self.run({option.key: value}, {})
        live = self.run({}, {option.key: value})
        if "failed" in start or "failed" in live:
            return False, f"{name}: {start.get('failed', live.get('failed'))}"
        wrong = []
        if value not in start["offered"].get(option.key, []):
            wrong.append("the core does not have it")
        waited = live["halves"] == self.base["halves"]
        if option.restart and not waited:
            wrong.append("it did not wait for the next start")
        if not option.restart and live["rebuilds"]:
            wrong.append("it makes RetroArch rebuild its video driver")
        rate = option.rates.get(value)
        if rate is not None and abs(rate - start["rate"]) > 0.01:
            wrong.append(f"systems.py says {rate} Hz")
        same = start["halves"] == self.base["halves"]
        size = "/".join(f"{width}x{height}" for width, height in start["sizes"])
        said = [f"{size} at {start['rate']:.3f} Hz", "same" if same else "different"]
        said.append(
            "waits" if option.restart else "at once: " + ("same" if waited else "different")
        )
        return not wrong, f"{name}: {', '.join(said + [f'WRONG: {text}' for text in wrong])}"

    def everything(self) -> bool:
        self.base, again = self.run({}, {}), self.run({}, {})
        if "failed" in self.base:
            print("BAD the game does not run:", self.base["failed"])
            return False
        sizes = "/".join(f"{width}x{height}" for width, height in self.base["sizes"])
        print(f"{self.system.name}, {Path(self.common['game']).name}")
        print(f"    defaults: {sizes} at {self.base['rate']:.3f} Hz")
        if again.get("halves") != self.base["halves"]:
            print("BAD two equal runs differ, so nothing can be compared")
            return False
        values = [
            (option, value)
            for option in self.system.offered
            for value in option.values
            if value != option.default
        ]
        good = True
        with ThreadPoolExecutor(WORKERS) as pool:
            for well, text in pool.map(lambda pair: self.check(*pair), values):
                good &= well
                print("ok " if well else "BAD", text, flush=True)
        return good


def main() -> None:
    if sys.argv[1:2] == ["--job"]:
        job(BY_FOLDER[sys.argv[2]], json.loads(sys.argv[3]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("system")
    parser.add_argument("game", type=Path)
    parser.add_argument("--bios", type=Path, default=Path("/nonexistent"))
    parser.add_argument("--cores", type=Path)
    parser.add_argument("--frames", type=int, default=1800)
    raise SystemExit(0 if Checker(parser.parse_args()).everything() else 1)


if __name__ == "__main__":
    main()
