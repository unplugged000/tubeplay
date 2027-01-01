"""The player's settings."""

import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from tubeplay.base import paths
from tubeplay.base.timing import TvLimits, TvSignal

# The choices for the screen saver in minutes. 0 is never.
SAVER_MINUTES = (0, 1, 3, 5, 10, 15)


class Handheld(StrEnum):
    """How a handheld's picture uses the screen."""

    ORIGINAL = "original"
    FULL = "full"
    STRETCHED = "stretched"


class Scaler(StrEnum):
    """How a handheld's full-screen picture is scaled onto the TV's lines."""

    BOX = "box"
    SHARP = "sharp"
    FSR = "fsr"


# What each handheld scaler is called, and what it does. Shown in the PC app and on the TV.
SCALER_CHOICES = {
    Scaler.BOX: ("Box (even)", "Even brightness, softer vertical edges"),
    Scaler.SHARP: ("Sharp (Lanczos)", "Crisper vertical edges with anti-ringing"),
    Scaler.FSR: ("Edge-adaptive (FSR)", "Sharpens diagonals and edges cleanly"),
}


class Filter(StrEnum):
    """An analog filter. Its place in this list is its number in data/filter.slang."""

    OFF = "off"
    SNES_COMPOSITE = "snes-composite"
    GENESIS_COMPOSITE = "genesis-composite"
    GENESIS_NOTCH_LOW = "genesis-notch-low"
    NTSC_NOTCH_LOW = "ntsc-notch-low"


# What each filter is called, and what it does. Shown in the PC app and on the TV.
FILTER_CHOICES = {
    Filter.OFF: ("Off", ""),
    Filter.SNES_COMPOSITE: ("SNES Composite", "Slightly soft. Colors bleed"),
    Filter.GENESIS_COMPOSITE: ("Genesis Composite", "Blends dithering. Colors bleed"),
    Filter.GENESIS_NOTCH_LOW: ("Genesis Notch + Low", "Blends dithering. Colors stay sharp"),
    Filter.NTSC_NOTCH_LOW: ("NTSC Notch + Low", "Soft as composite. Colors stay sharp"),
}
CORE_FILTER_ON = "Off: the core's own filter is on"


class Scheme(StrEnum):
    """A color scheme of the TV browser and the in-game menu. See screens/palettes.py."""

    TUBEPLAY = "tubeplay"
    # Video tapes.
    FUJI = "fuji"
    KODAK = "kodak"
    MAXELL = "maxell"
    MEMOREX = "memorex"
    SONY = "sony"
    TDK = "tdk"
    # Consoles.
    NES = "nes"
    SNES = "snes"
    SUPER_FAMICOM = "super-famicom"
    N64 = "n64"
    GAME_BOY = "game-boy"
    VIRTUAL_BOY = "virtual-boy"
    MASTER_SYSTEM = "master-system"
    GENESIS = "genesis"
    MEGA_DRIVE = "mega-drive"
    DREAMCAST = "dreamcast"
    PLAYSTATION = "playstation"


class Audio(StrEnum):
    """Where the sound of a session goes."""

    TV = "tv"
    PC = "pc"


@dataclass(frozen=True)
class PictureArea:
    """The part of the CRT mode that the picture uses."""

    shift_x: int = 0  # Thousandths of the width; positive moves right.
    shift_y: int = 0  # TV lines; positive moves down.
    width: int = 100  # Percent.
    height: int = 240  # TV lines.


@dataclass(frozen=True)
class Settings:
    library: str = str(Path.home() / "tubeplay")
    width: int = 2560
    audio: Audio = Audio.TV
    # PipeWire's name of the output for sound on the PC. Empty: Ubuntu's choice.
    pc_sink: str = ""
    volume: int = 100  # Percent of the TV's sound output. Above 100 is gain.
    # Percent of what a game asks of the controller's motors. Many ask for everything.
    rumble: int = 50
    signal: TvSignal = field(default_factory=TvSignal)
    # The same for 50 Hz modes, on a TV that shows those elsewhere. None: as
    # `signal`. See timing.SLOW_LINES.
    signal_50: TvSignal | None = None
    area: PictureArea = field(default_factory=PictureArea)
    limits: TvLimits = field(default_factory=TvLimits)
    gba_picture: Handheld = Handheld.ORIGINAL
    gb_picture: Handheld = Handheld.ORIGINAL
    handheld_scaler: Scaler = Scaler.BOX
    # Of a game with too many lines: most exact, or all blended, which ripples less.
    sharp: bool = True
    # The analog filter of each system that has one, by the system's folder.
    filters: dict[str, Filter] = field(default_factory=dict)
    # The systems with their second emulator, by the system's folder. See systems.py.
    emulators: dict[str, str] = field(default_factory=dict)
    run_ahead: bool = True
    direct: bool = True
    # Time frames by the TV's real refresh, not by the driver's late reports.
    real_refresh: bool = True
    # The colors of the TV browser and the in-game menu.
    scheme: Scheme = Scheme.TUBEPLAY
    # Minutes until a picture that stands still goes dark. 0: never. See saver.py.
    screen_saver: int = 5
    # For tubeplay's developers: take over changes in its code. See live.py.
    live_code: bool = False


DEFAULT_LIBRARY = Path(Settings().library)
# As far as the porches of a 60 Hz, 240-line mode allow. See timing.py.
SIGNAL_X, SIGNAL_Y = (-57, 24), (-9, 1)
SIGNAL_WIDTH = (80, 100)
# The TV's volume in percent, lowest and highest.
VOLUME = (10, 150)
RUMBLE = (0, 100)
# A 50 Hz mode has more lines above and below its picture. An EDID cannot
# say more than 63 lines before the sync pulse, which ends the way up.
SIGNAL_Y_50 = (-35, 27)


def _clamped(value: object, low: float, high: float, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != value:  # NaN
        return default
    return min(max(value, low), high)


def _choice[T: StrEnum](kind: type[T], value: object, default: T) -> T:
    return next((choice for choice in kind if choice.value == value), default)


def _minutes(value: object, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in SAVER_MINUTES:
        return default
    return value


def _signal(value: dict[str, Any], down: tuple[int, int]) -> TvSignal:
    return TvSignal(
        int(_clamped(value.get("x"), *SIGNAL_X, 0)),
        int(_clamped(value.get("y"), *down, 0)),
        int(_clamped(value.get("width"), *SIGNAL_WIDTH, 100)),
    )


def _filters(value: object) -> dict[str, Filter]:
    stored = value if isinstance(value, dict) else {}
    chosen = {str(folder): _choice(Filter, name, Filter.OFF) for folder, name in stored.items()}
    return {folder: name for folder, name in chosen.items() if name is not Filter.OFF}


def _emulators(value: object) -> dict[str, str]:
    stored = value if isinstance(value, dict) else {}
    return {str(folder): str(name) for folder, name in stored.items()}


def parse(data: dict[str, Any]) -> Settings:
    """Build settings from stored data. A bad value falls back to its default."""
    base = Settings()
    area = data.get("area") if isinstance(data.get("area"), dict) else {}
    limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
    assert isinstance(area, dict) and isinstance(limits, dict)  # noqa: S101
    low = _clamped(limits.get("min_refresh"), 48.0, 60.0, base.limits.min_refresh)
    high = _clamped(limits.get("max_refresh"), 60.0, 65.0, base.limits.max_refresh)
    library = data.get("library")
    shift_x = int(_clamped(area.get("shift_x"), -150, 150, 0))
    shift_y = int(_clamped(area.get("shift_y"), -40, 40, 0))
    signal = data.get("signal")
    if not isinstance(signal, dict):
        # Settings from before the signal could move: centre with the signal
        # what was centred by cutting the picture.
        signal = {"x": shift_x, "y": shift_y}
        shift_x -= int(_clamped(shift_x, *SIGNAL_X, 0))
        shift_y -= int(_clamped(shift_y, *SIGNAL_Y, 0))
    slow = data.get("signal_50")
    return Settings(
        library=library if isinstance(library, str) and library else base.library,
        width=3840 if data.get("width") == 3840 else 2560,
        audio=_choice(Audio, data.get("audio"), base.audio),
        pc_sink=sink if isinstance(sink := data.get("pc_sink"), str) else "",
        volume=int(_clamped(data.get("volume"), *VOLUME, base.volume)),
        rumble=int(_clamped(data.get("rumble"), *RUMBLE, base.rumble)),
        signal=_signal(signal, SIGNAL_Y),
        signal_50=_signal(slow, SIGNAL_Y_50) if isinstance(slow, dict) else None,
        area=PictureArea(
            shift_x=shift_x,
            shift_y=shift_y,
            width=int(_clamped(area.get("width"), 60, 100, 100)),
            height=int(_clamped(area.get("height"), 180, 288, 240)),
        ),
        limits=TvLimits(low, high, int(_clamped(limits.get("max_lines"), 240, 288, 240))),
        gba_picture=_choice(Handheld, data.get("gba_picture"), base.gba_picture),
        gb_picture=_choice(Handheld, data.get("gb_picture"), base.gb_picture),
        handheld_scaler=_choice(Scaler, data.get("handheld_scaler"), base.handheld_scaler),
        sharp=data.get("sharp") is not False,
        filters=_filters(data.get("filters")),
        emulators=_emulators(data.get("emulators")),
        run_ahead=data.get("run_ahead") is not False,
        direct=data.get("direct") is not False,
        real_refresh=data.get("real_refresh") is not False,
        scheme=_choice(Scheme, data.get("scheme"), base.scheme),
        screen_saver=_minutes(data.get("screen_saver"), base.screen_saver),
        live_code=data.get("live_code") is True,
    )


def load(path: Path | None = None) -> Settings:
    try:
        data = json.loads((path or paths.SETTINGS).read_text())
    except OSError, ValueError:
        return Settings()
    return parse(data) if isinstance(data, dict) else Settings()


def save(settings: Settings, path: Path | None = None) -> None:
    paths.write_atomic(path or paths.SETTINGS, json.dumps(asdict(settings), indent=2) + "\n")


def _merged(old: Any, new: Any, now: Any) -> Any:
    """Return `now` with what differs between `old` and `new`, entry by entry."""
    if not (isinstance(old, dict) and isinstance(new, dict) and isinstance(now, dict)):
        return now if new == old else new
    entries = {name: _merged(old.get(name), new.get(name), now.get(name)) for name in now | new}
    return {name: value for name, value in entries.items() if value is not None}


def save_changes(before: Settings, after: Settings) -> Settings:
    """Save what differs between the two. Return all settings as the file has them now.

    The PC app and the session both save, and hear of each other's changes a moment
    later. A whole copy would undo those. See tests/test_settings_orders.py.
    """
    merged = parse(_merged(asdict(before), asdict(after), asdict(load())))
    save(merged)
    return merged
