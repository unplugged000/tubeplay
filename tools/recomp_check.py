"""Run recomps as a session does, without a TV and without a desktop.

    python3 tools/recomp_check.py LIBRARY OUT [KEY...]

For each recomp, or for those named, it downloads the release if needed, gets the
game past its launcher, and writes what the TV would show into OUT as PNG files. It
pauses the game, looks whether it stands still, lets it go on, saves and loads a state if
the game can, and closes it.

    --seconds N    how long the game runs before the pause (20)
    --every N      seconds between two pictures (5)
    --desktop      open a window on the desktop's second monitor instead. For
                   tools/simtv.py
    --keep         leave the settings and saves in OUT for the next time
    --try ACTIONS  find the way through a new game's launcher instead. ACTIONS is one
                   text such as "6 shot key:Return 2 shot": seconds to wait, a picture,
                   or a command of native/stage/tvstage.c with a colon for its first space.
                   Each picture also comes with the names of the game's threads

It keeps the TV's time by itself and opens no display: see TUBEPLAY_LEASE_DRY in
native/display/tvlease.c. The game's settings and saves go into OUT, never into the player's own
folders.
Only the downloaded release is shared with tubeplay. The game draws on the NVIDIA
card, and its sound is off.
"""

import argparse
import os
import re
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tubeplay.base import paths  # noqa: E402
from tubeplay.base.settings import PictureArea  # noqa: E402
from tubeplay.base.timing import CrtMode, GameTiming, TvLimits, plan_modes  # noqa: E402
from tubeplay.crt.picture import Picture, place_area  # noqa: E402
from tubeplay.games import recomps, states  # noqa: E402
from tubeplay.games.recomps import Recomp  # noqa: E402
from tubeplay.play.awake import Awake  # noqa: E402
from tubeplay.play.overlay import Overlay, capture_area  # noqa: E402
from tubeplay.play.stage import Stage, StageLaunch, StageSpec  # noqa: E402

START_SECONDS = 90.0
_RATE = re.compile(r"^\[stage\] ([\d.]+) pictures a second from the game", re.MULTILINE)


def tv_mode(refresh: float = 59.94) -> CrtMode:
    return plan_modes([GameTiming(refresh, 240)], TvLimits(), 2560, 1)[0]


def read_ppm(path: Path) -> tuple[int, int, bytes]:
    data = path.read_bytes()
    _, size, _, pixels = data.split(b"\n", 3)
    width, height = map(int, size.split())
    return width, height, pixels


def write_picture(source: Path, target: Path) -> bytes:
    """Write a TV picture as a PNG with square dots. Return its pixels."""
    width, height, pixels = read_ppm(source)
    share = width // 320
    rows = []
    for y in range(height):
        row = pixels[3 * width * y : 3 * width * (y + 1)]
        small = bytearray()
        for x in range(0, width - share + 1, share):
            part = row[3 * x : 3 * (x + share)]
            small += bytes(sum(part[c::3]) // share for c in range(3)) + b"\xff"
        rows.append(bytes(small))
    states.write_png(target, 320, height, b"".join(rows))
    return pixels


class Check:
    def __init__(
        self,
        key: str,
        spec: StageSpec,
        out: Path,
        *,
        desktop: bool,
    ) -> None:
        self.key, self.spec, self.out = key, spec, out
        mode = tv_mode(spec.refresh)
        area = place_area(PictureArea(), mode.width, mode.lines)
        self.overlay = Overlay(out / "overlay.bin")
        self.overlay.set_rects(area, capture_area(area, Picture()))
        self.stage = Stage(
            StageLaunch(
                spec=spec,
                mode=mode,
                area=area,
                picture=Picture(),
                monitor=1,
                lease=None if desktop else {"TUBEPLAY_LEASE_DRY": "1"},
                overlay=self.overlay.path,
            ),
            out / "stage",
        )
        self.shots = 0

    @classmethod
    def for_recomp(cls, recomp: Recomp, library: Path, out: Path, *, desktop: bool) -> Check:
        found = recomps.originals(library).get(recomp.key)
        if found is None:
            raise recomps.RecompError(recomps.advice(library, recomp))
        place = recomps.prepare(recomp, found, out / "saves" / recomp.key, print)
        return cls(recomp.key, StageSpec.from_recomp(recomp, place), out, desktop=desktop)

    def wait(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and self.stage.process.poll() is None:
            self.stage.tick()
            time.sleep(0.05)

    def shoot(self, name: str = "") -> bytes:
        self.shots += 1
        name = name or f"{self.shots:02d}"
        source = self.out / f"{self.key}-{name}.ppm"
        self.stage.command(f"shot {source}")
        end = time.monotonic() + 5
        while f"wrote {source}" not in self.stage.log_text() and time.monotonic() < end:
            time.sleep(0.02)
        try:
            return write_picture(source, source.with_suffix(".png"))
        finally:
            source.unlink(missing_ok=True)

    def explore(self, actions: str) -> list[str]:
        """Do one thing after the other, and show where that leads."""
        for action in actions.split():
            if action.replace(".", "", 1).isdigit():
                self.wait(float(action))
            elif action == "shot":
                self.shoot()
                tasks = Path(f"/proc/{self.stage.game_process}/task").glob("*/comm")
                names = Counter(task.read_text().strip() for task in tasks)
                print(f"   {self.key}-{self.shots:02d}.png, threads {dict(names)}")
            else:
                self.stage.command(action.replace(":", " ", 1))
        ended = self.stage.process.poll()
        return [] if ended is None else [f"it ended with {ended}: {self.stage.problem()}"]

    def try_states(self) -> list[str]:
        """Save, play on, and load. The pictures "saved" and "loaded" show the same scene."""
        state = self.out / f"{self.key}.state"
        self.stage.pause()
        self.shoot("saved")
        begun = time.monotonic()
        if not self.stage.save_state(state):
            return ["it saved no state"]
        print(f"   saved {state.stat().st_size:,} bytes in {time.monotonic() - begun:.1f} seconds")
        self.stage.resume()
        self.wait(6)
        self.shoot("played-on")
        self.stage.load_state(state)
        self.wait(2)
        self.shoot("loaded")
        return []

    def run(self, seconds: float, every: float) -> list[str]:
        """Play the game. Return what went wrong."""
        wrong = []
        begun = time.monotonic()
        while self.stage.curtain() is not None and time.monotonic() < begun + START_SECONDS:
            if self.stage.process.poll() is not None:
                break
            self.wait(0.05)
        if self.stage.curtain() is not None:
            wrong.append(f"it did not start: {self.stage.problem()}")
            if self.stage.process.poll() is None:
                self.shoot("stuck")
            return wrong
        print(f"   started after {time.monotonic() - begun:.1f} seconds")
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.wait(min(every, max(0.1, end - time.monotonic())))
            self.shoot()
        self.wait(21)  # The stage says how fast the game is every ten seconds.
        rates = [float(rate) for rate in _RATE.findall(self.stage.log_text())]
        print(f"   {rates[-1] if rates else 0:.2f} pictures a second")
        if not rates or rates[-1] < self.spec.refresh - 1:
            wrong.append("the game is too slow for the TV")
        self.stage.pause()
        time.sleep(0.5)
        token = self.overlay.request_capture()
        self.overlay.show(bytes((0, 0, 96, 255)) * (320 * 240))
        before = self.shoot("paused-1")
        time.sleep(1)
        if not self.overlay.capture_ready(token):
            wrong.append("no capture for the menu")
        if self.shoot("paused-2") != before:
            wrong.append("the game went on during the pause")
        self.overlay.hide()
        self.stage.resume()
        self.wait(2)
        if self.stage.process.poll() is not None:
            wrong.append(f"it ended after the pause: {self.stage.problem()}")
            return wrong
        if self.shoot("resumed") == before:
            print("   the picture after the pause is the same. Is it a still one?")
        if self.spec.quick_save is not None:
            wrong += self.try_states()
        begun = time.monotonic()
        self.stage.stop()
        print(f"   closed after {time.monotonic() - begun:.1f} seconds, with "
              f"{self.stage.process.returncode}")  # fmt: skip
        if "the game did not end when it was asked to" in self.stage.log_text():
            wrong.append("it had to be closed by force")
        return wrong


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("keys", nargs="*", metavar="KEY")
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--every", type=float, default=5)
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--try", dest="actions", default="")
    options = parser.parse_args()
    out = options.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.environ["TUBEPLAY_SIMULATED"] = "1"  # No sound.
    released = paths.RECOMPS
    failed = False
    awake = Awake()
    awake.start()  # As a session does. Without it, pictures take up to three times as long.
    try:
        for key in options.keys or [recomp.key for recomp in recomps.RECOMPS]:
            recomp = recomps.BY_KEY[key]
            # The program is shared unless `recomp.writes` modifies inside it.
            paths.RECOMPS = out / "recomps"
            home = paths.RECOMPS / key
            if not options.keep:
                shutil.rmtree(home, ignore_errors=True)
                shutil.rmtree(out / "saves" / key, ignore_errors=True)
            shared = recomp.family or key
            link, program = paths.RECOMPS / shared / "program", released / shared / "program"
            program.mkdir(parents=True, exist_ok=True)
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.exists():
                if recomp.writes:
                    shutil.copytree(program, link, symlinks=True)
                else:
                    link.symlink_to(program)
            print(key, flush=True)
            try:
                check = Check.for_recomp(
                    recomp, options.library.expanduser(), out, desktop=options.desktop
                )
            except recomps.RecompError as error:
                print("BAD", key, error, flush=True)
                failed = True
                continue
            try:
                if options.actions:
                    wrong = check.explore(options.actions)
                else:
                    wrong = check.run(options.seconds, options.every)
            finally:
                check.stage.stop()
            shutil.copyfile(out / "stage/stage.log", out / f"{key}.log")
            print("BAD" if wrong else "ok ", key, "; ".join(wrong), flush=True)
            failed |= bool(wrong)
    finally:
        awake.stop()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
