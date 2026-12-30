"""Tests for PortMaster x86_64 compatibility and catalog installer."""

import hashlib
import io
import json
import subprocess
import urllib.request
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tubeplay.base import paths
from tubeplay.games import portmaster
from tubeplay.games.library import Library
from tubeplay.games.records import Lists
from tubeplay.games.systems import PORTS
from tubeplay.input import gptokeyb
from tubeplay.play.stage import StageSpec
from tubeplay.screens.browser import Action, Browser


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_parse_catalog_filters_x86_64_runtimes_checksums_and_unsafe_items() -> None:
    raw = {
        "ports": {
            "armonly.zip": {
                "items": ["ArmOnly.sh", "armonly/"],
                "attr": {"title": "Arm Only", "arch": ["aarch64"], "rtr": True},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/armonly.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "needs_rt.zip": {
                "items": ["RT.sh", "rt/"],
                "attr": {
                    "title": "Needs Runtime",
                    "arch": ["x86_64"],
                    "runtime": ["godot.squashfs"],
                },
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/rt.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "no_md5.zip": {
                "items": ["NoMd5.sh", "nomd5/"],
                "attr": {"title": "No MD5", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/nomd5.zip",
                    "md5": "",
                    "size": 100,
                },
            },
            "bad_items_dot.zip": {
                "items": ["."],
                "attr": {"title": "Bad Dot", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/bad1.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "bad_items_parent.zip": {
                "items": ["../escape", "ok.sh"],
                "attr": {"title": "Bad Parent", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/bad2.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "bad_items_abs.zip": {
                "items": ["/etc/passwd"],
                "attr": {"title": "Bad Abs", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/bad3.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "../bad_key.zip": {
                "items": ["BadKey.sh", "badkey/"],
                "attr": {"title": "Bad Key", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/bad4.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "bad_optional.zip": {
                "items": ["BadOptional.sh", "badoptional/"],
                "items_opt": ["../escape.sh"],
                "attr": {"title": "Bad Optional", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/bad5.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            # Right in everything but the place of their archives.
            "elsewhere.zip": {
                "items": ["Elsewhere.sh", "elsewhere/"],
                "attr": {"title": "Elsewhere", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/someone/else/releases/download/1/elsewhere.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "climbs_out.zip": {
                "items": ["ClimbsOut.sh", "climbsout/"],
                "attr": {"title": "Climbs Out", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/"
                    "../../../../someone/else/releases/download/1/climbs_out.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "mv.zip": {
                "items": ["MV Game.sh", "mvgame/"],
                "attr": {"title": "MV Game", "arch": ["x86_64"]},
                "source": {
                    "url": "https://github.com/PortsMaster-MV/PortMaster-MV-New/releases/download/"
                    "2026-01-01_0000/mv.zip",
                    "md5": "abc",
                    "size": 100,
                },
            },
            "abbaye.zip": {
                "items": ["L'Abbaye des Morts.sh", "abbayedesmorts/"],
                "items_opt": ["L'Abbaye des Morts - Hard.sh"],
                "attr": {
                    "title": "L'Abbaye des Morts",
                    "desc": "Platformer",
                    "inst": "Ready to run.",
                    "genres": ["platformer"],
                    "arch": ["aarch64", "x86_64"],
                    "rtr": True,
                },
                "source": {
                    "url": "https://github.com/PortsMaster/PortMaster-New/releases/download/1/abbaye.zip",
                    "md5": "deadbeef",
                    "size": 1234,
                },
            },
        }
    }
    entries = portmaster.parse_catalog(raw)
    assert [e.key for e in entries] == ["abbaye", "mv"]
    assert entries[0].ready_to_run is True
    assert entries[0].size == 1234
    assert entries[0].items == ("L'Abbaye des Morts.sh", "abbayedesmorts/")
    assert entries[0].optional == ("L'Abbaye des Morts - Hard.sh",)


def test_runtime_shim_bind_directories_and_braces_in_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "PORTMASTER", tmp_path / "pm")
    library = tmp_path / "lib{1}"
    script = library / "roms/ports/Demo {v1}.sh"
    script.parent.mkdir(parents=True)
    script.write_text(
        """#!/bin/bash
XDG_DATA_HOME=${XDG_DATA_HOME:-$HOME/.local/share}
controlfolder="$XDG_DATA_HOME/PortMaster"
source "$controlfolder/control.txt"
[ -f "${controlfolder}/mod_${CFW_NAME}.txt" ] && source "${controlfolder}/mod_${CFW_NAME}.txt"
get_controls
GAMEDIR="/$directory/ports/demo"
echo "ARCH=$DEVICE_ARCH CFW=$CFW_NAME DIR=$GAMEDIR W=$DISPLAY_WIDTH H=$DISPLAY_HEIGHT"
bind_directories "$HOME/.config/demo" "$TUBEPLAY_PORT_SAVES/demo_cfg"
echo "saved" > "$HOME/.config/demo/save.dat"
pm_platform_helper /bin/true
pm_finish
"""
    )
    script.chmod(0o755)
    saves = library / "saves/ports/Demo {v1}"
    spec = StageSpec.from_port(script, *portmaster.prepare(script, library, saves))
    assert spec.capture == "auto"
    assert spec.hidden == ("guide",)
    assert spec.arguments == (str(script.resolve()),)
    assert spec.environment["XDG_CONFIG_HOME"] == str((spec.data / ".config").resolve())  # type: ignore[operator]

    # Seed pre-existing save in target before transition 1: should migrate into $source.
    assert spec.data is not None
    pre = spec.data / ".config/demo"
    pre.mkdir(parents=True)
    (pre / "first.sav").write_text("from-target")

    env = {"PATH": "/usr/bin:/bin", "TUBEPLAY_STAGE_SIZE": "1280x960", **spec.environment}
    result = subprocess.run(
        [str(spec.program), *spec.arguments],
        cwd=spec.folder,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    expected_dir = f"/{str((library / 'roms').resolve()).lstrip('/')}/ports/demo"
    assert f"ARCH=x86_64 CFW=tubeplay DIR={expected_dir} W=1280 H=960" in result.stdout
    assert (saves / "demo_cfg/first.sav").read_text() == "from-target"
    assert (saves / "demo_cfg/save.dat").read_text() == "saved\n"

    # Transition 2: replace symlink with a new non-symlink dir while $source is non-empty.
    # bind_directories must preserve it as `.before` rather than deleting it.
    pre.unlink()
    pre.mkdir()
    (pre / "conflict.sav").write_text("keep-me")
    subprocess.run(
        [str(spec.program), *spec.arguments],
        cwd=spec.folder,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (spec.data / ".config/demo.before/conflict.sav").read_text() == "keep-me"
    assert (saves / "demo_cfg/first.sav").read_text() == "from-target"


def test_install_uninstall_and_browser_scanning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "PORTMASTER", tmp_path / "pm")
    archive = make_zip(
        {
            "Abbaye.sh": b'#!/bin/bash\nGAMEDIR="/$directory/ports/abbaye"\n',
            "abbaye/port.json": json.dumps({"attr": {"title": "L'Abbaye des Morts"}}).encode(),
            "abbaye/game.x86_64": b"elf",
        }
    )
    md5 = hashlib.md5(archive, usedforsecurity=False).hexdigest()
    entry = portmaster.PortEntry(
        key="abbaye",
        title="L'Abbaye des Morts",
        description="Retro game",
        instructions="",
        genres=("platformer",),
        ready_to_run=True,
        url="https://github.com/PortsMaster/PortMaster-New/releases/download/1/abbaye.zip",
        md5=md5,
        size=len(archive),
        items=("Abbaye.sh", "abbaye/"),
    )

    class _FakeResponse(io.BytesIO):
        headers: dict[str, str]

        def __init__(self, payload: bytes) -> None:
            super().__init__(payload)
            self.headers = {"Content-Length": str(len(payload))}

        def __enter__(self) -> _FakeResponse:
            return self

        def __exit__(self, *_: object) -> None:
            self.close()

    class FakeOpener:
        def open(self, _request: Any, timeout: float = 30) -> Any:
            assert timeout > 0
            return _FakeResponse(archive)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: FakeOpener())

    assert not portmaster.is_installed(entry, tmp_path)
    installed_script = portmaster.install_port(entry, tmp_path)
    assert installed_script.is_file()
    assert portmaster.is_installed(entry, tmp_path)

    # Library and Browser pick it up under Ports.
    library = Library(tmp_path)
    assert PORTS in library.systems()
    games = library.games(PORTS)
    assert len(games) == 1
    assert games[0].title == "L'Abbaye des Morts"
    assert games[0].key == "ports/Abbaye.sh"

    browser = Browser(library, Lists(), save=lambda _: None)
    assert "Ports" in [r.label for r in browser.page.rows]
    while browser.selected is not None and browser.selected.label != "Ports":
        browser.act(Action.DOWN)
    browser.act(Action.CONFIRM)
    assert [r.label for r in browser.page.rows] == ["L'Abbaye des Morts"]

    ready = portmaster.prepare(installed_script, tmp_path, tmp_path / "saves/ports/a")
    spec = StageSpec.from_port(installed_script, *ready)
    assert spec.capture == "auto"
    assert spec.environment["GALLIUM_DRIVER"] == "zink"

    # Uninstall cleans up.
    portmaster.uninstall_port(entry, tmp_path)
    assert not portmaster.is_installed(entry, tmp_path)


def test_an_archive_stays_inside_the_ports_own_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "PORTMASTER", tmp_path / "pm")
    ports = tmp_path / "roms/ports"
    (ports / "other").mkdir(parents=True)
    (ports / "Other.sh").write_text("another port")
    (ports / "other/data").write_text("another port")
    archives: list[bytes] = []

    def fake_download(_url: str, target: Path, _say: Any = None, **_kwargs: Any) -> None:
        target.write_bytes(archives[-1])

    monkeypatch.setattr(portmaster, "_download", fake_download)

    def entry(files: dict[str, bytes], optional: tuple[str, ...] = ()) -> portmaster.PortEntry:
        archives.append(make_zip(files))
        return portmaster.PortEntry(
            key="game",
            title="Game",
            description="",
            instructions="",
            genres=(),
            ready_to_run=True,
            url="https://github.com/PortsMaster/PortMaster-New/releases/download/1/game.zip",
            md5="abc",
            size=len(archives[-1]),
            items=("Game.sh", "game/"),
            optional=optional,
        )

    own = {"Game.sh": b"#!/bin/bash\n", "game/data": b"data"}
    # Another port's script, another port's folder, and a folder that only starts
    # like this port's.
    for stray in ("Other.sh", "other/data", "game2/data", "Extra.sh"):
        with pytest.raises(portmaster.PortError, match="not part of the port"):
            portmaster.install_port(entry(own | {stray: b"stray"}), tmp_path)
        # Nothing was unpacked, and the other port is as it was.
        assert sorted(path.name for path in ports.iterdir()) == ["Other.sh", "other"]
        assert (ports / "Other.sh").read_text() == "another port"
        assert (ports / "other/data").read_text() == "another port"
        assert not (paths.PORTMASTER / "manifests/game.json").exists()

    # A good archive that is not in one of PortMaster's repositories is refused too.
    elsewhere = replace(
        entry(own), url="https://github.com/someone/else/releases/download/1/game.zip"
    )
    with pytest.raises(portmaster.PortError, match="PortMaster's repositories"):
        portmaster.install_port(elsewhere, tmp_path)
    assert sorted(path.name for path in ports.iterdir()) == ["Other.sh", "other"]

    # The catalog's optional items are the port's too, and go when it goes.
    extra = entry(own | {"Extra.sh": b"#!/bin/bash\n"}, optional=("Extra.sh",))
    assert portmaster.install_port(extra, tmp_path) == ports / "Game.sh"
    assert (ports / "Extra.sh").stat().st_mode & 0o111
    portmaster.uninstall_port(extra, tmp_path)
    assert sorted(path.name for path in ports.iterdir()) == ["Other.sh", "other"]


def test_uninstall_rejects_traversal_items(tmp_path: Path) -> None:
    ports = tmp_path / "roms/ports"
    ports.mkdir(parents=True)
    keep = tmp_path / "roms/keep.txt"
    keep.write_text("safe")
    for bad_item in ("", "/", ".", "../keep.txt", "/abs/path"):
        bad = portmaster.PortEntry(
            key="bad",
            title="Bad",
            description="",
            instructions="",
            genres=(),
            ready_to_run=True,
            url="https://github.com/PortsMaster/PortMaster-New/releases/download/1/x.zip",
            md5="abc",
            size=10,
            items=(bad_item,),
        )
        with pytest.raises(portmaster.PortError, match="unsafe port item"):
            portmaster.uninstall_port(bad, tmp_path)
    assert keep.is_file()


def test_safe_extract_rejects_traversal_and_preserves_nonzero_modes(tmp_path: Path) -> None:
    bad = tmp_path / "bad.zip"
    bad.write_bytes(make_zip({"../escape.sh": b"bad"}))
    with pytest.raises(portmaster.PortError, match="unsafe path"):
        portmaster._safe_extract(bad, tmp_path / "out")

    # S_IFREG with zero permission bits must not chmod(0) the extracted file.
    zero_perm = tmp_path / "zero.zip"
    with zipfile.ZipFile(zero_perm, "w") as zf:
        info = zipfile.ZipInfo("data.txt")
        info.external_attr = 0o100000 << 16
        zf.writestr(info, b"readable")
    out = tmp_path / "extracted"
    portmaster._safe_extract(zero_perm, out)
    assert (out / "data.txt").read_bytes() == b"readable"
    assert (out / "data.txt").stat().st_mode & 0o777 != 0


def test_gptokeyb_parses_gptk_and_cli_args(tmp_path: Path) -> None:
    cfg = tmp_path / "digger.gptk"
    assert gptokeyb.find_config(["digger.x86_64", "-c", str(cfg)]) == cfg
    assert gptokeyb.find_config(["digger.x86_64", f"-c={cfg}"]) == cfg
    assert gptokeyb.find_config(["digger.x86_64"]) is None

    text = """
    # Digger controls
    [controls]
    start = enter
    back = f10
    a = f1
    x = space
    y = y
    up = up
    left_analog_left = left
    r2 = none
    """
    parsed = gptokeyb.parse_gptk(text)
    assert parsed == {
        "start": "Return",
        "back": "F10",
        "a": "F1",
        "x": "space",
        "y": "y",
        "dpup": "Up",
        "leftx-": "Left",
    }


def test_drop_relative_and_open_target(tmp_path: Path) -> None:
    def make_entry(key: str, folder: str, inst: str) -> portmaster.PortEntry:
        return portmaster.PortEntry(
            key=key,
            title=key,
            description="",
            instructions=inst,
            genres=(),
            ready_to_run=False,
            url="https://github.com/PortsMaster/PortMaster-New/releases/download/1/x.zip",
            md5="abc",
            size=10,
            items=(f"{key}.sh", folder),
        )

    gravity = make_entry(
        "gravitycircuit",
        "gravitycircuit",
        "Drop GravityCircuit.exe into /roms/ports/gravitycircuit/gamedata",
    )
    assert portmaster.drop_relative(gravity) == "roms/ports/gravitycircuit/gamedata"

    # Apostrophe before a single-quoted subfolder path must not break quoting.
    bstone = make_entry(
        "bstone-ps",
        "bstone-ps",
        "You'll need to add (*.VSI) files to the 'ports/bstone-ps/gamedata/planet_strike' folder.",
    )
    assert portmaster.drop_relative(bstone) == "roms/ports/bstone-ps/gamedata/planet_strike"

    # Quoted filename with spaces and extension must not be mistaken for a subfolder.
    duke = make_entry(
        "duke3dawo",
        "duke3dawo",
        "See 'ports/duke3dawo/Place Duke3D AWT files here.txt' for instructions.",
    )
    assert portmaster.drop_relative(duke) == "roms/ports/duke3dawo"

    # Multiple referenced subfolders fall back to the port's root folder.
    hexen2 = make_entry(
        "hexen2",
        "hexen2/",
        "Copy pak0.pak into hexen2/data1 and pak3.pak into hexen2/portals.",
    )
    assert portmaster.drop_relative(hexen2) == "roms/ports/hexen2"

    # open_target resolves to the subfolder when present, or the base folder otherwise.
    assert portmaster.open_target(gravity, tmp_path) is None
    base = tmp_path / "roms/ports/gravitycircuit"
    base.mkdir(parents=True)
    assert portmaster.open_target(gravity, tmp_path) == base.resolve()
    sub = base / "gamedata"
    sub.mkdir()
    assert portmaster.open_target(gravity, tmp_path) == sub.resolve()


def test_files_state_manifest_detection_and_missing_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(paths, "PORTMASTER", tmp_path / "pm")
    archive = make_zip(
        {
            "Gravity Circuit.sh": b"#!/bin/bash\n",
            "gravitycircuit/port.json": b'{"attr":{"title":"Gravity Circuit"}}',
            "gravitycircuit/gamedata/README.txt": b"drop files here",
        }
    )
    md5 = hashlib.md5(archive, usedforsecurity=False).hexdigest()
    entry = portmaster.PortEntry(
        key="gravitycircuit",
        title="Gravity Circuit",
        description="Action platformer",
        instructions="Drop GravityCircuit.exe into /roms/ports/gravitycircuit/gamedata",
        genres=("action",),
        ready_to_run=False,
        url="https://github.com/PortsMaster/PortMaster-New/releases/download/1/gc.zip",
        md5=md5,
        size=len(archive),
        items=("Gravity Circuit.sh", "gravitycircuit"),
    )

    def fake_download(
        _url: str,
        target: Path,
        _say: Any = None,
        **_kwargs: Any,
    ) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive)

    monkeypatch.setattr(portmaster, "_download", fake_download)

    portmaster.install_port(entry, tmp_path)
    assert portmaster.files_state(entry, tmp_path) is portmaster.FilesState.MISSING
    assert portmaster.missing_files_count(tmp_path) == 1

    # Launch logs and OS metadata files must not count as game files.
    port_dir = tmp_path / "roms/ports/gravitycircuit"
    (port_dir / "log.txt").write_text("missing exe")
    (port_dir / "stderr.txt").write_text("err")
    (port_dir / "debug.log").write_text("err")
    (port_dir / "gamedata/.DS_Store").write_bytes(b"junk")
    assert portmaster.files_state(entry, tmp_path) is portmaster.FilesState.MISSING
    assert portmaster.missing_files_count(tmp_path) == 1

    # Adding the player's game file flips the state to PRESENT.
    (port_dir / "gamedata/GravityCircuit.exe").write_bytes(b"MZ...")
    assert portmaster.files_state(entry, tmp_path) is portmaster.FilesState.PRESENT
    assert portmaster.missing_files_count(tmp_path) == 0

    # Re-installing over existing game files keeps detecting them via the zip manifest.
    portmaster.install_port(entry, tmp_path)
    assert portmaster.files_state(entry, tmp_path) is portmaster.FilesState.PRESENT

    # Without a manifest (manually installed port), state is UNKNOWN.
    manifest = paths.PORTMASTER / "manifests/gravitycircuit.json"
    manifest.unlink()
    assert portmaster.files_state(entry, tmp_path) is portmaster.FilesState.UNKNOWN

    # Uninstalling removes both port files and manifest.
    portmaster.install_port(entry, tmp_path)
    assert manifest.is_file()
    portmaster.uninstall_port(entry, tmp_path)
    assert not manifest.exists()
    assert portmaster.missing_files_count(tmp_path) == 0


def test_uninstall_unlinks_symlinks_without_deleting_targets(tmp_path: Path) -> None:
    outside = tmp_path / "keep"
    outside.mkdir()
    precious = outside / "save.dat"
    precious.write_text("keep")
    ports = tmp_path / "roms/ports"
    ports.mkdir(parents=True)
    (ports / "Demo.sh").write_text("#!/bin/bash\n")
    (ports / "demo").symlink_to(outside)
    entry = portmaster.PortEntry(
        key="demo",
        title="Demo",
        description="",
        instructions="",
        genres=(),
        ready_to_run=True,
        url="https://github.com/PortsMaster/PortMaster-New/releases/download/1/demo.zip",
        md5="0" * 32,
        size=10,
        items=("Demo.sh", "demo"),
    )
    portmaster.uninstall_port(entry, tmp_path)
    assert not (ports / "demo").exists()
    assert precious.read_text() == "keep"
