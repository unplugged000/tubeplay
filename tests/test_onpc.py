from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_recomps import cartridge, packed, recomp_for
from tubeplay.base import paths
from tubeplay.games import recomps
from tubeplay.games.originals import Found
from tubeplay.games.recomps import File, Recomp, RecompError
from tubeplay.play import onpc


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(paths, "RECOMPS", tmp_path / "recomps")
    return tmp_path / "library"


def installed(script: str) -> Recomp:
    """Return a recomp whose program is this shell script, as if it was downloaded before."""
    recomp = replace(
        recomp_for(packed()),
        menu_key="F1",
        opengl=True,
        files=(File("a.ini", always={"full": 1}, on_pc={"full": 0}),),
        save_files=("save.eep",),
        arguments=("--data", "{data}"),
        folder="{data}",
    )
    program = recomps.program_folder(recomp) / recomp.release.program
    program.parent.mkdir(parents=True)
    program.write_text(f"#!/bin/sh\n{script}\n")
    program.chmod(0o755)
    return recomp


def test_only_an_installed_game_with_settings_can_open(library: Path) -> None:
    assert library
    found = Found(Path("a.z64"), "")
    recomp = replace(recomp_for(packed()), menu_key="F1")
    assert not onpc.can_open(recomp, found)
    recomp = installed("")
    assert not onpc.can_open(recomp, found)  # A download that did not finish.
    recomps.program_folder(recomp).joinpath(recomps._MARK).write_text("{}")
    assert onpc.can_open(recomp, found)
    assert not onpc.can_open(recomp, None)
    assert not onpc.can_open(replace(recomp, menu_key=""), found)


def test_the_game_runs_on_the_pc_and_its_save_gets_home(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = tmp_path / "a.z64"
    game.write_bytes(cartridge("NAAE"))
    recomp = installed('echo "$@" > said; echo "$GALLIUM_DRIVER" >> said; echo x > save.eep')
    monkeypatch.setattr(recomps, "installed", lambda _: True)
    monkeypatch.setattr(recomps, "verify", lambda r: recomps.program_folder(r) / r.release.program)
    onpc.play(recomp, Found(game, ""), library)
    data = recomps.data_folder(recomp)
    assert (data / "said").read_text() == f"--data {data}\n\n"
    assert (data / "a.ini").read_text() == "full=0\n"
    other = replace(recomp, pc_arguments=("--menu",))
    onpc.play(other, Found(game, ""), library)
    assert (data / "said").read_text() == "--menu\n\n"
    assert (library / "save.eep").read_text() == "x\n"


def test_a_game_that_does_not_start(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game = tmp_path / "a.z64"
    game.write_bytes(cartridge("NAAE"))
    recomp = installed("exit 3")
    monkeypatch.setattr(recomps, "installed", lambda _: True)
    monkeypatch.setattr(recomps, "verify", lambda r: recomps.program_folder(r) / r.release.program)
    with pytest.raises(RecompError, match="stopped by itself"):
        onpc.play(recomp, Found(game, ""), library)
    # Some games crash while they close. The player has seen them run.
    monkeypatch.setattr(onpc, "TOO_SOON", -1.0)
    onpc.play(recomp, Found(game, ""), library)
