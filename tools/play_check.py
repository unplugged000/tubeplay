"""Drive a whole session on the simulated TV with a virtual gamepad.

    python3 tools/simtv.py -- python3 tools/play_check.py LIBRARY OUTPUT SYSTEM...

For each system folder named, it opens the first game from the TV browser,
takes a screenshot, opens and closes the in-game menu with Home and with
Select+Start, saves a state, and closes the game from the menu.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tests.virtual_pad import VirtualPad  # noqa: E402
from tools.simtv import screenshot  # noqa: E402
from tubeplay.games.library import Library  # noqa: E402
from tubeplay.games.systems import BY_FOLDER  # noqa: E402
from tubeplay.input.evdev import EV_ABS, EV_KEY  # noqa: E402

SOUTH, EAST, NORTH, SELECT, START, HOME = 0x130, 0x131, 0x134, 0x13A, 0x13B, 0x13C
HAT_X, HAT_Y = 16, 17
# tubeplay's in-game menu: Resume, Save State, Load State, [Change Disc], [Cheats],
# [Core Options], Settings, Console Reset, Relaunch, Close Game. Which entries a game has in
# the middle depends on its discs and its cheat files, so the walk counts from the
# end: the cursor goes around from Resume to Close Game.
LOAD_TO_CLOSE, CLOSE_TO_OPTIONS = 3, 4


class Driver:
    def __init__(self, library: Path, output: Path) -> None:
        self.output = output
        home = output / "home"
        # Mirror roms/ and bios/ into OUTPUT/home/library so saves never touch LIBRARY.
        isolated = home / "library"
        isolated.mkdir(parents=True, exist_ok=True)
        for sub in ("roms", "bios"):
            link, target = isolated / sub, library / sub
            if link.is_symlink():
                link.unlink()
            if target.exists():
                link.symlink_to(target)
        (isolated / "saves").mkdir(exist_ok=True)
        self.library = isolated
        self.data_home = Path(os.environ.get("TUBEPLAY_TEST_DATA", str(home / "data")))
        env = os.environ | {
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_DATA_HOME": str(self.data_home),
            "XDG_STATE_HOME": str(home / "state"),
        }
        (home / "config/tubeplay").mkdir(parents=True, exist_ok=True)
        chosen = home / "config/tubeplay/settings.json"
        chosen.write_text(json.dumps({"library": str(self.library), "gba_picture": "full"}))
        self.log = home / "state/tubeplay/retroarch/retroarch.log"
        self.pad = VirtualPad(ids=(3, 0x045E, 0x028E, 0x0999))
        self.status = output / "status.txt"
        with self.status.open("wb") as out:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "tubeplay", "session"],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
            )

    def state(self) -> str:
        lines = self.status.read_text().splitlines()
        return str(json.loads(lines[-1])["state"]) if lines else ""

    def wait_for(self, state: str, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while self.state() != state:
            if time.monotonic() > deadline or self.process.poll() is not None:
                raise TimeoutError(f"waited for {state!r}: {self.status.read_text()}")
            time.sleep(0.05)

    def processor_time(self) -> float:
        fields = Path(f"/proc/{self.process.pid}/stat").read_text().rpartition(")")[2].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")

    def down(self, times: int) -> None:
        for _ in range(times):
            self.pad.push(HAT_Y, 1, 0.05)

    def up(self, times: int) -> None:
        for _ in range(times):
            self.pad.push(HAT_Y, -1, 0.05)

    def shot(self, name: str) -> None:
        wanted = os.environ.get("TUBEPLAY_TEST_SHOTS")
        if wanted and name.rpartition("-")[2] not in wanted.split(","):
            return
        screenshot(self.output / f"{name}.png")

    def log_text(self) -> str:
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    def play(self, position: int, name: str) -> None:
        self.down(position + 2)  # Favorites and Recents come first.
        self.pad.tap(EAST)
        time.sleep(0.3)
        self.pad.tap(NORTH)
        time.sleep(0.2)
        self.shot(f"{name}-list")
        self.pad.tap(EAST)
        self.wait_for("starting game", 10)
        time.sleep(2.5)
        self.shot(f"{name}-notice")
        self.wait_for("playing", 30)
        time.sleep(2.5)
        before, start = self.processor_time(), time.monotonic()
        time.sleep(1)
        busy = (self.processor_time() - before) / (time.monotonic() - start)
        if busy > 0.1:
            raise TimeoutError(f"the TV browser uses {busy:.0%} of a processor during a game")
        self.shot(f"{name}-game")
        self.pad.tap(HOME)
        time.sleep(0.6)
        self.shot(f"{name}-menu")
        self.pad.tap(HOME)
        time.sleep(0.4)
        self.pad.send(EV_KEY, SELECT, 1)
        self.pad.tap(START)
        self.pad.send(EV_KEY, SELECT, 0)
        time.sleep(0.6)
        self.shot(f"{name}-menu2")
        self.down(1)  # Save State.
        self.pad.tap(EAST)
        time.sleep(0.4)
        self.pad.tap(EAST)  # Save Slot 0.
        time.sleep(1.0)
        self.shot(f"{name}-menu3")
        states_dir = self.library / "saves" / name / "tubeplay"
        if not list(states_dir.glob("*.state")):
            raise TimeoutError("no save state was written")
        if not list(states_dir.glob("*.state.png")):
            raise TimeoutError("no save state screenshot was written")
        self.pad.tap(SOUTH)  # Back to main in-game menu.
        time.sleep(0.3)
        self.down(1)  # Load State.
        self.pad.tap(EAST)
        time.sleep(0.4)
        self.shot(f"{name}-load")
        self.pad.tap(SOUTH)  # Back to main in-game menu, at Load State.
        time.sleep(0.3)
        self.up(LOAD_TO_CLOSE)
        if BY_FOLDER[name].offered:
            self.change_option(name)
        self.pad.tap(EAST)  # Close Game asks once.
        time.sleep(0.3)
        self.shot(f"{name}-sure")
        self.pad.tap(EAST)
        self.wait_for("browsing", 8)
        time.sleep(1)
        (self.output / f"{name}.log").write_text(self.log_text())
        choices = self.data_home / f"tubeplay/core-options/{name}.cfg"
        if BY_FOLDER[name].offered and not choices.is_file():
            raise TimeoutError("the core options were not saved")
        self.shot(f"{name}-after")
        self.pad.tap(SOUTH)
        time.sleep(0.2)
        for _ in range(position + 2):
            self.pad.push(HAT_Y, -1, 0.05)

    def change_option(self, name: str) -> None:
        """Change the first core option in tubeplay's menu, from Close Game and back to it."""
        self.up(CLOSE_TO_OPTIONS)
        self.pad.tap(EAST)
        time.sleep(0.4)
        self.pad.push(HAT_X, 1, 0.05)
        time.sleep(0.4)
        self.shot(f"{name}-options")
        self.pad.tap(SOUTH)  # Back to tubeplay's main in-game menu (at Core Options).
        time.sleep(0.3)
        self.down(CLOSE_TO_OPTIONS)
        self.shot(f"{name}-menu4")

    def close(self) -> None:
        self.pad.send(EV_ABS, HAT_Y, 0)
        self.process.terminate()
        try:
            self.process.wait(8)
        finally:
            self.process.kill()
            self.pad.close()


def main() -> None:
    library, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    output.mkdir(parents=True, exist_ok=True)
    folders = [system.folder for system in Library(library).systems()]
    if os.environ.get("TUBEPLAY_TEST_CORNER"):
        # The TV at the far corner of a 200% monitor. See placement_check.py.
        from tools.display_check import simulated_tv
        from tools.placement_check import join_desktop
        from tubeplay.crt.display import Display, State

        State.tv = simulated_tv  # type: ignore[assignment,method-assign]
        join_desktop(Display())
    driver = Driver(library, output)
    failed = False
    try:
        driver.wait_for("browsing", 10)
        time.sleep(0.5)
        driver.shot("home")
        for name in sys.argv[3:]:
            try:
                driver.play(folders.index(name), name)
                print("ok ", name, flush=True)
            except TimeoutError as error:
                failed = True
                print("BAD", name, error, flush=True)
                driver.shot(f"{name}-failed")
                break
    finally:
        driver.close()
    print(driver.status.read_text())
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
