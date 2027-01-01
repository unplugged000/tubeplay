"""Play one end-to-end test inside the sandbox, and write down all that happened.

    inside.py OUT TEST      (run.py starts it, in the project's folder)

A session of tubeplay runs with the stand-ins of desktop.py, and with a TV that is a hidden
X server of 2560x240. OUT receives `trace.json`, what the program said on its standard
error, and a picture for each `shot`.
"""

import ctypes
import hashlib
import json
import mmap
import os
import pty
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
import tty
import zipfile
import zlib
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[2]))

from tests.e2e import scenarios
from tests.e2e.desktop import Gnome, World, serve_programs, serve_wayland

ROOM = Path(os.environ["E2E_ROOM"])
WIDTH, LINES = 2560, 240
# Linux's numbers: kind, code and value of the event for each thing that the player presses.
KEYS = {
    **{"up": (3, 17, -1), "down": (3, 17, 1), "left": (3, 16, -1), "right": (3, 16, 1)},
    **{"ok": (1, 0x131, 1), "back": (1, 0x130, 1), "menu": (1, 0x13C, 1)},
    **{"letter up": (1, 0x136, 1), "letter down": (1, 0x137, 1), "emulator": (1, 0x133, 1)},
    **{"favorite": (1, 0x134, 1), "remove": (1, 0x13A, 1)},
}


def library(root: Path) -> None:
    """Make a small Library. Its titles are short: a name that slides never stands still."""
    roms = root / "roms"
    for name in (
        *("nintendo_snes/Alpha (USA).sfc", "nintendo_snes/Beta (Europe).sfc"),
        *("nintendo_snes/Hacks/Gamma.sfc", "nintendo_gba/Delta (USA).gba"),
        *("nintendo_gb/Epsilon.gb", "sega_smd/Zeta (Japan).md", "sony_psx/Eta (Disc 1).cue"),
        *("sony_psx/Eta (Disc 1).bin", "sony_psx/Eta (Disc 2).cue", "sony_psx/Eta (Disc 2).bin"),
        *("arcade_fbneo/pacman.zip", "arcade_fbneo/neogeo.zip", "nintendo_n64/Theta (USA).z64"),
    ):
        path = roms / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    for number in (1, 2):
        cue = f'FILE "Eta (Disc {number}).bin" BINARY\n  TRACK 01 MODE2/2352\n'
        (roms / f"sony_psx/Eta (Disc {number}).cue").write_text(cue)
    (roms / "sony_psx/Eta.m3u").write_text("Eta (Disc 1).cue\nEta (Disc 2).cue\n")
    with zipfile.ZipFile(roms / "nintendo_snes/Iota.zip", "w") as archive:
        archive.writestr("rom.sfc", "iota")
    cheats = 'cheats = 2\ncheat0_desc = "Lives"\ncheat0_code = "7E00:09"\ncheat0_enable = false\n'
    cheats += 'cheat1_desc = "Time"\ncheat1_code = "7E01:63"\n'
    (roms / "nintendo_snes/Alpha (USA).cht").write_text(cheats)
    (root / "bios").mkdir(exist_ok=True)
    (root / "bios/scph5501.bin").write_bytes(b"bios")


def cores(share: Path) -> None:
    folder = share / "cores"
    (folder / "info").mkdir(parents=True)
    titles = {
        **{"snes9x": "Snes9x", "mgba": "mGBA", "genesis_plus_gx": "Genesis Plus GX"},
        **{"swanstation": "SwanStation", "fbneo": "FinalBurn Neo"},
        **{"mupen64plus_next": "Mupen64Plus-Next"},
    }
    sums = {}
    for name, title in titles.items():
        (folder / f"{name}_libretro.so").write_bytes(name.encode())
        sums[name] = hashlib.sha256(name.encode()).hexdigest()
        (folder / f"info/{name}_libretro.info").write_text(f'corename = "{title}"\n')
    (folder / "checksums.json").write_text(json.dumps(sums))


def write_png(path: Path, width: int, height: int, rgb: bytes) -> None:
    rows = b"".join(b"\0" + rgb[y * width * 3 : (y + 1) * width * 3] for y in range(height))

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 6))
        + chunk(b"IEND", b"")
    )


class Tv:
    """The hidden X server that is the TV, and its window manager."""

    def __init__(self) -> None:
        self.server = subprocess.Popen(
            [
                *("Xvfb", ":9", "-screen", "0", f"{WIDTH}x{LINES}x24", "-fbdir", str(ROOM)),
                *("-ac", "-extension", "GLX", "-nocursor"),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.frame = ROOM / "Xvfb_screen0"
        self.x = ctypes.CDLL("libX11.so.6")
        self.x.XOpenDisplay.restype = ctypes.c_void_p
        self.x.XDefaultRootWindow.restype = ctypes.c_ulong
        deadline = time.monotonic() + 20
        display = None
        while not display and time.monotonic() < deadline:
            display = self.x.XOpenDisplay(b":9")
            time.sleep(0.02)
        assert display, "no X server"
        # A window can close while we look at it.
        self.quiet = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(
            lambda _display, _error: 0
        )
        self.x.XSetErrorHandler(self.quiet)
        threading.Thread(target=self._manage, args=(ctypes.c_void_p(display),), daemon=True).start()

    def _manage(self, display: ctypes.c_void_p) -> None:
        """Let each window fill the TV, once it is mapped."""
        root = ctypes.c_ulong(self.x.XDefaultRootWindow(display))
        placed: set[int] = set()
        told = 0.0
        while True:
            one, two, count = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_uint()
            children = ctypes.POINTER(ctypes.c_ulong)()
            self.x.XQueryTree(
                *(display, root, ctypes.byref(one), ctypes.byref(two)),
                *(ctypes.byref(children), ctypes.byref(count)),
            )
            windows = {int(children[at]) for at in range(count.value)}
            self.x.XFree(children)
            windows = {window for window in windows if self._mapped(display, window)}
            for window in windows - placed:
                self.x.XMoveResizeWindow(display, ctypes.c_ulong(window), 0, 0, WIDTH, LINES)
                self.x.XSetInputFocus(display, ctypes.c_ulong(window), 0, ctypes.c_ulong(0))
            placed = windows
            if time.monotonic() >= told:
                told = time.monotonic() + 0.1
                for window in windows:
                    self._tell_size(display, window)
            self.x.XSync(display, 0)
            time.sleep(0.01)

    def _mapped(self, display: ctypes.c_void_p, window: int) -> bool:
        about = ctypes.create_string_buffer(136)  # An XWindowAttributes.
        self.x.XGetWindowAttributes(display, ctypes.c_ulong(window), about)
        return bool(struct.unpack_from("i", about, 92)[0] == 2)

    def _tell_size(self, display: ctypes.c_void_p, window: int) -> None:
        """Tell a window its size again, as window managers do.

        SDL drops what it hears while it sets a window up. Without this it can go on with
        the single dot that a window begins with, and the TV stays black.
        """
        event = ctypes.create_string_buffer(192)  # An XConfigureEvent, in its XEvent.
        struct.pack_into("i4xLi4xP", event, 0, 22, 0, 1, 0)
        struct.pack_into("LLiiiii", event, 32, window, window, 0, 0, WIDTH, LINES, 0)
        structure_notify = ctypes.c_long(1 << 17)
        self.x.XSendEvent(display, ctypes.c_ulong(window), 0, structure_notify, event)

    def picture(self) -> bytes:
        """Return what the desktop shows on the TV, as RGB."""
        raw = self.frame.read_bytes()
        header = struct.unpack(">25I", raw[:100])
        at, row = header[0] + header[19] * 12, header[12]
        pixels = b"".join(raw[at + y * row : at + y * row + 4 * WIDTH] for y in range(LINES))
        rgb = bytearray(WIDTH * LINES * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = pixels[2::4], pixels[1::4], pixels[0::4]
        return bytes(rgb)


class Pad:
    """A controller. fakepad.c answers what programs ask it, and this one plays."""

    def __init__(self) -> None:
        self.ours, theirs = pty.openpty()
        tty.setraw(theirs)
        number = os.fstat(theirs).st_rdev
        data = Path("/run/udev/data")
        data.mkdir(parents=True, exist_ok=True)
        name = f"c{os.major(number)}:{os.minor(number)}"
        (data / name).write_text("E:ID_INPUT=1\nE:ID_INPUT_JOYSTICK=1\n")
        Path("/dev/input").mkdir(exist_ok=True)
        self.path = Path("/dev/input/event0")
        self.path.symlink_to(os.ttyname(theirs))
        self.theirs = theirs
        os.set_blocking(self.ours, False)

    def send(self, kind: int, code: int, value: int) -> None:
        for event in ((kind, code, value), (0, 0, 0)):
            os.write(self.ours, struct.pack("@llHHi", 0, 0, *event))

    def press(self, key: str, held: float = 0.04) -> None:
        kind, code, value = KEYS[key]
        self.send(kind, code, value)
        time.sleep(held)
        self.send(kind, code, 0)
        time.sleep(0.02)

    def limits(self) -> list[int]:
        """Return the limits for the rumble that arrived since the last call."""
        try:
            data = os.read(self.ours, 24 * 64)
        except OSError:
            return []
        told = struct.iter_unpack("@llHHi", data[: len(data) // 24 * 24])
        return [value for *_, kind, code, value in told if (kind, code) == (0x15, 0x60)]


class Run:
    def __init__(self, out: Path) -> None:
        self.out, self.world = out, World()
        # A stand-in that breaks must not pass for a tubeplay that does nothing.
        threading.excepthook = lambda about: self.world.harm.append(
            f"a stand-in broke: {about.exc_type.__name__}: {about.exc_value}"
        )
        self.shots: dict[str, str] = {}
        home = ROOM / "home"
        for name in ("config/tubeplay", "data/tubeplay", "state/tubeplay", "run"):
            (home / name).mkdir(parents=True)
        self.home, self.library = home, home / "library"
        library(self.library)
        cores(home / "data/tubeplay")
        self.settings = home / "config/tubeplay/settings.json"
        self.settings.write_text(json.dumps({"library": str(self.library), "screen_saver": 0}))
        self.overlay: Path | None = None
        bus = ROOM / "bus"
        subprocess.Popen(
            ["dbus-daemon", f"--config-file={Path(__file__).parent / 'bus.conf'}", "--nofork"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        while not bus.exists():
            time.sleep(0.01)
        address = f"unix:path={bus}"
        self.gnome = Gnome(self.world, address)
        serve_wayland(self.world, home / "run/wayland-0")
        serve_programs(self.world, ROOM / "world", self._game)
        programs = ROOM / "bin"
        programs.mkdir()
        for name in ("sudo", "pw-dump", "wpctl", "pw-metadata", "retroarch"):
            (programs / name).symlink_to(Path(__file__).parent / "programs.py")
        self.tv, self.pad = Tv(), Pad()
        self.environment = {
            "PATH": f"{programs}:/usr/bin:/bin",
            "HOME": str(home),
            "USER": "player",
            "LANG": "C.UTF-8",
            "TZ": "UTC",
            "DISPLAY": ":9",
            "SDL_VIDEO_DRIVER": "x11",
            "SDL_RENDER_DRIVER": "software",
            "SDL_FRAMEBUFFER_ACCELERATION": "0",
            "MESA_SHADER_CACHE_DISABLE": "true",
            "WAYLAND_DISPLAY": "wayland-0",
            "XDG_RUNTIME_DIR": str(home / "run"),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_DATA_HOME": str(home / "data"),
            "XDG_STATE_HOME": str(home / "state"),
            "DBUS_SESSION_BUS_ADDRESS": address,
            "DBUS_SYSTEM_BUS_ADDRESS": address,
            "E2E_WORLD": str(ROOM / "world"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LD_AUDIT": os.environ["E2E_FAKEPAD"],
        }
        self.process: Any = None
        self.reports: list[dict[str, Any]] = []
        self.felt = False

    # --- What the game tells ---

    def _game(self, talk: Any, request: dict[str, Any]) -> None:
        environment = request["environment"]
        overlay = environment.get("TUBEPLAY_OVERLAY")
        self.overlay = Path(overlay) if overlay else None
        if request.pop("ask files", False):  # What the game finds in its own folders.
            request["files"] = {
                str(path.relative_to(self.home)): path.read_text(errors="replace")
                for folder in ("recomps", "portmaster")
                for path in sorted((self.home / "data/tubeplay" / folder).rglob("*"))
                if path.is_file() and "/program/" not in str(path) and path.stat().st_size < 200_000
            }
        self.world.note("game", "starts", {k: v for k, v in request.items() if k != "name"})
        for line in talk:
            self.world.note("game", *json.loads(line))
        self.world.note("game", "ends")
        self.overlay = None

    # --- What the player does ---

    def saved(self, name: str) -> Any:
        """Return what a JSON file holds: `settings`, `lists` or `timings`."""
        data = self.home / "data/tubeplay" / f"{name}.json"
        path = self.settings if name == "settings" else data
        return json.loads(path.read_text()) if path.exists() else {}

    def heard(self, *what: str) -> list[list[Any]]:
        """Return the rest of each event that begins like this, such as "game", "command"."""
        trace = [event[1:] for event in self.world.trace]
        return [event[len(what) :] for event in trace if event[: len(what)] == list(what)]

    @property
    def last(self) -> dict[str, Any]:
        """Return the last thing that the session told about its state."""
        states = [one for one in self.reports if "state" in one]
        return states[-1]

    def start(self) -> None:
        self.errors = (self.out / "stderr.txt").open("wb")
        self.process = subprocess.Popen(
            ["/usr/bin/python3", "-m", "tubeplay", "session", "--follow"],
            env=self.environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.errors,
        )
        os.set_blocking(self.process.stdout.fileno(), False)
        self._rest = b""

    def _listen(self) -> None:
        try:
            data = os.read(self.process.stdout.fileno(), 65536)
        except BlockingIOError:
            return
        *lines, self._rest = (self._rest + data).split(b"\n")
        for line in lines:
            self.reports.append(json.loads(line))
            self.world.note("says", self.reports[-1])

    def _feel(self) -> None:
        for limit in self.pad.limits():
            self.felt = True
            self.world.note("rumble", limit)

    def wait(self, state: str, seconds: float = 20) -> None:
        deadline = time.monotonic() + seconds
        while True:
            self._listen()
            states = [one["state"] for one in self.reports if "state" in one]
            self._feel()
            # The program limits the rumble of a controller as soon as it listens to it.
            if states[-1:] == [state] and self.felt:
                return
            if time.monotonic() > deadline:
                raise TimeoutError(f"waited for {state}, and it says {states}")
            time.sleep(0.01)

    def _menu(self) -> bytes | None:
        """Return the pixels of the in-game menu, if it is open."""
        overlay = self.overlay
        if overlay is None or not overlay.exists():
            return None
        with overlay.open("rb") as file, mmap.mmap(file.fileno(), 0, prot=mmap.PROT_READ) as shared:
            if not struct.unpack_from("<I", shared, 4)[0]:
                return None
            return bytes(shared[64 : 64 + 320 * 240 * 4])

    def _seen(self) -> bytes:
        menu = self._menu()
        return self.tv.picture() if menu is None else menu

    def settle(self, quiet: float = 0.2, most: float = 6.0) -> bytes:
        """Wait until neither the picture nor the trace has changed for a moment."""
        deadline, since = time.monotonic() + most, time.monotonic()
        before = b"", -1
        while time.monotonic() < deadline:
            self._listen()
            self._feel()
            now = (self._seen(), len(self.world.trace))
            if now != before:
                before, since = now, time.monotonic()
            elif time.monotonic() - since > quiet:
                break
            time.sleep(0.02)
        return before[0]

    def shot(self, name: str) -> None:
        pixels = self.settle()
        menu = len(pixels) == 320 * 240 * 4
        self.shots[name] = hashlib.sha256(pixels).hexdigest()
        self.world.note("shot", name, "menu" if menu else "desktop", self.shots[name])
        colours = {pixels[at : at + 4] for at in range(0, len(pixels), 12 * 33)}
        # The stand-in for a game draws nothing, so the TV can be empty with one.
        if len(colours) < 2 and (menu or self.last["state"] == "browsing"):
            self.world.harm.append(f"nothing to see in the picture '{name}'")
        if menu:
            rgb = bytearray(320 * 240 * 3)
            for part in range(3):
                rgb[part::3] = pixels[part::4]
            write_png(self.out / f"{name}.png", 320, 240, bytes(rgb))
        else:
            write_png(self.out / f"{name}.png", WIDTH, LINES, pixels)

    def press(self, *keys: str) -> None:
        for key in keys:
            self.world.note("key", key)
            self.pad.press(key)
            self.settle(0.06, 1.0)

    def tell(self, command: str) -> None:
        self.world.note("tell", command)
        self.process.stdin.write(command.encode() + b"\n")
        self.process.stdin.flush()

    def stop(self, how: str = "stop") -> None:
        if how == "stop":
            self.tell("stop")
        elif how == "close":
            self.process.stdin.close()
        elif how == "terminate":
            self.process.send_signal(signal.SIGTERM)
        elif how == "kill":
            self.process.kill()

    def end(self) -> None:
        """Wait for the end of the session, and look at what it leaves behind."""
        deadline = time.monotonic() + 30
        while self.process.poll() is None:
            self._listen()
            if time.monotonic() > deadline:
                self.world.harm.append("the session does not end")
                self.process.kill()
            time.sleep(0.02)
        self._listen()
        time.sleep(0.3)
        world = self.world
        # Without pw-dump, nobody can tell tubeplay that WirePlumber chose the profile.
        unknown = "pw-dump" in world.hangs and not self.heard("wpctl", "set-profile")
        for wrong, what in (
            (world.plugged, "the TV is still on"),
            (world.loan is not None, "a game still has the TV"),
            (world.calibrating, "GNOME still holds a calibration"),
            (world.inhibited, "GNOME still keeps the PC unlocked"),
            (world.profile != 1 and not unknown, "the sound card still has the TV's profile"),
        ):
            if wrong:
                world.harm.append(what)

    def write(self) -> None:
        left = {}
        for path in sorted(self.home.rglob("*")):
            name = str(path.relative_to(self.home))
            if path.is_file() and not name.startswith(
                ("run/", "library/roms", "library/bios", "data/tubeplay/cores")
            ):
                data = path.read_bytes()
                text = path.suffix in (".json", ".cfg", ".opt", ".cheats", ".disc", ".slangp")
                left[name] = data.decode(errors="replace") if text else len(data)
        result = {
            "trace": self.world.trace,
            "harm": self.world.harm,
            "code": self.process.returncode,
            "files": left,
        }
        room = str(ROOM)
        told = json.dumps(result, indent=1).replace(room, "ROOM")
        (self.out / "trace.json").write_text(told.replace(str(Path.cwd()), "PROJECT"))


def main() -> int:
    out, name = Path(sys.argv[1]), sys.argv[2]
    out.mkdir(parents=True, exist_ok=True)
    run = Run(out)
    fault = ""
    try:
        if name.startswith("fault "):  # For example "fault 12 stop".
            _, at, fault = name.split(" ", 2)
            scenarios.with_fault(run, int(at), fault)
        elif name.startswith("random "):
            scenarios.random_buttons(run, int(name.split()[1]))
        else:
            scenarios.SCENARIOS[name](run)
        run.end()
        states = [one["state"] for one in run.reports if "state" in one]
        # Without its TV, a session has to give up. Nothing else that goes wrong is a reason.
        if "browsing" in states and states[-1] == "failed" and fault != "unplug":
            run.world.harm.append("the session gave up")
        if not states:
            run.world.harm.append("the program did not start")
    except Exception as error:
        line = traceback.extract_tb(error.__traceback__)[1].line
        run.world.harm.append(f"{type(error).__name__} at `{line}`: {error}")
        if run.process is not None:
            run.process.kill()
            run.process.wait()
    run.write()
    for harm in run.world.harm:
        print(harm)
    return bool(run.world.harm)


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
