"""Play the end-to-end tests, each in a sandbox of its own.

    ./check --e2e                          all the written ones
    ./check --e2e play tuner               some of them, by name
    ./check --e2e --random 24              random buttons, in 24 different Libraries
    ./check --e2e --faults                 a game is played, and one thing goes wrong: at each
                                           step, in each way
    ./check --e2e --against main           also compare what the player sees and what other
                                           programs are told with those of another commit

A sandbox (bwrap) has no devices, no network, no sudo, and nothing of the player's. It can
write into one folder, build/e2e/NAME. Look there after a failure: `trace.json` has all that
happened, `stderr.txt` the program's log, and there is a picture for each step.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
sys.path.insert(0, str(PROJECT))

from tests.e2e import scenarios  # noqa: E402
from tests.e2e.compare import differences  # noqa: E402

# The sandbox has a /tmp of its own.
ROOM, PAD = "/tmp/room", "/tmp/fakepad.so"  # noqa: S108
OUT = PROJECT / "build/e2e"
# The programs that a sandbox needs, and the Ubuntu package of each.
NEEDED = {"bwrap": "bubblewrap", "Xvfb": "xvfb", "dbus-daemon": "dbus-daemon", "gcc": "gcc"}
# Much more than any of them takes.
SECONDS = 240
# The last ones come after the end. Then nothing goes wrong at all.
FAULT_STEPS = 40


def sandbox(project: Path, out: Path, name: str) -> list[str]:
    """Return the command that plays one test with the tubeplay in `project`."""
    build = project / "build"
    # The stage of a recomp is a program of the project's own, so its stand-in lies over it.
    over = ["--ro-bind", str(HERE / "programs.py"), str(build / "tvstage")]
    if name == "no_library":  # Something lies over it that is no file.
        over += ["--ro-bind", "/dev/null", str(build / "tvlease.so")]
    helper = project / "tubeplay/crt/helper.py"
    return [
        *("bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"),
        *(
            "--tmpfs",
            "/run",
            "--tmpfs",
            "/home",
            "--tmpfs",
            "/root",
            "--tmpfs",
            str(Path(ROOM).parent),
        ),
        *("--tmpfs", "/usr/local", "--dir", ROOM, "--dir", str(Path(ROOM).with_name(".X11-unix"))),
        *("--ro-bind", str(project), str(project), *over),
        *("--ro-bind", str(helper), "/usr/local/libexec/tubeplay-helper"),
        *("--ro-bind", str(HERE), str(HERE), "--bind", str(out), str(out)),
        *("--ro-bind", str(OUT / "fakepad.so"), PAD),
        *("--unshare-pid", "--unshare-net", "--die-with-parent", "--clearenv"),
        *("--setenv", "E2E_ROOM", ROOM, "--setenv", "E2E_FAKEPAD", PAD),
        *("--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8"),
        *("--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--chdir", str(project)),
        *("/usr/bin/python3", str(HERE / "inside.py"), str(out), name),
    ]


def play(project: Path, out: Path, name: str) -> str:
    """Play one test. Return what went wrong, or nothing."""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    try:
        done = subprocess.run(
            sandbox(project, out, name),
            capture_output=True,
            text=True,
            timeout=SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"it takes longer than {SECONDS} seconds"
    return (done.stdout + done.stderr[-2000:]).strip() if done.returncode else ""


def other_version(commit: str) -> Path:
    """Return a folder with another commit of this project."""
    folder = OUT / "other"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    files = subprocess.run(
        ["git", "archive", "--format=tar", commit], cwd=PROJECT, stdout=subprocess.PIPE, check=True
    )
    subprocess.run(["tar", "-x", "-C", str(folder)], input=files.stdout, check=True)
    subprocess.run(["make", "-s"], cwd=folder, check=True)
    return folder


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="./check --e2e",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("name", nargs="*")
    parser.add_argument("--random", type=int, default=0, metavar="COUNT")
    parser.add_argument("--faults", action="store_true")
    parser.add_argument("--against", metavar="COMMIT")
    parser.add_argument("--repeat", type=int, default=1, help="to find one that fails now and then")
    # Each keeps two or three programs busy. With too many at once, they wait for each other.
    parser.add_argument("--jobs", type=int, default=max(2, (os.process_cpu_count() or 2) * 2 // 3))
    asked = parser.parse_args()
    missing = [package for program, package in NEEDED.items() if not shutil.which(program)]
    if missing:
        raise SystemExit(f"These are missing: sudo apt install {' '.join(missing)}")
    subprocess.run(["make", "-s"], cwd=PROJECT, check=True)
    OUT.mkdir(parents=True, exist_ok=True)
    pad = [str(OUT / "fakepad.so"), str(HERE / "fakepad.c")]
    subprocess.run(["gcc", "-O2", "-shared", "-fPIC", "-o", *pad], check=True)

    unknown = [name for name in asked.name if name not in scenarios.SCENARIOS]
    if unknown:
        there = ", ".join(scenarios.SCENARIOS)
        raise SystemExit(f"no such test: {', '.join(unknown)}. There are: {there}")
    names = asked.name or ([] if asked.random or asked.faults else list(scenarios.SCENARIOS))
    names += [f"random {seed}" for seed in range(1, asked.random + 1)]
    if asked.faults:
        steps = range(1, FAULT_STEPS + 1)
        names += [f"fault {at} {what}" for at in steps for what in scenarios.FAULTS]
    other = other_version(asked.against) if asked.against else None

    def job(one: tuple[str, int]) -> str:
        name, time_number = one
        folder = f"{name} {time_number}" if time_number else name
        if other is None:
            return play(PROJECT, OUT / folder, name)
        # At the same time, because some of what they show and write is the date.
        with ThreadPoolExecutor(2) as both:
            before = both.submit(play, other, OUT / "before" / folder, name)
            now = both.submit(play, PROJECT, OUT / folder, name)
        problems = [before.result() and f"with {asked.against}: {before.result()}", now.result()]
        problems += differences(OUT / "before" / folder, OUT / folder)
        return "\n".join(filter(None, problems))

    began, failed = time.monotonic(), 0
    jobs = [(name, number) for number in range(asked.repeat) for name in names]
    with ThreadPoolExecutor(asked.jobs // (1 if other is None else 2) or 1) as pool:
        for (name, _), problem in zip(jobs, pool.map(job, jobs), strict=True):
            if problem:
                failed += 1
                print(f"FAILED {name}", *(f"    {line}" for line in problem.splitlines()), sep="\n")
            elif len(jobs) < 60:
                print(f"ok     {name}", flush=True)
    print(f"{len(jobs) - failed} of {len(jobs)} passed in {time.monotonic() - began:.0f} s")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
