"""PortMaster x86_64 compatibility layer and catalog installer.

PortMaster ports live in `roms/ports/` inside the Library: one `<Game>.sh` launch script
beside its `<game>/` folder. Unmodified PortMaster x86_64 scripts that need no external
squashfs runtime discover tubeplay's shim through `XDG_DATA_HOME/PortMaster/control.txt`
and run on `native/stage/tvstage.c`. Controllers are passed via `SDL_GAMECONTROLLERCONFIG`;
`$GPTOKEYB` runs `tubeplay.input.gptokeyb`, translating `.gptk` bindings from the player's
controllers directly into the stage's private X11 display via XTest.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from tubeplay.base import paths
from tubeplay.games import recomps
from tubeplay.games.recomps import RecompError

Say = Callable[[str], None]

CATALOG_URL = "https://raw.githubusercontent.com/PortsMaster/PortMaster-Info/main/ports.json"
# Where PortMaster keeps the archives of its ports: release files of two repositories.
# The catalog names an address for each port, and only these are followed.
_ARCHIVE_URL = re.compile(
    r"https://github\.com/(?:PortsMaster/PortMaster-New|PortsMaster-MV/PortMaster-MV-New)"
    r"/releases/download/[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*"
)
MAX_CATALOG_BYTES = 16 * 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024


class PortError(Exception):
    """A PortMaster operation failed, with a message for the player."""


class FilesState(StrEnum):
    """Whether an installed port appears to have the game files it needs."""

    READY = "ready"
    MISSING = "missing"
    PRESENT = "present"
    UNKNOWN = "unknown"


_TOKEN_RE = re.compile(r"""(?<!\w)'([^'\n]+)'|"([^"\n]+)"|`([^`\n]+)`|([^\s'"`()\[\]<>]+)""")
_IGNORED_FILES = frozenset({"log.txt", "stdout.txt", "stderr.txt", "thumbs.db", "desktop.ini"})


@dataclass(frozen=True)
class PortEntry:
    """One installable x86_64 port from PortMaster."""

    key: str
    title: str
    description: str
    instructions: str
    genres: tuple[str, ...]
    ready_to_run: bool
    url: str
    md5: str
    size: int
    items: tuple[str, ...]
    # The catalog's `items_opt`: more scripts and folders that the archive may bring.
    optional: tuple[str, ...] = ()

    @property
    def owned(self) -> tuple[str, ...]:
        """Everything in `roms/ports/` that belongs to the port."""
        return self.items + self.optional


def _download(
    url: str,
    target: Path,
    say: Say,
    *,
    max_bytes: int,
    expected_size: int = 0,
    sha256: str = "",
    md5: str = "",
) -> None:
    """Download from GitHub with mandatory size limit and optional checksum verification."""
    try:
        recomps.download_github(
            url,
            target,
            say,
            max_bytes=max_bytes,
            expected_size=expected_size,
            sha256=sha256,
            md5=md5,
        )
    except RecompError as error:
        raise PortError(str(error)) from error


def _from_portmaster(url: str) -> bool:
    """Whether an archive's address is a release file of one of PortMaster's repositories."""
    return _ARCHIVE_URL.fullmatch(url) is not None


def _safe_item(raw: str) -> str | None:
    """Validate one catalog item path (relative to `roms/ports/`, no traversal)."""
    cleaned = raw.strip()
    if not cleaned or "\\" in cleaned:
        return None
    stripped = cleaned.rstrip("/")
    if not stripped:
        return None
    part = PurePosixPath(stripped)
    if part.is_absolute() or not part.parts or any(p in ("", ".", "..") for p in part.parts):
        return None
    return cleaned


def _safe_items(raw: object) -> tuple[str, ...] | None:
    """Return a catalog's list of item paths, or None if it is no list or has an unsafe path."""
    if not isinstance(raw, list):
        return None
    items = [_safe_item(str(item)) for item in raw]
    safe = tuple(item for item in items if item is not None)
    return safe if len(safe) == len(items) else None


def _port_target(root: Path, item: str) -> Path:
    """Return a validated path strictly inside `root` without dereferencing the leaf."""
    safe = _safe_item(item)
    if safe is None:
        raise PortError(f"unsafe port item: {item!r}")
    root_resolved = root.resolve()
    parts = PurePosixPath(safe).parts
    parent = (root_resolved.joinpath(*parts[:-1])).resolve()
    if parent != root_resolved and not parent.is_relative_to(root_resolved):
        raise PortError(f"unsafe port item: {item!r}")
    target = parent / parts[-1]
    if target == root_resolved:
        raise PortError(f"unsafe port item: {item!r}")
    return target


# --- PortMaster runtime shim --------------------------------------------------

_CONTROL_TXT = """#!/bin/bash
# tubeplay PortMaster x86_64 compatibility layer.

export CFW_NAME="tubeplay"
export DEVICE_ARCH="x86_64"
export DEVICE_CPU="x86_64"
export DEVICE_NAME="tubeplay"
export ANALOGSTICKS="2"
export LOWRES="N"
export CUR_TTY="/dev/null"
export ESUDO=""
export ESUDOKILL="-1"
export ESUDOKILL2="-1"
export PM_CAN_MOUNT="N"

if [ -n "${TUBEPLAY_PORTS_ROOT:-}" ]; then
  export directory="${TUBEPLAY_PORTS_ROOT#/}"
else
  export directory="roms"
fi

if [ -n "${TUBEPLAY_STAGE_SIZE:-}" ]; then
  export DISPLAY_WIDTH="${TUBEPLAY_STAGE_SIZE%x*}"
  export DISPLAY_HEIGHT="${TUBEPLAY_STAGE_SIZE#*x}"
else
  export DISPLAY_WIDTH="1280"
  export DISPLAY_HEIGHT="960"
fi
export DISPLAY_ORIENTATION="0"

export controlfolder="${controlfolder:-${XDG_DATA_HOME:-$HOME/.local/share}/PortMaster}"
export SDL_GAMECONTROLLERCONFIG_FILE="$controlfolder/gamecontrollerdb.txt"
export sdl_controllerconfig="${SDL_GAMECONTROLLERCONFIG:-}"
export GPTOKEYB="$controlfolder/gptokeyb"
export GPTOKEYB2="$controlfolder/gptokeyb2"
export raloc="/usr/bin"
export raconf=""

get_controls() {
  export ANALOGSTICKS="2"
  export LOWRES="N"
  export sdl_controllerconfig="${SDL_GAMECONTROLLERCONFIG:-}"
}

bind_directories() {
  local target="${1%/}"
  local source="${2%/}"
  [ -n "$target" ] && [ -n "$source" ] || return 1
  mkdir -p "$source" || return 1
  mkdir -p "$(dirname "$target")" || return 1
  if [ -e "$target" ] && [ "$target" -ef "$source" ]; then
    return 0
  fi
  if [ -L "$target" ]; then
    if [ "$(readlink "$target")" = "$source" ]; then
      return 0
    fi
    rm -f "$target" || return 1
  elif [ -e "$target" ]; then
    if [ -d "$target" ] && [ -z "$(ls -A "$source" 2>/dev/null)" ]; then
      cp -a "$target/." "$source/" || return 1
      rm -rf "$target" || return 1
    else
      local backup="${target}.before"
      rm -rf "$backup"
      mv "$target" "$backup" || return 1
    fi
  fi
  ln -s "$source" "$target"
}

[ -f "$controlfolder/funcs.txt" ] && source "$controlfolder/funcs.txt"
"""

_FUNCS_TXT = """#!/bin/bash
if [ -n "${PM_FUNCS_VERSION:-}" ]; then
  return
fi
export PM_FUNCS_VERSION=6
export PM_SCRIPTNAME="$(basename "${PM_SCRIPTNAME:-$0}")"
export PM_PORTNAME="${PM_PORTNAME:-${PM_SCRIPTNAME%.sh}}"
export PM_VERSION="tubeplay"
export PM_CAN_MOUNT="N"
export PM_RETROARCH="/usr/bin/retroarch"
export PM_RETROARCH_CONFIG=""
export PM_LIBRARY_PATH="$controlfolder/libs.x86_64"
export LD_LIBRARY_PATH="${LD_LIBRARY_PATH:+$LD_LIBRARY_PATH:}$PM_LIBRARY_PATH"

pm_retroarch() {
  "$PM_RETROARCH" "$@"
}

pm_message() {
  echo "[portmaster] $*" >&2
}

pm_show_error() {
  echo "[portmaster] ERROR: $*" >&2
}

pm_message_close() {
  :
}

PortMasterDialogExit() {
  :
}

pm_platform_helper() {
  :
}

pm_finish() {
  if [ -n "${GPTOKEYB_PID:-}" ]; then
    kill "$GPTOKEYB_PID" 2>/dev/null || true
  fi
  pkill -P $$ -f tubeplay.input.gptokeyb 2>/dev/null || true
}

[ -f "$controlfolder/PortMasterDialog.txt" ] && source "$controlfolder/PortMasterDialog.txt"
"""

_MOD_TUBEPLAY_TXT = """#!/bin/bash
export GODOT2_OPTS="-r ${DISPLAY_WIDTH}x${DISPLAY_HEIGHT} -f"
export GODOT_OPTS="--resolution ${DISPLAY_WIDTH}x${DISPLAY_HEIGHT} -f"
"""


def _device_ram_gb() -> int:
    try:
        total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        return max(1, round(total / (1024**3)))
    except OSError, ValueError:
        return 16


def _device_info_txt() -> str:
    return (
        "#!/bin/bash\n"
        'export DEVICE_ARCH="${DEVICE_ARCH:-x86_64}"\n'
        'export DEVICE_CPU="${DEVICE_CPU:-x86_64}"\n'
        f'export DEVICE_RAM="{_device_ram_gb()}"\n'
        'export DISPLAY_WIDTH="${DISPLAY_WIDTH:-1280}"\n'
        'export DISPLAY_HEIGHT="${DISPLAY_HEIGHT:-960}"\n'
        'export CFW_NAME="${CFW_NAME:-tubeplay}"\n'
    )


_DIALOG_TXT = """#!/bin/bash
PortMasterDialogInit() { :; }
PortMasterDialog() { echo "[portmaster] $*" >&2; }
PortMasterDialogExit() { :; }
"""

_PATCHER_TXT = """#!/bin/bash
if [ -n "${PATCHER_FILE:-}" ] && [ -f "$PATCHER_FILE" ]; then
  bash "$PATCHER_FILE"
fi
"""


def _funcs_txt() -> str:
    retroarch_bin = shutil.which("retroarch") or "/usr/bin/retroarch"
    return _FUNCS_TXT.replace("/usr/bin/retroarch", retroarch_bin)


def _gptokeyb_wrapper() -> str:
    python_bin = shlex.quote(sys.executable or "/usr/bin/python3")
    return (
        "#!/bin/bash\n"
        '[ -n "${TUBEPLAY_REPO:-}" ] || exit 0\n'
        'export PYTHONPATH="${TUBEPLAY_REPO}${PYTHONPATH:+:$PYTHONPATH}"\n'
        f'exec {python_bin} -m tubeplay.input.gptokeyb "$@"\n'
    )


def control_folder() -> Path:
    """Return the PortMaster control folder inside tubeplay's data dir."""
    return paths.PORTMASTER / "PortMaster"


def ensure_runtime() -> Path:
    """Create or update tubeplay's PortMaster x86_64 shim files."""
    folder = control_folder()
    for sub in ("libs.x86_64", "utils"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    gptokeyb = _gptokeyb_wrapper()
    files = {
        "control.txt": _CONTROL_TXT,
        "funcs.txt": _funcs_txt(),
        "mod_tubeplay.txt": _MOD_TUBEPLAY_TXT,
        "device_info.txt": _device_info_txt(),
        "PortMasterDialog.txt": _DIALOG_TXT,
        "utils/patcher.txt": _PATCHER_TXT,
        "gptokeyb": gptokeyb,
        "gptokeyb2": gptokeyb,
    }
    for rel, content in files.items():
        target = folder / rel
        if not target.is_file() or target.read_text(errors="replace") != content:
            paths.write_atomic(target, content)
        if rel in ("gptokeyb", "gptokeyb2") or rel.endswith(".txt"):
            target.chmod(0o755)
    db = folder / "gamecontrollerdb.txt"
    if not db.is_file():
        paths.write_atomic(db, "# Populated via SDL_GAMECONTROLLERCONFIG by tubeplay.\n")
    return folder


# --- Scanning installed ports -------------------------------------------------


def ports_dir(library_root: Path) -> Path:
    return library_root / "roms" / "ports"


def _port_meta(script: Path) -> dict[str, Any]:
    """Read port.json beside a port script, if one exists."""
    folder = script.parent / script.stem.lower().replace(" ", "")
    candidates = [
        script.parent / script.stem / "port.json",
        folder / "port.json",
    ]
    with contextlib.suppress(OSError):
        text = script.read_text(errors="replace")
        for line in text.splitlines():
            if "GAMEDIR=" in line and "/ports/" in line:
                tail = line.split("/ports/", 1)[1].strip().strip('"').strip("'")
                name = tail.split("/", 1)[0]
                if name and "/" not in name and ".." not in name:
                    candidates.insert(0, script.parent / name / "port.json")
                    break
    for path in candidates:
        if path.is_file():
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(path.read_text(errors="replace"))
                if isinstance(data, dict):
                    return data
    return {}


def _title_from_meta(meta: dict[str, Any], fallback: str) -> str:
    attr = meta.get("attr")
    if isinstance(attr, dict):
        title = attr.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
    return fallback


def port_title(script: Path) -> str:
    """Return the human-readable title of an installed port script."""
    return _title_from_meta(_port_meta(script), script.stem)


def installed_scripts(library_root: Path) -> list[Path]:
    """Return top-level PortMaster `.sh` launch scripts in `roms/ports/`."""
    root = ports_dir(library_root)
    if not root.is_dir():
        return []
    scripts = []
    for path in sorted(root.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".sh":
            continue
        if path.name.startswith(".") or path.name.lower() == "portmaster.sh":
            continue
        scripts.append(path)
    return scripts


def is_installed(entry: PortEntry, library_root: Path) -> bool:
    """Return whether a catalog port's launch script is in `roms/ports/`."""
    return _items_installed(entry.items, library_root)


def _items_installed(items: Sequence[str], library_root: Path) -> bool:
    root = ports_dir(library_root)
    if not root.is_dir():
        return False
    scripts = [item for item in items if item.lower().endswith(".sh")]
    targets = scripts or list(items)
    for item in targets:
        try:
            target = _port_target(root, item)
        except PortError:
            continue
        if scripts and target.is_file():
            return True
        if not scripts and target.exists():
            return True
    return False


def port_folder_name(entry: PortEntry) -> str | None:
    """Return the port's main directory name inside `roms/ports/`, if present."""
    for item in entry.items:
        if not item.lower().endswith(".sh"):
            cleaned = _safe_item(item)
            if cleaned is not None:
                return cleaned.rstrip("/")
    return None


def _mentioned_subfolders(folder: str, instructions: str) -> list[str]:
    """Return unique subfolder paths inside `folder/` referenced in `instructions`."""
    if not folder or not instructions:
        return []
    prefix_re = re.compile(
        rf"^(?:/?roms/)?(?:ports/)?{re.escape(folder)}/(.+)$",
        re.IGNORECASE,
    )
    found: list[str] = []
    for match in _TOKEN_RE.finditer(instructions):
        token = next(group for group in match.groups() if group is not None).strip(".,;:")
        matched = prefix_re.match(token)
        if not matched:
            continue
        tail = matched.group(1).strip().rstrip("/")
        if not tail or "\\" in tail:
            continue
        parts = PurePosixPath(tail).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            continue
        # Ignore filenames such as `sdlpal.cfg` or `Place files here.txt`.
        if "." in parts[-1]:
            continue
        sub = "/".join(parts)
        if sub not in found:
            found.append(sub)
    return found


def drop_relative(entry: PortEntry) -> str:
    """Return the Library-relative folder path where a port's game files belong."""
    folder = port_folder_name(entry)
    if folder is None:
        return "roms/ports"
    subs = _mentioned_subfolders(folder, entry.instructions)
    if len(subs) == 1:
        return f"roms/ports/{folder}/{subs[0]}"
    return f"roms/ports/{folder}"


def open_target(entry: PortEntry, library_root: Path) -> Path | None:
    """Return the existing folder to open for an installed port, or None."""
    root = ports_dir(library_root)
    if not root.is_dir():
        return None
    folder = port_folder_name(entry)
    if folder is None:
        return root
    try:
        base = _port_target(root, folder)
    except PortError:
        return None
    subs = _mentioned_subfolders(folder, entry.instructions)
    if len(subs) == 1:
        with contextlib.suppress(PortError):
            sub_path = _port_target(root, f"{folder}/{subs[0]}")
            if sub_path.is_dir():
                return sub_path
    return base if base.is_dir() else None


def _safe_key(key: str) -> bool:
    """Whether a port's key, which the catalog chose, can be a file name."""
    return bool(key) and not any(c in key for c in "/\\\0") and key not in (".", "..")


def _manifest_path(key: str) -> Path:
    return paths.PORTMASTER / "manifests" / f"{key}.json"


def _write_manifest(entry: PortEntry, shipped_files: list[str]) -> None:
    path = _manifest_path(entry.key)
    payload = {
        "rtr": entry.ready_to_run,
        "items": list(entry.items),
        "files": shipped_files,
    }
    paths.write_atomic(path, json.dumps(payload))


def _archive_files(archive: Path) -> list[str]:
    with zipfile.ZipFile(archive) as zf:
        return sorted(
            PurePosixPath(info.filename).as_posix() for info in zf.infolist() if not info.is_dir()
        )


def _is_ignored_file(name: str) -> bool:
    low = name.lower()
    return low.startswith(".") or low in _IGNORED_FILES or low.endswith(".log")


def _has_user_files(items: Sequence[str], shipped: set[str], library_root: Path) -> bool:
    """Return whether any non-ignored file outside `shipped` exists in the port folders."""
    root = ports_dir(library_root)
    if not root.is_dir():
        return False
    root_resolved = root.resolve()
    folders = [item for item in items if not item.lower().endswith(".sh")]
    for item in folders:
        try:
            base = _port_target(root, item)
        except PortError:
            continue
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [name for name in dirnames if not name.startswith(".")]
            parent = Path(dirpath)
            for filename in filenames:
                if _is_ignored_file(filename):
                    continue
                rel = (parent / filename).relative_to(root_resolved).as_posix()
                if rel not in shipped:
                    return True
    return False


def files_state(entry: PortEntry, library_root: Path) -> FilesState:
    """Return whether an installed port has user-supplied game files beyond its zip."""
    if entry.ready_to_run:
        return FilesState.READY
    manifest = _manifest_path(entry.key)
    if not manifest.is_file():
        return FilesState.UNKNOWN
    try:
        data = json.loads(manifest.read_text(errors="replace"))
        raw_files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(raw_files, list):
            return FilesState.UNKNOWN
        shipped = {PurePosixPath(str(item)).as_posix() for item in raw_files}
    except OSError, ValueError:
        return FilesState.UNKNOWN
    return (
        FilesState.PRESENT
        if _has_user_files(entry.items, shipped, library_root)
        else FilesState.MISSING
    )


def missing_files_count(library_root: Path) -> int:
    """Count installed non-RTR ports with a manifest that still have no user files."""
    manifests = paths.PORTMASTER / "manifests"
    if not manifests.is_dir():
        return 0
    missing = 0
    for path in manifests.glob("*.json"):
        try:
            data = json.loads(path.read_text(errors="replace"))
        except OSError, ValueError:
            continue
        if not isinstance(data, dict) or data.get("rtr"):
            continue
        raw_items = data.get("items")
        raw_files = data.get("files")
        if not isinstance(raw_items, list) or not isinstance(raw_files, list):
            continue
        items = [str(item) for item in raw_items]
        if not _items_installed(items, library_root):
            continue
        shipped = {PurePosixPath(str(item)).as_posix() for item in raw_files}
        if not _has_user_files(items, shipped, library_root):
            missing += 1
    return missing


# --- Running a port on tvstage ------------------------------------------------


def prepare(script: Path, library_root: Path, saves: Path) -> tuple[Path, dict[str, str]]:
    """Get a port ready to start. Return its data folder, and its environment."""
    if not script.is_file():
        raise PortError("The port launch script is missing.")
    ensure_runtime()

    saves.mkdir(parents=True, exist_ok=True)
    port_key = script.stem
    data = paths.PORTMASTER / "data" / port_key
    data.mkdir(parents=True, exist_ok=True)
    return data, {
        "SDL_VIDEODRIVER": "x11",
        "SDL_VIDEO_DRIVER": "x11",
        "SDL_JOYSTICK_HIDAPI": "0",
        "SDL_GAMECONTROLLER_USE_BUTTON_LABELS": "0",
        "GTK_USE_PORTAL": "0",
        "NO_AT_BRIDGE": "1",
        "GTK_A11Y": "none",
        "HOME": str(data.resolve()),
        "XDG_DATA_HOME": str(paths.PORTMASTER.resolve()),
        "XDG_CONFIG_HOME": str((data / ".config").resolve()),
        "TUBEPLAY_PORTS_ROOT": str((library_root / "roms").resolve()).lstrip("/"),
        "TUBEPLAY_PORT_SAVES": str(saves.resolve()),
        "TUBEPLAY_REPO": str(paths.PROJECT),
        "TUBEPLAY_CONFIG_HOME": str(paths.CONFIG.parent.resolve()),
        "controlfolder": str(control_folder().resolve()),
        "__GLX_VENDOR_LIBRARY_NAME": "mesa",
        "MESA_LOADER_DRIVER_OVERRIDE": "zink",
        "GALLIUM_DRIVER": "zink",
        "LIBGL_KOPPER_DRI2": "1",
    }


# --- Catalog (x86_64 PortMaster) ----------------------------------------------


def parse_catalog(raw: dict[str, Any]) -> list[PortEntry]:
    """Extract runnable x86_64 ports from PortMaster's `ports.json`.

    Rejects entries with missing checksums/sizes, an archive outside PortMaster's
    repositories, unsafe item paths, or external squashfs runtimes (which tubeplay does
    not mount).
    """
    ports = raw.get("ports", raw)
    entries: list[PortEntry] = []
    if isinstance(ports, dict):
        for name, item in ports.items():
            if not isinstance(item, dict):
                continue
            attr = item.get("attr") or {}
            arch = attr.get("arch") or []
            if "x86_64" not in arch:
                continue
            raw_rt = attr.get("runtime") or []
            runtimes = [rt for rt in (raw_rt if isinstance(raw_rt, list) else [raw_rt]) if rt]
            if runtimes:
                continue
            source = item.get("source") or {}
            url = str(source.get("url") or "")
            md5 = str(source.get("md5") or "").strip().lower()
            size = int(source.get("size") or 0)
            if not _from_portmaster(url) or not md5 or size <= 0:
                continue
            items = _safe_items(item.get("items"))
            optional = _safe_items(item.get("items_opt") or [])
            if not items or optional is None:
                continue
            key = str(name).removesuffix(".zip")
            if not _safe_key(key):
                continue
            entries.append(
                PortEntry(
                    key=key,
                    title=str(attr.get("title") or key),
                    description=str(attr.get("desc") or "").strip(),
                    instructions=str(attr.get("inst") or "").strip(),
                    genres=tuple(str(g) for g in (attr.get("genres") or ())),
                    ready_to_run=bool(attr.get("rtr")),
                    url=url,
                    md5=md5,
                    size=size,
                    items=items,
                    optional=optional,
                )
            )
    entries.sort(key=lambda entry: entry.title.casefold())
    return entries


def fetch_catalog(*, refresh: bool = False) -> list[PortEntry]:
    """Return the x86_64 PortMaster catalog, caching `ports.json` locally."""
    cache_file = paths.PORTMASTER / "catalog.json"
    if not refresh and cache_file.is_file():
        with contextlib.suppress(OSError, ValueError):
            return parse_catalog(json.loads(cache_file.read_text(errors="replace")))
    paths.PORTMASTER.mkdir(parents=True, exist_ok=True)
    partial = cache_file.with_name("catalog.json.new")
    try:
        _download(CATALOG_URL, partial, lambda _: None, max_bytes=MAX_CATALOG_BYTES)
        data = json.loads(partial.read_text(errors="replace"))
        partial.replace(cache_file)
    except (OSError, ValueError) as error:
        raise PortError(f"could not read PortMaster catalog: {error}") from error
    finally:
        partial.unlink(missing_ok=True)
    return parse_catalog(data)


# --- Safe extraction & installation -------------------------------------------


def _safe_extract(archive: Path, dest: Path) -> None:
    """Extract a zip safely into `dest`, streaming with a strict byte limit."""
    try:
        recomps.extract_zip(archive, dest, MAX_UNPACKED, preserve_mode=True)
    except RecompError as error:
        raise PortError(str(error)) from error


def _check_archive(archive: Path, entry: PortEntry) -> None:
    """Refuse an archive that has anything outside the port's own items.

    `roms/ports/` holds all ports side by side. The items say which part is this
    port's: uninstalling removes them, and no other port may write there.
    """
    owned = [PurePosixPath(item) for item in entry.owned]
    try:
        with zipfile.ZipFile(archive) as zf:
            names = [PurePosixPath(info.filename) for info in zf.infolist()]
    except (zipfile.BadZipFile, OSError) as error:
        raise PortError(f"the archive cannot be unpacked: {error}") from error
    for name in names:
        if not any(name.is_relative_to(item) for item in owned):
            raise PortError(f"the archive has a file that is not part of the port: {name}")


def install_port(entry: PortEntry, library_root: Path, say: Say = lambda _: None) -> Path:
    """Download and install a PortMaster x86_64 port."""
    if not entry.md5 or entry.size <= 0:
        raise PortError("the port catalog entry is missing its checksum or size")
    if not _from_portmaster(entry.url):
        raise PortError("the port's archive is not in one of PortMaster's repositories")
    ensure_runtime()
    target_dir = ports_dir(library_root)
    target_dir.mkdir(parents=True, exist_ok=True)
    for item in entry.owned:
        _port_target(target_dir, item)
    with tempfile.TemporaryDirectory(prefix="tubeplay-port-") as tmp:
        archive = Path(tmp) / "port.zip"
        say(f"Downloading {entry.title}...")
        _download(
            entry.url,
            archive,
            say,
            max_bytes=entry.size,
            expected_size=entry.size,
            md5=entry.md5,
        )
        say(f"Unpacking {entry.title}...")
        _check_archive(archive, entry)
        _safe_extract(archive, target_dir)
        shipped = _archive_files(archive)
    _write_manifest(entry, shipped)
    scripts: list[Path] = []
    for item in entry.owned:
        path = _port_target(target_dir, item)
        if path.is_file() and path.suffix.lower() == ".sh":
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            scripts.append(path)
    return scripts[0] if scripts else target_dir


def uninstall_port(entry: PortEntry, library_root: Path) -> None:
    """Remove an installed port from `roms/ports/`."""
    root = ports_dir(library_root)
    if root.is_dir():
        for item in entry.owned:
            target = _port_target(root, item)
            if target.is_symlink() or target.is_file():
                target.unlink(missing_ok=True)
            elif target.is_dir():
                shutil.rmtree(target)
    _manifest_path(entry.key).unlink(missing_ok=True)
