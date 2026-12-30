"""Games in zip files. tubeplay unpacks one when it starts, and never changes the zip."""

import contextlib
import shutil
import zipfile
import zlib
from collections.abc import Collection
from pathlib import Path, PurePosixPath

# The largest cartridges hold 64 MB. A damaged or hostile zip can claim anything.
MAX_SIZE = 256 * 1024 * 1024
_PIECE = 1024 * 1024


class ArchiveError(Exception):
    """A game cannot be unpacked. The text is for the player."""


def games_in(archive: Path, extensions: Collection[str]) -> list[str]:
    """Return the names of the games in a zip. A file that is no zip has none."""
    try:
        with zipfile.ZipFile(archive) as file:
            names = [entry.filename for entry in file.infolist() if not entry.is_dir()]
    except OSError, zipfile.BadZipFile, ValueError, NotImplementedError:
        return []
    # A Mac adds hidden files with the same endings.
    return [
        name
        for name in names
        if (inner := PurePosixPath(name)).suffix.lower() in extensions
        and not inner.name.startswith(".")
    ]


def unpack(archive: Path, member: str, target: Path) -> None:
    """Write one file of a zip to `target`. Nothing half-written stays there."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name("partial")
    try:
        with zipfile.ZipFile(archive) as file:
            entry = file.getinfo(member)
            if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                # Python unpacks the others without a limit on what a piece grows to.
                raise ArchiveError("it uses a compression that is not supported")
            if entry.file_size > MAX_SIZE:
                raise ArchiveError("it is too large for a cartridge game")
            # A read stops at the size above, and then compares the checksum.
            with file.open(entry) as source, partial.open("wb") as copy:
                shutil.copyfileobj(source, copy, _PIECE)
        partial.replace(target)
    except KeyError as error:
        raise ArchiveError("the game is no longer in it") from error
    except NotImplementedError as error:
        raise ArchiveError("it uses a compression that is not supported") from error
    except RuntimeError as error:
        raise ArchiveError("it has a password") from error
    except (zipfile.BadZipFile, zlib.error, EOFError) as error:
        raise ArchiveError("the zip file is damaged") from error
    finally:
        partial.unlink(missing_ok=True)


def forget(folder: Path) -> None:
    """Remove the games that were unpacked earlier: files in the folders of `folder`."""
    for path in folder.glob("*/*"):
        with contextlib.suppress(OSError):
            path.unlink()
