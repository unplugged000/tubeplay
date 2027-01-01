"""Controller mappings: which control plays which role.

A mapping names each control by its Linux event code. From there it is written
for SDL, which the TV browser uses, and for RetroArch. Roles are positions, as
in SDL: `a` is the lowest of the four main buttons, whatever is printed on it.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tubeplay.base import paths
from tubeplay.input import evdev
from tubeplay.input.evdev import EV_ABS, EV_KEY, Device, Event

# Role, and the question on the mapping screen.
ROLES: tuple[tuple[str, str], ...] = (
    ("dpup", "D-pad up"),
    ("dpdown", "D-pad down"),
    ("dpleft", "D-pad left"),
    ("dpright", "D-pad right"),
    ("a", "Bottom main button"),
    ("b", "Right main button"),
    ("x", "Left main button"),
    ("y", "Top main button"),
    ("leftshoulder", "Left shoulder"),
    ("rightshoulder", "Right shoulder"),
    ("lefttrigger", "Left trigger"),
    ("righttrigger", "Right trigger"),
    ("back", "Select"),
    ("start", "Start"),
    ("guide", "Home"),
    ("leftstick", "Press the left stick in"),
    ("rightstick", "Press the right stick in"),
    ("leftx", "Push the left stick right"),
    ("lefty", "Push the left stick down"),
    ("rightx", "Push the right stick right"),
    ("righty", "Push the right stick down"),
)
ROLE_NAMES = dict(ROLES)
STICKS = ("leftx", "lefty", "rightx", "righty")

_RETROPAD = {
    "a": "b",
    "b": "a",
    "x": "y",
    "y": "x",
    "back": "select",
    "start": "start",
    "dpup": "up",
    "dpdown": "down",
    "dpleft": "left",
    "dpright": "right",
    "leftshoulder": "l",
    "rightshoulder": "r",
    "lefttrigger": "l2",
    "righttrigger": "r2",
    "leftstick": "l3",
    "rightstick": "r3",
    "guide": "menu_toggle",
}
_RETROPAD_STICKS = {"leftx": "l_x", "lefty": "l_y", "rightx": "r_x", "righty": "r_y"}


@dataclass(frozen=True)
class Control:
    """A key, or an axis. Direction 0 is the whole axis, 1 and -1 one half."""

    kind: int
    code: int
    direction: int = 0
    inverted: bool = False

    def store(self) -> list[int]:
        return [self.kind, self.code, self.direction, int(self.inverted)]


Layout = dict[str, Control]


def restore(data: object) -> Layout:
    """Read a stored mapping, leaving out anything malformed."""
    result: Layout = {}
    if not isinstance(data, dict):
        return result
    for role, value in data.items():
        if role not in ROLE_NAMES or not isinstance(value, list) or len(value) != 4:
            continue
        kind, code, direction, inverted = value
        if kind in (EV_KEY, EV_ABS) and isinstance(code, int) and direction in (-1, 0, 1):
            result[role] = Control(kind, code, direction, bool(inverted))
    return result


def store_layout(layout: Mapping[str, Control]) -> dict[str, list[int]]:
    return {role: control.store() for role, control in layout.items()}


def amount(role: str, control: Control, device: Device, value: int) -> float:
    """Return how far a control is used: 0 to 1, or -1 to 1 for a stick's axis."""
    if control.kind == EV_KEY:
        return float(value != 0)
    axis = device.axes[control.code]
    span = max(1, axis.high - axis.low)
    if role in STICKS or control.direction:
        side = control.direction or (-1 if control.inverted else 1)
        return side * (2 * (value - axis.low) / span - 1)
    level = (value - axis.low) / span
    return 1 - level if control.inverted else level


_SONY = 0x054C
_STANDARD_KEYS = {
    "a": 0x130,
    "b": 0x131,
    "leftshoulder": 0x136,
    "rightshoulder": 0x137,
    "back": 0x13A,
    "start": 0x13B,
    "guide": 0x13C,
    "leftstick": 0x13D,
    "rightstick": 0x13E,
    "dpup": 0x220,
    "dpdown": 0x221,
    "dpleft": 0x222,
    "dpright": 0x223,
}


def standard_layout(device: Device) -> Layout:
    """Return the layout that Linux drivers follow, or nothing for a joystick.

    The rules are SDL's own, for controllers that its list does not name.
    """
    if evdev.BTN_GAMEPAD not in device.keys:
        return {}
    keys = dict(_STANDARD_KEYS)
    # Sony's driver names the buttons by position, the others by Xbox letter.
    keys["x"], keys["y"] = (0x134, 0x133) if device.vendor == _SONY else (0x133, 0x134)
    layout = {role: Control(EV_KEY, code) for role, code in keys.items() if code in device.keys}
    axes = device.axes
    if {evdev.ABS_HAT0X, evdev.ABS_HAT0X + 1} <= axes.keys():
        across, down = evdev.ABS_HAT0X, evdev.ABS_HAT0X + 1
        layout |= {
            "dpleft": Control(EV_ABS, across, -1),
            "dpright": Control(EV_ABS, across, 1),
            "dpup": Control(EV_ABS, down, -1),
            "dpdown": Control(EV_ABS, down, 1),
        }
    # Triggers are the gas and brake axes, the Z axes, or two buttons.
    right_stick, triggers = (3, 4), (2, 5)
    if {9, 10} <= axes.keys():
        right_stick, triggers = ((3, 4) if {3, 4} <= axes.keys() else (2, 5)), (10, 9)
    elif not {3, 4} <= axes.keys():
        right_stick, triggers = (2, 5), (-1, -1)
    sticks = {"leftx": 0, "lefty": 1, "rightx": right_stick[0], "righty": right_stick[1]}
    layout |= {role: Control(EV_ABS, code) for role, code in sticks.items() if code in axes}
    for role, axis, key in (
        ("lefttrigger", triggers[0], 0x138),
        ("righttrigger", triggers[1], 0x139),
    ):
        if axis in axes:
            layout[role] = Control(EV_ABS, axis)
        elif key in device.keys:
            layout[role] = Control(EV_KEY, key)
    return layout


# --- SDL ---------------------------------------------------------------------

_HAT_BITS = {("y", -1): 1, ("x", 1): 2, ("y", 1): 4, ("x", -1): 8}


def _hat_parts(code: int) -> tuple[int, str]:
    number, vertical = divmod(code - evdev.ABS_HAT0X, 2)
    return number, "y" if vertical else "x"


def from_sdl(text: str, device: Device) -> Layout:
    """Convert an SDL mapping string to event codes."""
    buttons, axes, hats = (
        evdev.sdl_buttons(device),
        evdev.sdl_axes(device),
        evdev.sdl_hats(device),
    )
    result: Layout = {}
    for item in text.split(",")[2:]:
        role, _, source = item.partition(":")
        if role not in ROLE_NAMES:
            continue
        if (match := re.fullmatch(r"b(\d+)", source)) and int(match[1]) < len(buttons):
            result[role] = Control(EV_KEY, buttons[int(match[1])])
        elif match := re.fullmatch(r"h(\d+)\.(\d+)", source):
            for (letter, direction), bit in _HAT_BITS.items():
                if bit == int(match[2]) and int(match[1]) < len(hats):
                    code = evdev.ABS_HAT0X + 2 * hats[int(match[1])] + (letter == "y")
                    result[role] = Control(EV_ABS, code, direction)
        elif (match := re.fullmatch(r"([+-]?)a(\d+)(~?)", source)) and int(match[2]) < len(axes):
            direction = {"": 0, "+": 1, "-": -1}[match[1]]
            result[role] = Control(EV_ABS, axes[int(match[2])], direction, bool(match[3]))
    return result


def to_sdl(guid: str, name: str, mapping: Mapping[str, Control], device: Device) -> str:
    """Return the SDL mapping string for a device."""
    buttons, axes, hats = (
        evdev.sdl_buttons(device),
        evdev.sdl_axes(device),
        evdev.sdl_hats(device),
    )
    parts = [guid, re.sub(r"[,\n]", " ", name)]
    for role, control in mapping.items():
        if control.kind == EV_KEY and control.code in buttons:
            parts.append(f"{role}:b{buttons.index(control.code)}")
        elif control.kind == EV_KEY:
            continue
        elif evdev.is_hat(control.code):
            number, letter = _hat_parts(control.code)
            if number in hats and control.direction:
                bit = _HAT_BITS[letter, control.direction]
                parts.append(f"{role}:h{hats.index(number)}.{bit}")
        elif control.code in axes:
            sign = {0: "", 1: "+", -1: "-"}[control.direction]
            turn = "~" if control.inverted else ""
            parts.append(f"{role}:{sign}a{axes.index(control.code)}{turn}")
    return ",".join([*parts, "platform:Linux", ""])


# --- RetroArch ---------------------------------------------------------------


def to_retroarch(mapping: Mapping[str, Control], device: Device) -> dict[str, str]:
    """Return RetroArch's profile for a device."""
    buttons, axes = evdev.retroarch_buttons(device), evdev.retroarch_axes(device)
    profile = {
        "input_driver": "udev",
        # The controller chose its name. A quote or a line break in it would add
        # settings of its own to the profile.
        "input_device": re.sub(r'[\x00-\x1f\x7f"]', "", device.name),
        "input_vendor_id": str(device.vendor),
        "input_product_id": str(device.product),
    }
    for role, control in mapping.items():
        if role in STICKS:
            if control.kind == EV_ABS and control.code in axes:
                index, name = axes.index(control.code), _RETROPAD_STICKS[role]
                plus, minus = ("-", "+") if control.inverted else ("+", "-")
                profile[f"input_{name}_plus_axis"] = f"{plus}{index}"
                profile[f"input_{name}_minus_axis"] = f"{minus}{index}"
            continue
        key = f"input_{_RETROPAD[role]}"
        if control.kind == EV_KEY:
            if control.code in buttons:
                profile[f"{key}_btn"] = str(buttons.index(control.code))
        elif evdev.is_hat(control.code):
            number, letter = _hat_parts(control.code)
            if control.direction:
                way = {"x": ("left", "right"), "y": ("up", "down")}[letter][control.direction > 0]
                profile[f"{key}_btn"] = f"h{number}{way}"
        elif control.code in axes:
            negative = control.direction < 0 or control.inverted
            profile[f"{key}_axis"] = f"{'-' if negative else '+'}{axes.index(control.code)}"
    return profile


# What a role can be turned into for one system: RetroArch's number for it.
TARGETS: dict[str, tuple[str, int]] = {
    "a": ("Bottom main button", 0),
    "b": ("Right main button", 8),
    "x": ("Left main button", 1),
    "y": ("Top main button", 9),
    "leftshoulder": ("Left shoulder", 10),
    "rightshoulder": ("Right shoulder", 11),
    "lefttrigger": ("Left trigger", 12),
    "righttrigger": ("Right trigger", 13),
    "back": ("Select", 2),
    "start": ("Start", 3),
    "leftstick": ("Left stick press", 14),
    "rightstick": ("Right stick press", 15),
    "rightup": ("Right stick up", 23),
    "rightdown": ("Right stick down", 22),
    "rightleft": ("Right stick left", 21),
    "rightright": ("Right stick right", 20),
}
# The Nintendo 64 core reads the C buttons from the right stick and Z from the
# left trigger.
SYSTEM_TARGET_NAMES: dict[str, dict[str, str]] = {
    "nintendo_n64": {
        "a": "A",
        "x": "B",
        "lefttrigger": "Z",
        "leftshoulder": "L",
        "rightshoulder": "R",
        "start": "Start",
        "rightup": "C up",
        "rightdown": "C down",
        "rightleft": "C left",
        "rightright": "C right",
    },
    "sega_st": {
        "a": "A",
        "b": "B",
        "rightshoulder": "C",
        "x": "X",
        "y": "Y",
        "leftshoulder": "Z",
        "lefttrigger": "L",
        "righttrigger": "R",
        "start": "Start",
    },
    "sega_dc": {
        "a": "A",
        "b": "B",
        "x": "X",
        "y": "Y",
        "lefttrigger": "L",
        "righttrigger": "R",
        "start": "Start",
    },
}
CHANGEABLE = (
    *("a", "b", "x", "y", "leftshoulder", "rightshoulder", "lefttrigger", "righttrigger"),
    *("leftstick", "rightstick", "back", "start"),
)


def remap_lines(changes: Mapping[str, str], players: int = 4) -> dict[str, str]:
    """Return RetroArch's remap file for one system's changes. It reads that only at a start."""
    lines = {}
    for role, target in changes.items():
        if role in CHANGEABLE and target in TARGETS:
            for player in range(1, players + 1):
                key = f"input_player{player}_btn_{_RETROPAD[role]}"
                lines[key] = str(TARGETS[target][1])
    return lines


# --- Storage -----------------------------------------------------------------


@dataclass
class Store:
    """The mappings the player made, and the changes for single systems."""

    mappings: dict[str, Layout] = field(default_factory=dict)
    systems: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None) -> Store:
        try:
            data: Any = json.loads((path or paths.CONTROLLERS).read_text())
            mappings = {str(k): restore(v) for k, v in data["mappings"].items()}
            systems = {
                str(folder): {str(a): str(b) for a, b in changes.items() if b in TARGETS}
                for folder, changes in data["systems"].items()
            }
        except OSError, ValueError, KeyError, AttributeError, TypeError:
            return cls()
        return cls({k: v for k, v in mappings.items() if v}, systems)

    def save(self, path: Path | None = None) -> None:
        data = {
            "mappings": {key: store_layout(mapping) for key, mapping in self.mappings.items()},
            "systems": self.systems,
        }
        paths.write_atomic(path or paths.CONTROLLERS, json.dumps(data, indent=2) + "\n")


def write_profiles(
    folder: Path, found: Sequence[tuple[Device, Layout]], *, menu_toggle: bool = True
) -> None:
    """Write one RetroArch profile per controller model."""
    target = folder / "udev"
    target.mkdir(parents=True, exist_ok=True)
    for old in target.glob("tubeplay-*.cfg"):
        old.unlink()
    for number, (device, mapping) in enumerate(found):
        profile = to_retroarch(mapping, device)
        if not menu_toggle:
            profile = {
                key: value
                for key, value in profile.items()
                if not key.startswith("input_menu_toggle")
            }
        text = "".join(f'{key} = "{value}"\n' for key, value in profile.items())
        (target / f"tubeplay-{number}.cfg").write_text(text)


# --- The mapping screen ------------------------------------------------------


class Capture:
    """Turn the events of one device into the control the player used.

    A button counts when it is released, and an axis when it returns, so that
    one press never answers two questions.
    """

    def __init__(self, device: Device) -> None:
        self.device = device
        self.pending: Control | None = None

    def _rest(self, code: int) -> float:
        """Return where an axis stands when nobody touches it.

        A Bluetooth controller that has sent nothing yet reports zero, which
        can be the far end of a stick. The usual stick axes rest in the middle.
        """
        axis = self.device.axes[code]
        return (axis.low + axis.high) / 2 if code in (0, 1, 3, 4) else axis.value

    def _side(self, code: int, value: int) -> int:
        """Return -1, 0 or 1: how far an axis is from its rest position."""
        axis = self.device.axes[code]
        span = max(1, axis.high - axis.low)
        moved = (value - self._rest(code)) / span
        # A stick rests in the middle and moves half its range. A trigger rests
        # at one end and moves all of it.
        return 0 if abs(moved) < 0.3 else (1 if moved > 0 else -1)

    def feed(self, event: Event, role: str) -> Control | None:
        """Return the control once it was used and let go."""
        if event.kind == EV_KEY:
            if role in STICKS or event.value == 2:
                return None
            control = Control(EV_KEY, event.code)
            if event.value == 1 and self.pending is None:
                self.pending = control
            elif event.value == 0 and self.pending == control:
                self.pending = None
                return control
            return None
        if event.code not in self.device.axes:
            return None
        side = self._side(event.code, event.value)
        if side:
            if self.pending is None:
                self.pending = self._axis_control(event.code, side, role)
            return None
        if self.pending and self.pending.kind == EV_ABS and self.pending.code == event.code:
            control, self.pending = self.pending, None
            return control
        return None

    def _axis_control(self, code: int, side: int, role: str) -> Control:
        if evdev.is_hat(code):
            return Control(EV_ABS, code, side)
        if role in STICKS:
            return Control(EV_ABS, code, 0, inverted=side < 0)
        axis = self.device.axes[code]
        rests_low = self._rest(code) - axis.low < (axis.high - axis.low) * 0.2
        return Control(EV_ABS, code, 0 if rests_low else side)
