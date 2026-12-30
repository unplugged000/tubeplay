"""Build tubeplay/data/arcade.tsv.gz: real names, timing and orientation.

    python3 tools/build_arcade_db.py mame0285.xml

Refresh rate, line count, orientation and titles come from MAME's list
(`mame -listxml`), covering every runnable arcade machine (excluding BIOSes,
devices, mechanical games and software-list machines).
"""

import gzip
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

OUTPUT = Path(__file__).parent.parent / "tubeplay" / "data" / "arcade.tsv.gz"
Machine = tuple[str, float, int, bool]


def _normalize_refresh(refresh: float) -> float:
    return refresh * 2 if refresh < 40 else refresh


def mame_machines(path: Path) -> dict[str, Machine]:
    """Return runnable arcade machines from `mame -listxml`."""
    arcade: dict[str, Machine] = {}
    context = ET.iterparse(path, events=("start", "end"))  # noqa: S314
    _, root = next(context)
    for event, node in context:
        if event != "end" or node.tag != "machine":
            continue
        display = node.find("display")
        if display is not None and display.get("height") and display.get("refresh"):
            name = node.attrib["name"]
            refresh = _normalize_refresh(float(display.attrib["refresh"]))
            lines = int(display.attrib["height"])
            vertical = display.get("rotate") in ("90", "270")
            if (
                node.get("isbios") != "yes"
                and node.get("isdevice") != "yes"
                and node.get("ismechanical") != "yes"
                and node.get("runnable") != "no"
                and node.find("softwarelist") is None
                and display.get("type") in ("raster", "vector")
                and 40 < refresh < 100
                and lines >= 100
            ):
                title = " ".join((node.findtext("description") or name).split())
                arcade[name] = (title, refresh, lines, vertical)
        root.clear()
    return arcade


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 tools/build_arcade_db.py MAME_LISTXML")
    arcade = mame_machines(Path(sys.argv[1]))
    rows = [
        f"{name}\t{title}\t{refresh:.6f}\t{lines}\t{int(vertical)}\n"
        for name, (title, refresh, lines, vertical) in sorted(arcade.items())
    ]
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_bytes(gzip.compress("".join(rows).encode(), mtime=0))
    print(f"{len(rows)} games, {OUTPUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
