"""The TV browser's lists: what is in each, and what the buttons do there."""

import textwrap
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any, Protocol

from tubeplay.base import settings
from tubeplay.base.settings import CORE_FILTER_ON, FILTER_CHOICES, Filter, Scheme, Settings
from tubeplay.games.core_options import saved_cable_filter_on
from tubeplay.games.library import Game, Library, sort_key
from tubeplay.games.records import LISTS
from tubeplay.games.systems import BY_FOLDER, EMULATORS, RECOMPS, System
from tubeplay.screens import icons
from tubeplay.screens.draw import NARROW, TEXT_WIDTH, VISIBLE
from tubeplay.screens.pages import Page, Pages, Row
from tubeplay.screens.palettes import PALETTES

# Shown instead of the Audio list while the TV has no sound of its own.
NO_AUDIO = "The sound comes from the PC, not from the TV.\n\nSet its volume there."


class App(Protocol):
    """What the lists ask the rest of the TV browser to do."""

    def keep(self, update: Callable[[Settings], Settings] | None = None, **values: Any) -> None: ...
    def play(self, game: Game) -> None: ...
    def open_tuner(self) -> None: ...
    def exit(self) -> None: ...
    def turn_volume(self, step: int) -> None: ...
    def mute(self, _step: int) -> None: ...
    def sound(self) -> tuple[str, str] | None: ...


def _filter(system: System) -> Filter:
    return settings.load().filters.get(system.folder, Filter.OFF)


class Browser:
    def __init__(self, library: Library, app: App) -> None:
        self.library, self.app = library, app
        # The last list of games, and what it was made from. It can have thousands of rows.
        self._made: tuple[object, Page] | None = None
        self.pages = Pages(self.build, "home")

    def build(self, place: object) -> Page:
        """Make a list from what is true now."""
        match place:
            case "home":
                return self._home()
            case "favorites" | "recents" | ("system", *_):
                now = place, self.library.reloads, LISTS.now(), settings.load()
                if self._made is None or self._made[0] != now:
                    self._made = now, self._of_games(place)
                return self._made[1]
            case ("filters", str(folder)):
                return self._choose_filter(BY_FOLDER[folder])
            case "colors":
                return self._colors()
        rows: list[Row] = []
        # A picture in a higher resolution has no pixels to filter. See `picture_for`.
        filtered = [system for system in self.library.systems() if not system.native_width]
        if place == "settings":
            rows = [
                Row("Signal Position", act=self.app.open_tuner),
                Row("Audio", open="audio"),
                Row("Colors", open="colors"),
                *([Row("Analog Filters", open="filters")] if filtered else []),
            ]
            return self._page("Settings", rows)
        if place == "filters":
            for system in filtered:
                name = FILTER_CHOICES[_filter(system)][0]
                about = CORE_FILTER_ON if saved_cable_filter_on(system) else ""
                rows.append(
                    Row(system.name, open=("filters", system.folder), value=name, info=about)
                )
            return self._page("Analog Filters", rows)
        if sound := self.app.sound():
            volume, on = sound
            rows = [
                Row("Volume", step=self.app.turn_volume, value=volume),
                Row("Sound", step=self.app.mute, value=on),
            ]
        return self._page("Audio", rows, empty=NO_AUDIO)

    def _of_games(self, place: object) -> Page:
        if isinstance(place, tuple):
            _, folder, *path = place
            return self._folder(BY_FOLDER[folder], tuple(path))
        return self._games(str(place))

    def _page(self, title: str, rows: list[Row], **more: object) -> Page:
        values: dict[str, object] = {"room": VISIBLE, "letters": True, **more}
        return Page(title, rows, **values)  # type: ignore[arg-type]

    def _home(self) -> Page:
        rows = [Row("Favorites", open="favorites"), Row("Recents", open="recents")]
        rows += [
            Row(one.name, open=("system", one.folder), count=len(self.library.games(one)))
            for one in self.library.systems()
        ]
        tools = [
            Row("Settings", open="settings"),
            Row("Exit", act=self.app.exit, sure="exit tubeplay"),
        ]
        # A line sets the pinned rows apart.
        room = VISIBLE - len(tools) - 1
        return self._page("tubeplay", [*rows, *tools], pinned=len(tools), room=room)

    def _game(self, game: Game, name: str) -> Row:
        """Return a game's row. `name` is the list that the remove button takes it out of."""
        lists = LISTS.now()
        listed = name != "favorites" or game.key in lists.favorites

        def remove() -> str:
            LISTS.change(lambda now: now.without(name, game.key))
            return f"Removed from {name.capitalize()}"

        def star() -> str:
            if game.key in lists.favorites:
                return "Already in Favorites"
            LISTS.change(lambda now: now.with_favorite(game.key))
            return "Added to Favorites"

        return Row(
            game.title,
            key=game.key,
            act=partial(self.app.play, game),
            remove=remove if listed else None,
            sure_remove=f"remove from {name.capitalize()}",
            star=star,
            heart=game.key in lists.favorites,
            game=game,
        )

    def _games(self, name: str) -> Page:
        lists = LISTS.now()
        games = [game for key in getattr(lists, name) if (game := self.library.find(key))]
        rows, star, grouped = [], None, lists.group_favorites
        if name == "favorites":
            order = list(BY_FOLDER)
            games.sort(key=lambda g: (grouped and order.index(g.system.folder), sort_key(g.title)))
            star = self._group
        for at, game in enumerate(games):
            if name == "favorites" and grouped and (not at or games[at - 1].system != game.system):
                count = sum(one.system == game.system for one in games)
                system = game.system
                rows.append(Row(system.name, key=system.folder, header=True, count=count))
            rows.append(self._game(game, name))
        if name == "favorites":  # There, none needs the mark.
            rows = [replace(row, heart=False) for row in rows]
        other = "Favorite" if name == "recents" else "By name" if grouped else "By system"
        return self._page(
            name.capitalize(),
            rows,
            star=star,
            empty=f"{name.capitalize()} is empty."
            + (f"\n\n{icons.FAVORITE} on a game adds it." if star else ""),
            tips=f"{icons.SELECT} Remove   {icons.FAVORITE} {other}",
        )

    def _group(self) -> str:
        grouped = not LISTS.now().group_favorites
        LISTS.change(lambda now: replace(now, group_favorites=grouped))
        return "Grouped by system" if grouped else "Sorted by name"

    def _folder(self, system: System, path: tuple[str, ...]) -> Page:
        depth = len(path)
        inside = [game for game in self.library.games(system) if game.folder[:depth] == path]
        counts: dict[str, int] = {}
        for game in inside:
            if len(game.folder) > depth:
                counts[game.folder[depth]] = counts.get(game.folder[depth], 0) + 1
        rows = [
            Row(name, open=("system", system.folder, *path, name), folder=True, count=counts[name])
            for name in sorted(counts, key=sort_key)
        ]
        rows += [self._game(game, "favorites") for game in inside if len(game.folder) == depth]
        emulator, switch = "", None
        if system.folder in EMULATORS:
            first, second = EMULATORS[system.folder]
            emulator = settings.load().emulators.get(system.folder) or first

            def switch() -> str:
                self.app.keep(lambda now: now.with_emulator(system.folder, second.emulator))
                now = settings.load().emulators.get(system.folder) or first
                return f"Emulator: {now}"

        title = path[-1] if path else system.name
        return self._page(title, rows, right=emulator, switch=switch)

    def _choose_filter(self, system: System) -> Page:
        chosen, core = _filter(system), saved_cable_filter_on(system)

        def row(one: Filter, name: str, about: str) -> Row:
            return Row(
                name,
                act=partial(self.app.keep, lambda now: now.with_filter(system.folder, one)),
                value="Chosen" if one is chosen else "",
                info=CORE_FILTER_ON if core else about,
            )

        rows = [row(one, *words) for one, words in FILTER_CHOICES.items()]
        return self._page(system.name, rows, start=list(FILTER_CHOICES).index(chosen))

    def _colors(self) -> Page:
        chosen = settings.load().scheme

        def row(key: Scheme, name: str) -> Row:
            act = partial(self.app.keep, scheme=key)
            return Row(name, act=act, value="Chosen" if key is chosen else "", swatch=key)

        rows = [row(key, one.name) for key, one in PALETTES.items()]
        return self._page("Colors", rows, start=list(PALETTES).index(chosen))

    # --- The two lines under the list ---

    def words(self) -> tuple[str, str]:
        """Return what the lines under the list say while there is nothing to tell.

        Favorites and Recents mix the systems, so the first line names that of the game
        under the cursor. The list of one system has its name as the title. If it
        is longer than the screen, the line names the buttons that go through it
        faster. The first list says how many systems are out of sight.

        The second has the buttons that are worth knowing. Confirm and Back are found by
        trying. These are not: the button that adds a favorite, the one that removes a game
        from a list, the one that groups Favorites by system, and the one that switches the
        emulator. The arrows around a setting's value say how to change it.
        """
        page, level = self.pages.now()
        row = page.rows[level.cursor] if page.rows else None
        switch = f"{icons.EMULATOR} Emulator" if page.switch is not None else ""
        about = [*textwrap.wrap(row.info if row else "", TEXT_WIDTH // NARROW), "", ""]
        if row is None or self.pages.message is not None:
            return "", switch
        if row.swatch is not None:
            keep = f"{icons.CONFIRM} Keep   {icons.BACK} Leave it as it was"
            return "", "" if row.value else keep
        game = row.game
        if level.place in ("favorites", "recents"):
            if game is None:
                return "", page.tips
            group = f" - {game.folder[0]}" if game.system is RECOMPS and game.folder else ""
            return f"{game.system.name}{group}", page.tips
        status = about[0]
        if isinstance(level.place, tuple) and level.place[0] == "system":
            long = len(page.rows) > VISIBLE
            faster = f"{icons.L} {icons.R} Next letter   {icons.SIDES} Page"
            status = faster if long else ""
        below = max(0, page.scrolled - level.top - page.room)
        if level.place == "home" and below:
            status = f"{below} more system{'s' if below > 1 else ''} below"
        if game is None:
            return status, switch or about[1]
        star = f"{icons.SELECT} Unfavorite" if row.remove else f"{icons.FAVORITE} Favorite"
        return status, f"{star}   {switch}".rstrip()
