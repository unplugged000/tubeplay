"""The TV browser's lists and what each button does. Draws nothing itself."""

import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum, auto

from tubeplay.base.settings import FILTER_CHOICES, Filter, Scheme
from tubeplay.games.library import Game, Library, sort_key
from tubeplay.games.records import LISTS, Lists
from tubeplay.games.systems import BY_FOLDER, EMULATORS, System
from tubeplay.screens import icons
from tubeplay.screens.palettes import PALETTES


class Action(Enum):
    UP = auto()
    DOWN = auto()
    PAGE_UP = auto()
    PAGE_DOWN = auto()
    LETTER_UP = auto()
    LETTER_DOWN = auto()
    CONFIRM = auto()
    BACK = auto()
    FAVORITE = auto()
    REMOVE = auto()
    EMULATOR = auto()
    MENU = auto()


@dataclass(frozen=True)
class Row:
    """One line of a list: a label and what it opens."""

    label: str
    open: object
    folder: bool = False
    count: int | None = None
    header: bool = False


class Exit(Enum):
    EXIT = auto()


class Tool(Enum):
    """A screen of the TV browser that is not a list."""

    SIGNAL = auto()  # See tuner.py.


@dataclass(frozen=True)
class Menu:
    """A list of the TV browser's own: "settings", "audio", "colors" or "filters"."""

    name: str


@dataclass(frozen=True)
class Filters:
    """The list of the analog filters that a system can have."""

    system: System


@dataclass(frozen=True)
class FilterChoice:
    """A row that gives a system an analog filter."""

    system: System
    filter: Filter


@dataclass(frozen=True)
class SwitchEmulator:
    """The wish to run a system's games in its other emulator."""

    system: System


class Setting(Enum):
    """A row with a value that Left and Right change."""

    VOLUME = auto()
    SOUND = auto()  # On or off.


@dataclass(frozen=True)
class Change:
    """A setting and the way to change it: -1, 1, or 0 for the button that confirms."""

    setting: Setting
    step: int


@dataclass(frozen=True)
class GameList:
    """A list of games kept by tubeplay: "favorites" or "recents"."""

    name: str


@dataclass(frozen=True)
class Folder:
    system: System
    path: tuple[str, ...] = ()


@dataclass
class Page:
    """A list on the screen with its cursor."""

    title: str
    rows: list[Row]
    place: object = None
    cursor: int = 0
    top: int = 0
    # The last rows that stay on the screen, under the others, while those scroll.
    pinned: int = 0

    @property
    def position(self) -> tuple[int, int]:
        """Return (1-based index, total) among selectable rows."""
        total = sum(1 for row in self.rows if not row.header)
        here = sum(1 for row in self.rows[: self.cursor + 1] if not row.header)
        return here, total

    @property
    def scrolled(self) -> int:
        """Return how many rows scroll: all but the pinned ones."""
        return len(self.rows) - self.pinned


def _nearest(rows: list[Row], index: int, direction: int) -> int:
    """Return the nearest non-header index to `index`, trying `direction` first."""
    for step in (direction, -direction):
        at = index
        while 0 <= at < len(rows):
            if not rows[at].header:
                return at
            at += step
    return index


def plain(text: str) -> str:
    """Return text in the characters the TV font has."""
    spaced = text.replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    simple = "".join(
        c for c in unicodedata.normalize("NFKD", spaced) if not unicodedata.combining(c)
    )
    return "".join(c if " " <= c <= "~" else "?" for c in simple)


def _letter(label: str) -> str:
    first = plain(label)[:1].upper()
    return first if first.isalpha() else "#"


# Shown instead of the Audio list while the TV has no sound of its own.
NO_AUDIO = "The sound comes from the PC, not from the TV.\n\nSet its volume there."
# Shown after the first press of the button that removes a game from a list.
# A second press removes it. Anything else, and the game stays.
REMOVE_AGAIN = f"{icons.SELECT} again: remove from {{}}"
# The same for Exit, which switches the TV off.
EXIT_AGAIN = f"{icons.CONFIRM} again: exit tubeplay"


# On a setting, Left and Right change its value, and so does the button that confirms.
_CHANGES = {Action.PAGE_UP: -1, Action.PAGE_DOWN: 1, Action.CONFIRM: 0}


@dataclass
class Browser:
    """The TV browser's state. `visible` is the number of rows on the screen."""

    library: Library
    visible: int = 19
    message: str | None = None
    notice: str | None = None
    # The list and the game that the next press of the remove button takes out.
    removing: tuple[str, str] | None = None
    stack: list[Page] = field(default_factory=list)
    # What each setting stands at now. Empty while the TV has no sound of its own.
    values: Callable[[], Mapping[Setting, str]] = dict
    # The analog filter of each system that has one, by the system's folder.
    filters: Callable[[], Mapping[str, Filter]] = dict
    # The systems that have their second emulator now, by the system's folder.
    emulators: Callable[[], Mapping[str, str]] = dict
    # The color scheme that the player has chosen.
    scheme: Callable[[], Scheme] = lambda: Scheme.TUBEPLAY

    def __post_init__(self) -> None:
        self.stack = [self._home()]

    @property
    def page(self) -> Page:
        return self.stack[-1]

    @property
    def lists(self) -> Lists:
        return LISTS.now()

    def _change_lists(self, update: Callable[[Lists], Lists]) -> bool:
        """Change Favorites or Recents. Return whether that went well, or say why not."""
        try:
            LISTS.change(update)
        except OSError as error:
            self.message = f"The list could not be saved.\n\n{error}"
            return False
        return True

    @property
    def selected(self) -> Row | None:
        rows = self.page.rows
        return rows[self.page.cursor] if rows else None

    def _home(self) -> Page:
        rows = [Row("Favorites", GameList("favorites")), Row("Recents", GameList("recents"))]
        rows += [
            Row(system.name, Folder(system), count=len(self.library.games(system)))
            for system in self.library.systems()
        ]
        tools = [Row("Settings", Menu("settings")), Row("Exit", Exit.EXIT)]
        return Page("tubeplay", [*rows, *tools], pinned=len(tools))

    def _menu(self, place: Menu) -> Page:
        if place.name == "audio":
            rows = [Row("Volume", Setting.VOLUME), Row("Sound", Setting.SOUND)]
            return Page("Audio", rows, place)
        if place.name == "colors":
            rows = [Row(one.name, key) for key, one in PALETTES.items()]
            page = Page("Colors", rows, place)
            self._move(page, list(PALETTES).index(self.scheme()))
            return page
        # A picture in a higher resolution has no pixels to filter. See `picture_for`.
        filtered = [system for system in self.library.systems() if not system.native_width]
        if place.name == "filters":
            rows = [Row(system.name, Filters(system)) for system in filtered]
            return Page("Analog Filters", rows, place)
        rows = [Row("Signal Position", Tool.SIGNAL), Row("Audio", Menu("audio"))]
        rows += [Row("Colors", Menu("colors"))]
        rows += [Row("Analog Filters", Menu("filters"))] if filtered else []
        return Page("Settings", rows, place)

    def _filter_list(self, place: Filters) -> Page:
        """Return a system's filters, with the cursor on the one it has."""
        rows = [
            Row(name, FilterChoice(place.system, one)) for one, (name, _) in FILTER_CHOICES.items()
        ]
        page = Page(place.system.name, rows, place)
        self._move(page, list(FILTER_CHOICES).index(self._filter(place.system)))
        return page

    def _filter(self, system: System) -> Filter:
        return self.filters().get(system.folder, Filter.OFF)

    def shown_scheme(self) -> Scheme:
        """Return the color scheme to draw with: in their list, the one under the cursor.

        So the player sees each one at once, and leaving the list brings the chosen one back.
        """
        row = self.selected
        return row.open if row is not None and isinstance(row.open, Scheme) else self.scheme()

    def room(self, page: Page) -> int:
        """Return how many rows can scroll at once. A line sets the pinned ones apart."""
        return max(1, self.visible - page.pinned - 1) if page.pinned else self.visible

    def below(self) -> int:
        """Return how many rows of the list come after the last one on the screen."""
        page = self.page
        return max(0, page.scrolled - page.top - self.room(page))

    def marked(self, row: Row) -> bool:
        """Return whether a row gets the mark of a favorite. In Favorites none needs it."""
        if self.page.place == GameList("favorites") or not isinstance(row.open, Game):
            return False
        return row.open.key in self.lists.favorites

    def emulator(self) -> str | None:
        """Return the emulator of the list on the screen, if the player can choose it."""
        place = self.page.place
        if not isinstance(place, Folder) or place.system.folder not in EMULATORS:
            return None
        folder = place.system.folder
        return self.emulators().get(folder) or EMULATORS[folder][0]

    def value(self, row: Row) -> str:
        """Return what stands at the end of a row: its setting, or its filter."""
        match row.open:
            case Setting():
                return self.values().get(row.open, "")
            case Filters(system):
                return FILTER_CHOICES[self._filter(system)][0]
            case FilterChoice(system, one):
                return "Chosen" if one is self._filter(system) else ""
            case Scheme():
                return "Chosen" if row.open is self.scheme() else ""
        return ""

    def _list(self, place: GameList) -> Page:
        keys = self.lists.favorites if place.name == "favorites" else self.lists.recents
        games = [game for key in keys if (game := self.library.find(key))]
        if place.name == "favorites":
            if self.lists.group_favorites:
                rows = self._grouped_rows(games)
                page = Page("Favorites", rows, place)
                if rows:
                    self._move(page, _nearest(rows, 0, 1))
                return page
            games.sort(key=lambda game: sort_key(game.title))
        return Page(place.name.capitalize(), [Row(game.title, game) for game in games], place)

    def _grouped_rows(self, games: list[Game]) -> list[Row]:
        by_system: dict[str, list[Game]] = {}
        for game in games:
            by_system.setdefault(game.system.folder, []).append(game)
        rows: list[Row] = []
        for folder, system in BY_FOLDER.items():
            group = by_system.get(folder)
            if not group:
                continue
            group.sort(key=lambda game: sort_key(game.title))
            rows.append(Row(system.name, None, count=len(group), header=True))
            rows += [Row(game.title, game) for game in group]
        return rows

    def _folder(self, place: Folder) -> Page:
        depth = len(place.path)
        inside = [g for g in self.library.games(place.system) if g.folder[:depth] == place.path]
        folders = sorted({g.folder[depth] for g in inside if len(g.folder) > depth}, key=sort_key)
        rows = [
            Row(
                name,
                Folder(place.system, (*place.path, name)),
                folder=True,
                count=sum(1 for g in inside if len(g.folder) > depth and g.folder[depth] == name),
            )
            for name in folders
        ]
        rows += [Row(game.title, game) for game in inside if len(game.folder) == depth]
        return Page(place.path[-1] if place.path else place.system.name, rows, place)

    def _open(self, target: object) -> None:
        page = self._list(target) if isinstance(target, GameList) else None
        if isinstance(target, Folder):
            page = self._folder(target)
        if isinstance(target, Filters):
            page = self._filter_list(target)
        if isinstance(target, Menu):
            if target.name == "audio" and not self.values():
                self.message = NO_AUDIO
                return
            page = self._menu(target)
        if page is None:
            return
        if not page.rows:
            hint = f"{icons.FAVORITE} on a game adds it." if page.title == "Favorites" else ""
            self.message = f"{page.title} is empty.\n\n{hint}".rstrip()
            return
        self.stack.append(page)

    def refresh(self) -> None:
        """Rebuild open lists after changes, keeping each page's cursor on the same row."""

        def row_key(row: Row) -> object:
            return row.open.key if isinstance(row.open, Game) else row.open

        for depth, page in enumerate(list(self.stack)):
            wanted = row_key(page.rows[page.cursor]) if page.rows else None
            if page.place is None:
                rows = self._home().rows
            elif isinstance(page.place, Folder):
                rows = self._folder(page.place).rows
            elif isinstance(page.place, GameList):
                rows = self._list(page.place).rows
            elif isinstance(page.place, Menu):
                rows = self._menu(page.place).rows
            else:
                continue
            if page.place is not None and not rows:
                del self.stack[depth:]
                break
            page.rows = rows
            if rows:
                found = next(
                    (i for i, r in enumerate(rows) if not r.header and row_key(r) == wanted), None
                )
                fallback = _nearest(rows, min(page.cursor, len(rows) - 1), 1)
                self._move(page, found if found is not None else fallback)

    def _move(self, page: Page, cursor: int) -> None:
        page.cursor, room = cursor, self.room(page)
        if cursor < page.scrolled:
            above = cursor - 1 if cursor > 0 and page.rows[cursor - 1].header else cursor
            page.top = min(page.top, above)
            page.top = max(page.top, cursor - room + 1)
        page.top = max(0, min(page.top, page.scrolled - room))

    def _turn(self, page: Page, step: int) -> None:
        """Move by a page. It stops at the end of the rows that scroll, before the pinned ones."""
        last = page.scrolled - 1
        target = page.cursor + step * self.room(page)
        if page.cursor > last:
            target = last if step < 0 else len(page.rows) - 1
        elif page.cursor < last:
            target = min(target, last)
        self._move(page, _nearest(page.rows, max(0, min(target, len(page.rows) - 1)), step))

    def _step(self, page: Page, step: int) -> None:
        count = len(page.rows)
        target = (page.cursor + step) % count
        while page.rows[target].header:
            target = (target + step) % count
        self._move(page, target)

    def _jump(self, page: Page, step: int) -> None:
        """Move to the first entry of the next or previous letter, or system when grouped."""
        if any(row.header for row in page.rows):
            self._jump_group(page, step)
            return
        letters = [_letter(row.label) for row in page.rows]
        here = letters[page.cursor]
        if step > 0:
            after = range(page.cursor + 1, len(letters))
            target = next((i for i in after if letters[i] != here), len(letters) - 1)
        else:
            before = range(page.cursor - 1, -1, -1)
            last = next((i for i in before if letters[i] != here), 0)
            target = last
            while target > 0 and letters[target - 1] == letters[last]:
                target -= 1
        self._move(page, target)

    def _jump_group(self, page: Page, step: int) -> None:
        """Move to the first game of the next or previous system group."""
        starts = [i + 1 for i, row in enumerate(page.rows) if row.header]
        if step > 0:
            target = next((i for i in starts if i > page.cursor), len(page.rows) - 1)
        else:
            current = max((i for i in starts if i <= page.cursor), default=starts[0])
            target = max((i for i in starts if i < current), default=starts[0])
        self._move(page, target)

    def act(
        self, action: Action
    ) -> Game | Exit | Tool | Change | FilterChoice | Scheme | SwitchEmulator | None:
        """Carry out an action.

        Return a game to play, a screen to open, a setting to change, a filter to
        use, a color scheme to keep, a system that gets its other emulator, or, at
        the second press in a row, `Exit.EXIT`.
        """
        # The question stands only as long as the player can read it.
        asked = self.removing if self.notice == self._question() else None
        leaving = self.notice == EXIT_AGAIN
        self.notice = self.removing = None
        if self.message is not None:
            if action in (Action.CONFIRM, Action.BACK):
                self.message = None
            return None
        page = self.page
        target = page.rows[page.cursor].open
        if isinstance(target, Setting) and action in _CHANGES:
            return Change(target, _CHANGES[action])
        match action:
            case Action.UP:
                self._step(page, -1)
            case Action.DOWN:
                self._step(page, 1)
            case Action.PAGE_UP:
                self._turn(page, -1)
            case Action.PAGE_DOWN:
                self._turn(page, 1)
            case Action.LETTER_UP:
                self._jump(page, -1)
            case Action.LETTER_DOWN:
                self._jump(page, 1)
            case Action.BACK:
                if len(self.stack) > 1:
                    self.stack.pop()
            case Action.CONFIRM:
                if target is Exit.EXIT and not leaving:
                    self.notice = EXIT_AGAIN
                    return None
                if isinstance(target, Game | Exit | Tool | FilterChoice | Scheme):
                    return target
                self._open(target)
            case Action.FAVORITE:
                self._favorite(target)
            case Action.REMOVE:
                self._remove(page, asked)
            case Action.EMULATOR:
                if self.emulator() is not None and isinstance(page.place, Folder):
                    return SwitchEmulator(page.place.system)
        return None

    def _favorite(self, target: object) -> None:
        lists = self.lists
        if self.page.place == GameList("favorites"):
            grouped = not lists.group_favorites
            if self._change_lists(lambda now: replace(now, group_favorites=grouped)):
                self.notice = "Grouped by system" if grouped else "Sorted by name"
                self.refresh()
        elif isinstance(target, Game):
            if target.key in lists.favorites:
                self.notice = "Already in Favorites"
            elif self._change_lists(lambda now: now.with_favorite(target.key)):
                self.notice = "Added to Favorites"

    def _question(self) -> str | None:
        if self.removing is None:
            return None
        return REMOVE_AGAIN.format(self.removing[0].capitalize())

    def removable(self) -> str | None:
        """Return the list that the remove button takes the selected game out of."""
        row = self.selected
        if row is None or not isinstance(row.open, Game):
            return None
        place = self.page.place
        name = place.name if isinstance(place, GameList) else "favorites"
        if name == "favorites" and row.open.key not in self.lists.favorites:
            return None
        return name

    def _remove(self, page: Page, asked: tuple[str, str] | None) -> None:
        """Take the selected game out of its list, at the second press in a row."""
        target = page.rows[page.cursor].open
        name = self.removable()
        if name is None or not isinstance(target, Game):
            return
        if asked != (name, target.key):
            self.removing = (name, target.key)
            self.notice = self._question()
            return
        if self._change_lists(lambda now: now.without(name, target.key)):
            self.notice = f"Removed from {name.capitalize()}"
        self.refresh()

    def played(self, game: Game) -> None:
        self._change_lists(lambda now: now.played(game.key))
        self.refresh()
