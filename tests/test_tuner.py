"""Placing the signal from the TV: what each button does, and what the screen says."""

import pytest

from tubeplay.base.settings import SIGNAL_WIDTH, SIGNAL_X, SIGNAL_Y, SIGNAL_Y_50
from tubeplay.base.timing import TvSignal
from tubeplay.screens import icons
from tubeplay.screens.browser import Action
from tubeplay.screens.tuner import KEEP_SECONDS, Request, Tuner
from tubeplay.screens.tv import tuner_lines


def press(tuner: Tuner, *actions: Action) -> Request | None:
    request = None
    for action in actions:
        request = tuner.act(action)
    return request


def test_the_buttons_move_the_preview_and_nothing_else() -> None:
    tuner = Tuner(TvSignal(-19, -5))
    assert press(tuner, Action.UP, Action.PAGE_DOWN, Action.PAGE_DOWN, Action.LETTER_UP) is None
    assert tuner.chosen == TvSignal(-13, -6, 99)
    assert tuner.applied == TvSignal(-19, -5)
    assert not tuner.deciding
    assert press(tuner, Action.DOWN, Action.PAGE_UP, Action.LETTER_DOWN) is None
    assert tuner.chosen == TvSignal(-16, -5, 100)


@pytest.mark.parametrize(("slow", "down"), [(False, SIGNAL_Y), (True, SIGNAL_Y_50)])
def test_the_preview_stops_where_the_signal_can_go(slow: bool, down: tuple[int, int]) -> None:
    tuner = Tuner(TvSignal(), slow)
    press(tuner, *[Action.UP] * 80, *[Action.PAGE_UP] * 80, *[Action.LETTER_UP] * 80)
    assert tuner.chosen == TvSignal(SIGNAL_X[0], down[0], SIGNAL_WIDTH[0])
    press(tuner, *[Action.DOWN] * 80, *[Action.PAGE_DOWN] * 80, *[Action.LETTER_DOWN] * 80)
    assert tuner.chosen == TvSignal(SIGNAL_X[1], down[1], SIGNAL_WIDTH[1])


def test_a_new_signal_is_tried_and_then_kept() -> None:
    tuner = Tuner(TvSignal(-19, -5))
    assert press(tuner, Action.CONFIRM) is None  # Nothing to try.
    assert press(tuner, Action.DOWN, Action.CONFIRM) is Request.APPLY
    assert tuner.applied == TvSignal(-19, -4)
    assert tuner.deciding
    # Until the TV shows it, no time passes.
    assert tuner.seconds_left(50.0) is None
    assert not tuner.expired(1000.0)
    tuner.shown(100.0)
    tuner.shown(105.0)  # Said again: it counts from the first time.
    assert tuner.seconds_left(104.0) == KEEP_SECONDS - 4
    assert press(tuner, Action.UP, Action.FAVORITE) is None  # First the answer.
    assert press(tuner, Action.CONFIRM) is Request.KEEP
    assert not tuner.deciding
    assert tuner.applied == tuner.chosen == TvSignal(-19, -4)
    assert not tuner.expired(1000.0)


@pytest.mark.parametrize("answer", ["back", "nothing"])
def test_a_signal_that_is_not_confirmed_goes_back(answer: str) -> None:
    tuner = Tuner(TvSignal(-19, -5))
    press(tuner, Action.PAGE_DOWN, Action.CONFIRM)
    tuner.shown(100.0)
    if answer == "back":
        assert press(tuner, Action.BACK) is Request.APPLY
    else:
        assert not tuner.expired(100.0 + KEEP_SECONDS - 0.1)
        assert tuner.expired(100.0 + KEEP_SECONDS)
        assert tuner.undo() is Request.APPLY
    assert tuner.applied == TvSignal(-19, -5)
    assert not tuner.deciding
    assert not tuner.expired(1000.0)
    # The preview is still where the player had it.
    assert tuner.chosen == TvSignal(-16, -5)
    assert press(tuner, Action.BACK) is Request.LEAVE


def test_the_other_kind_and_leaving_are_asked_for() -> None:
    tuner = Tuner(TvSignal())
    assert press(tuner, Action.FAVORITE) is Request.KIND
    assert press(tuner, Action.BACK) is Request.LEAVE
    assert press(tuner, Action.REMOVE, Action.MENU) is None


def test_the_preview_says_where_the_picture_would_go() -> None:
    tuner = Tuner(TvSignal(-19, -5))
    assert tuner.preview() == (0, 0, 1)
    press(tuner, Action.PAGE_DOWN, Action.UP, Action.UP)
    assert tuner.preview() == (3, -2, 1)
    # Half as wide: it also moves half as far from the middle of the signal.
    half = Tuner(TvSignal(-20, 0, 100), wanted=TvSignal(-20, 0, 50))
    assert half.preview() == (10, 0, 0.5)


@pytest.mark.parametrize("slow", [False, True])
def test_the_screen_has_room_for_every_number(slow: bool) -> None:
    low = SIGNAL_Y_50[0] if slow else SIGNAL_Y[0]
    tuner = Tuner(TvSignal(SIGNAL_X[0], low, SIGNAL_WIDTH[1]), slow)
    lines = tuner_lines(tuner, 0.0, both=True)
    assert lines[0] == f"Signal for {50 if slow else 60} Hz games"
    assert lines[-1] == f"{icons.NORTH} {60 if slow else 50} Hz games"
    assert len(tuner_lines(tuner, 0.0, both=False)) == len(lines) - 1
    # What the buttons move is a preview. It must not pass for the TV's signal.
    assert f"Preview only. {icons.CONFIRM} Try it" in lines
    press(tuner, Action.DOWN, Action.CONFIRM)
    lines += tuner_lines(tuner, 0.0, both=True)
    assert lines[-1] == "The TV is changing..."
    tuner.shown(0.0)
    lines += tuner_lines(tuner, 0.4, both=True)
    assert lines[-1] == "Going back in 15 s"
    assert max(icons.width(line) for line in lines) <= 29 * 8
