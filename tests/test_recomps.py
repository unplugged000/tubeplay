import hashlib
import io
import json
import os
import shutil
import tarfile
import urllib.request
import zipfile
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from tubeplay.base import paths
from tubeplay.games import originals, recomps
from tubeplay.games.originals import Found, Original
from tubeplay.games.recomps import File, Recomp, RecompError, Release, Settings
from tubeplay.games.systems import BY_FOLDER

ENDING = ".tar.gz"


def cartridge(code: str, revision: int = 0, size: int = 4096) -> bytes:
    """Return something with the header of a Nintendo 64 game."""
    header = bytearray(64)
    header[:4] = b"\x80\x37\x12\x40"
    header[0x3B:0x3F] = code.encode()
    header[0x3F] = revision
    return bytes(header) + bytes(at % 251 for at in range(size - 64))


def swapped(data: bytes, width: int) -> bytes:
    """Return a game in the byte order of another copying device."""
    return b"".join(data[at : at + width][::-1] for at in range(0, len(data), width))


def packed(program: bytes = b"#!/bin/sh\n", name: str = "game/run") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as made:
        entry = tarfile.TarInfo(name)
        entry.size = len(program)
        made.addfile(entry, io.BytesIO(program))
    return buffer.getvalue()


def recomp_for(archive: bytes, version: str = "1") -> Recomp:
    return Recomp(
        key="a-game",
        title="A Game",
        release=Release(
            version,
            f"https://github.com/a/b/releases/download/{version}/game{ENDING}",
            len(archive),
            hashlib.sha256(archive).hexdigest(),
            "game/run",
        ),
        original=Original("A Game (USA)", ("nintendo_n64",), frozenset({"NAAE.0"})),
    )


class Server:
    """Stands in for GitHub."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def open(self, request: object, timeout: float) -> io.BytesIO:
        assert timeout
        return io.BytesIO(self.files[request.full_url])  # type: ignore[attr-defined]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Server:
    made = Server()
    monkeypatch.setattr(paths, "RECOMPS", tmp_path / "recomps")
    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: made)
    return made


def quiet(_: str) -> None:
    pass


# --- The adapters ------------------------------------------------------------


@pytest.mark.parametrize("recomp", recomps.RECOMPS, ids=lambda recomp: recomp.key)
def test_every_adapter_is_complete(recomp: Recomp) -> None:
    release = recomp.release
    assert release.url.startswith("https://github.com/")
    assert len(release.sha256) == 64
    assert release.size > 1_000_000
    assert recomp.original.codes
    assert all(
        folder in BY_FOLDER or folder in originals.SYSTEM_NAMES
        for folder in recomp.original.folders
    )
    # The stage scales a 4:3 picture.
    assert recomp.screen[0] * 3 == recomp.screen[1] * 4
    assert recomp.quit in ("close", "term")
    # Something of the player's progress has to reach the Library.
    assert recomp.saves or recomp.save_files
    # Only a game that makes a file can have questions about it.
    assert recomp.made or not recomp.first_steps
    assert recomp.made or not recomp.then
    # tubeplay's own menu opens with these. An arcade game needs Select for its coins.
    assert {"guide", *(() if recomp.original.arcade else ("back",))} <= set(recomp.hidden)
    assert 55 <= recomp.refresh <= 60  # Any TV shows that.
    place = recomps.Place(Path("/p"), Path("/d"), Path("/o"))
    for text in (*recomp.arguments, *recomp.environment.values(), recomp.folder):
        assert "{" not in place.fill(text, recomp)
    for file in recomp.files:
        assert not Path(file.name).is_absolute()
        assert ".." not in Path(file.name).parts


def test_the_keys_and_titles_differ() -> None:
    assert len(recomps.BY_KEY) == len(recomps.RECOMPS)
    assert len({recomp.title for recomp in recomps.RECOMPS}) == len(recomps.RECOMPS)


# --- The original game -------------------------------------------------------


def test_the_code_is_read_in_every_byte_order(tmp_path: Path) -> None:
    game = cartridge("NBKE", 1)
    for number, data in enumerate((game, swapped(game, 2), swapped(game, 4))):
        path = tmp_path / f"{number}.z64"
        path.write_bytes(data)
        assert originals.cartridge_code(Found(path)) == "NBKE.1"
        assert originals.big_endian(data) == game


def test_the_code_of_something_else_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "notes.z64"
    for data in (b"", b"\x80\x37", b"x" * 100):
        path.write_bytes(data)
        assert originals.cartridge_code(Found(path)) == ""
    assert originals.cartridge_code(Found(tmp_path / "missing.z64")) == ""
    assert originals.disc_code(Found(tmp_path / "missing.iso")) == ""


def test_the_code_of_a_disc_in_each_format(tmp_path: Path) -> None:
    header = b"GZ2E01\x00\x00"
    for name, data in {
        "plain.iso": header,
        "packed.rvz": b"RVZ\x01" + bytes(0x54) + header,
        "sparse.ciso": b"CISO" + bytes(0x7FFC) + header,
    }.items():
        (tmp_path / name).write_bytes(data)
        assert originals.disc_code(Found(tmp_path / name)) == "GZ2E01.0"


def card(title: str = "0004000000030100", flags: int = 4) -> bytes:
    """Return the start of a Nintendo 3DS game. Without the flag 4 it is encrypted."""
    data = bytearray(0x600)
    data[0x100:0x104] = b"NCSD"
    data[0x108:0x110] = bytes.fromhex(title)[::-1]
    data[0x120:0x124] = (2).to_bytes(4, "little")  # The first part, in units of 0x200.
    data[0x500:0x504] = b"NCCH"
    data[0x58F] = flags
    return bytes(data)


def test_the_code_of_a_nintendo_3ds_game(tmp_path: Path) -> None:
    path = tmp_path / "game.3ds"
    for data, code in (
        (card(), "0004000000030100"),
        (card(flags=0), ""),  # Encrypted.
        (card()[:0x300], ""),
        (b"NCSD", ""),
    ):
        path.write_bytes(data)
        assert originals.card_code(Found(path)) == code
    assert originals.card_code(Found(tmp_path / "missing.3ds")) == ""


@pytest.mark.parametrize("system", ("sega_model2", "sega_model3", "namco_s22"))
def test_an_arcade_game_is_found_by_a_chip(tmp_path: Path, system: str) -> None:
    chip = b"program"
    wanted = Original("MAME's a.zip", (system,), frozenset({f"{zlib.crc32(chip):08x}"}))
    folder = tmp_path / "roms" / system
    folder.mkdir(parents=True)
    (folder / "broken.zip").write_bytes(b"PK")
    with zipfile.ZipFile(folder / "a.zip", "w") as made:
        made.writestr("epr-1.12", b"an older program")
    assert originals.find(tmp_path, {"a": wanted}) == {}
    with zipfile.ZipFile(folder / "a.zip", "a") as made:
        made.writestr("another/epr-1a.12", chip)
    assert originals.find(tmp_path, {"a": wanted}) == {"a": Found(folder / "a.zip")}
    # It can stay in its zip, and nothing says otherwise.
    assert originals.advice(tmp_path, wanted) == f"Add MAME's a.zip to roms/{system}"


def test_originals_are_found_by_their_header_also_in_a_zip(tmp_path: Path) -> None:
    folder = tmp_path / "roms/nintendo_n64"
    folder.mkdir(parents=True)
    (folder / "any name.n64").write_bytes(swapped(cartridge("NSME"), 2))
    with zipfile.ZipFile(folder / "other.zip", "w") as archive:
        archive.writestr("inside.z64", cartridge("NBKE"))
    (folder / "Banjo-Kazooie (Europe).z64").write_bytes(cartridge("NBKP"))
    (folder / ".hidden.z64").write_bytes(cartridge("NPDE", 1))
    found = recomps.originals(tmp_path)
    assert found == {
        "banjo-kazooie": Found(folder / "other.zip", "inside.z64"),
        "super-mario-64": Found(folder / "any name.n64"),
    }
    assert recomps.originals(tmp_path / "nowhere") == {}


def test_advice_about_a_missing_original(tmp_path: Path) -> None:
    recomp = recomps.DUSKLIGHT
    folder = tmp_path / "roms" / recomp.original.folders[0]
    folder.mkdir(parents=True)
    assert recomps.advice(tmp_path, recomp).startswith(f"Add {recomp.original.name} to roms/")
    assert "unpacked" not in recomps.advice(tmp_path, recomp)
    (folder / "disc.7z").touch()
    assert "has to be unpacked first" in recomps.advice(tmp_path, recomp)


def test_the_outlook_for_the_setup_window(server: Server, tmp_path: Path) -> None:
    archive = packed()
    recomp = recomp_for(archive)
    server.files[recomp.release.url] = archive
    found = {recomp.key: Found(tmp_path / "a.z64")}
    assert recomps.outlook(tmp_path, recomp, {}) == "Add A Game (USA) to roms/nintendo_n64"
    large = replace(recomp, release=replace(recomp.release, size=99_600_000))
    assert recomps.outlook(tmp_path, large, found) == "Ready. The first start downloads 100 MB"
    recomps.install(recomp, quiet)
    assert recomps.outlook(tmp_path, recomp, found) == "Ready"


# --- The release -------------------------------------------------------------


def test_install_and_verify(server: Server) -> None:
    archive = packed()
    recomp = recomp_for(archive)
    server.files[recomp.release.url] = archive
    said: list[str] = []
    assert not recomps.installed(recomp)
    recomps.install(recomp, said.append)
    assert recomps.installed(recomp)
    assert "Downloading... 100%" in said
    program = recomps.verify(recomp)
    assert os.access(program, os.X_OK)
    program.write_bytes(b"changed")
    with pytest.raises(RecompError, match="has changed since it was installed"):
        recomps.verify(recomp)


def test_a_new_version_replaces_the_old_one_and_not_the_players_data(server: Server) -> None:
    archive = packed()
    old, new = recomp_for(archive, "1"), recomp_for(archive, "2")
    server.files = {old.release.url: archive, new.release.url: archive}
    recomps.install(old, quiet)
    mine = recomps.data_folder(old) / "progress"
    mine.parent.mkdir(parents=True)
    mine.write_text("far")
    assert not recomps.installed(new)
    recomps.install(new, quiet)
    assert recomps.installed(new)
    assert not recomps.program_folder(old).exists()
    assert mine.read_text() == "far"


def test_a_wrong_download_leaves_nothing_behind(server: Server) -> None:
    archive = packed()
    recomp = recomp_for(archive)
    broken = b"x" * len(archive)
    for data, message in (
        (archive + b"more", "larger"),
        (archive[:-1], "not the file"),
        (broken, "not the file"),
    ):
        server.files[recomp.release.url] = data
        with pytest.raises(RecompError, match=message):
            recomps.install(recomp, quiet)
    # The checksum is right, but these cannot be used.
    for data, message in ((broken, "unpacked"), (packed(name="game/other"), "does not contain")):
        odd = recomp_for(data)
        server.files[odd.release.url] = data
        with pytest.raises(RecompError, match=message):
            recomps.install(odd, quiet)
    folder = recomps.program_folder(recomp).parent
    assert list(folder.iterdir()) == []


def test_downloads_come_from_github_only() -> None:
    assert recomps._allowed("https://github.com/a/b.zip")
    assert recomps._allowed("https://objects.githubusercontent.com/a")
    for url in (
        "http://github.com/a",
        "https://github.com.example.org/a",
        "https://evilgithubusercontent.com/a",
        "file:///etc/passwd",
    ):
        assert not recomps._allowed(url)


# --- Settings ----------------------------------------------------------------


def test_the_players_own_settings_stay(tmp_path: Path) -> None:
    file = File(
        "in/settings.json",
        always={"video": {"width": 4}},
        first={"video": {"filter": "smooth"}, "sound": {"volume": 50}},
    )
    recomp = replace(recomp_for(b""), files=(file,))
    path = tmp_path / file.name
    recomps.write_settings(recomp, tmp_path)
    assert json.loads(path.read_text()) == {
        "video": {"filter": "smooth", "width": 4},
        "sound": {"volume": 50},
    }
    path.write_text(json.dumps({"video": {"width": 9, "filter": "sharp"}, "mine": [1]}))
    recomps.write_settings(recomp, tmp_path)
    assert json.loads(path.read_text()) == {
        "video": {"width": 4, "filter": "sharp"},
        "mine": [1],
        "sound": {"volume": 50},
    }


def test_a_window_on_the_pc_differs_only_where_it_has_to(tmp_path: Path) -> None:
    file = File(
        "settings.json",
        always={"video": {"full": True, "sync": 1}},
        first={"volume": 50},
        on_pc={"video": {"full": False}},
    )
    recomp = replace(recomp_for(b""), files=(file,))
    path = tmp_path / file.name
    path.write_text('{"volume": 70}')
    recomps.write_settings(recomp, tmp_path, on_pc=True)
    assert json.loads(path.read_text()) == {"video": {"full": False, "sync": 1}, "volume": 70}
    # The TV gets its own back, and the player's choice stays.
    recomps.write_settings(recomp, tmp_path)
    assert json.loads(path.read_text()) == {"video": {"full": True, "sync": 1}, "volume": 70}


def test_what_differs_on_the_pc_is_written_for_the_tv_as_well() -> None:
    """Otherwise it would stay on the TV after the player closed the window."""

    def names(settings: Settings, before: str = "") -> set[str]:
        inside = [names(v, f"{before}{k}.") for k, v in settings.items() if isinstance(v, dict)]
        return {f"{before}{k}" for k, v in settings.items() if not isinstance(v, dict)}.union(
            *inside
        )

    for recomp in recomps.RECOMPS:
        for file in recomp.files:
            missing = sorted(names(file.on_pc) - names(file.always))
            assert not missing, (
                f"{recomp.key} ({file.name}): on_pc keys {missing} must also appear in always "
                "so TV launches reset them after PC settings close."
            )


def test_a_damaged_settings_file_is_written_again(tmp_path: Path) -> None:
    recomp = replace(recomp_for(b""), files=(File("a.json", always={"b": {"c": 1}}),))
    for text in ("{", "[]", '{"b": 3}'):
        (tmp_path / "a.json").write_text(text)
        recomps.write_settings(recomp, tmp_path)
        assert json.loads((tmp_path / "a.json").read_text()) == {"b": {"c": 1}}


def test_settings_in_lines(tmp_path: Path) -> None:
    file = File("game.ini", always={"version": 9, "Video": {"VSync": 1}})
    recomp = replace(recomp_for(b""), files=(file,))
    path = tmp_path / "game.ini"
    path.write_text("# a remark\nname=x = y\n\n[Video]\nVSync=0\nWidth = 5\n[Sound]\nOn=1\n")
    recomps.write_settings(recomp, tmp_path)
    # Only its own lines change. The player's remarks and settings stay.
    assert path.read_text() == (
        "# a remark\nname=x = y\nversion=9\n\n[Video]\nVSync=1\nWidth = 5\n[Sound]\nOn=1\n"
    )
    before = path.stat().st_ino
    recomps.write_settings(recomp, tmp_path)
    assert path.stat().st_ino == before  # Nothing to write.


# --- Saves -------------------------------------------------------------------


def test_save_folders_live_in_the_library(server: Server, tmp_path: Path) -> None:
    assert server
    recomp = replace(recomp_for(b""), saves=("saves",))
    data, library = recomps.data_folder(recomp), tmp_path / "library"
    (data / "saves").mkdir(parents=True)
    (data / "saves/one").write_text("before tubeplay")
    recomps._link_saves(recomp, data, library)
    assert (library / "saves/one").read_text() == "before tubeplay"
    (data / "saves/two").write_text("new")
    assert (library / "saves/two").read_text() == "new"
    # Another start, and then a Library in another place.
    recomps._link_saves(recomp, data, library)
    moved = tmp_path / "moved"
    library.rename(moved)
    recomps._link_saves(recomp, data, moved)
    assert (data / "saves/two").read_text() == "new"


def test_one_save_never_replaces_another(server: Server, tmp_path: Path) -> None:
    assert server
    recomp = replace(recomp_for(b""), saves=("saves",))
    data, library = recomps.data_folder(recomp), tmp_path / "library"
    for folder, text in ((data, "here"), (library, "there")):
        (folder / "saves").mkdir(parents=True)
        (folder / "saves/one").write_text(text)
    recomps._link_saves(recomp, data, library)
    assert (data / "saves/one").read_text() == "there"
    assert (data / "saves.before/one").read_text() == "here"


def write_at(path: Path, text: str, seconds: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    os.utime(path, (seconds, seconds))


def test_the_newer_save_file_wins_and_the_older_one_stays(server: Server, tmp_path: Path) -> None:
    assert server
    recomp = replace(recomp_for(b""), save_files=("in/a.eep", "in/slots", "in/none"))
    data, library = recomps.data_folder(recomp) / "in", tmp_path / "library"
    recomps.share_files(recomp, library)  # Nothing is there yet.
    write_at(data / "a.eep", "first", 100)
    write_at(data / "slots/1/x", "slot", 100)
    write_at(data / "slots/1/x.lock", "", 100)
    recomps.share_files(recomp, library)
    assert not (library / "slots/1/x.lock").exists()
    assert (library / "a.eep").read_text() == "first"
    assert (library / "slots/1/x").read_text() == "slot"
    # The player went on in the game.
    write_at(data / "a.eep", "second", 200)
    recomps.share_files(recomp, library)
    assert (library / "a.eep").read_text() == "second"
    assert (library / "a.eep.before").read_text() == "first"
    # And then brought a save from another computer.
    write_at(library / "a.eep", "third", 300)
    write_at(library / "slots/2/x", "other", 300)
    recomps.share_files(recomp, library)
    assert (data / "a.eep").read_text() == "third"
    assert (data / "slots/2/x").read_text() == "other"
    assert (library / "a.eep.before").read_text() == "second"
    # The copies that tubeplay keeps are no saves of the game.
    assert sorted(path.name for path in data.iterdir()) == ["a.eep", "slots"]


@pytest.mark.xfail(
    raises=AssertionError,
    reason="A save that is deleted in one place comes back from the other. To do: note in "
    "share_files() which files both places had, and take one that is gone as deleted.",
)
@pytest.mark.parametrize("place", ["game", "library"])
def test_a_deleted_save_file_stays_deleted(server: Server, tmp_path: Path, place: str) -> None:
    assert server
    recomp = replace(recomp_for(b""), save_files=("a.eep",))
    data, library = recomps.data_folder(recomp), tmp_path / "library"
    write_at(data / "a.eep", "a save", 100)
    recomps.share_files(recomp, library)
    ((data if place == "game" else library) / "a.eep").unlink()
    recomps.share_files(recomp, library)
    assert not (data / "a.eep").exists()


def test_an_arcade_game_gets_its_own_sets_only(tmp_path: Path) -> None:
    recomp = replace(recomp_for(b""), sets=("scud", "scudplus"))
    data, folder = tmp_path / "data", tmp_path / "roms"
    data.mkdir()
    folder.mkdir()
    for name in ("scud", "daytona"):
        (folder / f"{name}.zip").write_text(name)
    recomps._link_sets(recomp, data, folder)
    recomps._link_sets(recomp, data, folder)
    assert [path.name for path in (data / "roms").iterdir()] == ["scud.zip"]
    assert (data / "roms/scud.zip").read_text() == "scud"


def test_games_of_one_program_share_its_download() -> None:
    one, other = (replace(recomp_for(b""), key=key, family="many") for key in "ab")
    assert recomps.program_folder(one) == recomps.program_folder(other)
    assert recomps.data_folder(one) != recomps.data_folder(other)


# --- All of it ---------------------------------------------------------------


def test_prepare(server: Server, tmp_path: Path) -> None:
    game, archive = cartridge("NAAE"), packed()
    recomp = replace(
        recomp_for(archive),
        copy="rom.z64",
        made="made.bin",
        writes=("game/data", "data"),
        files=(File("a.ini", always={"b": 1}),),
    )
    recomp = replace(
        recomp,
        original=replace(recomp.original, sha1=hashlib.sha1(game).hexdigest()),  # noqa: S324
    )
    server.files[recomp.release.url] = archive
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as made:
        made.writestr("a.v64", swapped(game, 2))
    found = Found(path, "a.v64")
    place = recomps.prepare(recomp, found, tmp_path / "saves", quiet)
    assert place.original.read_bytes() == game
    assert (place.data / "a.ini").read_text() == "b=1\n"
    assert (recomps.program_folder(recomp) / "game/data").readlink() == place.data / "data"
    assert recomps.first_start(recomp, place.data)
    (place.data / "made.bin").touch()
    recomps.prepare(recomp, found, tmp_path / "saves", quiet)
    assert not recomps.first_start(recomp, place.data)
    # Files that an older version made do not stay.
    newer = replace(recomp, release=replace(recomp.release, version="2"))
    recomps.prepare(newer, found, tmp_path / "saves", quiet)
    assert recomps.first_start(newer, place.data)


def test_a_changed_original_is_refused(server: Server, tmp_path: Path) -> None:
    archive = packed()
    recomp = replace(recomp_for(archive), copy="rom.z64")
    recomp = replace(recomp, original=replace(recomp.original, sha1="0" * 40))
    server.files[recomp.release.url] = archive
    path = tmp_path / "a.z64"
    path.write_bytes(cartridge("NAAE"))
    with pytest.raises(RecompError, match=r"a\.z64 is damaged or changed"):
        recomps.prepare(recomp, Found(path), tmp_path / "saves", quiet)
    assert not (recomps.data_folder(recomp) / "rom.z64").exists()


def test_the_environment(tmp_path: Path) -> None:
    place = recomps.Place(tmp_path / "run", tmp_path, tmp_path / "rom")
    plain = recomp_for(b"")
    assert "GALLIUM_DRIVER" not in recomps.environment(plain, place)
    assert "TUBEPLAY_STAGE_PRELOAD" not in recomps.environment(plain, place)
    special = replace(plain, opengl=True, apart=True, environment={"HERE": "{data}/x"})
    made = recomps.environment(special, place)
    assert made["GALLIUM_DRIVER"] == "zink"
    assert made["TUBEPLAY_STAGE_PRELOAD"].endswith("tvapart.so")
    assert made["HERE"] == f"{tmp_path}/x"
    # On the PC, a game draws as its makers meant it to.
    here = recomps.environment(special, place, on_pc=True)
    assert here["HERE"] == f"{tmp_path}/x"
    assert not {"GALLIUM_DRIVER", "TUBEPLAY_STAGE_PRELOAD"} & here.keys()


def test_am2r_original_detection_and_patching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pc = tmp_path / "roms/pc"
    pc.mkdir(parents=True)

    # An unofficial Linux zip containing game.unx is rejected.
    linux_zip = pc / "AM2R_linux.zip"
    with zipfile.ZipFile(linux_zip, "w") as zf:
        zf.writestr("AM2R.exe", b"exe")
        zf.writestr("data.win", b"win")
        zf.writestr("D3DX9_43.dll", b"dll")
        zf.writestr("game.unx", b"linux")
    assert originals.pc_code(linux_zip) == ""

    # Valid Windows zip is recognised by data.win's SHA-256 and built into data/runner.
    exe_bytes, win_bytes, dll_bytes = b"exe-11", b"win-11", b"dll-11"
    hashes = {
        "AM2R.exe": hashlib.sha256(exe_bytes).hexdigest(),
        "data.win": hashlib.sha256(win_bytes).hexdigest(),
        "D3DX9_43.dll": hashlib.sha256(dll_bytes).hexdigest(),
    }
    monkeypatch.setattr(recomps, "_AM2R_11_HASHES", hashes)
    am2r_orig = replace(recomps.AM2R.original, codes=frozenset({hashes["data.win"]}))
    source = pc / "AM2R_11.zip"
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("AM2R.exe", exe_bytes)
        zf.writestr("data.win", win_bytes)
        zf.writestr("D3DX9_43.dll", dll_bytes)
        zf.writestr("MusTitle.OGG", b"ogg")
    found = originals.find(tmp_path, {"am2r": am2r_orig})
    assert found == {"am2r": Found(source)}

    # Fake patcher directory and a small shell xdelta3 stand-in that writes dst from src+patch.
    patcher_data = tmp_path / "patcher/data"
    (patcher_data / "files_to_copy").mkdir(parents=True)
    (patcher_data / "files_to_copy/Extra.TXT").write_bytes(b"extra")
    (patcher_data / "HDR_HQ_in-game_music").mkdir()
    (patcher_data / "HDR_HQ_in-game_music/HQ.OGG").write_bytes(b"hq")
    (patcher_data / "AM2R.AppDir/usr/lib32").mkdir(parents=True)
    (patcher_data / "AM2R.AppDir/usr/lib32/libfake.so").write_bytes(b"so")
    (patcher_data / "AM2R.xdelta").write_bytes(b"+runner")
    (patcher_data / "game.xdelta").write_bytes(b"+game")

    fake_xdelta = tmp_path / "xdelta3"
    fake_xdelta.write_text('#!/bin/sh\ncat "$2" "$3" > "$4"\n')
    fake_xdelta.chmod(0o755)

    # Missing system xdelta3 fails cleanly with install instructions.
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    data = tmp_path / "data"
    data.mkdir()
    with pytest.raises(RecompError, match=r"xdelta3"):
        recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet)

    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: str(fake_xdelta) if name == "xdelta3" else None,
    )
    runner = recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet)
    assert runner == data / "runner"
    assert runner.read_bytes() == b"exe-11+runner"
    assert (data / "assets/game.unx").read_bytes() == b"win-11+game"
    assert (data / "assets/mustitle.ogg").read_bytes() == b"ogg"
    assert (data / "assets/extra.txt").read_bytes() == b"extra"
    assert (data / "assets/hq.ogg").read_bytes() == b"hq"
    assert (data / "lib32/libfake.so").read_bytes() == b"so"
    assert source.is_file()

    # Second start verifies runner and lib32 hashes without needing xdelta3 again.
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet) == runner

    # Tampering with runner or lib32 is rejected.
    (data / "lib32/libfake.so").write_bytes(b"tampered")
    with pytest.raises(RecompError, match="changed since it was installed"):
        recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet)
    (data / "lib32/libfake.so").write_bytes(b"so")
    (data / "lib32/extra.so").write_bytes(b"stray")
    with pytest.raises(RecompError, match="changed since it was installed"):
        recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet)
    (data / "lib32/extra.so").unlink()

    # Legacy plain-text version mark upgrades cleanly across two consecutive runs.
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: str(fake_xdelta) if name == "xdelta3" else None,
    )
    (data / "tubeplay-version").write_text("1.5.5")
    assert recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet) == runner
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert recomps._build_am2r(patcher_data, source, data, "1.5.5", quiet) == runner

    monkeypatch.setattr(
        shutil,
        "which",
        lambda name: str(fake_xdelta) if name == "xdelta3" else None,
    )

    # Corrupted AM2R.exe in zip fails hash verification cleanly.
    bad_source = pc / "bad.zip"
    with zipfile.ZipFile(bad_source, "w") as zf:
        zf.writestr("AM2R.exe", b"tampered")
        zf.writestr("data.win", win_bytes)
        zf.writestr("D3DX9_43.dll", dll_bytes)
    with pytest.raises(RecompError, match=r"unexpected AM2R\.exe"):
        recomps._build_am2r(patcher_data, bad_source, tmp_path / "data2", "1.5.5", quiet)

    # A second entry that unpacks over the right AM2R.exe is found too.
    twice = pc / "twice.zip"
    with zipfile.ZipFile(twice, "w") as zf:
        zf.writestr("AM2R.exe", exe_bytes)
        zf.writestr("data.win", win_bytes)
        zf.writestr("D3DX9_43.dll", dll_bytes)
        zf.writestr("./AM2R.exe", b"tampered")
    with pytest.raises(RecompError, match=r"unexpected AM2R\.exe"):
        recomps._build_am2r(patcher_data, twice, tmp_path / "data3", "1.5.5", quiet)

    # Other files of the zip, which nothing checks, cannot take the place of the
    # patched game or of the patcher's files, whatever the case of their names.
    for stray in ("game.unx", "Game.UNX"):
        sneaky = pc / "sneaky.zip"
        with zipfile.ZipFile(sneaky, "w") as zf:
            zf.writestr("AM2R.exe", exe_bytes)
            zf.writestr("data.win", win_bytes)
            zf.writestr("D3DX9_43.dll", dll_bytes)
            zf.writestr(stray, b"another game")
            zf.writestr("EXTRA.txt", b"another text")
            zf.writestr("hq.ogg", b"another tune")
        data4 = tmp_path / f"data-{stray}"
        data4.mkdir()
        recomps._build_am2r(patcher_data, sneaky, data4, "1.5.5", quiet)
        assert (data4 / "assets/game.unx").read_bytes() == b"win-11+game"
        assert (data4 / "assets/extra.txt").read_bytes() == b"extra"
        assert (data4 / "assets/hq.ogg").read_bytes() == b"hq"
        assert sorted(path.name for path in (data4 / "assets").iterdir()) == [
            "extra.txt",
            "game.unx",
            "hq.ogg",
        ]

    # Without the 32-bit ELF loader, prepare() fails before downloading anything.
    monkeypatch.setattr(recomps, "_LD_LINUX_32", tmp_path / "no-ld-linux")
    with pytest.raises(RecompError, match=r"32-bit Linux support"):
        recomps.prepare(recomps.AM2R, Found(source), tmp_path / "saves", quiet)

    # GitHub archive downloads redirect to codeload.github.com.
    assert recomps._allowed("https://codeload.github.com/org/repo/zip/abc")
    assert not recomps._allowed("https://evil.github.com/file.zip")

    # write_settings disables GameMaker's flaky Linux joypad reader and enforces keyboard
    # bindings (driven by tubeplay.input.gptokeyb), while preserving taste settings in `first`.
    cfg_dir = tmp_path / "am2r-data/.config/AM2R"
    cfg_dir.mkdir(parents=True)
    cfg = cfg_dir / "config.ini"
    cfg.write_text('[Screen]\nWidescreen="1.000000"\nFullscreen="0.000000"\n')
    recomps.write_settings(recomps.AM2R, tmp_path / "am2r-data")
    text = cfg.read_text()
    assert 'Widescreen="0.000000"' in text
    assert 'Fullscreen="1.000000"' in text
    assert 'EnableXBJoypad="0.000000"' in text
    assert 'EnableJoystick="0.000000"' in text
    assert 'KeyboardButtonA="90.000000"' in text
    assert 'AutoMorph="1.000000"' in text
    # Player taste choices in `first` stay intact on subsequent starts.
    cfg.write_text(text.replace('AutoMorph="1.000000"', 'AutoMorph="0.000000"'))
    recomps.write_settings(recomps.AM2R, tmp_path / "am2r-data")
    assert 'AutoMorph="0.000000"' in cfg.read_text()


def _rave_eeprom(steer: int, gas: int, brake: int) -> bytes:
    ee = bytearray(8192)
    blk = bytearray(32)
    blk[0:6] = steer.to_bytes(2, "big") + gas.to_bytes(2, "big") + brake.to_bytes(2, "big")
    blk[0x1A:0x1E] = b"V154"
    blk[30:32] = (~sum(blk[:30]) & 0xFFFF).to_bytes(2, "big")
    ee[0x200:0x220] = blk
    return bytes(ee)


def test_rave_racer_eeprom_calibration_and_controls(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    rom = tmp_path / "raverace.zip"
    # Older cabinet dump (raveracw): wheel/gas/brake zero-points mismatch namco22-decompile.
    with zipfile.ZipFile(rom, "w") as zf:
        zf.writestr("rv1eeprm.9e", _rave_eeprom(0x0705, 0x058F, 0x02E1))

    recomps._calibrate_rave_racer_eeprom(data, rom)
    nv = data / "rr_eeprom.nv"
    assert nv.is_file()
    raw = nv.read_bytes()
    assert raw[0x200:0x206] == bytes.fromhex("082003e00bc0")
    assert raw[0x200:0x220] == raw[0x220:0x240]
    assert int.from_bytes(raw[0x21E:0x220], "big") == (~sum(raw[0x200:0x21E]) & 0xFFFF)

    # Already-calibrated EEPROM is left untouched (preserves mtime and records).
    mtime = nv.stat().st_mtime_ns
    recomps._calibrate_rave_racer_eeprom(data, rom)
    assert nv.stat().st_mtime_ns == mtime

    # Miscalibrated saved rr_eeprom.nv is repaired in place without losing other blocks.
    bad = bytearray(_rave_eeprom(0x0705, 0x058F, 0x02E1))
    bad[0x280:0x284] = b"\x01\x02\x03\x04"
    nv.write_bytes(bad)
    recomps._calibrate_rave_racer_eeprom(data, rom)
    fixed = nv.read_bytes()
    assert fixed[0x200:0x206] == bytes.fromhex("082003e00bc0")
    assert fixed[0x280:0x284] == b"\x01\x02\x03\x04"

    # First-run gamepad defaults are written once and player changes are preserved.
    recomps.write_settings(recomps.RAVE_RACER, data)
    cfg = data / "rr_controls.cfg"
    text = cfg.read_text()
    assert "pad_deadzone=4000" in text
    assert "stick_steering=1" in text
    assert "steer_return=480" in text
    assert "draw_distance=maximum" in text
    cfg.write_text(text.replace("stick_steering=1", "stick_steering=2"))
    recomps.write_settings(recomps.RAVE_RACER, data)
    assert "stick_steering=2" in cfg.read_text()
