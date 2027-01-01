"""Architectural boundaries and cross-language contracts. docs/development.md explains the parts."""

import ast
import re
import subprocess
import sys
from pathlib import Path

from tubeplay.base import paths, timing
from tubeplay.base.settings import Filter, Scaler
from tubeplay.crt import edid, helper, picture
from tubeplay.games import recomps
from tubeplay.games.systems import SYSTEMS
from tubeplay.play import overlay, retroarch, session

ROOT = Path(__file__).parent.parent
PACKAGE = ROOT / "tubeplay"
NATIVE = ROOT / "native"
# From the lowest up. A part imports from itself and from the lines above its own.
LAYERS = (("base",), ("crt", "input", "games"), ("play",), ("screens",))
MAY_IMPORT = {
    part: {part, *(low for layer in LAYERS[:height] for low in layer)}
    for height, layer in enumerate(LAYERS)
    for part in layer
}
ALLOWED_SCREEN_ASYNC = {
    ("screens/setup.py", "_dispatch"),
    ("screens/tv.py", "TvApp._prepare"),
}


def _c_number(path: Path, name: str) -> float:
    text = path.read_text()
    match = re.search(
        rf"^#define\s+{re.escape(name)}\s+(0x[0-9a-fA-F]+|\d+(?:\.\d+)?)[uU]?\b", text, re.M
    )
    assert match is not None, f"missing #define {name} in {path.relative_to(ROOT)}"
    raw = match.group(1)
    return float(int(raw, 16)) if raw.startswith("0x") else float(raw)


def _c_int(path: Path, name: str) -> int:
    return int(_c_number(path, name))


def _overlay_header_offsets(path: Path) -> tuple[dict[str, int], int]:
    """Return byte offsets of uint32_t fields in OVERLAY_HEADER_FIELDS and total bytes."""
    text = path.read_text()
    match = re.search(r"#define\s+OVERLAY_HEADER_FIELDS\s*\\\n((?:.*\\\n)*.*)", text)
    assert match is not None, f"missing OVERLAY_HEADER_FIELDS in {path.relative_to(ROOT)}"
    offsets: dict[str, int] = {}
    offset = 0
    for line in match.group(1).splitlines():
        cleaned = re.sub(r"/\*.*?\*/|//.*", "", line).rstrip("\\").strip()
        if not cleaned:
            continue
        field = re.fullmatch(r"uint32_t\s+(\w+)(?:\[(\d+)\])?;", cleaned)
        assert field is not None, f"unexpected overlay header field in {path.name}: {cleaned}"
        count = int(field.group(2)) if field.group(2) else 1
        offsets[field.group(1)] = offset
        offset += 4 * count
    return offsets, offset


def imported_parts(path: Path) -> set[str]:
    """Return the parts that a file imports from, also inside its functions."""
    names = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):  # Ruff refuses relative ones.
            names += [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
    return {name.split(".")[1] for name in names if name.startswith("tubeplay.")}


def _raw_async_calls(
    tree: ast.AST, relpath: str, owner: str = "", *, in_func: bool = False
) -> list[str]:
    found: list[str] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef) and not in_func:
            found += _raw_async_calls(node, relpath, f"{owner}.{node.name}" if owner else node.name)
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            next_owner = owner if in_func else (f"{owner}.{node.name}" if owner else node.name)
            found += _raw_async_calls(node, relpath, next_owner, in_func=True)
            continue
        if isinstance(node, ast.Call):
            callee = node.func
            raw = (
                isinstance(callee, ast.Attribute)
                and isinstance(callee.value, ast.Name)
                and (callee.value.id, callee.attr)
                in {("threading", "Thread"), ("GLib", "idle_add")}
            ) or (isinstance(callee, ast.Name) and callee.id in {"Thread", "idle_add"})
            if raw and (relpath, owner) not in ALLOWED_SCREEN_ASYNC:
                found.append(f"{relpath}:{node.lineno} ({owner or '<module>'})")
        found += _raw_async_calls(node, relpath, owner, in_func=in_func)
    return found


def test_every_part_imports_only_from_below() -> None:
    assert {path.parent.name for path in PACKAGE.glob("*/__init__.py")} == set(MAY_IMPORT)
    wrong = [
        f"{path.relative_to(PACKAGE)} imports {part} (allowed: {', '.join(sorted(allowed))})"
        for part, allowed in MAY_IMPORT.items()
        for path in (PACKAGE / part).rglob("*.py")
        for part in sorted(imported_parts(path) - allowed)
    ]
    assert not wrong, (
        "Layer boundary violated (see docs/development.md — move shared code lower or pass a "
        "callback):\n" + "\n".join(wrong)
    )


def test_screens_use_canonical_background_tasks() -> None:
    wrong = [
        hit
        for path in sorted((PACKAGE / "screens").rglob("*.py"))
        for hit in _raw_async_calls(ast.parse(path.read_text()), str(path.relative_to(PACKAGE)))
    ]
    assert not wrong, (
        "Raw threading.Thread / GLib.idle_add in tubeplay/screens/ risks stale callbacks and "
        "updates after close; use _Latest, _Serial, or _dispatch in setup.py for the PC app, or "
        "allowlist non-GTK helpers in ALLOWED_SCREEN_ASYNC:\n" + "\n".join(wrong)
    )


def test_nobody_keeps_a_copy_of_what_a_file_holds() -> None:
    kept = re.compile(
        r"self\.\w+(: [^=]+)? = (\w+\.)?(settings\.load|STORE\.now|LISTS\.now|TIMINGS\.now)\("
    )
    wrong = [str(path) for path in sorted(PACKAGE.rglob("*.py")) if kept.search(path.read_text())]
    assert not wrong, (
        "The PC app and a session both change these files, so a copy is soon an old one. "
        "Ask the file each time, which takes microseconds: see base/store.py. " + ", ".join(wrong)
    )


def test_helper_uses_only_stdlib() -> None:
    source = (PACKAGE / "crt/helper.py").read_text()
    assert source.splitlines()[0] == "#!/usr/bin/python3 -I", (
        "tubeplay/crt/helper.py runs as root and must keep #!/usr/bin/python3 -I (isolated mode) "
        "so user site-packages and PYTHONPATH cannot inject code."
    )
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                imported.add("<relative>")
            elif node.module:
                imported.add(node.module.split(".")[0])
    non_stdlib = sorted(imported - sys.stdlib_module_names)
    assert not non_stdlib, (
        "tubeplay/crt/helper.py is installed standalone at /usr/local/libexec/tubeplay-helper "
        f"under python3 -I; non-stdlib imports fail after install: {', '.join(non_stdlib)}"
    )


def test_crt_safety_constants_match_across_python_and_c() -> None:
    tvlease = NATIVE / "display/tvlease.c"
    c_window = (_c_number(tvlease, "LINE_RATE_MIN"), _c_number(tvlease, "LINE_RATE_MAX"))
    assert timing.H_FREQ_WINDOW == helper.H_FREQ_WINDOW == c_window, (
        "15 kHz CRT safety window diverged across timing.py, helper.py, and tvlease.c "
        f"({timing.H_FREQ_WINDOW} vs {helper.H_FREQ_WINDOW} vs {c_window}); all three must agree "
        "so planned modes pass the root helper and Vulkan lease layer."
    )
    assert (edid.BLOCK, edid.BLOCK * edid.MAX_BLOCKS) == (helper.BLOCK, helper.MAX_EDID), (
        "EDID block/size limits diverged between edid.py and helper.py; helper.py rejects any "
        "EDID larger than MAX_EDID."
    )


def test_lease_shutdown_timeouts_nest() -> None:
    stage_quit_ms = _c_int(NATIVE / "stage/tvstage.c", "QUIT_MS")
    borrow_quit_ms = _c_int(NATIVE / "display/tvborrow.c", "QUIT_MS")
    assert stage_quit_ms < borrow_quit_ms, (
        f"tvstage.c QUIT_MS ({stage_quit_ms}) must be less than tvborrow.c QUIT_MS "
        f"({borrow_quit_ms}) so tvstage kills a stuck game before tvborrow kills tvstage."
    )
    assert borrow_quit_ms / 1000 < retroarch.GIVE_BACK_SECONDS, (
        f"tvborrow.c QUIT_MS ({borrow_quit_ms}) must be less than GIVE_BACK_SECONDS "
        f"({retroarch.GIVE_BACK_SECONDS:g}s) so tubeplay waits for GNOME to confirm that it "
        "has the TV back before it changes the layout (ADR 0005)."
    )
    assert helper.HAND_BACK_SECONDS == session.HAND_BACK_SECONDS, "GNOME needs the same for both."
    after_a_dead_session = borrow_quit_ms / 1000 + helper.HAND_BACK_SECONDS
    assert after_a_dead_session < helper.UNLOAD_SECONDS < session.HELPER_SECONDS, (
        "`unload` in helper.py waits for a dead session's helper, which waits for its game. "
        "tubeplay must wait for both, or it says that the TV may still be on."
    )


def test_overlay_shm_abi_matches_c() -> None:
    header = NATIVE / "display/tvoverlay.h"
    header_text = header.read_text()
    for rel in ("display/tvoverlay.c", "libretro/coreoptions.c", "stage/tvstage.c"):
        src = (NATIVE / rel).read_text()
        assert re.search(r'^#include\s+"(?:\.\./display/)?tvoverlay\.h"', src, re.M), (
            f"native/{rel} must include native/display/tvoverlay.h instead of duplicating "
            "the overlay shared-memory ABI."
        )
        assert not re.search(r"^#define\s+OVERLAY_MAGIC\b", src, re.M), (
            f"native/{rel} redefines OVERLAY_MAGIC; keep the ABI single-sourced in tvoverlay.h."
        )

    assert _c_int(header, "OVERLAY_MAGIC") == overlay.MAGIC, (
        "Overlay shared-memory MAGIC drifted between overlay.py and tvoverlay.h."
    )
    c_dims = (
        _c_int(header, "OVERLAY_W"),
        _c_int(header, "OVERLAY_H"),
        _c_int(header, "CAPTURE_W"),
        _c_int(header, "CAPTURE_H"),
    )
    assert c_dims == (
        overlay.OVERLAY_W,
        overlay.OVERLAY_H,
        overlay.CAPTURE_W,
        overlay.CAPTURE_H,
    ), "Overlay/capture pixel dimensions drifted between overlay.py and tvoverlay.h."

    offsets, c_header_bytes = _overlay_header_offsets(header)
    assert overlay.HEADER_SIZE == c_header_bytes == _c_int(header, "OVERLAY_HEADER_BYTES"), (
        "Overlay shared-memory header size drifted between overlay.py and tvoverlay.h; "
        "mismatched sizes shift the RGBA pixel buffers."
    )
    expected_offsets = {
        "magic": 0,
        "visible": overlay._VISIBLE,
        "generation": overlay._GENERATION,
        "menu_x": overlay._MENU_RECT,
        "capture_req": overlay._CAPTURE_REQ,
        "capture_gen": overlay._CAPTURE_GEN,
        "capture_x": overlay._CAPTURE_RECT,
        "core_frames": overlay._CORE_FRAMES,
        "options_gen": overlay._OPTIONS_GEN,
        "disc_wanted": overlay._DISC_WANTED,
    }
    for field, py_offset in expected_offsets.items():
        assert offsets.get(field) == py_offset, (
            f"tvoverlay.h field {field} is at byte {offsets.get(field)}, "
            f"but overlay.py expects byte {py_offset}."
        )
    shm_match = re.search(r"struct\s+overlay_shm\s*\{(.*?)\};", header_text, re.S)
    assert shm_match is not None, "missing struct overlay_shm in tvoverlay.h"
    tail = [
        re.sub(r"/\*.*?\*/|//.*", "", line).strip()
        for line in shm_match.group(1).splitlines()
        if line.strip()
    ]
    assert tail == [
        "OVERLAY_HEADER_FIELDS",
        "uint8_t menu_pixels[MENU_BYTES];",
        "uint8_t capture_pixels[CAPTURE_BYTES];",
    ], (
        "struct overlay_shm pixel buffers drifted from overlay.py's HEADER_SIZE / "
        "MENU_BYTES / CAPTURE_BYTES layout."
    )


def test_crt_shader_parameters_match_python(tmp_path: Path) -> None:
    crt_text = (paths.DATA_FILES / "crt.slang").read_text()
    filter_text = (paths.DATA_FILES / "filter.slang").read_text()
    shader_params = set(re.findall(r"^#pragma\s+parameter\s+(\w+)\b", crt_text, re.M)) | set(
        re.findall(r"^#pragma\s+parameter\s+(\w+)\b", filter_text, re.M)
    )
    launch = retroarch.Launch(
        core=tmp_path / "core.so",
        content=None,
        mode=timing.make_mode(timing.GameTiming(60, 240)),
        area=picture.Area(0, 0, 2560, 240),
        picture=picture.Picture(lines=213, filter=Filter.SNES_COMPOSITE, scaler=Scaler.SHARP),
        monitor=0,
        saves=tmp_path,
        states=tmp_path,
        bios=tmp_path,
    )
    preset = retroarch.write_preset(launch, tmp_path).read_text()
    match = re.search(r'^parameters = "([^"]+)"$', preset, re.M)
    assert match is not None, "retroarch.write_preset() produced no parameters line"
    py_params = set(match.group(1).split(";"))
    assert shader_params == py_params, (
        "Shader #pragma parameters and retroarch.write_preset() diverged "
        f"(only in shaders: {sorted(shader_params - py_params)}, "
        f"only in Python: {sorted(py_params - shader_params)}); "
        "RetroArch silently ignores unknown parameter names."
    )
    tall_match = re.search(r"^const\s+float\s+TALL\s*=\s*(\d+)\.0;", crt_text, re.M)
    assert tall_match is not None, "missing const float TALL in crt.slang"
    tall = int(tall_match.group(1))
    assert timing.progressive_lines(tall) == tall and timing.progressive_lines(tall + 1) < tall, (
        f"crt.slang TALL={tall} disagrees with timing.progressive_lines() line-blending threshold."
    )


# A file of this project, and not the end of an address. The name of a heading can follow:
# docs/timing.md, "Timing".
_PATH = re.compile(
    r"(?<![\w/.~-])((?:tubeplay|native|tests|tools|docs)/[\w./-]+\.[a-z]+\b)(?:, \"([^\"\n]+)\")?"
)
_LINK = re.compile(r"\]\((?!\w+:)([^)#\s]*)(?:#([^)\s]+))?\)")


def _anchor(title: str) -> str:
    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")


def test_docs_and_comments_point_at_things_that_exist() -> None:
    listing = ["git", "ls-files", "--cached", "--others", "--exclude-standard"]
    listed = subprocess.run(listing, cwd=ROOT, capture_output=True, text=True, check=True)
    kinds = {".md", ".py", ".c", ".h", ".slang", ".frag"}
    paths = [ROOT / name for name in listed.stdout.splitlines() if Path(name).suffix in kinds]
    texts = {path: path.read_text(errors="replace") for path in paths if path.is_file()}
    code = "\n".join(text for path, text in texts.items() if path.suffix != ".md")
    functions = set(re.findall(r"\b(\w+)\(", code))
    records = ROOT / "docs/adr"
    wrong = []
    for path, text in texts.items():
        targets = {(ROOT / target, _anchor(title)) for target, title in _PATH.findall(text)}
        for number in re.findall(r"(?:\bADR |\bdocs/adr/)(\d{4})\b", text):
            targets.add((next(records.glob(f"{number}-*"), records / number), ""))
        if path.suffix == ".md":
            links = _LINK.findall(text)
            targets |= {(path.parent / link if link else path, anchor) for link, anchor in links}
            if path.parent != records:  # Those also name functions of other programs.
                named = set(re.findall(r"`(?:\w+\.)*(\w+)\(\)`", text))
                wrong += [f"{path.name}: {function}()" for function in named - functions]
        for target, anchor in targets:
            known = target.exists()
            if known and anchor and target.suffix == ".md":
                known = anchor in map(_anchor, re.findall(r"^#+ (.+)$", target.read_text(), re.M))
            if not known:
                wrong.append(f"{path.name}: {target.name} {anchor}")
    assert not wrong, "These point at nothing:\n" + "\n".join(sorted(wrong))


def test_games_doc_lists_all_systems_and_recomp_folders() -> None:
    doc = (ROOT / "docs/games.md").read_text()
    missing_folders = [
        f"roms/{system.folder}" for system in SYSTEMS if f"`roms/{system.folder}`" not in doc
    ]
    missing_bios = [
        f"{system.folder}: {Path(bios).name}"
        for system in SYSTEMS
        for bios in system.bios
        if Path(bios).name not in doc
    ]
    missing_recomps = sorted(
        {
            f"roms/{folder}"
            for recomp in recomps.RECOMPS
            for folder in recomp.original.folders
            if f"`roms/{folder}`" not in doc
        }
    )
    problems = [
        *(f"system folder {item}" for item in missing_folders),
        *(f"BIOS {item}" for item in missing_bios),
        *(f"recomp original folder {item}" for item in missing_recomps),
    ]
    assert not problems, (
        "docs/games.md is missing entries defined in systems.py or recomps.py "
        "(update docs/games.md so players know where files go): " + ", ".join(problems)
    )
