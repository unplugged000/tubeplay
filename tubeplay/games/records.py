"""What tubeplay remembers: Favorites, Recents, and the timing of games."""

from dataclasses import asdict, dataclass, replace
from typing import Any

from tubeplay.base import paths
from tubeplay.base.store import Store
from tubeplay.base.timing import GameTiming

MAX_RECENTS = 50


@dataclass(frozen=True)
class Lists:
    """Favorites and Recents, as game keys."""

    favorites: tuple[str, ...] = ()
    recents: tuple[str, ...] = ()
    group_favorites: bool = False

    def without(self, name: str, key: str) -> Lists:
        """Return the lists with a game taken out of one of them."""
        kept: Any = {name: tuple(one for one in getattr(self, name) if one != key)}
        return replace(self, **kept)

    def with_favorite(self, key: str) -> Lists:
        others = self.without("favorites", key)
        return replace(others, favorites=(*others.favorites, key))

    def played(self, key: str) -> Lists:
        others = self.without("recents", key)
        return replace(others, recents=(key, *others.recents)[:MAX_RECENTS])


def _lists(data: dict[str, Any]) -> Lists:
    def names(key: str) -> tuple[str, ...]:
        value = data.get(key)
        return tuple(map(str, value)) if isinstance(value, list) else ()

    return Lists(names("favorites"), names("recents"), data.get("group_favorites") is True)


def _timings(data: dict[str, Any]) -> dict[str, GameTiming]:
    result = {}
    for key, value in data.items():
        if isinstance(value, list) and len(value) == 2:
            refresh, lines = value
            if isinstance(refresh, int | float) and isinstance(lines, int) and 40 < refresh < 80:
                result[key] = GameTiming(float(refresh), lines)
    return result


LISTS = Store(lambda: paths.LISTS, _lists, asdict)
# The timing that each game's core reported when it last ran.
TIMINGS = Store(
    lambda: paths.TIMINGS,
    _timings,
    lambda timings: {key: [one.refresh, one.lines] for key, one in timings.items()},
)
