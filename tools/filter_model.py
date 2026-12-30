"""The analog filters of tubeplay/data/filter.slang in Python, to check the shader.

The two circuits are worked out from their components here. The shader holds
only the resulting table.
"""

import cmath
import math
from collections.abc import Callable, Sequence
from functools import cache
from itertools import pairwise

from tubeplay.base.settings import Filter

Pixel = tuple[float, float, float]  # Red, green and blue, from 0 to 1.

SHARP = (44 / 64, 15 / 64, -6 / 64, 1 / 64)
SNES = tuple(0.3 * weight + 0.7 * (at == 0) for at, weight in enumerate(SHARP))
COLOUR = (20 / 64, 15 / 64, 6 / 64, 1 / 64)
LUMA = (0.299, 0.587, 0.114)
LINE = 640
SAMPLES = 14
# Samples per microsecond: a console draws 256 pixels at 5.36931818 MHz.
SPEED = LINE * 5.36931818 / 256
# The notch in MHz and how narrow it is.
CIRCUITS = {Filter.GENESIS_NOTCH_LOW: (3.3558, 1.15), Filter.NTSC_NOTCH_LOW: (3.579545, 1.25)}
LOW_PASS = 4.2  # MHz.


@cache
def circuit(which: Filter) -> tuple[list[float], float]:
    """Return how the circuit answers an edge, sample by sample, and its delay."""
    megahertz, narrow = CIRCUITS[which]
    notch, low = 2 * math.pi * megahertz, 2 * math.pi * LOW_PASS
    half = cmath.sqrt(1 / narrow**2 - 4)
    poles = [notch * (-1 / narrow + half) / 2, notch * (-1 / narrow - half) / 2]
    poles += [low * cmath.exp(1j * math.pi * (2 * k + 3) / 8) for k in range(1, 5)]
    scale = low**4

    def residue(pole: complex) -> complex:
        others = math.prod((pole - other for other in poles if other != pole), start=1 + 0j)
        return scale * (pole**2 + notch**2) / (pole * others)

    residues = [residue(pole) for pole in poles]
    answer = [0.0]
    for sample in range(1, SAMPLES + 1):
        waves = zip(residues, poles, strict=True)
        total = sum(part * cmath.exp(pole * sample / SPEED) for part, pole in waves)
        answer.append(1 + total.real)
    steps = [after - before for before, after in pairwise(answer)]
    if which is Filter.GENESIS_NOTCH_LOW:
        # Take what the cut after 14 samples left over from the last four, so that
        # dither of 320 pixels vanishes completely.
        sums = [sum(steps[at::4]) for at in range(4)]
        even = 0.25 * (sums[0] + sums[2]) / (0.5 * sum(sums))
        for at, wanted in enumerate((even, 0.5 - even, even, 0.5 - even)):
            steps[SAMPLES - 1 - (SAMPLES - 1 - at) % 4] += wanted - sums[at]
    else:
        steps = [step / sum(steps) for step in steps]
    table = [0.0]
    for step in steps:
        table.append(table[-1] + step)
    table[-1] = 1.0
    return table, sum(1 - (a + b) / 2 for a, b in pairwise(table))


def _mix(a: Pixel, b: Pixel, share: float) -> Pixel:
    red, green, blue = (x * (1 - share) + y * share for x, y in zip(a, b, strict=True))
    return red, green, blue


def _by_pixels(which: Filter, line: Sequence[Pixel], dots: int) -> list[Pixel]:
    snes = which is Filter.SNES_COMPOSITE
    weights = SNES if snes else SHARP
    width = len(line)
    wide = width > 448
    apart = 2 if wide else 1

    def limited(values: list[float]) -> float:
        total = sum(weights[abs(at - 3)] * value for at, value in enumerate(values))
        return min(max(total, min(values[2:5])), max(values[2:5]))

    @cache
    def filtered(column: int) -> Pixel:
        near = [line[min(max(column + at * apart, 0), width - 1)] for at in range(-3, 4)]
        lumas = [sum(a * b for a, b in zip(LUMA, pixel, strict=True)) for pixel in near]
        luma = limited(lumas)
        red, green, blue = (
            luma
            + sum(COLOUR[abs(at - 3)] * (pixel[part] - lumas[at]) for at, pixel in enumerate(near))
            for part in range(3)
        )
        return red, green, blue

    def curve(share: float) -> float:
        return share * share * (3 - 2 * share)

    out = []
    for dot in range(dots):
        at = (dot + 0.5) * width / dots - 0.5
        if wide and snes:
            at -= 0.5
            first = math.floor(at)
            # Half of the curve that runs over two columns.
            within = first % 2
            share = 2 * curve((within + at - first) / 2) - within
            left = _mix(filtered(first), filtered(first + 1), 0.5)
            right = _mix(filtered(first + 1), filtered(first + 2), 0.5)
            out.append(_mix(left, right, share))
        else:
            first = math.floor(at)
            out.append(_mix(filtered(first), filtered(first + 1), curve(at - first)))
    return out


def _by_time(which: Filter, line: Sequence[Pixel], dots: int) -> list[Pixel]:
    table, delay = circuit(which)
    width = len(line)

    def edge(time: float) -> float:
        if time >= SAMPLES:
            return 1.0
        at = int(max(time, 0.0))
        return table[at] + (max(time, 0.0) - at) * (table[at + 1] - table[at])

    out = []
    for dot in range(dots):
        time = (dot + 0.5) * LINE / dots + delay
        total = [0.0, 0.0, 0.0]
        column, before = math.floor(time * width / LINE), 0.0
        age = 0.0
        while age < SAMPLES:
            age = time - column * LINE / width
            now = edge(age)
            pixel = line[min(max(column, 0), width - 1)]
            total = [
                value + (now - before) * part for value, part in zip(total, pixel, strict=True)
            ]
            column, before = column - 1, now
        out.append((total[0], total[1], total[2]))
    return out


def filtered_line(which: Filter, line: Sequence[Pixel], dots: int) -> list[Pixel]:
    """Return what the filter makes of one line of a game, on this many dots."""
    run: Callable[[Filter, Sequence[Pixel], int], list[Pixel]]
    run = _by_time if which in CIRCUITS else _by_pixels
    return [
        (min(max(red, 0.0), 1.0), min(max(green, 0.0), 1.0), min(max(blue, 0.0), 1.0))
        for red, green, blue in run(which, line, dots)
    ]
