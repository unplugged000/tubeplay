"""Find the games in the Library."""

import gzip
import os
import re
import shutil
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path, PurePosixPath

from tubeplay.base import paths
from tubeplay.base.timing import GameTiming
from tubeplay.games import archives, originals, portmaster, recomps
from tubeplay.games.originals import Found
from tubeplay.games.systems import BY_FOLDER, PORTS, RECOMPS, SYSTEMS, System


@dataclass(frozen=True)
class ArcadeGame:
    title: str
    timing: GameTiming
    vertical: bool


@cache
def arcade_games() -> dict[str, ArcadeGame]:
    """Return the arcade database, by the name of the game's archive."""
    games = {}
    text = gzip.decompress((paths.DATA_FILES / "arcade.tsv.gz").read_bytes()).decode()
    for line in text.splitlines():
        name, title, refresh, lines, vertical = line.split("\t")
        timing = GameTiming(float(refresh), int(lines))
        games[name] = ArcadeGame(title, timing, vertical == "1")
    return games


@dataclass(frozen=True)
class Game:
    """One entry in a system folder."""

    system: System
    path: Path  # Relative to the system folder.
    title: str
    # Its name inside `path`, when that is a zip.
    member: str = ""
    # The zip holds other games as well.
    shared: bool = False
    # An arcade game for a screen that stands on its short side. It is shown upright.
    vertical: bool = False

    @property
    def key(self) -> str:
        """The game's name in tubeplay's own lists."""
        if self.system is RECOMPS:
            return f"{self.system.folder}/{self.name}"
        inside = f"#{self.member}" if self.shared else ""
        return f"{self.system.folder}/{self.path}{inside}"

    @property
    def name(self) -> str:
        """The game's file name without its ending. Saves are named after it.

        A game alone in a zip has the zip's name, because the name inside can be
        as poor as "rom", and then two games would share a save.
        """
        return PurePosixPath(self.member).stem if self.shared else self.path.stem

    @property
    def folder(self) -> tuple[str, ...]:
        return self.path.parent.parts


# RetroArch changes a game as it loads it, with a patch file beside it that has
# the game's name and one of these endings: a translation, or a hack.
# The arcade and disc cores read their own files, so there it does not.
PATCHES = (".ips", ".bps", ".ups", ".xdelta")


def patches(folder: Path, name: str) -> Iterator[Path]:
    """Yield the patch files in a folder for the game of this name.

    After the first patch, RetroArch applies those numbered 1 to 9.
    """
    for ending in PATCHES:
        for number in ("", *map(str, range(1, 10))):
            path = folder / f"{name}{ending}{number}"
            if path.is_file():
                yield path


def sort_key(text: str) -> tuple[bool, str]:
    """Sort names without regard to case, with digits and symbols first."""
    folded = text.casefold()
    return folded[:1].isalpha(), folded


def m3u_discs(path: Path) -> list[tuple[Path, str]]:
    """Return the discs of a playlist in its order: each one's file and its name.

    A line can name its disc after a `|`. Otherwise the file's name does.
    """
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    discs = []
    for line in lines:
        name, _, label = line.strip().partition("|")
        if name and not name.startswith("#"):
            file = Path(os.path.normpath(path.parent / name.strip().replace("\\", "/")))
            discs.append((file, label.strip() or file.stem))
    return discs


def _m3u_entries(path: Path) -> set[Path]:
    return {file for file, _ in m3u_discs(path)}


def cue_files(path: Path) -> set[Path]:
    """Return the track files a cue sheet names. They are not games."""
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return set()
    names = re.findall(r'^\s*FILE\s+"?(.+?)"?\s+\w+\s*$', text, re.MULTILINE | re.IGNORECASE)
    return {Path(os.path.normpath(path.parent / name.strip().replace("\\", "/"))) for name in names}


def _title(name: str) -> str:
    """Linux names are bytes. GTK refuses text with a byte that is not UTF-8."""
    return os.fsencode(name).decode(errors="replace")


def _zipped(system: System, root: Path, files: list[Path]) -> list[Game]:
    """Return the games in zips, except those that are also there unpacked."""
    if not system.zipped:
        return []
    loose = {
        (path.parent, path.stem.casefold())
        for path in files
        if path.suffix.lower() in system.extensions
    }
    games = []
    for path in files:
        if path.suffix.lower() != ".zip":
            continue
        members = archives.games_in(path, system.zipped)
        for member in members:
            game = Game(system, path.relative_to(root), "", member, shared=len(members) > 1)
            if (path.parent, game.name.casefold()) not in loose:
                games.append(replace(game, title=_title(game.name)))
    return games


_EUROPE = {
    *("europe", "germany", "france", "spain", "italy", "netherlands", "sweden"),
    *("united kingdom", "australia", "scandinavia"),
}


def is_european(name: str) -> bool:
    """Return whether a file name says that the game is for 50 Hz countries only.

    Joint `(Europe, Brazil)` releases (for example Tectoy Master System games) carry
    the European 50 Hz ROM, whereas `(Brazil)` alone or `(USA, Brazil)` are 60 Hz.
    """
    found = re.search(r"\(([^)]*)\)", name)
    regions = {part.strip().lower() for part in found[1].split(",")} if found else set()
    return bool(regions & _EUROPE) and regions <= (_EUROPE | {"brazil"})


def _leads_back(path: Path) -> bool:
    """Return whether a link leads to a folder that it is in."""
    if not path.is_symlink():
        return False
    target = path.resolve()
    ancestors = [path.parent, *path.parent.parents]
    return any(folder.resolve() == target for folder in ancestors)


def _searched(folder: Path, names: Iterable[str]) -> list[str]:
    """Return which of the folders in a folder can have games."""
    return sorted(
        name for name in names if not name.startswith((".", "_")) and not _leads_back(folder / name)
    )


def _files(root: Path) -> list[Path]:
    found = []
    for folder, folders, names in os.walk(root, followlinks=True):
        folders[:] = _searched(Path(folder), folders)
        found += [Path(folder) / name for name in names if not name.startswith(".")]
    return found


class Library:
    """The player's games, BIOS files and saves. docs/adr/0003 has the layout."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._games: dict[str, list[Game]] = {}
        # Tells whoever keeps something made of the games that it is out of date.
        self.reloads = 0
        # When each folder under `roms/` last changed, and the folders that were in it then.
        self._folders: dict[Path, tuple[int, list[Path]]] = {}
        # The player's own copies of the games that recomps were made from.
        self.originals: dict[str, Found] = {}

    def games(self, system: System) -> list[Game]:
        """Return a system's games in order. The first call reads the folder."""
        if system.folder not in self._games:
            self._games[system.folder] = self._scan(system)
        return self._games[system.folder]

    def reload(self) -> None:
        """Forget cached scans so added or removed games and ports appear."""
        self._games.clear()
        self.reloads += 1

    def stamp(self) -> dict[Path, int]:
        """Return when each folder that can have games last changed.

        Cheap: it reads again only the folders that did. What is inside a port's own folder
        does not count, as ports keep their saves and logs there.
        """
        roms, stamp = self.root / "roms", {}
        waiting = [roms]
        while waiting:
            folder = waiting.pop()
            try:
                changed = folder.stat().st_mtime_ns
                if self._folders.get(folder, (0,))[0] != changed:
                    names = [entry.name for entry in os.scandir(folder) if entry.is_dir()]
                    inside = [] if folder == roms / PORTS.folder else _searched(folder, names)
                    self._folders[folder] = changed, [folder / name for name in inside]
            except OSError:
                continue
            stamp[folder] = changed
            waiting += self._folders[folder][1]
        return stamp

    def systems(self) -> list[System]:
        """Return the systems that have games, plus Recomps and Ports when present."""
        return [system for system in (*SYSTEMS, RECOMPS, PORTS) if self.games(system)]

    def find(self, key: str) -> Game | None:
        """Return the game with a key from tubeplay's lists, if it is still there."""
        system = BY_FOLDER.get(key.partition("/")[0])
        if system is None:
            return None
        return next((game for game in self.games(system) if game.key == key), None)

    def path(self, game: Game) -> Path:
        return self.root / "roms" / game.system.folder / game.path

    def content(self, game: Game) -> Path:
        """Return the file for the core. A game in a zip has one after `unpack`."""
        if not game.member:
            return self.path(game)
        # RetroArch names saves after the file, and options for a folder after that.
        folder = game.folder[-1] if game.folder else game.system.folder
        return paths.UNPACKED / folder / (game.name + PurePosixPath(game.member).suffix.lower())

    def unpack(self, game: Game) -> None:
        """Get the core's file ready. Only the last game is kept.

        Its patches go with it. RetroArch looks for them beside the file it loads,
        and would not find them beside the zip.
        """
        if game.member:
            archives.forget(paths.UNPACKED)
            content = self.content(game)
            archives.unpack(self.path(game), game.member, content)
            for patch in patches(self.path(game).parent, game.name):
                shutil.copyfile(patch, content.with_name(patch.name))

    def discs(self, game: Game) -> list[str]:
        """Return the names of a game's discs. Only a playlist has any."""
        if game.path.suffix.lower() != ".m3u":
            return []
        return [name for _, name in m3u_discs(self.path(game))]

    def missing_folders(self) -> list[Path]:
        """Return the folders of the layout that are not there yet."""
        wanted = [self.root / "roms" / system.folder for system in SYSTEMS]
        # A link counts as there, even while the drive it leads to is away.
        return [p for p in (*wanted, self.bios) if not (p.exists() or p.is_symlink())]

    def create_folders(self) -> None:
        """Create the missing folders. Nothing that exists is touched."""
        for path in self.missing_folders():
            path.mkdir(parents=True, exist_ok=True)

    @property
    def bios(self) -> Path:
        return self.root / "bios"

    def saves(self, system: System) -> Path:
        return self.root / "saves" / system.folder

    def states(self, system: System) -> Path:
        """tubeplay's own save states, apart from the saves: a core's update can end them."""
        return self.saves(system) / system.emulator / "tubeplay"

    def missing_bios(self, system: System) -> str | None:
        """Return the name of a BIOS file to add, or None when all is well."""
        if not system.bios or any((self.bios / name).is_file() for name in system.bios):
            return None
        if system.folder == "snk_ng":
            beside = self.root / "roms"
            if any((beside / f / "neogeo.zip").is_file() for f in ("snk_ng", "arcade_fbneo")):
                return None
        return system.bios[0]

    def _recomps(self) -> list[Game]:
        """Return the recomps whose original game is in the Library, grouped by system."""
        self.originals = recomps.originals(self.root)
        games = []
        for key, found in self.originals.items():
            recomp = recomps.BY_KEY[key]
            folder = originals.folder_of(recomp.original, found, self.root)
            group = (
                BY_FOLDER[folder].name if folder in BY_FOLDER else originals.SYSTEM_NAMES[folder]
            )
            games.append(Game(RECOMPS, Path(group) / recomp.key, recomp.title))
        return sorted(games, key=lambda game: sort_key(game.title))

    def _ports(self) -> list[Game]:
        """Return PortMaster `.sh` ports installed in `roms/ports/`."""
        scripts = portmaster.installed_scripts(self.root)
        games = [
            Game(PORTS, Path(script.name), portmaster.port_title(script)) for script in scripts
        ]
        return sorted(games, key=lambda game: sort_key(game.title))

    def _scan(self, system: System) -> list[Game]:
        if system is RECOMPS:
            return self._recomps()
        if system is PORTS:
            return self._ports()
        root = self.root / "roms" / system.folder
        everything = _files(root)
        files = [path for path in everything if path.suffix.lower() in system.extensions]
        hidden: set[Path] = set()
        for path in files:
            if path.suffix.lower() == ".m3u":
                hidden |= _m3u_entries(path)
        for path in [*files, *hidden]:
            if path.suffix.lower() == ".cue":
                hidden |= cue_files(path)
        games = _zipped(system, root, everything)
        for path in files:
            if path in hidden:
                continue
            title, vertical = _title(path.stem), False
            if system.arcade:
                known = arcade_games().get(path.stem.lower())
                # Unknown archives are BIOS sets and devices, not games.
                if known is None:
                    continue
                title, vertical = known.title, known.vertical
            games.append(Game(system, path.relative_to(root), title, vertical=vertical))
        return sorted(games, key=lambda game: sort_key(game.title))


def game_timing(game: Game, recorded: GameTiming | None = None) -> GameTiming:
    """Return a game's timing: the database first, corrected by what its core reported."""
    known = arcade_games().get(game.path.stem.lower()) if game.system.arcade else None
    default = known.timing if known is not None else game.system.timing
    if game.system is RECOMPS:
        return replace(default, refresh=recomps.BY_KEY[game.name].refresh)
    if recorded is None:
        if game.system.pal_rate and is_european(game.name):
            return replace(default, refresh=game.system.pal_rate)
        return default
    # The core's log rounds to two decimals. Keep the exact rate when they agree.
    pal = game.system.pal_rate
    if abs(recorded.refresh - default.refresh) < 0.02:
        refresh = default.refresh
    elif pal is not None and abs(recorded.refresh - pal) < 0.02:
        refresh = pal
    else:
        refresh = recorded.refresh
    return GameTiming(refresh, recorded.lines)


def all_timings(library: Library, recorded: dict[str, GameTiming]) -> Iterable[GameTiming]:
    """Return the timing of every game in the Library, also after a change of options."""
    for system in library.systems():
        for option in system.offered:
            for rate in option.rates.values():
                yield GameTiming(rate, system.timing.lines)
        for game in library.games(system):
            yield game_timing(game, recorded.get(game.key))
