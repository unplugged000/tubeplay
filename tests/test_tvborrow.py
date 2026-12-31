"""native/display/tvborrow.c, without borrowing anything. tools/vm tests it with a real GNOME."""

import os
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tubeplay.base import paths
from tubeplay.base.settings import PictureArea
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt.picture import Picture, place_area
from tubeplay.play import retroarch, stage
from tubeplay.play.retroarch import Launch, RetroArch
from tubeplay.play.stage import Stage, StageLaunch, StageSpec

PROJECT = Path(__file__).parent.parent
STUBBORN = "trap '' TERM; echo ready; while :; do sleep 0.05; done"


@pytest.fixture(scope="module")
def tvborrow() -> Path:
    subprocess.run(["make", "-s", "build/tvborrow"], cwd=PROJECT, check=True, capture_output=True)
    return PROJECT / "build/tvborrow"


def start(tvborrow: Path, script: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [tvborrow, "sh", "-c", script],
        env=os.environ | {"TUBEPLAY_LEASE_DRY": "1"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


def gone(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if "\nState:\tZ" in Path(f"/proc/{pid}/status").read_text():
                return True
        except OSError:
            return True
        time.sleep(0.02)
    return False


@pytest.mark.usefixtures("tvborrow")  # It makes the protocol's files in build/.
def test_the_tvs_dithering_is_put_back(tmp_path: Path) -> None:
    program = tmp_path / "test_tvborrow"
    build = PROJECT / "build"
    flags = subprocess.run(
        ["pkg-config", "--cflags", "libdrm"], check=True, capture_output=True, text=True
    ).stdout.split()
    subprocess.run(
        [
            *("cc", "-g", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined"),
            *("-fno-sanitize-recover=all", "-Wl,--allow-shlib-undefined", "-o", program),
            *(PROJECT / "tests/native/test_tvborrow.c", build / "drm-lease-v1.c"),
            *("-I", str(build), *flags, "-lwayland-client"),
        ],
        check=True,
    )
    subprocess.run([program], check=True, timeout=10)


@pytest.mark.parametrize(("script", "code"), [("exit 7", 7), ("kill -SEGV $$", 128 + 11)])
def test_it_ends_with_the_games_exit_code(tvborrow: Path, script: str, code: int) -> None:
    assert start(tvborrow, script).wait(5) == code


def test_commands_reach_the_game(tvborrow: Path) -> None:
    game = start(tvborrow, "read line; echo got $line")
    assert game.communicate("QUIT\n", timeout=5)[0] == "got QUIT\n"


def test_a_game_that_ignores_sigterm_is_killed(tvborrow: Path) -> None:
    game = start(tvborrow, STUBBORN)
    assert game.stdout is not None
    assert game.stdout.readline() == "ready\n"
    game.terminate()
    assert game.wait(6) == 128 + signal.SIGKILL


@pytest.mark.parametrize("killed", ["session", "tvborrow"])
def test_a_game_ends_with_the_program_that_started_it(tvborrow: Path, killed: str) -> None:
    script = "echo $PPID $$; exec sleep 30"
    code = (
        "import subprocess, sys, time;"
        "subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL); time.sleep(30)"
    )
    owner = subprocess.Popen(
        [sys.executable, "-c", code, tvborrow, "sh", "-c", script],
        env=os.environ | {"TUBEPLAY_LEASE_DRY": "1"},
        stdout=subprocess.PIPE,
        text=True,
    )
    assert owner.stdout is not None
    borrower, game = map(int, owner.stdout.readline().split())
    if killed == "tvborrow":
        os.kill(borrower, signal.SIGKILL)
    else:
        owner.kill()
    try:
        assert gone(game, 5)
        assert gone(borrower, 5)
    finally:
        owner.kill()
        owner.wait()


def test_it_says_why_it_cannot_borrow_and_starts_nothing(tvborrow: Path, tmp_path: Path) -> None:
    status = tmp_path / "lease"
    env = os.environ | {"WAYLAND_DISPLAY": "no-such-desktop", "TUBEPLAY_LEASE_STATUS": str(status)}
    env.pop("WAYLAND_SOCKET", None)
    result = subprocess.run(
        [tvborrow, "echo", "started"], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert status.read_text().startswith("failed: there is no Wayland desktop")


@pytest.mark.parametrize("runner", ["retroarch", "stage"])
def test_tubeplay_never_kills_tvborrow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: str
) -> None:
    native = tmp_path / "native"
    native.mkdir()
    fake = native / "tvborrow"
    fake.write_text(f"#!/bin/sh\n{STUBBORN}\n")
    fake.chmod(0o755)
    monkeypatch.setattr(paths, "NATIVE", native)
    monkeypatch.setattr(retroarch, "GIVE_BACK_SECONDS", 0.2)
    monkeypatch.setattr(stage, "GIVE_BACK_SECONDS", 0.2)
    monkeypatch.setattr(stage, "STOP_SECONDS", 0.1)
    mode = make_mode(GameTiming(60, 240))
    area = place_area(PictureArea(), mode.width, mode.lines)
    game: RetroArch | Stage
    if runner == "retroarch":
        game = RetroArch(
            Launch(
                core=tmp_path / "core.so",
                content=None,
                mode=mode,
                area=area,
                picture=Picture(),
                monitor=0,
                saves=tmp_path / "saves",
                states=tmp_path / "states",
                bios=tmp_path,
                lease={},
            ),
            tmp_path / "ra",
        )
    else:
        game = Stage(
            StageLaunch(
                spec=StageSpec(program=tmp_path / "game", folder=str(tmp_path)),
                mode=mode,
                area=area,
                picture=Picture(),
                lease={},
            ),
            tmp_path / "stage",
        )
    try:
        assert os.getpgid(game.process.pid) == game.process.pid, (
            f"{runner} must run tvborrow in its own process group so session cleanup "
            "cannot SIGKILL it and crash GNOME (ADR 0005)."
        )
        output = game.answers if isinstance(game, RetroArch) else game.log
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and "ready" not in output.read_text(errors="replace"):
            time.sleep(0.01)
        assert "ready" in output.read_text(errors="replace")
        game.stop(0.1)
        assert game.process.poll() is None, (
            f"{runner}.stop() must never SIGKILL tvborrow while holding a DRM lease (ADR 0005)."
        )
        assert not game.returned_tv()
        game.lease.write_text("returned\n")
        assert game.returned_tv()
    finally:
        game.process.kill()
        game.process.wait()


def test_the_game_gets_the_priority_and_not_tvborrow(
    tvborrow: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raised: list[int] = []
    monkeypatch.setattr(retroarch, "raise_priority", raised.append)
    game = RetroArch.__new__(RetroArch)
    mode = make_mode(GameTiming(59.94, 240))
    area = place_area(PictureArea(), mode.width, mode.lines)
    nowhere = Path("/nonexistent")
    launch = Launch(nowhere, None, mode, area, Picture(), 0, nowhere, nowhere, nowhere)
    child = start(tvborrow, "echo $$; read line")
    game.process = child  # type: ignore[assignment]
    assert child.stdout is not None
    inner = int(child.stdout.readline())
    game.launch = replace(launch, lease={})
    game.go_first()
    game.launch = launch
    game.go_first()
    child.communicate("\n", timeout=5)
    game.launch = replace(launch, lease={})
    game.go_first()  # The game has ended.
    assert raised == [inner, child.pid]
