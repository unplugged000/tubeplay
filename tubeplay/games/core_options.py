"""The core options a player can change during a game, and where they are kept.

`option_lists.py` lists them. RetroArch shows them in its menu and writes the
player's choices to a file per system. native/libretro/coreoptions.c keeps every other
option of the core out of the menu.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from tubeplay.base import paths
from tubeplay.games.library import Game
from tubeplay.games.option_lists import Option
from tubeplay.games.systems import System

# The entry of the in-game menu that starts the game again with the new choice.
# Its Console Reset is not enough: the core and its options stay as they are.
RELAUNCH = " (Relaunch)"


@dataclass(frozen=True)
class LiveOption:
    """One core option as resolved by native/libretro/coreoptions.c for the running game."""

    key: str
    label: str
    default: str
    values: tuple[tuple[str, str], ...]
    info: str = ""
    restart: bool = False


def choices_file(system: System) -> Path:
    """Return the file with the player's choices for all games of a system."""
    return paths.CORE_OPTIONS / f"{system.emulator or system.folder}.cfg"


def game_choices_file(game: Game, core_title: str) -> Path:
    """Return the per-game override file for one game."""
    return paths.CORE_OPTIONS / core_title / f"{game.name}.opt"


def _choice_files(game: Game, core_title: str) -> tuple[Path, Path, Path]:
    """Return the three option files RetroArch checks, in precedence order."""
    folder = paths.CORE_OPTIONS / core_title
    parent = game.folder[-1] if game.folder else game.system.folder
    return folder / f"{game.name}.opt", folder / f"{parent}.opt", choices_file(game.system)


def entries(fixed: Mapping[str, str], offered: Sequence[Option]) -> str:
    """Return the file that native/libretro/coreoptions.c reads."""
    rows: list[tuple[str, ...]] = [("fixed", key, value) for key, value in fixed.items()]
    for option in offered:
        after = RELAUNCH if option.restart else ""
        flags = "r" * option.restart + "d" * option.controller + "c" * option.cable
        texts = (option.label, after) if "*" in option.key else (option.label + after, option.info)
        rows.append(("offer", option.key, option.default, flags, *texts))
        for value, name in option.values.items():
            rows.append(("value", value, name))
            rows += [("also", *pair) for pair in option.also.get(value, {}).items()]
    if any("\t" in part or "\n" in part for row in rows for part in row):
        raise ValueError("a core option holds a tab or a line break")
    return "".join("\t".join(row) + "\n" for row in rows)


def _saved(path: Path) -> dict[str, str] | None:
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return None
    return dict(re.findall(r'^(\S+) = "(.*)"$', text, re.MULTILINE))


def active(game: Game, core_title: str) -> dict[str, str]:
    """Return the value each offered option will have when a game starts.

    RetroArch reads one file only: the game's, or its folder's, or the system's.
    """
    files = _choice_files(game, core_title)
    saved = next((found for path in files if (found := _saved(path)) is not None), {})
    return {
        option.key: value
        if (value := saved.get(option.key)) is not None and value in option.values
        else option.default
        for option in game.system.offered
    }


def stated_rate(system: System, choices: Mapping[str, str]) -> float | None:
    """Return the refresh rate that the choices lead to, if they decide it."""
    rates = (option.rates.get(choices.get(option.key, "")) for option in system.offered)
    return next((rate for rate in rates if rate is not None), None)


def fills_tv(system: System, choices: Mapping[str, str]) -> bool:
    """Return whether a handheld's core draws a picture made for a TV."""
    return any(choices.get(option.key) in option.for_tv for option in system.offered)


def cable_filter_on(system: System, choices: Mapping[str, str]) -> bool:
    """Return whether the core imitates a video cable itself."""
    return any(
        option.cable and choices.get(option.key) in set(option.values) - {option.default}
        for option in system.offered
    )


def saved_cable_filter_on(system: System) -> bool:
    """Return the same for the choices that all games of a system share."""
    return cable_filter_on(system, _saved(choices_file(system)) or {})


def saved_map(game: Game, core_title: str) -> tuple[dict[str, str], bool]:
    """Return the active saved key/value pairs and whether they are per-game."""
    per_game, folder_file, system_file = _choice_files(game, core_title)
    if (found := _saved(per_game)) is not None:
        return found, True
    if (found := _saved(folder_file)) is not None:
        return found, False
    return _saved(system_file) or {}, False


def read_live_options(path: Path, fallback: Sequence[Option]) -> list[LiveOption]:
    """Read options resolved by native/libretro/coreoptions.c, falling back to `fallback`."""
    parsed: list[LiveOption] = []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        lines = []
    current: tuple[str, str, str, bool, str] | None = None
    values: list[tuple[str, str]] = []

    def finish() -> None:
        if current is not None and values:
            key, default, label, restart, info = current
            parsed.append(LiveOption(key, label, default, tuple(values), info, restart))

    for line in lines:
        parts = line.split("\t")
        if parts[0] == "option" and len(parts) >= 6:
            finish()
            current = (parts[1], parts[2], parts[4], parts[3] == "1", parts[5])
            values = []
        elif parts[0] == "value" and len(parts) >= 3 and current is not None:
            values.append((parts[1], parts[2]))
    finish()
    if parsed:
        return parsed
    return [
        LiveOption(
            option.key,
            option.label + (RELAUNCH if option.restart else ""),
            option.default,
            tuple(option.values.items()),
            option.info,
            option.restart,
        )
        for option in fallback
        if "*" not in option.key and option.values
    ]


def write_live_choices(path: Path, choices: Mapping[str, str]) -> None:
    """Write live key/value pairs for native/libretro/coreoptions.c."""
    text = "".join(f"{key}\t{value}\n" for key, value in choices.items())
    paths.write_atomic(path, text)


def _format_cfg(values: Mapping[str, str]) -> str:
    return "".join(f'{key} = "{value}"\n' for key, value in sorted(values.items()))


def save_choices(
    game: Game,
    core_title: str,
    options: Sequence[LiveOption],
    choices: Mapping[str, str],
    *,
    per_game: bool,
) -> None:
    """Persist core option choices to the per-game or per-system file."""
    if per_game:
        path = game_choices_file(game, core_title)
        paths.write_atomic(path, _format_cfg(choices))
        return
    path = choices_file(game.system)
    existing = _saved(path) or {}
    defaults = {opt.key: opt.default for opt in options}
    merged = {**existing, **choices}
    kept = {key: value for key, value in merged.items() if defaults.get(key) != value}
    if kept:
        paths.write_atomic(path, _format_cfg(kept))
    else:
        path.unlink(missing_ok=True)


def clear_game_choices(game: Game, core_title: str) -> None:
    """Remove a game's own override file so it falls back to system choices."""
    game_choices_file(game, core_title).unlink(missing_ok=True)


def forget_defaults(system: System) -> None:
    """Keep only what the player changed.

    RetroArch also writes the values that nobody touched. Left there, they
    would hide a default that a later version of tubeplay improves.
    """
    path = choices_file(system)
    saved = _saved(path)
    if saved is None:
        return
    defaults = {option.key: option.default for option in system.offered}
    families = tuple(key.removesuffix("*") for key in defaults if key.endswith("*"))
    kept = {
        key: value
        for key, value in saved.items()
        if defaults.get(key, value) != value or (families and key.startswith(families))
    }
    if kept:
        paths.write_atomic(path, "".join(f'{key} = "{value}"\n' for key, value in kept.items()))
    else:
        path.unlink()
