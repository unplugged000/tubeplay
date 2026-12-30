"""Let a game go first when other programs keep the processor busy."""

import sys

from gi.repository import Gio, GLib

# RealtimeKit allows down to -15. Sound servers use -11, too.
NICE = -11
TIMEOUT_MS = 1000


def raise_priority(thread: int) -> None:
    """Give a process's main thread priority. A game runs without it as well.

    Linux does not pass this on to new processes or threads, so it has to be the
    thread that does the work. RealtimeKit is a system service that may do this
    without a password. It refuses more than 25 threads for each user.
    """
    try:
        Gio.bus_get_sync(Gio.BusType.SYSTEM).call_sync(
            "org.freedesktop.RealtimeKit1",
            "/org/freedesktop/RealtimeKit1",
            "org.freedesktop.RealtimeKit1",
            "MakeThreadHighPriorityWithPID",
            GLib.Variant("(tti)", (thread, thread, NICE)),
            None,
            Gio.DBusCallFlags.NONE,
            TIMEOUT_MS,
            None,
        )
    except GLib.Error as error:
        print(f"The game runs without priority: {error.message}", file=sys.stderr)
