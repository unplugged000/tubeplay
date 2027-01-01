"""Game timings and the CRT modes that carry them.

Sync widths and porches follow Switchres's generic 15 kHz preset. All modes
are progressive and share one width, the super resolution.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass, replace

# Switchres "generic_15": front porch, sync and back porch in microseconds.
H_FRONT_US, H_SYNC_US, H_BACK_US = 2.0, 4.7, 8.0
# The same preset's vertical front porch, sync and back porch in milliseconds.
V_FRONT_MS, V_SYNC_MS, V_BACK_MS = 0.064, 0.192, 1.024
H_FREQ_MAX = 15_750.0
H_FREQ_TARGET = 15_734.0  # NTSC's line rate.
# The window the administrator helper enforces. Wider than the preset, so that
# rounding never rejects a good mode, and far below any 31 kHz PC mode.
H_FREQ_WINDOW = (15_000.0, 16_500.0)
PIXEL_CLOCK_STEP = 10_000  # An EDID stores the pixel clock in 10 kHz units.
H_STEP = 8
# What moving the signal must leave of the porches. The TV and the converter
# find the black level in the back porch, and the beam needs time to return.
H_FRONT_MIN_US, H_BACK_MIN_US = 0.8, 4.7
H_FRONT_MAX = 1023  # An EDID has ten bits for it.
V_FRONT_MIN, V_BACK_MIN = 1, 8  # Lines.
V_FRONT_MAX = 63  # An EDID has six bits for it. Only a 50 Hz mode has that many lines.
# A mode with this many lines or more in all counts as a 50 Hz mode, which can
# have a signal position of its own: a TV may keep its 50 Hz and 60 Hz pictures
# in different places. 288 is the first whole number nearer to the 312.5 lines
# of a 50 Hz field than to the 262.5 of a 60 Hz one. At the TV's line rate that
# is every refresh rate under about 54.7 Hz. Where a TV itself draws the line
# is not known here, and it can differ from this.
SLOW_LINES = 288


@dataclass(frozen=True, order=True)
class GameTiming:
    """A game's original refresh rate and line count."""

    refresh: float
    lines: int


@dataclass(frozen=True)
class TvLimits:
    """What the player's TV shows well."""

    min_refresh: float = 55.0
    max_refresh: float = 62.0
    max_lines: int = 240

    def clamp(self, timing: GameTiming) -> GameTiming:
        """Return the nearest timing inside the limits, in TV lines."""
        refresh = min(max(timing.refresh, self.min_refresh), self.max_refresh)
        return GameTiming(refresh, min(progressive_lines(timing.lines), self.max_lines))


@dataclass(frozen=True)
class TvSignal:
    """Where the whole signal sits on the TV's screen, and how wide it is.

    There is no height: the TV sets the distance between lines.
    """

    x: int = 0  # Thousandths of the picture's width; positive moves right.
    y: int = 0  # TV lines; positive moves down.
    width: int = 100  # Percent. The dots stay, and pass in less time.


@dataclass(frozen=True)
class CrtMode:
    """One progressive video mode at the TV's 15 kHz line rate."""

    width: int
    h_front: int
    h_sync: int
    h_back: int
    lines: int
    v_front: int
    v_sync: int
    v_back: int
    pixel_clock: int

    @property
    def h_total(self) -> int:
        return self.width + self.h_front + self.h_sync + self.h_back

    @property
    def v_total(self) -> int:
        return self.lines + self.v_front + self.v_sync + self.v_back

    @property
    def h_freq(self) -> float:
        return self.pixel_clock / self.h_total

    @property
    def refresh(self) -> float:
        return self.h_freq / self.v_total

    @property
    def slow(self) -> bool:
        """Whether this counts as a 50 Hz mode. See SLOW_LINES."""
        return self.v_total >= SLOW_LINES

    def moved(self, signal: TvSignal) -> CrtMode:
        """Return this mode with the picture elsewhere between the sync pulses.

        The TV places the picture by the time that passes after a pulse. Time
        moves from one porch to the other, so the rates stay the same.
        """
        clock = self.pixel_clock / 1_000_000
        left = H_STEP * round(-signal.x * self.width / 1000 / H_STEP)
        left = min(left, self.h_back - math.ceil(H_BACK_MIN_US * clock), H_FRONT_MAX - self.h_front)
        left = max(left, math.ceil(H_FRONT_MIN_US * clock) - self.h_front)
        up = min(-signal.y, self.v_back - V_BACK_MIN, V_FRONT_MAX - self.v_front)
        up = max(up, V_FRONT_MIN - self.v_front)
        return replace(
            self,
            h_front=self.h_front + left,
            h_back=self.h_back - left,
            v_front=self.v_front + up,
            v_back=self.v_back - up,
        )


def progressive_lines(lines: int) -> int:
    """Return the TV lines a game needs: 480-line games are blended to half.

    NVIDIA's driver sends no interlaced mode, so 480i is no choice. See ADR 0002.
    A core that renders in a higher resolution can report 960 lines or more.
    """
    while lines > 300:
        lines = (lines + 1) // 2
    return lines


def make_mode(
    timing: GameTiming,
    width: int = 2560,
    signal: TvSignal = TvSignal(),
    slow_signal: TvSignal | None = None,
) -> CrtMode:
    """Return the CRT mode for a timing that is already inside the TV limits.

    A 50 Hz mode takes `slow_signal` if there is one.
    """
    # At least 240 lines, so that every game shares the same picture height.
    lines = max(240, timing.lines + timing.lines % 2)
    line_ms = 1000.0 / H_FREQ_MAX
    v_front_min, v_sync, v_back_min = (
        max(1, round(ms / line_ms)) for ms in (V_FRONT_MS, V_SYNC_MS, V_BACK_MS)
    )
    blank_min = v_front_min + v_sync + v_back_min
    fitting = min(round(H_FREQ_TARGET / timing.refresh), int(H_FREQ_MAX / timing.refresh))
    v_total = max(lines + blank_min, fitting)
    if slow_signal is not None and v_total >= SLOW_LINES:
        signal = slow_signal
    # A fast, tall game does not fit the line rate. It runs slightly slower.
    refresh = min(timing.refresh, H_FREQ_MAX / v_total)
    h_freq = refresh * v_total

    line_us = 1_000_000.0 / h_freq
    active_us = line_us - H_FRONT_US - H_SYNC_US - H_BACK_US
    # What a narrower picture leaves goes to both sides, so it stays in place.
    side_us = active_us * (1 - signal.width / 100) / 2
    dot_us = (active_us - 2 * side_us) / width
    h_front, h_sync, h_back = (
        H_STEP * round(us / dot_us / H_STEP)
        for us in (H_FRONT_US + side_us, H_SYNC_US, H_BACK_US + side_us)
    )
    # The EDID's clock step is coarse, so use the back porch to land closest to
    # the wanted refresh rate. Among equally close ones the smallest change wins,
    # because it also changes the picture's width a little.
    best: CrtMode | None = None
    v_blank = v_total - lines
    # Split extra blanking lines equally between both porches, as Switchres does,
    # so slower modes keep the same vertical centre as 60 Hz.
    v_front = v_front_min + (v_blank - blank_min) // 2
    for extra in sorted(range(-24, 25), key=abs):
        h_total = width + h_front + h_sync + h_back + extra
        clock = PIXEL_CLOCK_STEP * round(h_total * h_freq / PIXEL_CLOCK_STEP)
        mode = CrtMode(
            width=width,
            h_front=h_front,
            h_sync=h_sync,
            h_back=h_back + extra,
            lines=lines,
            v_front=v_front,
            v_sync=v_sync,
            v_back=v_blank - v_front - v_sync,
            pixel_clock=clock,
        )
        if best is None or round(abs(mode.refresh - refresh), 3) < round(
            abs(best.refresh - refresh), 3
        ):
            best = mode
    assert best is not None  # noqa: S101
    return best.moved(signal)


def plan_modes(
    timings: Iterable[GameTiming],
    limits: TvLimits,
    width: int = 2560,
    capacity: int = 80,
    signal: TvSignal = TvSignal(),
    slow_signal: TvSignal | None = None,
) -> list[CrtMode]:
    """Return the CRT modes for a set of game timings, most common size first.

    When there are more timings than the EDID can hold, the two closest
    refresh rates of the same height share a mode, again and again until the
    rest fit.
    """
    wanted: dict[int, list[float]] = {}
    for timing in timings:
        inside = limits.clamp(timing)
        lines = max(240, inside.lines + inside.lines % 2)
        rates = wanted.setdefault(lines, [])
        if not any(abs(rate - inside.refresh) < 0.004 for rate in rates):
            rates.append(inside.refresh)
    for rates in wanted.values():
        rates.sort()
    while sum(len(rates) for rates in wanted.values()) > capacity:
        gap, lines, index = min(
            (rates[i + 1] - rates[i], lines, i)
            for lines, rates in wanted.items()
            for i in range(len(rates) - 1)
        )
        del gap
        rates = wanted[lines]
        rates[index : index + 2] = [(rates[index] + rates[index + 1]) / 2]
    return [
        make_mode(GameTiming(rate, lines), width, signal, slow_signal)
        for lines, rates in sorted(wanted.items())
        for rate in rates
    ]


def slow_timing(limits: TvLimits) -> GameTiming | None:
    """Return a timing whose mode counts as a 50 Hz mode, if the TV limits allow one.

    A tall game does not fit the line rate at 60 Hz, so its mode is slow as well.
    """
    for lines in (240, limits.max_lines):
        timing = limits.clamp(GameTiming(50.0, lines))
        if make_mode(timing).slow:
            return timing
    return None


# A mode this close to a game's rate, in Hz, is as good as the exact one: the game's sound
# follows. An EDID cannot say a rate more exactly than about 0.01.
SAME_RATE = 0.05


def is_better(new: CrtMode, old: CrtMode, timing: GameTiming) -> bool:
    """Return whether a game gains something from the new mode, such as lines or its own rate."""
    lines = progressive_lines(timing.lines)
    missing, missed = (max(0, lines - mode.lines) for mode in (new, old))
    away, was = (abs(mode.refresh - timing.refresh) for mode in (new, old))
    return missing < missed or (missing == missed and away < was - SAME_RATE)


def nearest_mode(modes: Iterable[CrtMode], timing: GameTiming) -> CrtMode:
    """Return the mode that shows a game best.

    Enough lines comes first, then the closest refresh rate, then the fewest
    spare lines.
    """
    lines = progressive_lines(timing.lines)
    return min(
        modes,
        key=lambda m: (max(0, lines - m.lines), round(abs(m.refresh - timing.refresh), 3), m.lines),
    )
