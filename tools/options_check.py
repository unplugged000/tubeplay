"""List a core's options, and compare them with the lists in option_lists.py.

    python3 tools/options_check.py            # check every core that is installed
    python3 tools/options_check.py SYSTEM     # list the options of a system's core

It asks the core itself, without a game and without a window.
"""

import ctypes
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from tubeplay.games.cores import Cores
from tubeplay.games.systems import BY_FOLDER, SYSTEMS, System

GET_CORE_OPTIONS_VERSION, SET_VARIABLES = 52, 16
Options = dict[str, tuple[str, list[str]]]


class Variable(ctypes.Structure):
    _fields_ = (("key", ctypes.c_char_p), ("value", ctypes.c_char_p))


def ask(core: Path) -> None:
    """Print a core's options as key, name and values. The first is its default."""

    seen = False

    def environment(command: int, data: int) -> bool:
        nonlocal seen
        if command == GET_CORE_OPTIONS_VERSION:
            ctypes.c_uint.from_address(data).value = 0
            return True
        if command == SET_VARIABLES and data:
            entry = ctypes.cast(data, ctypes.POINTER(Variable))
            at, seen = 0, True
            while entry[at].key:
                name, _, values = (entry[at].value or b"").decode().partition("; ")
                print(entry[at].key.decode(), name, values, sep="\t", flush=True)
                at += 1
            return True
        return False

    kind = ctypes.CFUNCTYPE(ctypes.c_bool, ctypes.c_uint, ctypes.c_void_p)
    callback = kind(environment)
    library = ctypes.CDLL(str(core))
    library.retro_set_environment(callback)
    if not seen:
        library.retro_init()


def options_of(system: System) -> Options:
    """Ask in a process of its own, because some cores crash without a game."""
    command = [sys.executable, __file__, "--ask", str(Cores().path(system.core))]
    text = subprocess.run(command, capture_output=True, text=True, check=False).stdout
    found: Options = {}
    for line in text.splitlines():
        key, name, values = (*line.split("\t"), "", "")[:3]
        found[key] = (name, values.split("|"))
    return found


def problems(system: System, found: Options) -> list[str]:
    """Return what option_lists.py names and the core does not have."""
    wanted = [(key, value) for key, value in system.options.items()]
    for option in system.offered:
        wanted += [pair for more in option.also.values() for pair in more.items()]
        if not option.controller and "*" not in option.key:
            wanted += [(option.key, value) for value in option.values]
    return [
        f"{key} = {value}"
        for key, value in wanted
        if key not in found or value not in found[key][1]
    ]


def main() -> None:
    if sys.argv[1:2] == ["--ask"]:
        ask(Path(sys.argv[2]))
        return
    if len(sys.argv) > 1:
        for key, (name, values) in options_of(BY_FOLDER[sys.argv[1]]).items():
            print(f"{key}\n    {name}: {' | '.join(values)}")
        return
    good = True
    for system in SYSTEMS:
        if not Cores().installed(system.core):
            print(f"--  {system.folder}: the {system.core} core is not installed")
            continue
        found = options_of(system)
        if not found:
            print(f"--  {system.folder}: the {system.core} core names its options only in a game")
            continue
        wrong = problems(system, found)
        good &= not wrong
        print("BAD" if wrong else "ok ", system.folder, f"{len(found)} options", *wrong)
    raise SystemExit(0 if good else 1)


if __name__ == "__main__":
    main()
