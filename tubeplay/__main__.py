"""tubeplay's command line.

python3 -m tubeplay             open the PC app
python3 -m tubeplay session     run a session on the TV, without the PC app
python3 -m tubeplay window      show the TV browser in a window on the PC monitor
python3 -m tubeplay signal      show which modes the TV output offers, then switch it off
python3 -m tubeplay lag         measure input lag on the TV
python3 -m tubeplay cheats      download the cheat database
"""

import argparse
import signal
import sys


def main() -> int:
    parser = argparse.ArgumentParser(prog="tubeplay", description=__doc__)
    parser.add_argument(
        "command",
        nargs="?",
        choices=("setup", "session", "window", "signal", "lag", "cheats", "pads", "awake"),
    )
    parser.add_argument("--follow", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.command in ("session", "window"):
        from tubeplay.screens.tv import run_session

        return run_session(windowed=options.command == "window", follow=options.follow)
    if options.command == "pads":  # Internal: see pads.py.
        from tubeplay.input.pads import main as pads

        return pads()
    if options.command == "cheats":
        from tubeplay.games.cheats import main as cheats

        return cheats()
    if options.command == "awake":
        from tubeplay.play.awake import main as awake

        return awake()
    # These have the TV on, too, and switch it off on their way out.
    for name in (signal.SIGTERM, signal.SIGHUP):
        if options.command in ("signal", "lag"):
            signal.signal(name, lambda *_: sys.exit(1))
    if options.command == "signal":
        from tubeplay.play.session import check_signal

        return check_signal()
    if options.command == "lag":
        from tubeplay.play.lag import main as lag

        return lag()
    from tubeplay.screens.setup import main as setup

    return setup()


if __name__ == "__main__":
    sys.exit(main())
