"""Where tubeplay keeps its files."""

import contextlib
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path


def _base(variable: str, default: str) -> Path:
    value = os.environ.get(variable, "")
    return (Path(value) if value.startswith("/") else Path.home() / default) / "tubeplay"


PROJECT = Path(__file__).resolve().parent.parent.parent
DATA_FILES = PROJECT / "tubeplay" / "data"
CONFIG = _base("XDG_CONFIG_HOME", ".config")
SHARE = _base("XDG_DATA_HOME", ".local/share")
STATE = _base("XDG_STATE_HOME", ".local/state")

SETTINGS = CONFIG / "settings.json"
CONTROLLERS = CONFIG / "controllers.json"
CORES = SHARE / "cores"
CHEATS = SHARE / "cheats"
# Built from native/ by `make`.
NATIVE = PROJECT / "build"
CORE_OPTIONS = SHARE / "core-options"
LISTS = SHARE / "lists.json"
TIMINGS = SHARE / "timings.json"
RETROARCH = STATE / "retroarch"
RECOMPS = SHARE / "recomps"
PORTMASTER = SHARE / "portmaster"
STAGE = STATE / "stage"
TV_LOCK = STATE / "tv.lock"
UNPACKED = STATE / "unpacked"


@contextlib.contextmanager
def _replacing(path: Path) -> Iterator[Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def write_atomic(path: Path, text: str) -> None:
    """Replace a file in one step, so that a crash never leaves half of it."""
    with _replacing(path) as temporary:
        temporary.write_text(text, encoding="utf-8")


def copy_atomic(source: Path, target: Path) -> None:
    """Copy a file to `target` in one step, even across filesystems."""
    with _replacing(target) as temporary:
        shutil.copyfile(source, temporary)
