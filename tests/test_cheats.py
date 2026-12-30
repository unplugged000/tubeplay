"""Cheat files, the cheats that are on, and the download of the database."""

import io
import re
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from tubeplay.games import cheats, cores
from tubeplay.games.cheats import Cheat, CheatError
from tubeplay.games.library import Library
from tubeplay.games.systems import BY_FOLDER, SYSTEMS

SNES = "Nintendo - Super Nintendo Entertainment System"
MEGA_DRIVE = "Sega - Mega Drive - Genesis"


def test_a_cheat_file_is_read_as_retroarch_writes_it() -> None:
    text = """cheats = 4

cheat0_desc = "Infinite Lives"
cheat0_code = "7E0DBE:63"
cheat0_enable = false

cheat1_desc = "Start with   9 Lives"
cheat1_code = "DDB4-6F07+D4B4-6F07"
cheat1_enable = true
cheat2_code = "C0DE"
cheat3_desc = "No code"
cheat3_code = ""
"""
    assert cheats.parse(text) == [
        Cheat("Infinite Lives", "7E0DBE:63"),
        Cheat("Start with 9 Lives", "DDB4-6F07+D4B4-6F07"),  # One cheat of two codes.
        Cheat("Cheat 3", "C0DE"),
    ]
    # A file of the database can name the device its codes are for.
    assert cheats.parse(text, "Game Genie")[0] == Cheat("Infinite Lives (Game Genie)", "7E0DBE:63")
    # Without quotes, and in any order.
    loose = 'cheat7_code = AB12\ncheat7_desc = Later\n  cheat2_code="CD34"'
    assert cheats.parse(loose) == [Cheat("Cheat 3", "CD34"), Cheat("Later", "AB12")]
    assert cheats.parse("") == cheats.parse("cheats = 0\nnothing = here") == []


def test_cheats_that_no_core_can_run_are_left_out() -> None:
    # RetroArch runs a cheat with a handler itself: the database's rumble and arcade files.
    rumble = (
        'cheat0_address = "6221"\ncheat0_code = ""\ncheat0_desc = "Rumble"\ncheat0_handler = "1"'
    )
    assert cheats.parse(rumble) == []
    # Skipped entries (handler, missing/empty/bad code) must not hide later valid cheats.
    mixed = (
        'cheat0_code = "AB12"\ncheat0_handler = "1"\n'
        'cheat1_desc = "Desc only"\n'
        'cheat2_code = "BAD%n"\n'
        'cheat3_code = "CD34"\ncheat3_handler = "0"\n'
    )
    assert cheats.parse(mixed) == [Cheat("Cheat 4", "CD34")]
    # A code goes to a parser inside a core: only the characters that codes have.
    for code in ("AB12\\x00", "AB12%n", "AB,12", 'AB"12', "AB\t12", "AB(12)", "AB/12", "ÀB12"):
        assert cheats.parse(f'cheat0_desc = "x"\ncheat0_code = "{code}"') == [], code
    assert cheats.parse(f'cheat0_code = "{"A" * (cheats.MAX_CODE + 1)}"') == []
    assert len(cheats.parse(f'cheat0_code = "{"A" * cheats.MAX_CODE}"')) == 1
    for code in ("8009C6E4 03E7", "FF1A72:03E7", "AAAA-BBBB+CCCC-DDDD", "00C0??:10", "$7E0019;02"):
        assert cheats.parse(f'cheat0_code = "{code}"') == [Cheat("Cheat 1", code)]
    long = cheats.parse(f'cheat0_code = "AB"\ncheat0_desc = "{"long " * 100}"')[0].name
    assert len(long) == cheats.MAX_NAME


def cht(path: Path, *codes: str) -> None:
    """Write a cheat file. Each cheat has its code and "!" as its name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f'cheat{at}_desc = "{code}!"\ncheat{at}_code = "{code}"\n' for at, code in enumerate(codes)
    ]
    path.write_text(f"cheats = {len(codes)}\n" + "".join(lines))


def test_a_games_cheats_are_beside_it_and_in_the_database(tmp_path: Path) -> None:
    database = tmp_path / "cheats"
    library = Library(tmp_path / "library")
    roms = tmp_path / "library/roms"
    for name in (
        "nintendo_snes/Asterix & Obelix (Europe).sfc",
        "nintendo_snes/Hacks/Mine.sfc",
        "nintendo_snes/None (USA).sfc",
        "nec_pce/Mine.pce",
    ):
        (roms / name).parent.mkdir(parents=True, exist_ok=True)
        (roms / name).touch()
    with zipfile.ZipFile(roms / "nintendo_snes/Zipped (USA).zip", "w") as file:
        file.writestr("anything.sfc", b"rom")
    # RetroArch writes "&" as "_" in a file's name.
    cht(database / SNES / "Asterix _ Obelix (Europe).cht", "AA", "BB")
    cht(database / SNES / "Asterix _ Obelix (Europe) (Game Genie).cht", "CC", "AA")
    cht(database / SNES / "Asterix _ Obelix (Europe) (Rev 1).cht", "DD")  # Another revision.
    cht(database / SNES / "Asterix _ Obelix (USA).cht", "EE")  # Another region.
    cht(database / MEGA_DRIVE / "Mine.cht", "FF")  # Another system.
    cht(database / SNES / "Mine.cht", "22", "11")
    cht(roms / "nintendo_snes/Hacks/Mine.cht", "11")  # The player's own.
    cht(roms / "nintendo_snes/Zipped (USA).cht", "33")  # Named after the zip, as the game is.
    cht(roms / "nec_pce/Mine.cht", "44")
    games = {game.name: game for game in library.games(BY_FOLDER["nintendo_snes"])}

    def found(name: str) -> list[Cheat]:
        return cheats.for_game(library, games[name], database)

    # A code that two files have is listed once.
    assert found("Asterix & Obelix (Europe)") == [
        Cheat("AA!", "AA"),
        Cheat("BB!", "BB"),
        Cheat("CC! (Game Genie)", "CC"),
    ]
    assert found("Mine") == [Cheat("11!", "11"), Cheat("22!", "22")]  # The player's own first.
    assert found("Zipped (USA)") == [Cheat("33!", "33")]
    assert found("None (USA)") == []
    # Without a database, the player's own files still count.
    assert cheats.for_game(library, games["Mine"], tmp_path / "none") == [Cheat("11!", "11")]
    # The PC Engine core ignores the codes it gets: no cheats there.
    (pc_engine,) = library.games(BY_FOLDER["nec_pce"])
    assert cheats.for_game(library, pc_engine, database) == []
    assert {system.folder for system in SYSTEMS if not system.cheats} == {
        *("arcade_fbneo", "arcade_mame", "snk_ng", "snk_ngcd", "sega_dc", "nec_pce", "nec_pcecd"),
    }
    # A file that is too large for a cheat file is not read.
    (roms / "nintendo_snes/Hacks/Mine.cht").write_bytes(b"\n" * (cheats.MAX_FILE + 1))
    assert found("Mine") == [Cheat("22!", "22"), Cheat("11!", "11")]


def test_a_code_stays_out_if_the_cores_parser_cannot_take_it(tmp_path: Path) -> None:
    # Three cores copy a code into 256 bytes, or cut it there. An unknown core counts as one.
    for core in ("snes9x", "fceumm", "genesis_plus_gx", "another"):
        assert cheats.fits(core, "A" * 255), core
        assert not cheats.fits(core, "A" * 256), core
        assert cheats.longest(core) == 255
    for core in ("mgba", "mupen64plus_next"):
        assert cheats.fits(core, "A" * cheats.MAX_CODE), core
        assert not cheats.fits(core, "A" * (cheats.MAX_CODE + 1)), core
        assert cheats.longest(core) == cheats.MAX_CODE
    # The Nintendo 64 core has room for 256 numbers in one code.
    pairs = ["8011A234 0063"] * 128
    assert cheats.fits("mupen64plus_next", "+".join(pairs))
    assert not cheats.fits("mupen64plus_next", "+".join([*pairs, "1"]))
    assert cheats.fits("mgba", "+".join([*pairs, "1"]))
    # The Mega Drive core has room for 150 codes at a time.
    on = ["FF0000:0001+FF0002:0001"] * 75
    assert not cheats.too_many("genesis_plus_gx", on)
    assert cheats.too_many("genesis_plus_gx", [*on, "FF0004:0001"])
    assert not cheats.too_many("snes9x", [*on, "FF0004:0001"])
    # And no core gets more than native/libretro/coreoptions.c reads.
    assert not cheats.too_many("snes9x", ["A" * 99] * 2000)
    assert cheats.too_many("snes9x", ["A" * 99] * 2001)

    library = Library(tmp_path / "library")
    roms = tmp_path / "library/roms"
    for name in ("nintendo_snes/Game.sfc", "nintendo_gba/Game.gba"):
        (roms / name).parent.mkdir(parents=True)
        (roms / name).touch()
        cht((roms / name).with_suffix(".cht"), "A" * 255, "B" * 256)
    (snes,) = library.games(BY_FOLDER["nintendo_snes"])
    (advance,) = library.games(BY_FOLDER["nintendo_gba"])
    assert [len(cheat.code) for cheat in cheats.for_game(library, snes, tmp_path)] == [255]
    assert [len(cheat.code) for cheat in cheats.for_game(library, advance, tmp_path)] == [255, 256]


def test_the_cheats_that_are_on_are_kept_with_the_games_states(tmp_path: Path) -> None:
    states = tmp_path / "saves/tubeplay"
    assert cheats.read_on(states, "Game") == set()
    cheats.write_on(states, "Game", [])  # Nothing to keep, and no folder for it.
    assert not states.exists()
    cheats.write_on(states, "Game", ["AA+BB", "7E0DBE:63"])
    assert cheats.record(states, "Game").read_text() == "AA+BB\n7E0DBE:63\n"
    assert cheats.read_on(states, "Game") == {"AA+BB", "7E0DBE:63"}
    # Updating when states_dir already exists overwrites cleanly.
    cheats.write_on(states, "Game", ["CC"])
    assert cheats.read_on(states, "Game") == {"CC"}
    # Non-UTF-8 bytes in cheat files are tolerated rather than crashing.
    cheats.record(states, "Game").write_bytes(b"AA\n\xffBB\n")
    assert cheats.read_on(states, "Game") == {"AA", "\ufffdBB"}
    bad_utf8 = tmp_path / "bad.cht"
    bad_utf8.write_bytes(b'cheat0_desc = "Caf\xe9"\ncheat0_code = "AA"\n')
    assert cheats.read(bad_utf8) == [Cheat("Caf\ufffd", "AA")]
    assert cheats.read_on(states, "Other") == set()
    cheats.write_on(states, "Game", [])
    assert list(states.iterdir()) == []


def database_zip(files: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


GOOD = b'cheat0_desc = "Lives"\ncheat0_code = "AA"\n'


def stored(folder: Path) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())


def test_the_database_is_downloaded_for_the_systems_with_cheats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "data/cheats"
    asked: list[tuple[str, int]] = []
    served = database_zip(
        {
            # Put skipped and directory entries BEFORE valid files so an early `break` would fail.
            f"{SNES}/": b"",
            f"{SNES}/fake.cht/": b"",
            "FBNeo - Arcade Games/1941.cht": GOOD,
            f"{SNES}/readme.md": b"",
            f"{SNES}/Game (USA).cht": GOOD,
            f"{SNES}/Game (USA) (Game Genie).cht": GOOD,
            f"{MEGA_DRIVE}/Other.cht": GOOD,
            # Systems without cheats in tubeplay.
            "NEC - PC Engine - TurboGrafx 16/Game.cht": GOOD,
            # Not cheat files, and names that lead elsewhere.
            f"{SNES}/sub/Deep.cht": GOOD,
            f"{SNES}/../../escaped.cht": GOOD,
            "../escaped.cht": GOOD,
            "/escaped.cht": GOOD,
            f"{SNES}/.hidden.cht": GOOD,
            f"{SNES}/back\\slash.cht": GOOD,
            f"{SNES}/{'n' * 250}.cht": GOOD,
            "top.cht": GOOD,
        }
    )

    def download(url: str, limit: int) -> bytes:
        asked.append((url, limit))
        return served

    monkeypatch.setattr(cores, "download", download)
    assert cheats.about(folder) is None
    assert cheats.download(folder) == 3
    assert asked == [("https://buildbot.libretro.com/assets/frontend/cheats.zip", 100 * 2**20)]
    kept = [
        f"{SNES}/Game (USA) (Game Genie).cht",
        f"{SNES}/Game (USA).cht",
        f"{MEGA_DRIVE}/Other.cht",
        "about.json",
    ]
    assert stored(folder) == sorted(kept)
    assert (folder / SNES / "Game (USA).cht").read_bytes() == GOOD
    assert stored(tmp_path) == sorted(f"data/cheats/{name}" for name in kept)  # Nothing elsewhere.
    count, day = cheats.about(folder) or (0, "")
    assert count == 3
    assert re.fullmatch(r"20\d\d-\d\d-\d\d", day)

    # A later download takes the place of the first, whole.
    served = database_zip({f"{SNES}/New (USA).cht": GOOD})
    assert cheats.download(folder) == 1
    assert stored(folder) == [f"{SNES}/New (USA).cht", "about.json"]
    assert [path.name for path in (tmp_path / "data").iterdir()] == ["cheats"]


def lying_zip(name: str, content: bytes, stated: int) -> bytes:
    """Return a zip whose one file unpacks to `content`, but states this size for it."""
    data = bytearray(database_zip({name: content}))
    # The size is in the file's own header, and again in the directory at the end.
    for at in (data.index(b"PK\x03\x04") + 22, data.rindex(b"PK\x01\x02") + 24):
        data[at : at + 4] = stated.to_bytes(4, "little")
    return bytes(data)


def test_a_file_that_unpacks_to_more_than_it_states_is_never_unpacked_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "data/cheats"
    bomb = lying_zip(f"{SNES}/Game (USA).cht", bytes(64 * 2**20), 10)
    assert len(bomb) < 2**20  # 64 MB in less than one.
    monkeypatch.setattr(cores, "download", lambda _url, _limit: bomb)
    tracemalloc.start()
    try:
        with pytest.raises(CheatError, match="damaged"):
            cheats.download(folder)
        _, most = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert most < 8 * 2**20
    assert not (tmp_path / "data").exists()
    # A file that states its size truthfully, and is too large, is left out.
    large = database_zip({f"{SNES}/Game (USA).cht": bytes(cheats.MAX_FILE + 1)})
    monkeypatch.setattr(cores, "download", lambda _url, _limit: large)
    with pytest.raises(CheatError, match="no cheats"):
        cheats.download(folder)


def test_a_download_that_fails_leaves_the_database_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "data/cheats"
    served: bytes | cores.CoreError = database_zip({f"{SNES}/Game (USA).cht": GOOD})

    def download(_url: str, _limit: int) -> bytes:
        if isinstance(served, cores.CoreError):
            raise served
        return served

    monkeypatch.setattr(cores, "download", download)
    assert cheats.download(folder) == 1
    before = stored(folder)
    two = {f"{SNES}/One.cht": GOOD, f"{SNES}/Two.cht": GOOD}
    bzip2 = database_zip(two, zipfile.ZIP_BZIP2)
    for bad, why, limits in (
        (cores.CoreError("no connection to the core server"), "no connection", {}),
        (b"not a zip", "damaged", {}),
        (database_zip({"FBNeo - Arcade Games/1941.cht": GOOD}), "no cheats", {}),
        (database_zip(two), "too large", {"MAX_FILES": 1}),
        (database_zip(two), "too large", {"MAX_UNPACKED": len(GOOD) + 1}),
        # Files that are too large are left out, and so are compressions that
        # Python unpacks without a limit.
        (database_zip(two), "no cheats", {"MAX_FILE": len(GOOD) - 1}),
        (bzip2, "no cheats", {}),
    ):
        served = bad
        with monkeypatch.context() as patch:
            for name, value in limits.items():
                patch.setattr(cheats, name, value)
            with pytest.raises(CheatError, match=why):
                cheats.download(folder)
        assert stored(folder) == before
        assert [path.name for path in (tmp_path / "data").iterdir()] == ["cheats"]

    # If moving the new database into place fails, the previous database is restored.
    served = database_zip({f"{SNES}/Replacement.cht": GOOD})
    real_rename = Path.rename

    def fail_swap(self: Path, target: Path) -> Path:
        if self.name == "cheats.new" and target == folder:
            raise OSError("rename failed")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_swap)
    with pytest.raises(CheatError, match="could not be stored"):
        cheats.download(folder)
    assert stored(folder) == before
    assert [path.name for path in (tmp_path / "data").iterdir()] == ["cheats"]


def test_the_command_line_downloads_the_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cheats, "download", lambda: 12)
    assert cheats.main() == 0
    assert capsys.readouterr().out.startswith("12 cheat files are in ")

    def fail() -> int:
        raise CheatError("no connection to the core server")

    monkeypatch.setattr(cheats, "download", fail)
    assert cheats.main() == 1
    said = capsys.readouterr().out
    assert said == "The cheats could not be downloaded: no connection to the core server.\n"
