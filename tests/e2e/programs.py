#!/usr/bin/python3 -I
"""Stands in for the programs that tubeplay starts: sudo, pw-dump, wpctl, retroarch...

It is found under their names. Each asks desktop.py what to answer. As
RetroArch, it reports what it was started with, obeys commands on standard input, and does
what the native parts inside RetroArch do for the in-game menu.
"""

import json
import mmap
import os
import select
import signal
import socket
import struct
import sys
import time
import types
from pathlib import Path
from typing import Any

WORLD = os.environ["E2E_WORLD"]
# Every state is written at this time, so that pictures of the slots do not change.
STATE_TIME = 1_750_000_000
CAPTURE = 64 + 320 * 240 * 4


def connect() -> Any:
    connection = socket.socket(socket.AF_UNIX)
    connection.connect(WORLD)
    return connection.makefile("rwb")


def config(path: str | Path) -> dict[str, str]:
    found = {}
    for line in Path(path).read_text().splitlines():
        key, _, value = line.partition(" = ")
        found[key] = value.strip('"')
    return found


def files(folder: Path) -> dict[str, str]:
    """Return the small text files of a folder."""
    found = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file() and path.suffix in (".cfg", ".slangp", ".txt", ".rmp", ".opt"):
            found[str(path.relative_to(folder))] = path.read_text(errors="replace")
    return found


# How tubeplay reaches its own native parts. What the game gets by that is in `choices`.
OWN = ("TUBEPLAY_LIVE_CHOICES", "TUBEPLAY_CHOICES", "TUBEPLAY_HOLD_FD", "TUBEPLAY_LEASE_DRY")


def choices(environment: dict[str, str]) -> dict[str, str]:
    """Return the value that each offered core option has now, as coreoptions.c finds it."""
    offers: list[tuple[str, str, list[str]]] = []
    found: dict[str, str] = {}
    listed = Path(environment.get("TUBEPLAY_CORE_OPTIONS", "/nonexistent"))
    for line in listed.read_text().splitlines() if listed.exists() else ():
        kind, key, *rest = line.split("\t")
        if kind == "offer" and "*" not in key:
            offers.append((key, rest[0], []))
        elif kind == "value" and offers:
            offers[-1][2].append(key)
    live = Path(environment.get("TUBEPLAY_LIVE_CHOICES", "/nonexistent"))
    if live.exists():
        found = dict(line.split("\t") for line in live.read_text().splitlines())
    return {
        key: found[key] if found.get(key) in values else standard
        for key, standard, values in offers
    }


class Overlay:
    """What tvoverlay.so and coreoptions.so do with the shared memory."""

    def __init__(self, path: str) -> None:
        with Path(path).open("r+b") as file:
            self.memory = mmap.mmap(file.fileno(), 0)
        self.capture, self.options = self.word(28), self.word(56)
        self.pictures = 0

    def word(self, at: int, value: int | None = None) -> int:
        if value is not None:
            struct.pack_into("<I", self.memory, at, value)
        return int(struct.unpack_from("<I", self.memory, at)[0])

    def news(self) -> list[list[Any]]:
        found = []
        if self.word(28) != self.capture:
            self.capture = self.word(28)
            # A picture with a slope, so that a wrong crop or scale shows. And each time
            # another one, so that an old one shows, too.
            pixels = bytearray()
            for y in range(120):
                for x in range(160):
                    pixels += bytes((x, 2 * y, (128 + 50 * self.pictures) % 256, 255))
            self.pictures += 1
            self.memory[CAPTURE : CAPTURE + len(pixels)] = bytes(pixels)
            self.word(32, self.capture)
            found.append(["capture", *struct.unpack_from("<4I", self.memory, 36)])
        if self.word(56) != self.options:
            self.options = self.word(56)
            found.append(["options"])
        if self.word(60):
            found.append(["disc", self.word(60) - 1])
            self.word(60, 0)
        return found


def play() -> int:
    plan_file = Path(WORLD).with_name("game.json")
    plan = json.loads(plan_file.read_text()) if plan_file.exists() else {}
    talk = connect()

    def tell(*what: object) -> None:
        talk.write(json.dumps(what).encode() + b"\n")
        talk.flush()

    arguments = sys.argv[1:]
    if "--config" not in arguments:
        return 2
    settings = Path(arguments[arguments.index("--config") + 1])
    log = Path(arguments[arguments.index("--log-file") + 1])
    wanted = ("TUBEPLAY_", "VK_", "LD_PRELOAD", "PIPEWIRE_", "LIBDECOR", "SDL_", "PULSE_")
    environment = {k: v for k, v in sorted(os.environ.items()) if k.startswith(wanted)}
    told = {key: value for key, value in environment.items() if key not in OWN}
    request = {
        "name": "retroarch",
        "arguments": arguments,
        "environment": told,
        "choices": choices(environment),
        "config": config(settings),
        "files": {
            k: v
            for k, v in files(settings.parent).items()
            if k not in ("retroarch.cfg", "live-choices.txt")
        },
    }
    talk.write(json.dumps(request).encode() + b"\n")
    talk.flush()
    log.write_text(plan.get("log", "[INFO] [Core] Geometry: 256x224, Aspect: 1.333, FPS: 60.10\n"))
    if plan.get("exit") is not None:
        return int(plan["exit"])
    time.sleep(plan.get("slow", 0.1))
    status = environment.get("TUBEPLAY_LEASE_STATUS")
    if status and "TUBEPLAY_LEASE_FD" in environment:
        Path(status).write_text(plan.get("status", "shown") + "\n")
        tell("lease", plan.get("status", "shown"))
    if plan.get("disc"):
        Path(environment["TUBEPLAY_DISC"]).write_text(plan["disc"])
    if plan.get("live"):
        Path(environment["TUBEPLAY_LIVE_OPTIONS"]).write_text(plan["live"])
    overlay = (
        Overlay(environment["TUBEPLAY_OVERLAY"]) if "TUBEPLAY_OVERLAY" in environment else None
    )

    def leave(number: int, _frame: object) -> None:
        tell("signal", signal.Signals(number).name)
        if not plan.get("deaf"):
            os._exit(0)

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, leave)
    slot, paused, pending, open_input = 0, False, b"", True
    states = Path(config(settings)["savestate_directory"])
    content = Path(arguments[-1]).stem
    while True:
        ready = select.select([0] if open_input else [], [], [], 0.01)[0]
        if ready:
            data = os.read(0, 4096)
            open_input = bool(data)
            *lines, pending = (pending + data).split(b"\n")
            for line in lines:
                command = line.decode()
                if command == "VERSION":
                    os.write(1, b"1.22.2\n")
                    continue
                tell("command", command)
                name = command.split()[0]
                if name == "QUIT" and not plan.get("deaf"):
                    return 0
                slot += {"STATE_SLOT_PLUS": 1, "STATE_SLOT_MINUS": -1}.get(name, 0)
                paused ^= name == "PAUSE_TOGGLE"
                target = states / f"{content}.state{slot or ''}"
                if name == "SAVE_STATE":
                    target.write_text(f"state {slot}\n")
                    os.utime(target, (STATE_TIME, STATE_TIME))
                    tell("saved", target.name)
                elif name == "LOAD_STATE":
                    tell("loaded", target.name, target.exists())
                elif name == "SET_SHADER":
                    tell("preset", Path(command.partition(" ")[2]).read_text())
        for what, *details in overlay.news() if overlay else ():
            if what == "options":
                path = Path(environment.get("TUBEPLAY_CHEATS", "/nonexistent"))
                tell("options", choices(environment), path.read_text() if path.exists() else None)
            else:
                tell(what, *details)
            if what == "disc" and plan.get("disc"):
                discs = plan["disc"].split()[1]
                Path(environment["TUBEPLAY_DISC"]).write_text(f"{details[0]} {discs}\n")


def stage() -> int:
    """Be tvstage: run no game, and say what the stage would say."""
    plan_file = Path(WORLD).with_name("game.json")
    plan = json.loads(plan_file.read_text()) if plan_file.exists() else {}
    talk = connect()

    def tell(*what: object) -> None:
        talk.write(json.dumps(what).encode() + b"\n")
        talk.flush()

    own = ("PATH", "PWD", "OLDPWD", "SHLVL", "_", "E2E_WORLD", "LD_AUDIT", "E2E_PAD")
    environment = {k: v for k, v in sorted(os.environ.items()) if k not in (*own, *OWN)}
    if "TUBEPLAY_STAGE" in environment:
        environment["TUBEPLAY_STAGE"] = environment["TUBEPLAY_STAGE"].rsplit("-", 1)[0]
    request = {
        "name": "retroarch",  # The same kind of news as that of the other player of games.
        "arguments": sys.argv[1:],
        "environment": environment,
        "folder": str(Path.cwd()),
        "secret": Path(environment["XAUTHORITY"]).stat().st_size,
        "ask files": True,
    }
    talk.write(json.dumps(request).encode() + b"\n")
    talk.flush()
    status = environment.get("TUBEPLAY_LEASE_STATUS")
    if status and "TUBEPLAY_LEASE_FD" in environment:
        Path(status).write_text("shown\n")
        tell("lease", "shown")

    def leave(number: int, _frame: object) -> None:
        tell("signal", signal.Signals(number).name)
        os._exit(0)

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, leave)
    overlay, pending, picture = Overlay(environment["TUBEPLAY_OVERLAY"]), b"", None
    quick = plan.get("quick", {})
    while True:
        if select.select([0], [], [], 0.01)[0]:
            data = os.read(0, 4096)
            if not data:
                time.sleep(0.05)
            *lines, pending = (pending + data).split(b"\n")
            for command in map(bytes.decode, lines):
                tell("command", command)
                if command == "quit":
                    return int(plan.get("exit", 0))
                if command == "start":
                    print(f"[stage] the game is process {os.getpid()}", file=sys.stderr, flush=True)
                    picture = time.monotonic() + 0.3
                if command == f"hold {quick.get('save')}":
                    Path(quick["file"]).parent.mkdir(parents=True, exist_ok=True)
                    Path(quick["file"]).write_text("quick")
                if command == f"hold {quick.get('load')}":
                    tell("loads", Path(quick["file"]).read_text())
                if command == plan.get("makes after") and plan.get("made"):
                    Path(plan["made"]).parent.mkdir(parents=True, exist_ok=True)
                    Path(plan["made"]).write_text("made")
        if picture is not None and time.monotonic() > picture:
            picture = None
            if plan.get("crash"):
                print(plan["crash"], file=sys.stderr, flush=True)
                return 1
            print("[stage] first picture", file=sys.stderr, flush=True)
            if plan.get("made") and not plan.get("makes after"):
                Path(plan["made"]).parent.mkdir(parents=True, exist_ok=True)
                Path(plan["made"]).write_text("made")
        for what, *details in overlay.news():
            tell(what, *details)


def main() -> int:
    name = Path(sys.argv[0]).name
    if name == "tvstage":
        return stage()
    if name == "retroarch":
        return play()
    if name == "sudo":
        return administrator()
    answer = ask(name, sys.argv[1:])
    stream = sys.stderr if answer["code"] else sys.stdout
    stream.write(answer["text"])
    return int(answer["code"])


def ask(name: str, arguments: list[str], data: bytes = b"") -> Any:
    talk = connect()
    request = {"name": name, "arguments": arguments, "input": data.hex()}
    talk.write(json.dumps(request).encode() + b"\n")
    talk.flush()
    return json.loads(talk.readline())


def administrator() -> int:
    """Run tubeplay's own helper, which changes the world's TV instead of the graphics card."""
    path = sys.argv[2]
    helper: Any = types.ModuleType("helper")
    exec(compile(Path(path).read_text(), path, "exec"), vars(helper))  # noqa: S102

    def tell(command: str, edid: bytes = b"") -> Any:
        answer = ask("sudo", ["-n", path, command], edid)
        if answer["code"]:
            raise helper.HelperError(answer["text"])
        return json.loads(answer["text"] or "{}")

    class Output:
        pci, connector, guard = "0000:01:00.0", "HDMI-A-1", True

        def __init__(self, _root: Path) -> None:
            pass

        def state(self) -> Any:
            return tell("status")["state"]

    def load(_output: object, edid: bytes) -> Any:
        helper.check_edid(edid)
        return tell("load", edid)

    helper.Output, helper.load, helper.unload = Output, load, lambda _: tell("unload")
    del sys.argv[1:3]
    return int(helper.main())


sys.exit(main())
