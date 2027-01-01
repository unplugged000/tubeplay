import json
import os
import zipfile
from pathlib import Path

import pytest

from tubeplay.base import paths
from tubeplay.base.timing import GameTiming
from tubeplay.games import archives
from tubeplay.games.library import (
    Game,
    Library,
    all_timings,
    arcade_games,
    game_timing,
    is_european,
)
from tubeplay.games.records import MAX_RECENTS, Lists, load_timings, save_timings
from tubeplay.games.systems import BY_FOLDER, RECOMPS, SYSTEMS


def make(root: Path, *names: str) -> Library:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return Library(root)


def titles(library: Library, folder: str) -> list[str]:
    return [game.title for game in library.games(BY_FOLDER[folder])]


def test_scan_sorts_and_skips_other_files(tmp_path: Path) -> None:
    library = make(
        tmp_path,
        "roms/nintendo_snes/zelda.sfc",
        "roms/nintendo_snes/Hacks/Another.SMC",
        "roms/nintendo_snes/3 Ninjas.sfc",
        "roms/nintendo_snes/readme.txt",
        "roms/nintendo_snes/.hidden.sfc",
        "roms/nintendo_snes/_extra/x.sfc",
        "roms/sega_smd/readme.txt",
    )
    assert titles(library, "nintendo_snes") == ["3 Ninjas", "Another", "zelda"]
    assert [system.folder for system in library.systems()] == ["nintendo_snes"]
    game = library.games(BY_FOLDER["nintendo_snes"])[1]
    assert game.folder == ("Hacks",)
    assert library.find(game.key) == game
    assert library.find("nintendo_snes/gone.sfc") is None
    assert library.find("nonsense") is None


def test_a_link_that_leads_back_is_not_followed(tmp_path: Path) -> None:
    """Two of them would make the scan go on for hours."""
    library = make(tmp_path, "roms/nintendo_nes/a.nes", "roms/nintendo_nes/more/b.nes")
    folder = tmp_path / "roms/nintendo_nes"
    (folder / "again").symlink_to(folder)
    (folder / "more/up").symlink_to(tmp_path / "roms")
    (folder / "short").symlink_to(folder / "more")
    assert sorted(set(titles(library, "nintendo_nes"))) == ["a", "b"]
    assert titles(library, "nintendo_nes").count("a") <= 3


def test_the_stamp_sees_a_new_game_wherever_it_is(tmp_path: Path) -> None:
    roms, library = tmp_path / "roms", Library(tmp_path)
    for folder in ("nintendo_snes/Hacks/Deep", "nintendo_snes/_hidden", "ports/game"):
        (roms / folder).mkdir(parents=True)
    (roms / "nintendo_snes/Hacks/back").symlink_to(roms / "nintendo_snes")
    for name, counts in (
        ("nintendo_snes/One.sfc", True),
        ("nintendo_snes/Hacks/Two.sfc", True),
        ("nintendo_snes/Hacks/Deep/Three.sfc", True),
        ("nintendo_snes/Hacks/New/Four.sfc", True),
        ("nintendo_snes/_hidden/Five.sfc", False),
        # Ports keep their own saves and logs there.
        ("ports/game/save.dat", False),
    ):
        before = library.stamp()
        path = roms / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
        later = path.parent.stat().st_mtime_ns + 1_000_000_000
        os.utime(path.parent, ns=(later, later))  # Two changes can share a clock tick.
        assert (library.stamp() != before) == counts, name
        assert library.stamp() == library.stamp()


def test_a_folder_that_cannot_be_read_hides_no_other(tmp_path: Path) -> None:
    library, roms = Library(tmp_path), tmp_path / "roms"
    assert library.stamp() == {}
    for name in ("nintendo_snes/A", "nintendo_snes/B", "nintendo_snes/C"):
        (roms / name).mkdir(parents=True)
    (roms / "nintendo_snes/B").chmod(0)
    shown = {path.name for path in library.stamp()}
    (roms / "nintendo_snes/B").chmod(0o700)
    assert shown == {"roms", "nintendo_snes", "A", "C"}


def test_a_name_that_is_not_utf8_still_has_a_title(tmp_path: Path) -> None:
    folder = tmp_path / "roms/nintendo_nes"
    folder.mkdir(parents=True)
    (folder / os.fsdecode(b"Pok\xe9mon.nes")).touch()
    library = Library(tmp_path)
    game = library.games(BY_FOLDER["nintendo_nes"])[0]
    assert game.title == "Pok\ufffdmon"
    assert library.path(game).is_file()
    assert library.find(json.loads(json.dumps(game.key))) == game


def test_multi_disc_games_appear_once(tmp_path: Path) -> None:
    library = make(tmp_path, "roms/sony_psx/Game (Disc 1).cue", "roms/sony_psx/Game (Disc 1).bin")
    folder = tmp_path / "roms/sony_psx"
    (folder / "Game (Disc 1).cue").write_text('FILE "Game (Disc 1).bin" BINARY\n  TRACK 01\n')
    (folder / "discs").mkdir()
    (folder / "discs/Game (Disc 2).chd").touch()
    (folder / "Game.m3u").write_text("# list\nGame (Disc 1).cue\ndiscs\\Game (Disc 2).chd\n")
    assert titles(library, "sony_psx") == ["Game"]


def test_a_playlist_names_its_discs(tmp_path: Path) -> None:
    library = make(tmp_path, "roms/sony_psx/Game (Disc 1).chd", "roms/sony_psx/Game (Disc 2).chd")
    folder = tmp_path / "roms/sony_psx"
    (folder / "Game.m3u").write_text(
        "#EXTM3U\nGame (Disc 1).chd\n\n  Game (Disc 2).chd | The second \nMore.chd|\n"
    )
    (folder / "Alone.chd").touch()
    library = Library(tmp_path)
    assert titles(library, "sony_psx") == ["Alone", "Game"]  # A named disc is no game either.
    alone, game = library.games(BY_FOLDER["sony_psx"])
    assert library.discs(game) == ["Game (Disc 1)", "The second", "More"]
    assert library.discs(alone) == []


def test_track_images_are_not_games(tmp_path: Path) -> None:
    library = make(tmp_path, "roms/sony_psx/A.img")
    (tmp_path / "roms/sony_psx/A.cue").write_text("FILE A.img BINARY\n")
    assert titles(library, "sony_psx") == ["A"]


def test_playlist_in_subfolder_hides_sibling_discs(tmp_path: Path) -> None:
    library = make(
        tmp_path,
        "roms/sony_psx/discs/Saga (Disc 1).chd",
        "roms/sony_psx/discs/Saga (Disc 2).chd",
    )
    playlists = tmp_path / "roms/sony_psx/playlists"
    playlists.mkdir()
    (playlists / "Saga.m3u").write_text("../discs/Saga (Disc 1).chd\n../discs/Saga (Disc 2).chd\n")
    assert titles(library, "sony_psx") == ["Saga"]
    game = library.games(BY_FOLDER["sony_psx"])[0]
    assert library.discs(game) == ["Saga (Disc 1)", "Saga (Disc 2)"]


def test_pce_cd_ignores_m3u_so_each_disc_appears_on_its_own(tmp_path: Path) -> None:
    library = make(
        tmp_path,
        "roms/nec_pcecd/Game (Disc 1).chd",
        "roms/nec_pcecd/Game (Disc 2).chd",
    )
    (tmp_path / "roms/nec_pcecd/Game.m3u").write_text("Game (Disc 1).chd\nGame (Disc 2).chd\n")
    assert titles(library, "nec_pcecd") == ["Game (Disc 1)", "Game (Disc 2)"]


def test_arcade_uses_real_names_and_knows_vertical_games(tmp_path: Path) -> None:
    library = make(
        tmp_path,
        "roms/arcade_fbneo/sf2.zip",
        "roms/arcade_fbneo/pacman.zip",
        "roms/arcade_fbneo/qsound.zip",
        "roms/snk_ng/mslug.zip",
        "roms/snk_ng/neogeo.zip",
    )
    assert titles(library, "arcade_fbneo") == [
        "Pac-Man (Midway)",
        "Street Fighter II: The World Warrior (World 910522)",
    ]
    assert [game.vertical for game in library.games(BY_FOLDER["arcade_fbneo"])] == [True, False]
    assert titles(library, "snk_ng") == ["Metal Slug - Super Vehicle-001"]
    assert library.missing_bios(BY_FOLDER["snk_ng"]) is None
    assert sorted(timing.refresh for timing in all_timings(library, {})) == [
        pytest.approx(59.185606),
        pytest.approx(59.637405),
        pytest.approx(60.606061),
    ]


def test_arcade_database_is_plausible() -> None:
    games = arcade_games()
    assert len(games) > 8000
    assert games["pacman"].vertical
    assert games["lostwsga"].timing.lines == 384
    assert all(40 < game.timing.refresh < 100 for game in games.values())


def test_folders_are_created_around_what_exists(tmp_path: Path) -> None:
    (tmp_path / "games").mkdir()
    (tmp_path / "library/roms").mkdir(parents=True)
    linked = tmp_path / "library/roms/sega_smd"
    linked.symlink_to(tmp_path / "games")
    away = tmp_path / "library/roms/sony_psx"
    away.symlink_to(tmp_path / "unplugged")
    library = Library(tmp_path / "library")
    library.create_folders()
    assert library.missing_folders() == []
    assert linked.is_symlink()
    assert away.is_symlink()
    assert not away.exists()
    assert (tmp_path / "library/roms/nintendo_nes").is_dir()
    assert (tmp_path / "library/bios").is_dir()
    assert list((tmp_path / "games").iterdir()) == []


def test_missing_bios_is_named(tmp_path: Path) -> None:
    library = make(tmp_path, "bios/bios_CD_J.bin", "bios/mpr-17933.bin")
    assert library.missing_bios(BY_FOLDER["sega_cd"]) is None
    assert library.missing_bios(BY_FOLDER["sega_st"]) is None
    assert library.missing_bios(BY_FOLDER["sega_dc"]) is None
    assert library.missing_bios(BY_FOLDER["nec_pcecd"]) == "syscard3.pce"
    assert library.missing_bios(BY_FOLDER["nintendo_nes"]) is None
    assert Library(tmp_path / "empty").missing_bios(BY_FOLDER["sega_st"]) == "mpr-17933.bin"


def test_reported_timing_corrects_the_table(tmp_path: Path) -> None:
    library = make(
        tmp_path,
        "roms/nintendo_nes/a.nes",
        "roms/arcade_fbneo/sf2.zip",
        "roms/arcade_fbneo/dbz2.zip",
    )
    game = library.games(BY_FOLDER["nintendo_nes"])[0]
    assert game_timing(game).refresh == 60.0988
    assert game_timing(game, GameTiming(60.10, 224)) == GameTiming(60.0988, 224)
    assert game_timing(game, GameTiming(50.01, 240)) == GameTiming(50.007, 240)
    assert game_timing(game, GameTiming(54.71, 240)) == GameTiming(54.71, 240)
    # Close to the table's rate, and still another one.
    assert game_timing(game, GameTiming(60.0, 240)) == GameTiming(60.0, 240)
    assert game_timing(game, GameTiming(50.1, 240)) == GameTiming(50.1, 240)
    # The next Start plans a mode for what the core reported.
    assert GameTiming(60.0, 240) in all_timings(library, {game.key: GameTiming(60.0, 240)})
    assert GameTiming(60.0, 240) not in all_timings(library, {})
    arcade = {g.path.stem: g for g in library.games(BY_FOLDER["arcade_fbneo"])}
    assert game_timing(arcade["sf2"]) == GameTiming(59.637405, 224)
    assert game_timing(arcade["sf2"], GameTiming(59.64, 240)) == GameTiming(59.637405, 240)
    assert game_timing(arcade["dbz2"]) == GameTiming(55.0, 256)
    assert game_timing(arcade["dbz2"], GameTiming(60.0, 256)) == GameTiming(60.0, 256)


def test_which_names_mean_50_hz() -> None:
    assert is_european("Game (Europe, Brazil)")
    for regions in ("Brazil", "USA, Brazil", "USA, Europe, Brazil"):
        assert not is_european(f"Game ({regions})")


def test_lists(tmp_path: Path) -> None:
    lists = Lists()
    assert not lists.group_favorites
    assert lists.add_favorite("a")
    assert not lists.add_favorite("a")
    for number in range(MAX_RECENTS + 5):
        lists.played(str(number))
    lists.played("20")
    assert lists.recents[0] == "20"
    assert len(lists.recents) == MAX_RECENTS
    lists.group_favorites = True
    lists.save(tmp_path / "lists.json")
    assert Lists.load(tmp_path / "lists.json") == lists
    lists.remove("favorites", "a")
    assert lists.favorites == []
    (tmp_path / "lists.json").write_text('{"favorites": ["a"], "group_favorites": "yes"}')
    assert Lists.load(tmp_path / "lists.json") == Lists(["a"], [], False)
    (tmp_path / "lists.json").write_text("[]")
    assert Lists.load(tmp_path / "lists.json") == Lists()


def test_timing_record(tmp_path: Path) -> None:
    timings = {"a/b.zip": GameTiming(55.5, 224)}
    save_timings(timings, tmp_path / "t.json")
    assert load_timings(tmp_path / "t.json") == timings


def test_system_table_is_consistent() -> None:
    assert len(BY_FOLDER) - 2 == len(SYSTEMS) == 18  # And Recomps, Ports.
    for system in SYSTEMS:
        assert all(extension.startswith(".") for extension in system.extensions)
        assert 50 < system.timing.refresh < 61


def pack(path: Path, files: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as file:
        for name, content in files.items():
            file.writestr(name, content)


def test_games_in_zips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "UNPACKED", tmp_path / "unpacked")
    library = make(tmp_path, "roms/nintendo_n64/Loose.z64", "roms/nintendo_n64/no zip.zip")
    folder = tmp_path / "roms/nintendo_n64"
    pack(folder / "Alone.zip", {"rom.Z64": b"alone", "readme.txt": b"", "__MACOSX/._rom.z64": b""})
    pack(folder / "LOOSE.zip", {"x.z64": b"twice"})
    pack(folder / "Hacks/Two.zip", {"a/One.z64": b"one", "../../Two.n64": b"two"})
    system = BY_FOLDER["nintendo_n64"]
    games = library.games(system)
    assert [game.title for game in games] == ["Alone", "Loose", "One", "Two"]
    assert len({game.key for game in games}) == 4
    assert [library.find(json.loads(json.dumps(game.key))) for game in games] == games
    for game, content in ((games[0], b"alone"), (games[2], b"one"), (games[3], b"two")):
        library.unpack(game)
        file = library.content(game)
        assert file.read_bytes() == content
        assert file.stem == game.title  # Saves are named after it.
        assert file.is_relative_to(paths.UNPACKED)
        assert file.parent.name == (game.folder[-1] if game.folder else system.folder)
        assert [path for path in paths.UNPACKED.rglob("*") if path.is_file()] == [file]
    assert library.content(games[1]) == library.path(games[1])
    library.unpack(games[1])  # Nothing to do.


def test_patches_beside_a_zip_go_with_the_unpacked_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "UNPACKED", tmp_path / "unpacked")
    library = Library(tmp_path)
    folder = tmp_path / "roms/nintendo_snes"
    pack(folder / "Alone (Japan).zip", {"rom.sfc": b"alone"})
    pack(folder / "Hacks/Two.zip", {"One.sfc": b"one", "Other.sfc": b"other"})
    for name in (
        "Alone (Japan).ips",  # Named after the zip, as the game is.
        "Alone (Japan).bps1",
        "Alone (Japan).xdelta9",
        "Alone (Japan).txt",
        "Alone (Japan).ips10",  # RetroArch stops at 9.
        "Alone.ips",
        "rom.ips",
        "Hacks/One.ups",  # Named after the game in a zip that holds several.
        "Hacks/Two.ips",
    ):
        (folder / name).write_bytes(name.encode())
    alone, one, other = library.games(BY_FOLDER["nintendo_snes"])
    assert [game.title for game in (alone, one, other)] == ["Alone (Japan)", "One", "Other"]

    def unpacked(game: Game) -> dict[str, bytes]:
        library.unpack(game)
        files = [path for path in paths.UNPACKED.rglob("*") if path.is_file()]
        assert {path.parent for path in files} == {library.content(game).parent}
        return {path.name: path.read_bytes() for path in files}

    assert unpacked(alone) == {
        "Alone (Japan).sfc": b"alone",
        "Alone (Japan).ips": b"Alone (Japan).ips",
        "Alone (Japan).bps1": b"Alone (Japan).bps1",
        "Alone (Japan).xdelta9": b"Alone (Japan).xdelta9",
    }
    # The patches of the last game go away with it.
    assert unpacked(one) == {"One.sfc": b"one", "One.ups": b"Hacks/One.ups"}
    assert unpacked(other) == {"Other.sfc": b"other"}
    # Patches are no games.
    assert len(library.games(BY_FOLDER["nintendo_snes"])) == 3


def test_other_zips_go_to_the_core_as_they_are_or_are_ignored(tmp_path: Path) -> None:
    library = Library(tmp_path)
    pack(tmp_path / "roms/sony_psx/Disc.zip", {"a.cue": b"", "a.bin": b""})
    pack(tmp_path / "roms/arcade_fbneo/mk2.zip", {"mk2.bin": b""})
    assert titles(library, "sony_psx") == []
    game = library.games(BY_FOLDER["arcade_fbneo"])[0]
    assert library.content(game) == library.path(game)


def test_a_zip_that_cannot_be_unpacked_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, target = tmp_path / "a.zip", tmp_path / "out/a.z64"
    pack(archive, {"a.z64": bytes(5000)})
    with pytest.raises(archives.ArchiveError, match="no longer"):
        archives.unpack(archive, "b.z64", target)
    with monkeypatch.context() as smaller:
        smaller.setattr(archives, "MAX_SIZE", 4999)
        with pytest.raises(archives.ArchiveError, match="too large"):
            archives.unpack(archive, "a.z64", target)
    # These could grow to any size in one step.
    for kind in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
        with zipfile.ZipFile(tmp_path / "other.zip", "w", kind) as file:
            file.writestr("a.z64", bytes(5000))
        with pytest.raises(archives.ArchiveError, match="not supported"):
            archives.unpack(tmp_path / "other.zip", "a.z64", target)
    whole = archive.read_bytes()
    # The checksum is in the list at the end. Change it there.
    listed = whole.index(b"PK\x01\x02")
    archive.write_bytes(whole[: listed + 16] + b"\x00\x00\x00\x00" + whole[listed + 20 :])
    with pytest.raises(archives.ArchiveError, match="damaged"):
        archives.unpack(archive, "a.z64", target)
    # The first bit of the flags says that a file is encrypted.
    locked = bytearray(whole)
    locked[6] |= 1
    locked[listed + 8] |= 1
    archive.write_bytes(locked)
    with pytest.raises(archives.ArchiveError, match="password"):
        archives.unpack(archive, "a.z64", target)
    assert list(target.parent.iterdir()) == []


def test_the_tv_follows_an_arcade_recomp() -> None:
    def rate(key: str) -> float:
        return game_timing(Game(RECOMPS, Path(key), key)).refresh

    assert rate("twilight-princess") == 59.94
    assert rate("banjo-kazooie") == 60.0
    assert rate("model2-srallyc") == 57.524


def test_a_european_game_gets_its_rate_from_the_first_start(tmp_path: Path) -> None:
    folder = "roms/nintendo_snes/"
    names = ("A (Europe) (En,Fr).sfc", "B (USA, Europe).sfc", "C (Germany).sfc", "D.sfc")
    library = make(tmp_path, *(folder + name for name in names), "roms/nec_pce/E (Europe).pce")
    snes = library.games(BY_FOLDER["nintendo_snes"])
    rates = [game_timing(game).refresh for game in snes]
    assert rates == [50.007, 60.0988, 50.007, 60.0988]
    # What the core reported counts, once there is a report.
    assert game_timing(snes[0], GameTiming(60.1, 224)).refresh == 60.0988
    # Not known for this system.
    assert game_timing(library.games(BY_FOLDER["nec_pce"])[0]).refresh == 59.8261
