"""Run a program in a private headless GNOME session with a simulated TV.

The session has two virtual monitors: an ordinary one, and a 2560x240 one that
stands in for the TV output. It never touches the real desktop or its outputs.

The virtual monitors have no real refresh, and frames that wait for one stall.
TUBEPLAY_SIMULATED tells tubeplay to pace games by their own clock instead. So
this tool cannot show how smooth the picture is or measure input lag.

A session is a whole desktop, so only one runs at a time, inside a group with a
memory limit. When the program ends, everything left in the group is stopped.

A screenshot has both monitors side by side, the TV to the right and at the top.
The TV browser's picture is there. A game's window is drawn 100 lines lower, so
look for the first line of the picture before cutting it out.

    python3 tools/simtv.py --shot 6:build/browser.png -- python3 -m tubeplay session
"""

import argparse
import fcntl
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

MEMORY_LIMIT = "4G"
DISPLAY_NAME = f"tubeplay-sim-{os.getpid()}"
INNER = "--inner"
DOCK = """[org/gnome/shell/extensions/dash-to-dock]
multi-monitor=true
dock-position='BOTTOM'
"""
# A session bus that starts no services. The desktop's helpers, such as the
# accessibility bus and the calendar, use memory and crash when the session ends.
BUS = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:tmpdir=/tmp</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def wait_for_shell(timeout: float = 20.0) -> None:
    """Wait until the shell answers on the private session bus."""
    deadline = time.monotonic() + timeout
    command = [
        *("gdbus", "call", "--session", "--timeout", "2"),
        *("--dest", "org.gnome.Mutter.DisplayConfig"),
        *("--object-path", "/org/gnome/Mutter/DisplayConfig"),
        *("--method", "org.gnome.Mutter.DisplayConfig.GetCurrentState"),
    ]
    while time.monotonic() < deadline:
        if subprocess.run(command, capture_output=True, check=False).returncode == 0:
            return
        time.sleep(0.3)
    raise TimeoutError("the headless GNOME session did not start")


def leave_overview() -> None:
    """Close the Activities overview, which a new session opens with.

    GNOME slows down every window behind it to about one frame per second.
    """
    subprocess.run(
        [
            *("gdbus", "call", "--session", "--dest", "org.gnome.Shell"),
            *("--object-path", "/org/gnome/Shell"),
            *("--method", "org.freedesktop.DBus.Properties.Set"),
            *("org.gnome.Shell", "OverviewActive", "<false>"),
        ],
        check=True,
        capture_output=True,
    )


def screenshot(path: Path) -> None:
    """Save both simulated monitors, side by side, as one PNG."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            *("gdbus", "call", "--session", "--dest", "org.gnome.Shell.Screenshot"),
            *("--object-path", "/org/gnome/Shell/Screenshot"),
            *("--method", "org.gnome.Shell.Screenshot.Screenshot"),
            *("false", "false", str(path.resolve())),
        ],
        check=True,
        capture_output=True,
    )


def run_inner(options: argparse.Namespace) -> int:
    """Start the shell, run the program, take the screenshots."""
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    # Unsafe mode only opens the screenshot call, inside this private session.
    shell = subprocess.Popen(
        [
            *("gnome-shell", "--headless", "--unsafe-mode", "--wayland", "--no-x11"),
            *(("--mode=ubuntu",) if options.dock else ()),
            *("--wayland-display", DISPLAY_NAME),
            *("--virtual-monitor", options.desktop, "--virtual-monitor", options.tv),
        ],
        env=env,
    )
    program: subprocess.Popen[bytes] | None = None
    try:
        wait_for_shell()
        time.sleep(1.5)
        leave_overview()
        time.sleep(0.5)
        started = time.monotonic()
        program = subprocess.Popen(
            options.program,
            env={**env, "WAYLAND_DISPLAY": DISPLAY_NAME},
            stdout=int(os.environ["SIMTV_OUTPUT"]),
            stderr=int(os.environ["SIMTV_OUTPUT"]),
            start_new_session=True,
        )
        for shot in sorted(options.shot, key=lambda s: float(s.split(":", 1)[0])):
            at, _, path = shot.partition(":")
            time.sleep(max(0.0, started + float(at) - time.monotonic()))
            screenshot(Path(path))
        if options.stop_after is None:
            return program.wait(options.timeout)
        time.sleep(max(0.0, started + options.stop_after - time.monotonic()))
        return 0
    finally:
        if program is not None and program.poll() is None:
            os.killpg(program.pid, signal.SIGTERM)
            try:
                program.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(program.pid, signal.SIGKILL)
        shell.terminate()
        shell.wait(10)
        os.write(int(os.environ["SIMTV_OUTPUT"]), memory_report().encode())


def memory_report() -> str:
    """Say how much memory the session's group used at most."""
    group = Path("/proc/self/cgroup").read_text().strip().partition("::")[2]
    peak = int((Path("/sys/fs/cgroup") / group.lstrip("/") / "memory.peak").read_text())
    return f"[simtv] peak memory {peak / 1e9:.1f} GB\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tv", default="2560x240@60")
    parser.add_argument("--desktop", default="1920x1080")
    parser.add_argument("--shot", action="append", default=[], metavar="SECONDS:PATH")
    parser.add_argument("--stop-after", type=float, metavar="SECONDS")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--dock", action="store_true", help="show Ubuntu's dock on every monitor")
    parser.add_argument("--log", default="build/simtv.log")
    parser.add_argument("--output", help="write what the program prints to this file")
    parser.add_argument(INNER, action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("program", nargs="+")
    options = parser.parse_args()
    if options.inner:
        return run_inner(options)
    log = Path(options.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    # The session's own messages go to the log. The program keeps our output.
    output = (
        os.open(options.output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        if options.output
        else os.dup(1)
    )
    unit = f"simtv-{os.getpid()}.scope"
    # Clean up below also when this program is told to end early.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    # One for the whole computer: copies of the project share its memory.
    lock = os.open(Path(os.environ["XDG_RUNTIME_DIR"], "tubeplay-simtv.lock"), os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    with tempfile.TemporaryDirectory(prefix="simtv-") as config, log.open("wb") as log_file:
        bus = Path(config) / "bus.conf"
        bus.write_text(BUS)
        dock = Path(config) / "glib-2.0/settings/keyfile"
        dock.parent.mkdir(parents=True)
        dock.write_text(DOCK)
        try:
            return subprocess.run(
                [
                    *("systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}"),
                    *(f"--property=MemoryMax={MEMORY_LIMIT}", "--property=MemorySwapMax=0"),
                    *(
                        "dbus-run-session",
                        "--config-file",
                        str(bus),
                        "--",
                        sys.executable,
                        __file__,
                        INNER,
                        *sys.argv[1:],
                    ),
                ],
                env={
                    **os.environ,
                    "XDG_CONFIG_HOME": config,
                    "SIMTV_OUTPUT": str(output),
                    "TUBEPLAY_SIMULATED": "1",
                    "GTK_A11Y": "none",
                    # Settings come from the file above, never from the player's own.
                    "GSETTINGS_BACKEND": "keyfile",
                    "NO_AT_BRIDGE": "1",
                },
                stdout=log_file,
                stderr=log_file,
                pass_fds=[output],
                check=False,
            ).returncode
        finally:
            # Everything in the group is ours and disposable, so do not wait for it.
            stop = ["systemctl", "--user", "kill", "--signal=KILL", unit]
            subprocess.run(stop, capture_output=True, timeout=30, check=False)


if __name__ == "__main__":
    sys.exit(main())
