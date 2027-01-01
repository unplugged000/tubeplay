"""The screen saver: a picture that stands still goes dark, to spare the TV's tube.

A CRT ages where it is lit. The TV browser, the in-game menu and the test pattern
show the same picture for as long as nobody presses anything. After some minutes
tubeplay shows black instead, with one dim word that moves now and then. The word
tells that the TV output is still on. The first press only brings the picture
back. A game that runs is left alone.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from tubeplay.screens.draw import Scene

WORD = "tubeplay"
COLOUR = (72, 76, 104)
# How long the word stays in one place.
HOP_SECONDS = 15.0
# Where the word's top left corner may be in the 320x240 picture. The edges stay
# free, because many TVs hide them.
_LEFT, _TOP = 24, 24
_ACROSS, _DOWN = 320 - 2 * _LEFT - 8 * len(WORD), 240 - 2 * _TOP - 8


@dataclass
class Saver:
    """Knows when the picture last changed by the player's hand."""

    clock: Callable[[], float] = time.monotonic
    dark: bool = False
    # When the player last did something, or when the picture went dark.
    since: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        self.since = self.clock()

    def touch(self) -> bool:
        """Take in that the player did something. Return whether that woke the picture."""
        woke, self.dark = self.dark, False
        self.since = self.clock()
        return woke

    def rest(self, minutes: int) -> None:
        """Go dark once the picture has stood still for long enough. 0 minutes: never."""
        if not self.dark and minutes and self.clock() - self.since >= 60 * minutes:
            self.dark, self.since = True, self.clock()

    def scene(self) -> Scene:
        """Return the word where it stands now. It never stays, so it cannot burn in either."""
        hop = int((self.clock() - self.since) / HOP_SECONDS)
        scene = Scene()
        scene.text(_LEFT + hop * 89 % _ACROSS, _TOP + hop * 55 % _DOWN, WORD, COLOUR)
        return scene
