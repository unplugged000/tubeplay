"""Cheats: codes that change a game while it runs.

A cheat file is in RetroArch's format, has the name of its game and ends in
.cht. tubeplay finds it beside the game, and in the cheat database that it
downloads from the libretro build server. The player switches cheats on in the
in-game menu, and native/libretro/coreoptions.c gives the codes that are on to the core.
"""

import io
import json
import re
import shutil
import time
import zipfile
import zlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from tubeplay.base import paths
from tubeplay.games import cores
from tubeplay.games.library import Game, Library
from tubeplay.games.systems import SYSTEMS

DATABASE_URL = cores.SERVER + "/assets/frontend/cheats.zip"
# In December 2026 the database was 39 MB, and 58 MB unpacked for tubeplay's systems.
MAX_DOWNLOAD = 100 * 1024 * 1024
MAX_UNPACKED = 300 * 1024 * 1024
MAX_FILES = 60_000
# The largest file had 3 MB, with 30,911 cheats for one Nintendo 64 game.
MAX_FILE = 4 * 1024 * 1024
# The longest code had 6,187 characters.
MAX_CODE = 8192
# What each core's own parser takes, read in its source on 23 December 2026:
#   snes9x            copies a code into 256 bytes without looking at its length
#   fceumm            does the same in older builds, and cuts a code at 1,023 characters
#                     in newer ones
#   genesis_plus_gx   cuts a code at 255 characters, and has room for 150 codes at a
#                     time: it writes the next one behind its table
#   mupen64plus_next  has room for 256 numbers in a code, and does not count them
#   mgba              reads a code through a small window, at any length
# The database has codes beyond each of these, 51 of its 564,102. A core that is not named here
# gets short codes only. A code that would be cut is another code: it stays out.
SHORT_CODE = 255
_ANY_LENGTH = frozenset({"mgba", "mupen64plus_next"})
_MOST_NUMBERS = {"mupen64plus_next": 256}
_MOST_AT_ONCE = {"genesis_plus_gx": 150}
MAX_NAME = 120
# The codes that are on, with a line end each, may have this many characters.
# native/libretro/coreoptions.c reads no more than MAX_CHEATS_BYTES, which is larger.
MAX_ON = 200_000
# Cheat devices. A file of the database can name the one that its codes were made for.
DEVICES = ("Action Replay", "Code Breaker", "Game Buster", "Game Genie", "GameShark", "Xploder")

_LINE = re.compile(r"\s*cheat(\d{1,6})_(desc|code|handler)\s*=(.*)")
# The characters of every code in the database, but for some thirty broken ones.
# A core reads a code with a parser of its own, written in C, and the build
# server signs nothing: anything else stays out.
_CODE = re.compile(r"[0-9A-Za-z+?:;$*.#_ -]+")
_NUMBER = re.compile(r"[0-9A-Fa-f]+")
# RetroArch writes these as "_" in the name of a file.
_NOT_IN_NAMES = re.compile(r'[&*/:`<>?\\|"]')


class CheatError(Exception):
    """The cheat database could not be downloaded, with a message for the player."""


@dataclass(frozen=True)
class Cheat:
    name: str
    code: str


def parse(text: str, device: str = "") -> list[Cheat]:
    """Return the cheats of a file that a core can run, in the file's order.

    RetroArch runs a cheat with a handler itself, by writing to the game's
    memory. The core gets none of it, so tubeplay cannot run it.
    """
    found: dict[int, dict[str, str]] = {}
    for line in text.splitlines():
        if match := _LINE.match(line):
            value = match[3].strip().removeprefix('"').removesuffix('"')
            found.setdefault(int(match[1]), {})[match[2]] = value
    cheats = []
    for number in sorted(found):
        entry = found[number]
        code = entry.get("code", "").strip()
        if entry.get("handler", "0") not in ("", "0"):
            continue
        if not code or len(code) > MAX_CODE or not _CODE.fullmatch(code):
            continue
        name = " ".join(entry.get("desc", "").split())[:MAX_NAME] or f"Cheat {number + 1}"
        cheats.append(Cheat(f"{name} ({device})" if device else name, code))
    return cheats


def longest(core: str) -> int:
    """Return the length of the longest code that a core's parser takes."""
    return MAX_CODE if core in _ANY_LENGTH else SHORT_CODE


def fits(core: str, code: str) -> bool:
    """Return whether a core's parser takes this code whole, and within its tables."""
    if len(code) > longest(core):
        return False
    most = _MOST_NUMBERS.get(core)
    return most is None or len(_NUMBER.findall(code)) <= most


def too_many(core: str, codes: Sequence[str]) -> bool:
    """Return whether these are more codes than may be on at once."""
    if sum(len(code) + 1 for code in codes) > MAX_ON:
        return True
    most = _MOST_AT_ONCE.get(core)
    return most is not None and sum(code.count("+") + 1 for code in codes) > most


def read(path: Path, device: str = "") -> list[Cheat]:
    try:
        if path.stat().st_size > MAX_FILE:
            return []
        return parse(path.read_text(errors="replace"), device)
    except OSError:
        return []


def files(library: Library, game: Game, database: Path | None = None) -> list[tuple[Path, str]]:
    """Return the game's cheat files, each with the device its codes are for.

    The player's own file beside the game comes first, then the database's. A
    file belongs to a game of exactly its name. The same game from another
    region, or in another revision, often needs other codes.
    """
    if not game.system.cheats:
        return []
    name = _NOT_IN_NAMES.sub("_", game.name)
    folder = (database or paths.CHEATS) / game.system.cheats
    wanted = [
        (library.path(game).with_name(f"{game.name}.cht"), ""),
        (folder / f"{name}.cht", ""),
        *((folder / f"{name} ({device}).cht", device) for device in DEVICES),
    ]
    return [(path, device) for path, device in wanted if path.is_file()]


def for_game(library: Library, game: Game, database: Path | None = None) -> list[Cheat]:
    """Return the cheats of a game that its core can take.

    A code that two files have is listed once.
    """
    cheats: dict[str, Cheat] = {}
    for path, device in files(library, game, database):
        for cheat in read(path, device):
            if fits(game.system.core, cheat.code):
                cheats.setdefault(cheat.code, cheat)
    return list(cheats.values())


def record(states_dir: Path, game_name: str) -> Path:
    """Return the file that keeps which cheats of a game are on: one code in a line."""
    return states_dir / f"{game_name}.cheats"


def read_on(states_dir: Path, game_name: str) -> set[str]:
    """Return the codes that were on when the game was last played."""
    path = record(states_dir, game_name)
    try:
        if path.stat().st_size > MAX_ON:
            return set()
        return {line for line in path.read_text(errors="replace").splitlines() if line}
    except OSError:
        return set()


def write_on(states_dir: Path, game_name: str, codes: Iterable[str]) -> None:
    """Keep which cheats of a game are on. With none, there is no file."""
    path = record(states_dir, game_name)
    text = "".join(f"{code}\n" for code in codes)
    if not text:
        path.unlink(missing_ok=True)
    else:
        states_dir.mkdir(parents=True, exist_ok=True)
        paths.write_atomic(path, text)


def about(folder: Path | None = None) -> tuple[int, str] | None:
    """Return how many files the downloaded database has, and the day of the download."""
    try:
        data = json.loads(((folder or paths.CHEATS) / "about.json").read_text())
        return int(data["files"]), str(data["day"])
    except OSError, ValueError, KeyError, TypeError:
        return None


def _wanted(item: zipfile.ZipInfo, folders: set[str]) -> tuple[str, str] | None:
    """Return the folder and the name to store a file of the database under, or None."""
    parts = PurePosixPath(item.filename).parts
    if item.is_dir() or len(parts) != 2 or parts[0] not in folders:
        return None
    name = parts[1]
    plain = not name.startswith(".") and "\\" not in name and "\0" not in name
    if not plain or not name.endswith(".cht") or len(name.encode()) > 240:
        return None
    # `cores.unpacked` refuses the other compressions.
    if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        return None
    return (parts[0], name) if item.file_size <= MAX_FILE else None


def download(folder: Path | None = None) -> int:
    """Download the cheat database. Return how many files it has for tubeplay's systems.

    The database on the build server holds a folder for each system, with the
    cheat files that RetroArch's own "Update Cheats" fetches. Only the systems
    whose cores run cheats are kept. The old database stays until the new one
    is complete.
    """
    folder = folder or paths.CHEATS
    try:
        data = cores.download(DATABASE_URL, MAX_DOWNLOAD)
    except cores.CoreError as error:
        raise CheatError(str(error)) from error
    folders = {system.cheats for system in SYSTEMS if system.cheats}
    new, old = folder.with_name(folder.name + ".new"), folder.with_name(folder.name + ".old")
    shutil.rmtree(new, ignore_errors=True)
    count = size = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for item in archive.infolist():
                if (place := _wanted(item, folders)) is None:
                    continue
                # The size in the zip is only what the server says. This counts
                # what was really unpacked, which is never more than MAX_FILE.
                content = cores.unpacked(archive, item, MAX_FILE)
                count, size = count + 1, size + len(content)
                if count > MAX_FILES or size > MAX_UNPACKED:
                    raise CheatError("the download is too large")
                target = new.joinpath(*place)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        if not count:
            raise CheatError("the download has no cheats for these systems")
        day = time.strftime("%Y-%m-%d")
        paths.write_atomic(new / "about.json", json.dumps({"files": count, "day": day}) + "\n")
        shutil.rmtree(old, ignore_errors=True)
        if folder.exists():
            folder.rename(old)
        try:
            new.rename(folder)
        except OSError:
            if old.exists():
                old.rename(folder)
            raise
        shutil.rmtree(old, ignore_errors=True)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as error:
        raise CheatError("the download is damaged") from error
    except OSError as error:
        raise CheatError(f"the cheats could not be stored: {error.strerror or error}") from error
    finally:
        shutil.rmtree(new, ignore_errors=True)
    return count


def main() -> int:
    """Download the cheat database from the command line."""
    try:
        count = download()
    except CheatError as error:
        print(f"The cheats could not be downloaded: {error}.")
        return 1
    print(f"{count} cheat files are in {paths.CHEATS}.")
    return 0
