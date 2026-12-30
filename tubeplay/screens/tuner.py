"""Placing the signal from the TV, with the gamepad. Draws nothing itself.

A new signal position needs new CRT modes, and the TV goes dark while they
load. So the player first moves a preview of the test pattern, then tries the
position, and has to confirm what they see. Without an answer the old position
comes back: the player may be looking at a picture that the TV does not show.
Only a confirmed position is saved.
"""

from dataclasses import dataclass, replace
from enum import Enum, auto

from tubeplay.base.settings import SIGNAL_WIDTH, SIGNAL_X, SIGNAL_Y, SIGNAL_Y_50
from tubeplay.base.timing import TvSignal
from tubeplay.screens.browser import Action

KEEP_SECONDS = 15.0
X_STEP = 3  # Thousandths of the width: the smallest move that shows.


class Request(Enum):
    """What the TV browser has to do after a button."""

    APPLY = auto()  # Send the signal from `Tuner.applied`, without saving it.
    KEEP = auto()  # Save it.
    KIND = auto()  # Place the signal of the other kind of mode.
    LEAVE = auto()


@dataclass
class Tuner:
    """One kind of mode's signal, where it is and where the player wants it."""

    applied: TvSignal
    slow: bool = False  # For 50 Hz modes.
    wanted: TvSignal | None = None
    # Where the signal was, while the player decides whether to keep a new one.
    previous: TvSignal | None = None
    deadline: float | None = None

    def __post_init__(self) -> None:
        self.wanted = self.wanted or self.applied

    @property
    def chosen(self) -> TvSignal:
        return self.wanted or self.applied

    @property
    def deciding(self) -> bool:
        return self.previous is not None

    def act(self, action: Action) -> Request | None:
        if self.deciding:
            if action is Action.CONFIRM:
                self.previous = self.deadline = None
                return Request.KEEP
            return self.undo() if action is Action.BACK else None
        match action:
            case Action.UP:
                self._move(y=-1)
            case Action.DOWN:
                self._move(y=1)
            case Action.PAGE_UP:
                self._move(x=-X_STEP)
            case Action.PAGE_DOWN:
                self._move(x=X_STEP)
            case Action.LETTER_UP:
                self._move(width=-1)
            case Action.LETTER_DOWN:
                self._move(width=1)
            case Action.FAVORITE:
                return Request.KIND
            case Action.BACK:
                return Request.LEAVE
            case Action.CONFIRM if self.chosen != self.applied:
                self.previous, self.applied = self.applied, self.chosen
                return Request.APPLY
        return None

    def _move(self, x: int = 0, y: int = 0, width: int = 0) -> None:
        now = self.chosen
        low, high = SIGNAL_Y_50 if self.slow else SIGNAL_Y
        self.wanted = replace(
            now,
            x=min(max(now.x + x, SIGNAL_X[0]), SIGNAL_X[1]),
            y=min(max(now.y + y, low), high),
            width=min(max(now.width + width, SIGNAL_WIDTH[0]), SIGNAL_WIDTH[1]),
        )

    def undo(self) -> Request:
        """Go back to where the signal was. The preview stays where the player had it."""
        assert self.previous is not None  # noqa: S101
        self.wanted, self.applied = self.applied, self.previous
        self.previous = self.deadline = None
        return Request.APPLY

    def shown(self, now: float) -> None:
        """Note that the TV shows the new signal. From now on the player can answer."""
        if self.deciding and self.deadline is None:
            self.deadline = now + KEEP_SECONDS

    def seconds_left(self, now: float) -> int | None:
        return None if self.deadline is None else max(0, round(self.deadline - now))

    def expired(self, now: float) -> bool:
        return self.deadline is not None and now >= self.deadline

    def preview(self) -> tuple[float, float, float]:
        """Return where the chosen signal would put the picture that is on the TV now.

        As thousandths of the width to the right, lines down, and its new width
        as a share of the present one. A narrower signal moves less far for the
        same number, because the position counts its dots.
        """
        chosen = self.chosen
        share = chosen.width / self.applied.width
        return chosen.x * share - self.applied.x, chosen.y - self.applied.y, share
