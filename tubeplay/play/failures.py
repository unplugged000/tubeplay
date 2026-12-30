"""Why a game did not run, in words for the TV.

RetroArch and the cores say it in RetroArch's log, each in its own words. The
lines that this module knows were written by RetroArch 1.22.2 and the cores
of December 2026, when they were given games that cannot start: an empty
file, a file that is no game, a disc without its BIOS, an arcade game without
its files. A log that has none of them is answered with RetroArch's last
error, as it is.

The message box on the TV has 16 lines of 31 characters. Every message here
leaves two of them for a sentence of the session.
"""

import re
import signal
from collections.abc import Sequence
from pathlib import Path

from tubeplay.games.library import Game, cue_files, m3u_discs

NOT_STARTED = "The game did not start."
STOPPED = "The game stopped by itself."

_ERROR = re.compile(r"^\[ERROR\]\s*(.+)$", re.MULTILINE)
# RetroArch could not read the file that it loads for the core.
_UNREADABLE = "[Content] Could not read content file"
# The core read the game and refused it.
_REFUSED = "[Content] Failed to load content"
# Genesis Plus GX, Beetle PCE and Beetle Saturn name the BIOS file that they looked for.
_BIOS = re.compile(
    r'Unable to open CD BIOS: "([^"\n]+)"'
    r"|Firmware not found: '([^'\n]+)'"
    r'|Cannot open BIOS file "([^"\n]+)"'
)
_NO_CORE = "[Core] Failed to open libretro core"
_NO_PICTURE = "[Video] Cannot open video driver"
# FinalBurn Neo reports a picture of 640x480 and runs nothing when a romset
# is not complete, so RetroArch counts such a game as started.
_ROMSET_WANTED = re.compile(r"\[FBNeo\] Searching all possible locations for romset (\S+)")
_ROMSET_FOUND = re.compile(r"\[FBNeo\] Romset found at ")
_ROM_WANTED = re.compile(r"\[FBNeo\] ROM at index \d+ with name (\S+) and CRC \S+ is required")
# It names the romset of every game that it knows, among other lines of its own.
_ROMSET_KNOWN, _ARCADE_LINE = "[FBNeo] Romset name: ", "[libretro INFO] [FBNeo] "
# MAME (libretro) logs unknown drivers and missing chip files on stderr/libretro.
_MAME_UNKNOWN = re.compile(r"\[libretro ERROR\] Unknown system '([^'\n]+)'")
_MAME_NOT_FOUND = re.compile(r"\[libretro ERROR\] (\S+) NOT FOUND \(tried in ([^)\n]+)\)")
_CORE_ERROR = re.compile(r"^(?:\[ERROR\] \[Core\] )?Error\(s\): .*?([^:\n]+)$", re.MULTILINE)
# tubeplay asks RetroArch to quit, and ends it with these when it does not.
_BY_FORCE = (signal.SIGTERM, signal.SIGKILL)


def errors(log: str) -> Sequence[str]:
    """Return the errors of RetroArch itself in its log."""
    return _ERROR.findall(log)


def _signal(code: int | None) -> int | None:
    """Return the signal that ended RetroArch, if one did.

    Python reports it as a negative number. native/display/tvborrow.c, which runs
    RetroArch on a borrowed TV, reports it as the shell does: 128 more.
    """
    if code is None:
        return None
    if code < 0:
        return -code
    return code - 128 if 128 < code <= 128 + signal.NSIG else None


def _short(name: str, most: int = 60) -> str:
    return name if len(name) <= most else name[: most - 2] + ".."


def _missing_romsets(log: str) -> list[str]:
    """Return the romsets that FinalBurn Neo looked for and found nowhere."""
    missing = []
    searches = list(_ROMSET_WANTED.finditer(log))
    for at, search in enumerate(searches):
        end = searches[at + 1].start() if at + 1 < len(searches) else len(log)
        if not _ROMSET_FOUND.search(log, search.end(), end) and search[1] not in missing:
            missing.append(search[1])
    return missing


def _mame_arcade(log: str, file: str) -> str | None:
    """Return what a MAME game lacks, or None when MAME reported no missing files."""
    if unknown := _MAME_UNKNOWN.search(log):
        shown = file or unknown[1]
        return (
            f"{NOT_STARTED}\n\nMAME knows no arcade game with the file name "
            f"{_short(shown, 24)}.\n\nAn arcade game must keep the name of its romset."
        )
    missing = _MAME_NOT_FOUND.findall(log)
    if not missing:
        return None
    stem = Path(file).stem.lower() if file else ""
    companion: tuple[str, str] | None = None
    files: list[str] = []
    for rom, tried in missing:
        if rom not in files:
            files.append(rom)
        if companion is None:
            others = [name for name in tried.split() if name.lower() != stem]
            if others:
                companion = (others[0], rom)
    if companion is not None:
        return (
            f"{NOT_STARTED}\n\nIt needs {_short(companion[0], 20)}.zip "
            f"(for {_short(companion[1], 24)}), or an updated romset.\n\n"
            "Put it beside the game, or into bios/mame/roms."
        )
    if len(files) == 1:
        lacking = f"Its file {_short(files[0], 30)} is missing or from another version."
    else:
        lacking = (
            f"{len(files)} of its files are missing or from another version, "
            f"such as {_short(files[0], 30)}."
        )
    return f"{NOT_STARTED}\n\n{lacking}\n\nMAME needs the romset of its own version."


def arcade(log: str, file: str = "") -> str | None:
    """Return what an arcade game lacks, or None when its romset is complete.

    `file` is the name of the game's file.
    """
    if (mame := _mame_arcade(log, file)) is not None:
        return mame
    if file and _ARCADE_LINE in log and _ROMSET_KNOWN not in log:
        return (
            f"{NOT_STARTED}\n\nFinalBurn Neo knows no arcade game with the file name "
            f"{_short(file, 24)}.\n\nAn arcade game must keep the name of its romset."
        )
    romsets = _missing_romsets(log)
    if romsets:
        return (
            f"{NOT_STARTED}\n\nIt needs {_short(romsets[0], 20)}.zip, which is missing.\n\n"
            "Put it beside the game, or into the Library's bios folder."
        )
    files = list(dict.fromkeys(_ROM_WANTED.findall(log)))
    if not files:
        return None
    if len(files) == 1:
        lacking = f"Its file {_short(files[0], 30)} is missing or from another version."
    else:
        lacking = (
            f"{len(files)} of its files are missing or from another version, "
            f"such as {_short(files[0], 30)}."
        )
    return f"{NOT_STARTED}\n\n{lacking}\n\nFinalBurn Neo needs the romset of its own version."


def _incomplete_disc(content: Path | None) -> str | None:
    """Return the name of a file that a disc names and that is not there."""
    kind = "" if content is None else content.suffix.lower()
    if content is None or kind not in (".m3u", ".cue"):
        return None
    discs = [file for file, _ in m3u_discs(content)] if kind == ".m3u" else [content]
    for disc in discs:
        if not disc.is_file():
            return disc.name
        if disc.suffix.lower() == ".cue":
            for track in sorted(cue_files(disc)):
                if not track.is_file():
                    return track.name
    return None


def explain(
    log: str, game: Game, content: Path | None, code: int | None, *, started: bool
) -> str | None:
    """Return why a game did not run and what the player can do, or None if it ran.

    `log` is RetroArch's log, `content` is the file that RetroArch was given,
    `code` is how RetroArch ended, and `started` says whether the core
    reported a picture.
    """
    lacking = arcade(log, game.path.name) if game.system.arcade else None
    if lacking is not None:
        return lacking
    if started and not code:
        return None
    ended_by = _signal(code)
    if ended_by in _BY_FORCE:
        return (
            "The game did not close when it was asked to, so it was closed by force.\n\n"
            "What it had not saved yet is lost."
        )
    if started:
        if ended_by:
            return "The game crashed."
        detail = _short((errors(log) or [""])[-1], 150)
        return f"{STOPPED}\n\n{detail}".rstrip()
    if _UNREADABLE in log:
        return (
            f"{NOT_STARTED}\n\nIts file is empty or cannot be read.\n\n"
            "Copy the game into the Library again."
        )
    if bios := _BIOS.search(log):
        name = Path(bios[1] or bios[2] or bios[3]).name
        return (
            f"{NOT_STARTED}\n\nIt needs the BIOS file {_short(name, 40)}.\n\n"
            "Add it to the Library's bios folder."
        )
    if (track := _incomplete_disc(content)) is not None:
        return (
            f"{NOT_STARTED}\n\nIts disc is not complete: the file {_short(track)} is missing.\n\n"
            "A disc needs every file that its .cue or .m3u names."
        )
    if _REFUSED in log:
        return (
            f"{NOT_STARTED}\n\nThe core for {game.system.name} could not read it. "
            "The file may be damaged, or made for another system.\n\n"
            "Try another copy of the game."
        )
    if _NO_CORE in log:
        reason = _CORE_ERROR.search(log)
        detail = f"\n\n{_short(reason[1].strip(), 90)}" if reason else ""
        return f"{NOT_STARTED}\n\nThe core for {game.system.name} could not be opened.{detail}"
    if _NO_PICTURE in log:
        return f"{NOT_STARTED}\n\nRetroArch could not open its picture on the TV."
    if ended_by:
        return "The game crashed while starting."
    last = (errors(log) or [""])[-1]
    return f"{NOT_STARTED}\n\n{_short(last, 150)}".rstrip()
