"""Which part of tubeplay may import which. docs/development.md explains the parts."""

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


def imported_parts(path: Path) -> set[str]:
    """Return the parts that a file imports from, also inside its functions."""
    names = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):  # Ruff refuses relative ones.
            names += [f"{node.module}.{alias.name}" for alias in node.names]
        elif isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
    return {name.split(".")[1] for name in names if name.startswith("tubeplay.")}


def test_every_part_imports_only_from_below() -> None:
    assert {path.parent.name for path in PACKAGE.glob("*/__init__.py")} == set(MAY_IMPORT)
    wrong = [
        f"{path.relative_to(PACKAGE)} imports {part}"
        for part, allowed in MAY_IMPORT.items()
        for path in (PACKAGE / part).rglob("*.py")
        for part in sorted(imported_parts(path) - allowed)
    ]
    assert not wrong
