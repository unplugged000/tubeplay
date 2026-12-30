"""Translate gamepad inputs to X11 key events inside a PortMaster game's stage.

PortMaster keyboard-only games (such as Digger or Chocolate Keen) launch `$GPTOKEYB`
with a `.gptk` mapping file. Upstream `gptokeyb` writes to `/dev/uinput`, which would
reach the PC's desktop instead of `native/stage/tvstage.c`'s private Xvfb display. This
module reads tubeplay's own `PadClient` (with the player's controller mappings) and
injects key presses directly into `$DISPLAY` via XTest (`libXtst`).
"""

from __future__ import annotations

import ctypes
import os
import select
import signal
import sys
from pathlib import Path

from tubeplay.input.pads import PadClient, Tracker

# PortMaster .gptk role names -> tubeplay Tracker role names.
_GPTK_TO_ROLE: dict[str, str] = {
    "up": "dpup",
    "down": "dpdown",
    "left": "dpleft",
    "right": "dpright",
    "a": "a",
    "b": "b",
    "x": "x",
    "y": "y",
    "l1": "leftshoulder",
    "r1": "rightshoulder",
    "l2": "lefttrigger",
    "r2": "righttrigger",
    "l3": "leftstick",
    "r3": "rightstick",
    "start": "start",
    "back": "back",
    "select": "back",
    "left_analog_up": "lefty-",
    "left_analog_down": "lefty+",
    "left_analog_left": "leftx-",
    "left_analog_right": "leftx+",
    "right_analog_up": "righty-",
    "right_analog_down": "righty+",
    "right_analog_left": "rightx-",
    "right_analog_right": "rightx+",
}

# PortMaster .gptk key names -> X11 keysym names accepted by XStringToKeysym.
_GPTK_TO_KEYSYM: dict[str, str] = {
    "enter": "Return",
    "return": "Return",
    "space": "space",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "backspace": "BackSpace",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "shift": "Shift_L",
    "leftshift": "Shift_L",
    "rightshift": "Shift_R",
    "ctrl": "Control_L",
    "leftctrl": "Control_L",
    "rightctrl": "Control_R",
    "alt": "Alt_L",
    "leftalt": "Alt_L",
    "rightalt": "Alt_R",
    "capslock": "Caps_Lock",
    "minus": "minus",
    "equal": "equal",
    "comma": "comma",
    "dot": "period",
    "period": "period",
    "slash": "slash",
    "backslash": "backslash",
    "semicolon": "semicolon",
    "apostrophe": "apostrophe",
    "grave": "grave",
    "leftbrace": "bracketleft",
    "rightbrace": "bracketright",
    "pageup": "Page_Up",
    "pagedown": "Page_Down",
    "home": "Home",
    "end": "End",
    "insert": "Insert",
    "delete": "Delete",
    **{f"f{n}": f"F{n}" for n in range(1, 13)},
    **{f"kp{n}": f"KP_{n}" for n in range(10)},
    "kpenter": "KP_Enter",
}


def key_to_keysym(name: str) -> str:
    """Convert a PortMaster `.gptk` key name to an X11 keysym name, or empty if ignored."""
    cleaned = name.strip().strip('"').strip("'").lower()
    if not cleaned or cleaned in ("none", "disabled", '""'):
        return ""
    if cleaned in _GPTK_TO_KEYSYM:
        return _GPTK_TO_KEYSYM[cleaned]
    if len(cleaned) == 1 and cleaned.isalnum():
        return cleaned
    return ""


def parse_gptk(text: str) -> dict[str, str]:
    """Parse a `.gptk` file into `{tracker_role: x11_keysym}`."""
    bindings: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].split("//", 1)[0].strip()
        if not line or line.startswith("[") or "=" not in line:
            continue
        left, _, right = line.partition("=")
        role = _GPTK_TO_ROLE.get(left.strip().lower())
        if not role:
            continue
        keysym = key_to_keysym(right)
        if keysym:
            bindings[role] = keysym
    return bindings


def find_config(argv: list[str]) -> Path | None:
    """Return the `.gptk` path from `gptokeyb` command-line arguments, if any."""
    for i, arg in enumerate(argv):
        if arg == "-c" and i + 1 < len(argv):
            return Path(argv[i + 1])
        if arg.startswith("-c="):
            return Path(arg[3:])
    return None


class _XTest:
    """Thin ctypes wrapper around X11 + XTest key injection on `$DISPLAY`."""

    def __init__(self) -> None:
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xtst = ctypes.CDLL("libXtst.so.6")
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.x11.XConnectionNumber.argtypes = [ctypes.c_void_p]
        self.x11.XConnectionNumber.restype = ctypes.c_int
        self.x11.XStringToKeysym.argtypes = [ctypes.c_char_p]
        self.x11.XStringToKeysym.restype = ctypes.c_ulong
        self.x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.x11.XKeysymToKeycode.restype = ctypes.c_uint
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.xtst.XTestFakeKeyEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_ulong,
        ]
        self.dpy = self.x11.XOpenDisplay(None)
        if not self.dpy:
            raise OSError("cannot open X11 display")
        self.fd = int(self.x11.XConnectionNumber(self.dpy))

    def keycode(self, keysym_name: str) -> int:
        sym = self.x11.XStringToKeysym(keysym_name.encode())
        if not sym:
            return 0
        return int(self.x11.XKeysymToKeycode(self.dpy, sym))

    def send(self, code: int, *, down: bool) -> None:
        self.xtst.XTestFakeKeyEvent(self.dpy, code, int(down), 0)
        self.x11.XFlush(self.dpy)

    def close(self) -> None:
        if self.dpy:
            self.x11.XCloseDisplay(self.dpy)
            self.dpy = None


def run(bindings: dict[str, str]) -> int:
    """Translate controller events into XTest key presses until stopped or display closes."""
    if not bindings or not os.environ.get("DISPLAY"):
        return 0
    if host_config := os.environ.get("TUBEPLAY_CONFIG_HOME"):
        os.environ["XDG_CONFIG_HOME"] = host_config
    try:
        xtest = _XTest()
    except OSError:
        return 0
    role_codes = {role: code for role, sym in bindings.items() if (code := xtest.keycode(sym)) != 0}
    if not role_codes:
        xtest.close()
        return 0

    stop = False

    def handle_stop(*_: object) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    client = PadClient()
    tracker = Tracker()
    held: dict[int, int] = {}
    poller = select.poll()
    poller.register(client.fd, select.POLLIN | select.POLLHUP)
    poller.register(xtest.fd, select.POLLERR | select.POLLHUP)

    try:
        while not stop and client.alive:
            try:
                ready = poller.poll(250)
            except InterruptedError:
                continue
            for fd, mask in ready:
                if fd == xtest.fd and mask & (select.POLLERR | select.POLLHUP):
                    stop = True
                    break
                if fd == client.fd:
                    _, events = client.read()
                    for pad, event in events:
                        for role, pressed in tracker.feed(pad, event):
                            keycode = role_codes.get(role)
                            if keycode is None:
                                continue
                            before = held.get(keycode, 0)
                            after = before + 1 if pressed else max(0, before - 1)
                            held[keycode] = after
                            if before == 0 and after > 0:
                                xtest.send(keycode, down=True)
                            elif before > 0 and after == 0:
                                xtest.send(keycode, down=False)
    finally:
        for code, count in held.items():
            if count > 0:
                xtest.send(code, down=False)
        client.close()
        xtest.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    config = find_config(args)
    if config is None or not config.is_file():
        return 0
    try:
        text = config.read_text(errors="replace")
    except OSError:
        return 0
    return run(parse_gptk(text))


if __name__ == "__main__":
    sys.exit(main())
