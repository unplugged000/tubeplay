"""Lend the TV to games that end in every possible way, and see if GNOME survives.

This runs only inside the test machine, because GNOME may crash:

    python3 tools/vm/vm.py run -- python3 -m tools.vm.lease_check
    python3 tools/vm/vm.py run -- python3 -m tools.vm.lease_check --before --wait 0

tubeplay's own code runs here: its session, native/display/tvborrow.c, its calls to GNOME,
and its administrator helper, through sudo. Only RetroArch has a stand-in, and the helper
pulls a plug instead of switching an output. The machine's second output has a TV's EDID.
A mouse moves all the time, because GNOME also uses the graphics card for the pointer.

With --before, the game borrows the TV itself and just exits. GNOME 50.1 then crashes
at the first game with --event-delay 0.02. Suspending during a game is not tested.
"""

import argparse
import collections
import fcntl
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from tubeplay.base import paths, settings
from tubeplay.base.settings import PictureArea, Settings
from tubeplay.base.timing import CrtMode, GameTiming, make_mode
from tubeplay.crt import helper
from tubeplay.crt.display import Display, DisplayError
from tubeplay.crt.edid import build_edid
from tubeplay.crt.picture import Picture, place_area
from tubeplay.games.library import Game
from tubeplay.games.systems import BY_FOLDER
from tubeplay.play import session
from tubeplay.play.retroarch import Launch, RetroArch
from tubeplay.play.session import Session, TvOutput

PROJECT = Path(__file__).resolve().parent.parent.parent
RESULTS = Path.home() / "results"
TV = Path("/sys/class/drm/card0-Virtual-2")
TV_PLUG = ("127.0.0.1", 5900)  # See vm.py.
MENU = make_mode(GameTiming(59.94, 240))
GAME = make_mode(GameTiming(60.1, 240))
# All of these end or stop a game. The number says how often one round has them.
ENDINGS = {
    "quit": 3,
    "quit at once": 2,
    "game crashes": 3,
    "game gets SIGTERM": 1,
    "game hangs": 1,
    "session stops": 2,
    "TV unplugged": 2,
    "TV unplugged as the game crashes": 1,
    "tvborrow killed": 1,
    "tvborrow and game killed": 1,
    "game rebuilds its video driver": 2,
    "session killed": 1,
    "session and its group killed": 1,
    "text console without a game": 1,
    "text console": 1,
    "text console as the game stops": 1,
    "text console twice as the game stops": 1,
    # Slow, and only with --only.
    "text console for a long time": 0,
}


def root(command: str, data: bytes | None = None) -> None:
    subprocess.run(["sudo", "sh", "-c", command], input=data, check=True, capture_output=True)


def gnome_pid() -> int:
    """Return the desktop's process, or 0 if it has ended."""
    show = ["systemctl", "show", "gnome", "--property=MainPID", "--value"]
    return int(subprocess.run(show, capture_output=True, text=True, check=True).stdout)


def gnome_log() -> list[str]:
    # Its login session has the messages, not its service.
    read = ["journalctl", "_COMM=gnome-shell", "--boot", "--output=short-precise", "--no-pager"]
    return subprocess.run(read, capture_output=True, text=True, check=True).stdout.splitlines()


def plug_tv(*, connected: bool) -> None:
    """Connect the TV to the machine's second output, or pull it out.

    QEMU does that when a VNC viewer of that output asks for another size.
    """
    width, height = (MENU.width, MENU.lines) if connected else (0, 0)
    with socket.create_connection(TV_PLUG, timeout=5) as viewer:
        stream = viewer.makefile("rb")
        viewer.sendall(stream.read(12))  # The protocol's version.
        stream.read(stream.read(1)[0])  # The ways to log in. 1 is without a password.
        viewer.sendall(b"\x01")
        stream.read(4)
        viewer.sendall(b"\x01")
        stream.read(20)
        stream.read(int.from_bytes(stream.read(4)))
        viewer.sendall(struct.pack(">BxHii", 2, 2, 0, -308))
        viewer.sendall(struct.pack(">BxHHBx", 251, width, height, 1))
        viewer.sendall(struct.pack(">IHHHHI", 0, 0, 0, width, height, 0))
        wanted = "connected" if connected else "disconnected"
        wait_until(lambda: (TV / "status").read_text().strip() == wanted, "the plug is stuck")


def helper_command(*arguments: str) -> list[str]:
    """Return how to run the administrator helper, in place of the installed one."""
    this = ["env", f"PYTHONPATH={PROJECT}", sys.executable, "-m", "tools.vm.lease_check"]
    return ["sudo", "-n", *this, "--helper", *arguments]


def be_the_helper(arguments: list[str]) -> int:
    """Run tubeplay's own. The TV's EDID stays the same here."""

    def load(_output: object, edid: bytes) -> dict[str, object]:
        helper.check_edid(edid)
        plug_tv(connected=False)
        plug_tv(connected=True)
        return {}

    vars(helper).update(
        Output=lambda _root: None, load=load, unload=lambda _output: plug_tv(connected=False)
    )
    sys.argv[1:] = arguments
    return helper.main()


def prepare_machine(event_delay: float) -> None:
    """Give the second output a TV's EDID, and start the desktop again."""
    root("systemctl stop gnome")
    if event_delay:
        rule = f'SUBSYSTEM=="drm", ENV{{LEASE}}=="1", PROGRAM="/bin/sleep {event_delay}"\n'
        root("cat >/etc/udev/rules.d/00-slow.rules; udevadm control --reload", rule.encode())
    edid = build_edid([MENU, GAME])
    root("mkdir -p /lib/firmware/edid && cat >/lib/firmware/edid/tubeplay.bin", edid)
    root(
        "echo Virtual-2:edid/tubeplay.bin >/sys/module/drm/parameters/edid_firmware;"
        "chmod a+w /dev/uinput && systemctl start gnome"
    )
    deadline = time.monotonic() + 30
    while True:
        try:
            Display().state()
            break
        except DisplayError:
            if time.monotonic() > deadline or not gnome_pid():
                raise
            time.sleep(0.3)
    time.sleep(2)


class Mouse:
    """A mouse that moves until the end."""

    resting = False

    def __init__(self) -> None:
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        for request, value in ((0x40045564, 1), (0x40045564, 2), (0x40045565, 0x110)):
            fcntl.ioctl(self.fd, request, value)
        for axis in (0, 1):
            fcntl.ioctl(self.fd, 0x40045566, axis)
        fcntl.ioctl(self.fd, 0x405C5503, struct.pack("@4H80sI", 3, 1, 1, 1, b"Test mouse", 0))
        fcntl.ioctl(self.fd, 0x5501)
        threading.Thread(target=self._move, daemon=True).start()

    def _move(self) -> None:
        step = 0
        while not self.resting:
            step += 1
            change = 7 if step % 100 < 50 else -7
            for kind, code, value in ((2, 0, change), (2, 1, change), (0, 0, 0)):
                os.write(self.fd, struct.pack("@llHHi", 0, 0, kind, code, value))
            time.sleep(0.004)


class Player:
    """Plays games, and ends each of them in the way that is asked for."""

    def __init__(self, folder: Path) -> None:
        library = folder / "library"
        game = library / "roms/nintendo_nes/a.nes"
        game.parent.mkdir(parents=True, exist_ok=True)
        game.touch()
        settings.change(lambda _: Settings(library=str(library), audio=settings.Audio.PC))
        self.folder = folder
        self.output = TvOutput()
        self.session = Session(self.output)
        self.session.modes, self.session.menu_mode = [MENU, GAME], MENU
        self.game: Game = self.session.library.games(BY_FOLDER["nintendo_nes"])[0]

    def start_tv(self) -> None:
        self.output.start([MENU, GAME], MENU)

    def start_game(self, mode: CrtMode = GAME) -> RetroArch:
        launch = Launch(
            core=self.folder / "core.so",
            content=None,
            mode=mode,
            area=place_area(PictureArea(), mode.width, mode.lines),
            picture=Picture(),
            monitor=1,
            saves=self.folder / "saves",
            states=self.folder / "states",
            bios=self.folder / "bios",
        )
        self.session.run(launch, self.folder / "retroarch", lambda: False, direct=True)
        if self.session.slow:
            raise RuntimeError(f"the game did not get the TV: {self.session.slow}")
        assert isinstance(self.session.game, RetroArch)  # noqa: S101
        return self.session.game

    def play(self, ending: str) -> str:
        """Play one game. Return what tvborrow said at the end."""
        if ending.startswith("session ") and ending != "session stops":
            return self._kill_session(group="group" in ending)
        if ending == "text console without a game":
            root("chvt 3; sleep 1; chvt 2; sleep 2")
            self.output.stop()
            self.start_tv()
            return ""
        if ending == "game hangs":
            os.environ["STANDIN_STUBBORN"] = "1"
        if ending == "game rebuilds its video driver":
            return self._rebuild()
        game = self.start_game()
        os.environ.pop("STANDIN_STUBBORN", None)
        if ending != "quit at once":
            time.sleep(0.3)
        inner = child_of(game.process.pid)
        plugged = True
        match ending:
            case "game crashes":
                os.kill(inner, signal.SIGKILL)
            case "game gets SIGTERM":
                os.kill(inner, signal.SIGTERM)
            case "TV unplugged" | "TV unplugged as the game crashes":
                plug_tv(connected=False)
                plugged = False
                if "crashes" in ending:
                    os.kill(inner, signal.SIGKILL)
                else:
                    wait_until(self.session.lost_tv, "the game did not notice the loss")
                    game.stop()
            case "tvborrow killed":
                game.process.kill()
            case "tvborrow and game killed":
                os.kill(inner, signal.SIGKILL)
                game.process.kill()
            case "session stops":
                self.session.stop()
                self.session.game = None
                said = game.lease_status()
                self.start_tv()
                return said
            case "text console":
                root("chvt 3; sleep 1; chvt 2; sleep 1")
                game.stop()
            case "text console as the game stops":
                # The offer after the first visit says nothing about the second one.
                root("chvt 3; sleep 1; chvt 2; sleep 2; chvt 3")
                threading.Timer(1, lambda: root("chvt 2")).start()
                time.sleep(0.2)
                game.stop()
            case "text console twice as the game stops":
                root("chvt 3")
                # GNOME is back for a moment only, too short to offer the TV again.
                visit = "sleep 0.5; chvt 2; sleep 0.2; chvt 3; sleep 10; chvt 2"
                threading.Thread(target=root, args=(visit,)).start()
                time.sleep(0.2)
                game.stop()
            case "text console for a long time":
                root("chvt 3")
                threading.Timer(25, lambda: root("chvt 2")).start()
                time.sleep(0.2)
                # The session gives up waiting, and changes the layout meanwhile.
                game.stop()
                self.output.stop()
            case "game hangs":
                game.stop(0.3)
            case _:
                game.stop()
        game.process.wait(40)
        said = game.lease_status()
        if not plugged or "console" in ending:
            # GNOME has no TV to show anything on: the guest's driver forgets it with
            # the console. The session ends, and starts again.
            self.session.game = None
            self.output.stop()
            self.start_tv()
        else:
            self.session.finish(self.game)
        return said

    def _rebuild(self) -> str:
        """Let a game take its video driver down and up again, five times, within one loan."""
        os.environ["STANDIN_REBUILDS"] = "5"
        game = self.start_game()
        del os.environ["STANDIN_REBUILDS"]
        inner = child_of(game.process.pid)
        log = self.folder / "retroarch/retroarch.log"
        if loan_changes_during(
            lambda: wait_until(lambda: "rebuilt 5" in log.read_text(), "the game did not rebuild")
        ):
            raise RuntimeError("the loan changed while the game rebuilt its driver")
        if game.lease_status() != "shown" or child_of(game.process.pid) != inner:
            raise RuntimeError(f"the game lost the TV: {game.lease_status()}")
        # The end of the loan shows that such a change would have been seen.
        if not loan_changes_during(game.stop):
            raise RuntimeError("the kernel did not report the end of the loan")
        self.session.finish(self.game)
        return game.lease_status()

    def _kill_session(self, *, group: bool) -> str:
        """Let another process play, kill it, and start a new session at once.

        `group` also cleans up after it, as the PC app does: that ends its
        process group, waits for the TV to come back, and switches it off.
        """
        self.output.stop()
        command = [sys.executable, "-m", "tools.vm.lease_check", "--victim", str(self.folder)]
        victim = subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True)
        assert victim.stdout is not None  # noqa: S101
        line = victim.stdout.readline()
        if not line:
            raise RuntimeError("the other session did not start its game")
        victim.kill()
        if group:
            session.clean_up(victim)
        victim.wait()
        self.start_tv()
        status = self.folder / "retroarch/lease"
        return status.read_text().strip()


def loan_changes_during(action: Callable[[], None]) -> bool:
    """Return whether the kernel reported a loan that began or ended meanwhile."""
    with tempfile.TemporaryFile("w+") as events:
        command = ["udevadm", "monitor", "--kernel", "--property", "--subsystem-match=drm"]
        watch = subprocess.Popen(command, stdout=events)
        time.sleep(0.3)
        action()
        time.sleep(0.3)
        watch.terminate()
        watch.wait()
        events.seek(0)
        return "LEASE=1" in events.read()


def wait_until(true: Callable[[], bool], problem: str) -> None:
    deadline = time.monotonic() + 10
    while not true():
        if time.monotonic() > deadline:
            raise RuntimeError(problem)
        time.sleep(0.02)


def child_of(pid: int) -> int:
    """Return the game that tvborrow runs, or the process itself if it has none."""
    text = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
    return int(text[0]) if text else pid


def known_to_fail(ending: str) -> bool:
    """Return whether GNOME's one attempt to end the loan may fail here.

    Off the screen it has no right to end loans. If tvborrow is killed, the kernel can
    be faster. One failure is harmless, a second is not.
    """
    return "console" in ending or "tvborrow" in ending


def play_the_old_way(folder: Path) -> None:
    """Take tvborrow out of the way, and let the game borrow the TV."""
    native = folder / "native"
    native.mkdir()
    (native / "tvborrow").write_text('#!/bin/sh\nexec "$@"\n')
    (native / "tvborrow").chmod(0o755)
    paths.NATIVE = native
    os.environ["STANDIN_BORROWS"] = "1"


def victim(folder: Path) -> None:
    """Play until this process is killed."""
    player = Player(folder)
    player.start_tv()
    player.start_game()
    print("playing", flush=True)
    time.sleep(60)


def look() -> None:
    """Switch the TV on by hand, and print what the kernel and GNOME make of it."""
    watch = subprocess.Popen(["udevadm", "monitor", "--kernel", "--property"])
    time.sleep(0.5)
    plug_tv(connected=True)
    time.sleep(2)
    watch.terminate()
    print("modes:", (TV / "modes").read_text().split(), len((TV / "edid").read_bytes()))
    for name, monitor in Display().state().monitors.items():
        print(name, monitor.vendor, monitor.product, monitor.modes[:4])
    subprocess.run(["sudo", "sh", "-c", "dmesg | tail -15"], check=True)


def main() -> int:
    if sys.argv[1:2] == ["--helper"]:
        return be_the_helper(sys.argv[2:])
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--rounds", type=int, default=1, help="each round has 24 of them")
    parser.add_argument("--before", action="store_true", help="the game borrows the TV itself")
    parser.add_argument("--wait", type=float, help="seconds to wait without a confirmation")
    parser.add_argument(
        "--event-delay",
        type=float,
        default=0,
        help="seconds until GNOME hears from the kernel that a loan ended",
    )
    parser.add_argument("--only", choices=ENDINGS, help="end every game in this way")
    parser.add_argument("--games", type=int, default=30, help="how many games with --only")
    parser.add_argument("--look", action="store_true", help="only show the state of the TV output")
    parser.add_argument("--victim", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if not Path("/etc/systemd/system/gnome.service").exists():
        print("This is not the test machine. See tools/vm/vm.py.")
        return 2
    os.environ["PATH"] = f"{PROJECT / 'build/standin'}:{os.environ['PATH']}"
    os.environ["WAYLAND_DISPLAY"] = "wayland-0"
    session.helper_command = helper_command
    if options.victim:
        victim(options.victim)
        return 0
    if options.wait is not None:
        session.HAND_BACK_SECONDS = options.wait
    RESULTS.mkdir(exist_ok=True)
    prepare_machine(options.event_delay)
    if options.look:
        look()
        return 0
    folder = Path(tempfile.mkdtemp())
    if options.before:
        play_the_old_way(folder)
    order = [name for name, times in ENDINGS.items() for _ in range(times)] * options.rounds
    if options.only:
        order = [options.only] * options.games
    mouse = Mouse()
    desktop = gnome_pid()
    player = Player(folder)
    player.start_tv()
    played: collections.Counter[str] = collections.Counter()
    confirmed: collections.Counter[str] = collections.Counter()
    slowest: dict[str, float] = {}
    problem = None
    started = time.monotonic()
    for ending in order:
        begun = time.monotonic()
        before = len(gnome_log())
        try:
            said = player.play(ending)
            time.sleep(0.1)
        except Exception as error:  # Every kind of failure ends the check.
            problem = f"{type(error).__name__}: {error}"
            said = ""
        played[ending] += 1
        confirmed[ending] += said == "returned"
        slowest[ending] = max(slowest.get(ending, 0), time.monotonic() - begun)
        for line in gnome_log()[before:]:
            if re.search(r"lease|assert|CRITICAL", line, re.IGNORECASE):
                print(f"  after '{ending}': {line}", flush=True)
            if "Failed to revoke" in line and not options.before and not known_to_fail(ending):
                problem = "GNOME could not end a loan"
        if gnome_pid() != desktop:
            problem = f"GNOME ended after {sum(played.values())} games"
        if problem:
            break
    time.sleep(1)  # An abort can follow a little later.
    mouse.resting = True
    if gnome_pid() != desktop:
        problem = f"GNOME ended after {sum(played.values())} games"
    lines = gnome_log()
    (RESULTS / "gnome.log").write_text("\n".join(lines) + "\n")
    for ending, times in played.items():
        print(
            f"{ending}: {times} games, {confirmed[ending]} confirmed, "
            f"at most {slowest[ending]:.1f} s"
        )
    refused = sum("Failed to revoke" in line for line in lines)
    print(
        json.dumps(
            {
                "games": sum(played.values()),
                "seconds": round(time.monotonic() - started),
                "failed revokes": refused,
                "gnome alive": gnome_pid() == desktop,
                "problem": problem,
            }
        )
    )
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(main())
