"""Finds the player's own copies of the games that recomps were made from.

File names say little, so a game is recognised by the code in its header. An arcade game
is a zip with a file for each chip, and one chip of its program tells which game it is.
"""

import contextlib
import hashlib
import struct
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from tubeplay.games import archives, cores

_ARCADE = frozenset({"namco_s22", "sega_model2", "sega_model3"})

# Names of original consoles and arcade boards that are not in systems.py.
SYSTEM_NAMES: Mapping[str, str] = {
    "nintendo_gc": "GameCube",
    "nintendo_wii": "Wii",
    "nintendo_3ds": "Nintendo 3DS",
    "pc": "PC",
    "namco_s22": "Namco System 22",
    "sega_model2": "Sega Model 2",
    "sega_model3": "Sega Model 3",
}


@dataclass(frozen=True)
class Original:
    """The game that the player has to own."""

    name: str  # For the player, with its version.
    folders: tuple[str, ...]  # In the Library's `roms`.
    # The codes in the headers of the versions that fit, and the revision after a dot. Of
    # an arcade game: the CRC-32 of a chip of its program.
    codes: frozenset[str]
    # Of a cartridge game, in the byte order of the console. Empty: any copy will do.
    sha1: str = ""

    @property
    def arcade(self) -> bool:
        return self.folders[0] in _ARCADE

    @property
    def zipped(self) -> bool:
        """Return whether the game can stay in a zip."""
        return self.arcade or "nintendo_n64" in self.folders or "pc" in self.folders


@dataclass(frozen=True)
class Found:
    """The player's copy of a game: a file, or a file in a zip."""

    path: Path
    member: str = ""


def folder_of(original: Original, found: Found | None = None, root: Path | None = None) -> str:
    """Return which `roms/` folder `found` came from, or the original's first."""
    if found is not None and root is not None:
        with contextlib.suppress(ValueError, IndexError):
            top = found.path.relative_to(root / "roms").parts[0]
            if top in original.folders:
                return top
    return original.folders[0]


_CARTRIDGES = frozenset({".n64", ".v64", ".z64", ".bin", ".u1"})
_DISCS = frozenset({".iso", ".gcm", ".rvz", ".wia", ".ciso"})
_CARDS = frozenset({".3ds", ".cci"})
_ARCHIVES = frozenset({".zip", ".7z", ".rar"})
# Where these formats keep the start of the disc.
_DISC_HEADERS = {b"RVZ\x01": 0x58, b"WIA\x01": 0x58, b"CISO": 0x8000}


def big_endian(data: bytes) -> bytes:
    """Return a Nintendo 64 game in the console's byte order, whatever it was dumped in."""
    if data[:4] == b"\x37\x80\x40\x12":
        swapped = bytearray(data)
        swapped[0::2], swapped[1::2] = data[1::2], data[0::2]
        return bytes(swapped)
    if data[:4] == b"\x40\x12\x37\x80":
        swapped = bytearray(data)
        for at in range(4):
            swapped[at::4] = data[3 - at :: 4]
        return bytes(swapped)
    return data


def _start_of(found: Found, size: int) -> bytes:
    try:
        if found.member:
            with zipfile.ZipFile(found.path) as archive, archive.open(found.member) as file:
                return file.read(size)
        with found.path.open("rb") as file:
            return file.read(size)
    except OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError, KeyError:
        return b""


def cartridge_code(found: Found) -> str:
    """Return the code and revision in a Nintendo 64 game's header, such as NBKE.0."""
    header = big_endian(_start_of(found, 64))
    if len(header) < 64 or header[:2] != b"\x80\x37":
        return ""
    return f"{header[0x3B:0x3F].decode('ascii', 'replace')}.{header[0x3F]}"


def disc_code(found: Found) -> str:
    """Return the code and revision of a GameCube or Wii disc, such as GZ2E01.0."""
    try:
        with found.path.open("rb") as file:
            file.seek(_DISC_HEADERS.get(file.read(4), 0))
            header = file.read(8)
    except OSError:
        return ""
    if len(header) < 8:
        return ""
    return f"{header[:6].decode('ascii', 'replace')}.{header[7]}"


def card_code(found: Found) -> str:
    """Return the number of a Nintendo 3DS game, such as 0004000000030100.

    A game that is still encrypted has none: no recomp can read it.
    """
    try:
        with found.path.open("rb") as file:
            header = file.read(0x200)
            if len(header) < 0x200 or header[0x100:0x104] != b"NCSD":
                return ""
            file.seek(struct.unpack_from("<I", header, 0x120)[0] * 0x200)
            program = file.read(0x200)
    except OSError:
        return ""
    if program[0x100:0x104] != b"NCCH" or len(program) < 0x200 or not program[0x18F] & 4:
        return ""
    return header[0x108:0x110][::-1].hex()


_MAX_PC_DATA = 64 * 1024 * 1024


def pc_code(path: Path) -> str:
    """Return the SHA-256 of a PC zip's main data file (`data.win`), or empty."""
    with (
        contextlib.suppress(OSError, zipfile.BadZipFile, cores.CoreError),
        zipfile.ZipFile(path) as z,
    ):
        names = set(z.namelist())
        if {"AM2R.exe", "data.win", "D3DX9_43.dll"} <= names and "game.unx" not in names:
            data = cores.unpacked(z, z.getinfo("data.win"), _MAX_PC_DATA)
            return hashlib.sha256(data).hexdigest()
    return ""


def _files(folder: Path) -> list[Path]:
    try:
        return sorted(path for path in folder.rglob("*") if not path.name.startswith("."))
    except OSError:
        return []


def _coded(folder: Path) -> Iterator[tuple[str, Found]]:
    """Return the games in a folder of the Library, each with its code."""
    for path in _files(folder):
        ending = path.suffix.lower()
        if folder.name in _ARCADE:
            if ending == ".zip":
                with contextlib.suppress(OSError, zipfile.BadZipFile), zipfile.ZipFile(path) as z:
                    for chip in z.infolist():
                        yield f"{chip.CRC:08x}", Found(path)
        elif folder.name == "nintendo_n64":
            if ending in _CARTRIDGES:
                yield cartridge_code(Found(path)), Found(path)
            elif ending == ".zip":
                for member in archives.games_in(path, _CARTRIDGES):
                    yield cartridge_code(Found(path, member)), Found(path, member)
        elif folder.name == "nintendo_3ds":
            if ending in _CARDS:
                yield card_code(Found(path)), Found(path)
        elif folder.name == "pc":
            if ending == ".zip":
                yield pc_code(path), Found(path)
        elif ending in _DISCS:
            yield disc_code(Found(path)), Found(path)


def find(root: Path, wanted: Mapping[str, Original]) -> dict[str, Found]:
    """Return the player's copies in a Library, by the keys of `wanted`.

    This opens every game in some folders and reads its header, so it takes a moment.
    """
    codes: dict[str, Found] = {}
    for folder in sorted({name for original in wanted.values() for name in original.folders}):
        for code, found in _coded(root / "roms" / folder):
            if code:
                codes.setdefault(code, found)
    result = {}
    for key, original in wanted.items():
        fitting = [codes[code] for code in sorted(original.codes) if code in codes]
        if fitting:
            result[key] = fitting[0]
    return result


def advice(root: Path, original: Original) -> str:
    """Return what the player can do about a missing original."""
    text = f"Add {original.name} to roms/{original.folders[0]}"
    if not original.zipped:
        with contextlib.suppress(OSError):
            for name in original.folders:
                if any(p.suffix.lower() in _ARCHIVES for p in (root / "roms" / name).iterdir()):
                    return f"{text}. A game in an archive has to be unpacked first"
    return text
