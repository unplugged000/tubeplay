"""settings.json has two writers. Try every order of their changes and messages.

The PC app and the session each have a copy of the settings, and hear of the other's
changes a moment later. All of this runs the real code, except for the pipes between the
two programs and the disk. To read the file, change it and replace it counts as one step:
it takes less than a millisecond, and has no lock.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("gi")

from tubeplay.base import settings
from tubeplay.base.settings import Filter, Settings
from tubeplay.games.systems import BY_FOLDER
from tubeplay.play.session import Session
from tubeplay.screens import setup, tv
from tubeplay.screens.browser import Change, FilterChoice, Setting

CHANGES = 3
ON_APP, ON_TV = "sega_smd", "nintendo_snes"  # Each program changes one system's filter.


@dataclass
class Programs:
    """The file, the two programs that write it, and their messages on the way."""

    file: Settings = field(default_factory=Settings)
    to_session: list[str] = field(default_factory=list)
    to_app: list[str] = field(default_factory=list)
    # What the players chose last. Noted when they choose it, whatever the programs do.
    wanted: dict[str, object] = field(default_factory=dict)
    changes: int = 0

    def __post_init__(self) -> None:
        def nothing(*_: object) -> None: ...

        self.app: Any = SimpleNamespace(
            settings=self.file,
            saved=self.file,
            session=SimpleNamespace(send=self.to_session.append),
            volume=SimpleNamespace(set_value=nothing),
            rumble=SimpleNamespace(set_value=nothing),
            _sync_stall_watch=nothing,
            _show_signal=nothing,
            _show_filter=nothing,
            _show_scaler=nothing,
        )
        self.session = Session.__new__(Session)
        vars(self.session).update(
            settings=self.file,
            saved=self.file,
            audio=SimpleNamespace(sink="tv", set_volume=nothing),
            muted=False,
            library=SimpleNamespace(reload=nothing, stamp=nothing),
        )
        self.tv = tv.TvApp.__new__(tv.TvApp)
        vars(self.tv).update(
            session=self.session,
            commands=SimpleNamespace(read=lambda: [self.to_session.pop(0)]),
            browser=SimpleNamespace(refresh=nothing),
            saver=SimpleNamespace(minutes=0),
            inputs=SimpleNamespace(client=SimpleNamespace(reload=nothing, rumble=nothing)),
            tuner=None,
            still=False,
        )

    # --- In the PC app ---

    def app_volume(self) -> None:
        # No multiple of the TV's steps, so that nobody chooses the same by chance.
        self.wanted["volume"] = volume = self.app.settings.volume + 7
        setup.Window._update(self.app, replace(self.app.settings, volume=volume))

    def app_filter(self) -> None:
        filters = dict(self.app.settings.filters)
        if filters.pop(ON_APP, None) is None:
            filters[ON_APP] = Filter.GENESIS_COMPOSITE
        self.wanted[ON_APP] = filters.get(ON_APP)
        setup.Window._update(self.app, replace(self.app.settings, filters=filters))

    def app_signal_width(self) -> None:
        self.wanted["width"] = width = self.app.settings.signal.width - 1
        signal = replace(self.app.settings.signal, width=width)
        setup.Window._update(self.app, replace(self.app.settings, signal=signal))

    # --- On the TV ---

    def tv_volume(self) -> None:
        self.wanted["volume"] = self.session.settings.volume + 5
        self.tv._change(Change(Setting.VOLUME, 1))

    def tv_filter(self) -> None:
        on = ON_TV in self.session.settings.filters
        self.wanted[ON_TV] = None if on else Filter.SNES_COMPOSITE
        chosen = Filter.OFF if on else Filter.SNES_COMPOSITE
        self.tv._choose_filter(FilterChoice(BY_FOLDER[ON_TV], chosen))

    def tv_signal_place(self) -> None:
        place = self.session.settings.signal
        self.wanted["y"] = place.y - 1
        self.session.choose(signal=replace(place, y=place.y - 1))
        self.tv._keep_signal()

    # --- On the way ---

    def app_hears(self) -> None:
        self.to_app.pop(0)
        setup.Window._adopt(self.app)

    def possible(self) -> Iterator[tuple[str, Callable[[], object]]]:
        if self.changes < CHANGES:
            yield "the PC app changes the volume", self.app_volume
            yield "the PC app switches a filter", self.app_filter
            yield "the PC app changes the signal's width", self.app_signal_width
            yield "the TV changes the volume", self.tv_volume
            yield "the TV switches another system's filter", self.tv_filter
            yield "the TV moves the signal", self.tv_signal_place
        if self.to_session:
            yield "the session hears of a change", self.tv._commands
        if self.to_app:
            yield "the PC app hears of a change", self.app_hears

    def take(self, step: int) -> str:
        name, happen = list(self.possible())[step]
        self.changes += "hears" not in name
        happen()
        return name

    def in_file(self) -> dict[str, object]:
        chosen = self.file
        everything = {
            "volume": chosen.volume,
            "width": chosen.signal.width,
            "y": chosen.signal.y,
            ON_APP: chosen.filters.get(ON_APP),
            ON_TV: chosen.filters.get(ON_TV),
        }
        return {name: everything[name] for name in self.wanted}

    def situation(self) -> str:
        app, session = self.app, self.session
        copies = self.file, app.settings, app.saved, session.settings, session.saved
        waiting = len(self.to_session), len(self.to_app), self.changes
        return repr((copies, waiting, sorted(self.wanted.items())))


def test_no_order_of_changes_loses_one(monkeypatch: pytest.MonkeyPatch) -> None:
    now = Programs()
    monkeypatch.setattr(settings, "load", lambda: now.file)
    monkeypatch.setattr(settings, "save", lambda chosen: setattr(now, "file", chosen))
    monkeypatch.setattr(tv, "report_settings", lambda: now.to_app.append("settings"))
    seen: set[str] = set()
    settled = 0
    todo: list[list[int]] = [[]]
    while todo:
        order = todo.pop(0)  # The shortest first: they are the easiest to read.
        now = Programs()
        story = "\n".join([now.take(step) for step in order])
        if now.situation() in seen:
            continue
        seen.add(now.situation())
        todo += [[*order, step] for step, _ in enumerate(now.possible())]
        assert now.in_file() == now.wanted, f"The file has lost a change:\n{story}"
        if now.to_session or now.to_app:
            continue
        settled += 1
        assert now.app.settings == now.file, f"The PC app shows something else:\n{story}"
        assert now.session.settings == now.file, f"The TV does something else:\n{story}"
    assert settled > 100  # Otherwise the changes above no longer reach the programs.
