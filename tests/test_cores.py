import ast
import hashlib
import io
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from tubeplay.games import cores
from tubeplay.games.cores import CoreError, Cores


def archive(**members: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as made:
        for name, data in members.items():
            made.writestr(name.replace("__", "."), data)
    return buffer.getvalue()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    files = {
        cores.INFO_URL: archive(a_libretro__info=b"x"),
        cores.CORE_URL.format(name="a"): archive(a_libretro__so=b"core"),
    }
    monkeypatch.setattr(cores, "download", lambda url: files[url])
    return files


def test_install_and_verify(tmp_path: Path, server: dict[str, bytes]) -> None:
    installed = Cores(tmp_path)
    assert server
    assert not installed.installed("a")
    path = installed.install("a")
    assert path.read_bytes() == b"core"
    assert installed.verify("a") == path
    assert (tmp_path / "info/a_libretro.info").exists()
    assert hashlib.sha256(b"core").hexdigest() in installed.record.read_text()


def test_a_changed_file_is_refused(tmp_path: Path, server: dict[str, bytes]) -> None:
    installed = Cores(tmp_path)
    installed.install("a").write_bytes(b"other")
    with pytest.raises(CoreError, match="changed"):
        installed.verify("a")
    server[cores.CORE_URL.format(name="a")] = archive(a_libretro__so=b"newer")
    with pytest.raises(CoreError, match="on the server has changed"):
        installed.install("a")
    assert installed.install("a", update=True).read_bytes() == b"newer"
    assert installed.verify("a")


@pytest.mark.xfail(
    raises=AssertionError,
    reason="The message sends the player to the settings, and none of them updates a core. To "
    "do: a button in the PC app that calls Cores.install() with update=True.",
)
def test_the_player_can_take_a_core_that_changed_on_the_server() -> None:
    package = Path(cores.__file__).parent.parent
    calls = [
        node
        for path in package.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "install"
    ]
    assert calls
    assert any(keyword.arg == "update" for call in calls for keyword in call.keywords)


def test_damaged_downloads(tmp_path: Path, server: dict[str, bytes]) -> None:
    url = cores.CORE_URL.format(name="a")
    for bad in (b"not a zip", archive(b_libretro__so=b"x")):
        server[url] = bad
        with pytest.raises(CoreError):
            Cores(tmp_path).install("a")
    assert not Cores(tmp_path).installed("a")


def packed(name: str, content: bytes, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as made:
        made.writestr(name, content)
    return buffer.getvalue()


def test_a_core_that_unpacks_to_more_than_it_states_is_never_unpacked_whole(
    tmp_path: Path, server: dict[str, bytes]
) -> None:
    data = bytearray(packed("a_libretro.so", bytes(64 * 2**20)))
    assert len(data) < 2**20  # 64 MB in less than one.
    # The size is in the file's own header, and again in the directory at the end.
    for at in (data.index(b"PK\x03\x04") + 22, data.rindex(b"PK\x01\x02") + 24):
        data[at : at + 4] = (10).to_bytes(4, "little")
    server[cores.CORE_URL.format(name="a")] = bytes(data)
    tracemalloc.start()
    try:
        with pytest.raises(CoreError):
            Cores(tmp_path).install("a")
        _, most = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert most < 8 * 2**20
    assert not Cores(tmp_path).installed("a")
    # The archive of core descriptions is unpacked with the same care.
    server[cores.CORE_URL.format(name="a")] = archive(a_libretro__so=b"core")
    server[cores.INFO_URL] = packed("a_libretro.info", b"x", zipfile.ZIP_BZIP2)
    with pytest.raises(CoreError, match="damaged"):
        Cores(tmp_path).install("a")


def test_only_https() -> None:
    with pytest.raises(CoreError, match="HTTPS"):
        cores.download("http://buildbot.libretro.com/x")


def test_core_title_rejects_dot_segments(tmp_path: Path) -> None:
    info = tmp_path / "info"
    info.mkdir()
    (info / "bad_libretro.info").write_text('corename = ".."\n')
    assert Cores(tmp_path).title("bad") == ""
