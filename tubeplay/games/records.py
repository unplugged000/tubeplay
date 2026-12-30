"""What tubeplay remembers: Favorites, Recents, and the timing of games."""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tubeplay.base import paths
from tubeplay.base.timing import GameTiming

MAX_RECENTS = 50


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@dataclass
class Lists:
    """Favorites and Recents, as game keys."""

    favorites: list[str] = field(default_factory=list)
    recents: list[str] = field(default_factory=list)
    group_favorites: bool = False

    @classmethod
    def load(cls, path: Path | None = None) -> Lists:
        data = _read(path or paths.LISTS)

        def names(key: str) -> list[str]:
            value = data.get(key)
            return [str(item) for item in value] if isinstance(value, list) else []

        return cls(
            names("favorites"),
            names("recents"),
            data.get("group_favorites") is True,
        )

    def save(self, path: Path | None = None) -> None:
        data = {
            "favorites": self.favorites,
            "recents": self.recents,
            "group_favorites": self.group_favorites,
        }
        paths.write_atomic(path or paths.LISTS, json.dumps(data, indent=2) + "\n")

    def add_favorite(self, key: str) -> bool:
        """Add a game. Return False when it was there already."""
        if key in self.favorites:
            return False
        self.favorites.append(key)
        return True

    def remove(self, name: str, key: str) -> None:
        items = self.favorites if name == "favorites" else self.recents
        if key in items:
            items.remove(key)

    def played(self, key: str) -> None:
        self.recents = [key, *(item for item in self.recents if item != key)][:MAX_RECENTS]


def load_timings(path: Path | None = None) -> dict[str, GameTiming]:
    """Return the timing each game's core reported when it last ran."""
    result = {}
    for key, value in _read(path or paths.TIMINGS).items():
        if isinstance(value, list) and len(value) == 2:
            refresh, lines = value
            if isinstance(refresh, int | float) and isinstance(lines, int) and 40 < refresh < 80:
                result[key] = GameTiming(float(refresh), lines)
    return result


def save_timings(timings: dict[str, GameTiming], path: Path | None = None) -> None:
    data = {key: [timing.refresh, timing.lines] for key, timing in timings.items()}
    paths.write_atomic(path or paths.TIMINGS, json.dumps(data, indent=2) + "\n")
