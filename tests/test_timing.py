import itertools

import pytest

from tubeplay.base.settings import SIGNAL_X, SIGNAL_Y, SIGNAL_Y_50
from tubeplay.base.timing import (
    H_FREQ_MAX,
    CrtMode,
    GameTiming,
    TvLimits,
    TvSignal,
    is_better,
    make_mode,
    nearest_mode,
    plan_modes,
    progressive_lines,
    slow_timing,
)
from tubeplay.crt.edid import CAPACITY, build_edid
from tubeplay.crt.helper import check_edid

KNOWN = [
    GameTiming(60.0988, 240),
    GameTiming(59.9227, 224),
    GameTiming(59.7275, 160),
    GameTiming(59.8261, 240),
    GameTiming(59.1856, 224),
    GameTiming(57.5245, 240),
]


@pytest.mark.parametrize("timing", KNOWN)
@pytest.mark.parametrize("width", [2560, 3840])
def test_mode_matches_the_game(timing: GameTiming, width: int) -> None:
    mode = make_mode(timing, width)
    assert mode.refresh == pytest.approx(timing.refresh, abs=0.002)
    assert mode.lines == 240
    assert 15_600 < mode.h_freq <= H_FREQ_MAX + 1


def test_blanking_follows_the_preset() -> None:
    mode = make_mode(GameTiming(59.94, 240))
    us = 1_000_000 / mode.pixel_clock
    assert mode.h_front * us == pytest.approx(2.0, abs=0.1)
    assert mode.h_sync * us == pytest.approx(4.7, abs=0.1)
    assert mode.h_back * us == pytest.approx(8.0, abs=0.6)
    assert mode.v_sync == 3


def test_a_game_too_fast_for_the_line_rate_slows_down() -> None:
    mode = make_mode(GameTiming(61.4, 240))
    assert mode.h_freq <= H_FREQ_MAX + 1
    assert mode.refresh < 61.4


def test_480_line_games_use_240_lines() -> None:
    assert progressive_lines(480) == 240
    assert progressive_lines(448) == 224
    assert progressive_lines(300) == 300
    assert progressive_lines(301) == 151
    assert progressive_lines(256) == 256
    assert progressive_lines(1920) == 240  # Rendered in a higher resolution.
    assert TvLimits(max_lines=288).clamp(GameTiming(60, 480)).lines == 240
    assert TvLimits(max_lines=288).clamp(GameTiming(50, 288)).lines == 288
    # Odd line counts above 240 round up to even so no line is cropped.
    assert make_mode(GameTiming(57.0, 255)).lines == 256
    assert plan_modes([GameTiming(57.0, 255)], TvLimits(max_lines=288))[0].lines == 256


def test_limits_apply_and_equal_timings_share_a_mode() -> None:
    modes = plan_modes(
        [GameTiming(50.0, 288), GameTiming(60.0, 224), GameTiming(60.001, 240)], TvLimits()
    )
    assert [mode.lines for mode in modes] == [240, 240]
    assert modes[0].refresh == pytest.approx(55, abs=0.01)


def test_too_many_timings_are_merged_to_fit() -> None:
    timings = [GameTiming(55 + i * 0.038, 240) for i in range(140)]
    modes = plan_modes(timings, TvLimits(), capacity=CAPACITY)
    assert len(modes) == CAPACITY
    for timing in timings:
        assert nearest_mode(modes, timing).refresh == pytest.approx(timing.refresh, abs=0.1)
    # When the closest pair is at the end of the sorted rates, those exact two are merged.
    tail = [
        GameTiming(55.0, 240),
        GameTiming(58.0, 240),
        GameTiming(59.9, 240),
        GameTiming(60.0, 240),
    ]
    merged = plan_modes(tail, TvLimits(), capacity=3)
    assert [round(m.refresh, 2) for m in merged] == [55.0, 58.0, 59.95]


def test_a_better_mode_has_enough_lines_or_a_rate_that_is_clearly_closer() -> None:
    now, game = make_mode(GameTiming(60, 240)), GameTiming(59.7, 224)
    assert is_better(make_mode(GameTiming(59.7, 240)), now, game)
    assert is_better(make_mode(GameTiming(60, 256)), now, GameTiming(60, 250))
    assert is_better(make_mode(GameTiming(55, 256)), now, GameTiming(60, 250))
    assert not is_better(now, now, game)
    for refresh in (59.3, 60.3):
        assert not is_better(make_mode(GameTiming(refresh, 240)), now, game)
    assert not is_better(make_mode(GameTiming(59.96, 240)), now, game)  # Hardly.
    assert not is_better(
        make_mode(GameTiming(59.7, 240)), make_mode(GameTiming(60, 256)), GameTiming(59.7, 250)
    )


def test_nearest_mode_prefers_enough_lines_over_refresh() -> None:
    modes = [make_mode(GameTiming(60, 240)), make_mode(GameTiming(57, 256))]
    assert nearest_mode(modes, GameTiming(60, 256)).lines == 256
    assert nearest_mode(modes, GameTiming(60, 241)).lines == 256  # Even 1 line short loses.
    assert nearest_mode(modes, GameTiming(57.1, 224)).lines == 256
    assert nearest_mode(modes, GameTiming(60, 480)).lines == 240


@pytest.mark.parametrize("refresh", [55, 59.94, 60.0988])
@pytest.mark.parametrize(
    "place",
    [(-19, -5), (SIGNAL_X[1], SIGNAL_Y[1]), (SIGNAL_X[0], SIGNAL_Y[0]), (-500, -90), (500, 90)],
)
def test_moving_the_signal_keeps_the_rates(refresh: float, place: tuple[int, int]) -> None:
    mode = make_mode(GameTiming(refresh, 240))
    moved = mode.moved(TvSignal(*place))
    assert (moved.h_total, moved.v_total) == (mode.h_total, mode.v_total)
    assert (moved.h_sync, moved.v_sync) == (mode.h_sync, mode.v_sync)
    assert (moved.h_freq, moved.refresh) == (mode.h_freq, mode.refresh)
    clock = moved.pixel_clock / 1e6
    assert moved.h_front / clock >= 0.8
    assert moved.h_back / clock >= 4.7
    assert moved.v_front >= 1
    assert moved.v_back >= 8


def test_the_signal_moves_as_far_as_asked() -> None:
    mode = make_mode(GameTiming(59.94, 240))
    moved = mode.moved(TvSignal(-19, -5))
    assert moved.h_front - mode.h_front == 48  # 19 thousandths of 2560 dots, in steps of 8.
    assert moved.v_front - mode.v_front == 5
    for x, y in ((SIGNAL_X[0], SIGNAL_Y[0]), (SIGNAL_X[1], SIGNAL_Y[1])):
        reached = mode.moved(TvSignal(x, y))
        assert abs((mode.h_front - reached.h_front) / 2.56 - x) < 2
        assert mode.v_front - reached.v_front == y


@pytest.mark.parametrize("refresh", [55, 59.94, 60.0988])
@pytest.mark.parametrize("dots", [2560, 3840])
@pytest.mark.parametrize("percent", [80, 90, 97])
def test_a_narrower_signal_keeps_its_dots_rates_and_centre(
    refresh: float, dots: int, percent: int
) -> None:
    timing = GameTiming(refresh, 240)
    full = make_mode(timing, dots)
    narrow = make_mode(timing, dots, TvSignal(width=percent))
    assert (narrow.width, narrow.lines, narrow.v_total) == (full.width, full.lines, full.v_total)
    assert narrow.refresh == pytest.approx(full.refresh, abs=0.002)

    def edges(mode: CrtMode) -> tuple[float, float]:
        """Return when the picture starts and ends after a sync pulse, in microseconds."""
        clock = mode.pixel_clock / 1e6
        start = (mode.h_sync + mode.h_back) / clock
        return start, start + mode.width / clock

    (a, b), (c, d) = edges(full), edges(narrow)
    assert (d - c) / (b - a) == pytest.approx(percent / 100, abs=0.004)
    assert (c + d) / 2 == pytest.approx((a + b) / 2, abs=0.4)
    assert narrow.h_sync / narrow.pixel_clock * 1e6 == pytest.approx(4.7, abs=0.15)
    everything = make_mode(timing, dots, TvSignal(SIGNAL_X[0], SIGNAL_Y[0], percent))
    assert check_edid(build_edid([everything])) == 1


@pytest.mark.parametrize("refresh", [55, 59.94, 60.0988, 59.9228])
def test_every_step_of_the_signal_width_makes_it_narrower(refresh: float) -> None:
    modes = [
        make_mode(GameTiming(refresh, 240), 2560, TvSignal(width=w)) for w in range(100, 79, -1)
    ]
    shares = [mode.width / mode.pixel_clock * mode.h_freq for mode in modes]
    assert all(b < a for a, b in itertools.pairwise(shares))
    assert all(abs(mode.refresh - refresh) < 0.002 for mode in modes)


@pytest.mark.parametrize(
    "timing",
    [
        GameTiming(48.0, 240),
        GameTiming(50.007, 240),
        GameTiming(50.007, 288),
        GameTiming(54.7068, 240),
        GameTiming(55.0, 240),
        GameTiming(57.0, 256),
        GameTiming(57.5245, 240),
        GameTiming(59.1856, 240),
        GameTiming(59.94, 240),
        GameTiming(60.0988, 240),
    ],
)
def test_vertical_centre_stays_steady_across_modes(timing: GameTiming) -> None:
    """Extra vertical blanking splits evenly, so slower modes do not drop down."""
    mode = make_mode(timing)
    assert mode.v_back - mode.v_front in (15, 16)
    for place in ((SIGNAL_X[0], SIGNAL_Y[0]), (SIGNAL_X[1], SIGNAL_Y[1])):
        moved = mode.moved(TvSignal(*place))
        assert moved.v_front >= 1
        assert moved.v_back >= 8
        assert check_edid(build_edid([moved])) == 1


@pytest.mark.parametrize(
    ("timing", "slow"),
    [
        (GameTiming(60.0988, 240), False),
        (GameTiming(55.0, 240), False),
        (GameTiming(54.7068, 240), False),  # Mortal Kombat II.
        (GameTiming(54.0, 240), True),
        (GameTiming(50.007, 240), True),
        (GameTiming(57.0, 256), False),
        (GameTiming(60.0, 288), True),  # Too tall for 60 Hz, so it runs at 51 Hz.
    ],
)
def test_which_modes_count_as_50_hz(timing: GameTiming, slow: bool) -> None:
    mode = make_mode(timing)
    assert mode.slow is slow
    assert (mode.refresh < 54.7) is slow


def test_50_hz_modes_can_have_a_signal_of_their_own() -> None:
    limits = TvLimits(min_refresh=48, max_lines=288)
    timings = [GameTiming(50.007, 240), GameTiming(59.94, 240), GameTiming(50.007, 288)]
    fast, slow = TvSignal(-19, -5), TvSignal(8, 12, 95)
    together = plan_modes(timings, limits, signal=fast)
    assert together == [make_mode(timing, signal=fast) for timing in timings]
    apart = plan_modes(timings, limits, signal=fast, slow_signal=slow)
    assert apart[1] == together[1]
    assert [apart[0], apart[2]] == [make_mode(timings[i], signal=slow) for i in (0, 2)]
    assert check_edid(build_edid(apart)) == 3
    # Exactly SLOW_LINES (288) total lines also counts as 50 Hz and takes slow_signal.
    boundary = make_mode(GameTiming(54.65, 240), signal=fast, slow_signal=slow)
    assert boundary.v_total == 288 and boundary.slow
    assert boundary == make_mode(GameTiming(54.65, 240), signal=slow)


def test_a_50_hz_signal_moves_farther_up_and_down() -> None:
    """Its mode has 53 more lines between two pictures."""
    mode = make_mode(GameTiming(50.0, 240))
    for y in SIGNAL_Y_50:
        moved = mode.moved(TvSignal(0, y))
        assert mode.v_front - moved.v_front == y
        assert check_edid(build_edid([moved])) == 1
        assert mode.moved(TvSignal(0, y * 2)) == moved  # No farther than that.


@pytest.mark.parametrize("refresh", [48.0, 50.0, 54.0])
@pytest.mark.parametrize("lines", [240, 288])
@pytest.mark.parametrize("y", [*SIGNAL_Y_50, -90, 90])
def test_a_50_hz_mode_fits_the_edid_wherever_its_signal_is(
    refresh: float, lines: int, y: int
) -> None:
    for x in (*SIGNAL_X, -500, 500):
        mode = make_mode(GameTiming(refresh, lines), 3840, TvSignal(), TvSignal(x, y, 80))
        assert mode.slow
        assert mode.h_front <= 1023
        assert check_edid(build_edid([mode])) == 1


def test_the_tv_limits_say_whether_there_is_a_50_hz_mode() -> None:
    assert slow_timing(TvLimits()) is None
    assert slow_timing(TvLimits(min_refresh=50)) == GameTiming(50.0, 240)
    assert slow_timing(TvLimits(min_refresh=54)) == GameTiming(54.0, 240)
    # A tall game is slow at any rate.
    assert slow_timing(TvLimits(max_lines=288)) == GameTiming(55.0, 288)
    assert slow_timing(TvLimits(max_lines=256)) is None
