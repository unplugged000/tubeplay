"""Keep the PC from locking by itself during a session.

GNOME locks the PC after some minutes without a key or the mouse, and a controller
does not count. It takes a borrowed TV back for that, and the game ends. The TV
browser's window keeps the PC unlocked, as every SDL window does, but it is closed
while a game has the TV.

GNOME keeps the promise only as long as the program that asked is connected. So a
session that dies leaves nothing behind.
"""

import sys

from gi.repository import Gio, GLib

_NAME = "org.gnome.SessionManager"
_PATH = "/org/gnome/SessionManager"
# Falling asleep by itself, and counting as idle, which locks the PC.
_SUSPEND, _IDLE = 4, 8
TIMEOUT_MS = 1000


class Unlocked:
    """GNOME's promise not to lock the PC by itself. A game runs without it as well."""

    def __init__(self) -> None:
        self.promise: int | None = None
        # It closes as soon as nobody holds it, and the promise ends with it.
        self.bus: Gio.DBusConnection | None = None

    def _ask(self, method: str, arguments: GLib.Variant) -> GLib.Variant | None:
        self.bus = self.bus or Gio.bus_get_sync(Gio.BusType.SESSION)
        flags = Gio.DBusCallFlags.NO_AUTO_START
        return self.bus.call_sync(
            _NAME, _PATH, _NAME, method, arguments, None, flags, TIMEOUT_MS, None
        )

    def start(self) -> None:
        if self.promise is not None:
            return
        wish = ("tubeplay", 0, "Games are running on the TV", _SUSPEND | _IDLE)
        try:
            answer = self._ask("Inhibit", GLib.Variant("(susu)", wish))
        except GLib.Error as error:
            print(f"The PC may lock during a game: {error.message}", file=sys.stderr)
            return
        if answer is not None:
            (self.promise,) = answer.unpack()

    def stop(self) -> None:
        promise, self.promise = self.promise, None
        if promise is None:
            return
        try:
            self._ask("Uninhibit", GLib.Variant("(u)", (promise,)))
        except GLib.Error as error:
            print(f"The PC stays unlocked until tubeplay ends: {error.message}", file=sys.stderr)
