"""Architectural boundaries enforced by AST. docs/development.md explains the parts."""

import ast
from pathlib import Path

PACKAGE = Path(__file__).parent.parent / "tubeplay"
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
