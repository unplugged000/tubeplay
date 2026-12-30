"""Download cores from the libretro build server, and notice when one changes."""

import hashlib
import io
import json
import re
import shutil
import urllib.error
import urllib.request
import zipfile
import zlib
from pathlib import Path

from tubeplay.base import paths

SERVER = "https://buildbot.libretro.com"
CORE_URL = SERVER + "/nightly/linux/x86_64/latest/{name}_libretro.so.zip"
INFO_URL = SERVER + "/assets/frontend/info.zip"
MAX_DOWNLOAD = 200 * 1024 * 1024
MAX_UNPACKED = 600 * 1024 * 1024
_PIECE = 1024 * 1024


class CoreError(Exception):
    """A core could not be installed, with a message for the player."""


class _SameServer(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that leaves HTTPS or the build server."""

    def redirect_request(self, *arguments: object) -> urllib.request.Request | None:
        url = str(arguments[-1])
        if not url.startswith(SERVER + "/"):
            raise CoreError("the core server sent us elsewhere")
        return super().redirect_request(*arguments)  # type: ignore[arg-type]


def download(url: str, limit: int = MAX_DOWNLOAD) -> bytes:
    """Fetch a file of the build server, of at most `limit` bytes."""
    if not url.startswith("https://"):
        raise CoreError("cores are only downloaded over HTTPS")
    # The server refuses Python's default name. This one says nothing about the player.
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})  # noqa: S310
    opener = urllib.request.build_opener(_SameServer)
    try:
        with opener.open(request, timeout=30) as response:
            data: bytes = response.read(limit + 1)
    except (OSError, urllib.error.URLError) as error:
        raise CoreError("no connection to the core server") from error
    if len(data) > limit:
        raise CoreError("the download is too large")
    return data


def unpacked(archive: zipfile.ZipFile, item: zipfile.ZipInfo, limit: int) -> bytes:
    """Return a file of a downloaded zip, of at most `limit` bytes.

    The size that a zip states for a file is the sender's word. `ZipFile.read`
    unpacks all it is given before it looks at that size, so a small download
    could ask for gigabytes of memory. A read of a stated length unpacks no
    more than that, and so this reads piece by piece.
    """
    if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        # Python unpacks the others without a limit on what a piece grows to.
        raise zipfile.BadZipFile("a compression that is not supported")
    pieces, size = [], 0
    with archive.open(item) as source:
        while piece := source.read(_PIECE):
            size += len(piece)
            if size > limit:
                raise zipfile.BadZipFile("a file larger than allowed")
            pieces.append(piece)
    return b"".join(pieces)


class Cores:
    """The folder of installed cores, with the checksum of each."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or paths.CORES
        self.record = self.folder / "checksums.json"

    def path(self, name: str) -> Path:
        return self.folder / f"{name}_libretro.so"

    def installed(self, name: str) -> bool:
        return self.path(name).is_file()

    def title(self, name: str) -> str:
        """Return the core's own name, which RetroArch uses for its files."""
        path = self.folder / "info" / f"{name}_libretro.info"
        try:
            text = path.read_text(errors="replace")
        except OSError:
            return ""
        match = re.search(r'^corename\s*=\s*"([^"/]+)"', text, re.MULTILINE)
        return match[1] if match and match[1] not in (".", "..") else ""

    def _checksums(self) -> dict[str, str]:
        try:
            data = json.loads(self.record.read_text())
        except OSError, ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def verify(self, name: str) -> Path:
        """Return an installed core after comparing it with its checksum."""
        path = self.path(name)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        expected = self._checksums().get(name)
        if expected != digest:
            raise CoreError(f"the {name} core has changed since it was downloaded")
        return path

    def install(self, name: str, *, update: bool = False) -> Path:
        """Download a core. An unexpected change needs `update`.

        The build server signs nothing. The first download is trusted, and a
        later one must match it unless the player asked for an update.
        """
        data = self._unpack(download(CORE_URL.format(name=name)), f"{name}_libretro.so")
        digest = hashlib.sha256(data).hexdigest()
        checksums = self._checksums()
        if not update and checksums.get(name) not in (None, digest):
            raise CoreError(f"the {name} core on the server has changed. Update it in the settings")
        if not (self.folder / "info").is_dir():
            self._install_info()
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = self.path(name).with_suffix(".new")
        temporary.write_bytes(data)
        temporary.chmod(0o755)
        temporary.replace(self.path(name))
        paths.write_atomic(self.record, json.dumps(checksums | {name: digest}, indent=2) + "\n")
        return self.path(name)

    def _install_info(self) -> None:
        """Install the descriptions RetroArch needs to allow preemptive frames."""
        archive = self._open(download(INFO_URL))
        folder = self.folder / "info"
        staging = self.folder / "info.new"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        try:
            for item in archive.infolist():
                if item.is_dir():
                    continue
                name = Path(item.filename).name
                if name.endswith("_libretro.info") and item.file_size < 1_000_000:
                    (staging / name).write_bytes(unpacked(archive, item, 1_000_000))
            shutil.rmtree(folder, ignore_errors=True)
            staging.replace(folder)
        except (zipfile.BadZipFile, zlib.error, EOFError) as error:
            raise CoreError("the download is damaged") from error
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    @staticmethod
    def _open(data: bytes) -> zipfile.ZipFile:
        try:
            return zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as error:
            raise CoreError("the download is damaged") from error

    def _unpack(self, data: bytes, member: str) -> bytes:
        archive = self._open(data)
        try:
            item = archive.getinfo(member)
            if item.file_size > MAX_UNPACKED:
                raise CoreError("the core is too large")
            return unpacked(archive, item, MAX_UNPACKED)
        except (KeyError, zipfile.BadZipFile, zlib.error, EOFError) as error:
            raise CoreError("the download does not contain the core") from error
