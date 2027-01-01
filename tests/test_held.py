"""Who keeps the TV on: session.Held, the real helper at the other end, and tvborrow.

Only sudo and the graphics card are stand-ins. The helper is a program of its own here, as
it is on the player's PC.
"""

import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_helper import EDID, root, status
from tests.test_tvborrow import gone, tvborrow
from tubeplay.crt import helper
from tubeplay.play import session
from tubeplay.play.session import Held, SessionError

__all__ = ["root", "tvborrow"]  # Fixtures.

# The real program, with other files than /sys, a connector that answers, and less patience.
HAND_BACK = 0.8
HELPER = """
import sys
from pathlib import Path
from tubeplay.crt import helper
def switch(output, state):
    (output.sysfs / "status").write_text("connected" if state == "detect" else state)
helper.Output.switch = switch
helper.LOCK_SECONDS, helper.HAND_BACK_SECONDS = 0.5, 0.8
root, real = Path(sys.argv.pop(1)), helper.run
helper.run = lambda arguments: real(arguments, root)
sys.exit(helper.main())
"""
# A session: it switches the TV on, lends it to a game, and waits to be killed.
SESSION = """
import os, subprocess, sys, time
from tests.test_held import use
from tubeplay.play import session
root, edid, *game = sys.argv[1:]
use(root)
held = session.Held()
held.load(bytes.fromhex(edid))
if game:
    subprocess.Popen(
        game,
        env=os.environ | {"TUBEPLAY_HOLD_FD": str(held.file), "TUBEPLAY_LEASE_DRY": "1"},
        pass_fds=[held.file],
        process_group=0,
    )
print("on", flush=True)
time.sleep(60)
"""


def use(root: str) -> None:
    """Let this program use the stand-in files."""
    command = [sys.executable, "-c", HELPER, root]
    session.helper_command = lambda *arguments: [*command, *arguments]


@pytest.fixture
def standin(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(session, "helper_command", session.helper_command)  # Put it back later.
    use(str(root))
    return root


def until_off(root: Path, seconds: float) -> float:
    """Return how long the TV stayed on."""
    began = time.monotonic()
    while status(root) != "off":
        assert time.monotonic() - began < seconds, "the TV is still on"
        time.sleep(0.02)
    return time.monotonic() - began


def test_a_session_has_the_tv_alone_and_switches_it_off_at_once(
    standin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    assert status(standin) == "off"
    for _ in range(2):
        held.load(EDID)
        assert status(standin) == "connected"
    assert session.run_helper("status")["state"] == "connected"
    monkeypatch.setattr(session, "HELPER_SECONDS", 10)
    with pytest.raises(SessionError, match="another tubeplay session"):
        Held()
    assert status(standin) == "connected"
    began = time.monotonic()
    assert held.release() == held.release() == ""
    assert time.monotonic() - began < 1
    assert status(standin) == "off"
    Held().release()


def test_what_the_helper_refuses_has_its_reason_and_leaves_the_tv_off(standin: Path) -> None:
    held = Held()
    held.load(EDID)
    with pytest.raises(SessionError, match="wrong checksum"):
        held.load(EDID[:-1] + bytes([EDID[-1] ^ 1]))
    assert status(standin) == "off"
    assert held.release() == ""  # It was told already.


def test_a_helper_that_hangs_is_not_waited_for(
    standin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    held.helper.send_signal(signal.SIGSTOP)
    monkeypatch.setattr(session, "HELPER_SECONDS", 0.2)
    with pytest.raises(SessionError, match="did not answer"):
        held.load(EDID)
    assert held.release() == session.NO_ANSWER
    held.helper.kill()
    held.helper.wait()
    assert standin.exists()


def start(root: Path, *game: object) -> subprocess.Popen[bytes]:
    command = [sys.executable, "-c", SESSION, str(root), EDID.hex(), *map(str, game)]
    running = subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True)
    assert running.stdout is not None
    assert running.stdout.readline() == b"on\n"
    assert status(root) == "connected"
    return running


@pytest.mark.parametrize("number", [signal.SIGKILL, signal.SIGSEGV, signal.SIGTERM])
def test_the_tv_goes_off_when_a_session_dies_in_any_way(root: Path, number: int) -> None:
    running = start(root)
    running.send_signal(number)
    running.wait()
    assert until_off(root, 5) >= HAND_BACK - 0.3


def test_the_tv_stays_on_until_a_game_has_given_it_back(
    root: Path, tvborrow: Path, tmp_path: Path
) -> None:
    """The session is gone, but GNOME still has to hear from tvborrow."""
    about = tmp_path / "game"
    script = f"""
        echo "${{TUBEPLAY_HOLD_FD-none}} $PPID" > {about}.new; ls /proc/self/fd >> {about}.new
        mv {about}.new {about}
        trap 'sleep 1; exit' TERM; while :; do sleep 0.05; done
    """
    running = start(root, tvborrow, "sh", "-c", script)
    while not about.exists():
        time.sleep(0.02)
    name, borrower = about.read_text().split()[:2]
    assert name == "none"
    assert len(about.read_text().split()[2:]) == 4  # Nor the file itself: 0, 1, 2 and the folder.
    running.kill()
    running.wait()
    assert until_off(root, 10) >= 1 + HAND_BACK - 0.3
    assert gone(int(borrower), 0.1)


def test_cleaning_up_after_a_dead_session_waits_for_its_helper(standin: Path) -> None:
    running = start(standin)
    running.kill()
    session.clean_up(running)
    assert status(standin) == "off"


def test_an_outdated_helper_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its refusals could be older than what tubeplay sends, and it may not know `hold`."""
    installed = tmp_path / "helper"
    monkeypatch.setattr(session, "HELPER", str(installed))
    with pytest.raises(SessionError, match=r"not installed yet. Run ./install\.sh"):
        session.helper_command("hold")
    ours = Path(helper.__file__).read_bytes()
    installed.write_bytes(ours + b"# Another version.\n")
    with pytest.raises(SessionError, match=r"Run ./install\.sh again"):
        session.helper_command("hold")
    installed.write_bytes(ours)
    assert session.helper_command("hold") == ["sudo", "-n", str(installed), "hold"]
    monkeypatch.setenv("TUBEPLAY_SIMULATED", "1")
    with pytest.raises(SessionError, match="simulated"):
        session.helper_command("hold")


def test_the_installer_allows_what_a_session_asks_for() -> None:
    """Without a password, and nothing else."""
    text = (Path(helper.__file__).parents[2] / "install.sh").read_text()
    rule = next(line for line in text.splitlines() if "NOPASSWD:" in line)
    allowed = [part.split("$HELPER ")[1] for part in rule.split("NOPASSWD:")[1].split(",")]
    assert allowed == ["hold", "unload", "status", "guard on", "guard off"]
