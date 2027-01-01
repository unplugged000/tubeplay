"""The TV browser's window, and what the player presses."""

import ctypes
import math
import select
import time
from enum import Enum, auto
from typing import Any

from tubeplay.base import sdl
from tubeplay.crt.picture import Area
from tubeplay.input.pads import Pad, PadClient, Tracker
from tubeplay.screens.draw import HEIGHT, WIDTH, Scene
from tubeplay.screens.palettes import Colour


class Action(Enum):
    """What a button does. It is here because live.py never replaces this file's code: a
    press then still means the same to a menu with new code."""

    UP = auto()
    DOWN = auto()
    PAGE_UP = auto()  # Left.
    PAGE_DOWN = auto()  # Right.
    LETTER_UP = auto()
    LETTER_DOWN = auto()
    CONFIRM = auto()
    BACK = auto()
    FAVORITE = auto()
    REMOVE = auto()
    EMULATOR = auto()
    MENU = auto()


REPEAT_DELAY, REPEAT_EVERY = 0.4, 0.05
# A held Up or Down moves faster the longer it is held: the first rows can be
# counted, and a long list still comes to its end. These are the rows in a
# second at first and at last, and the seconds from the one to the other.
SLOWEST, FASTEST, FASTEST_AFTER = 10.0, 40.0, 3.0
# Left and Right repeat slowly on a setting: a step of the volume is 5%.
VALUE_REPEAT = 0.15

_ROLES = {
    "a": Action.BACK,
    "b": Action.CONFIRM,
    "x": Action.EMULATOR,
    "y": Action.FAVORITE,
    "back": Action.REMOVE,
    "leftshoulder": Action.LETTER_UP,
    "rightshoulder": Action.LETTER_DOWN,
    "dpup": Action.UP,
    "dpdown": Action.DOWN,
    "dpleft": Action.PAGE_UP,
    "dpright": Action.PAGE_DOWN,
    "lefty-": Action.UP,
    "lefty+": Action.DOWN,
    "leftx-": Action.PAGE_UP,
    "leftx+": Action.PAGE_DOWN,
}
_KEYS = {
    0x0D: Action.CONFIRM,
    0x08: Action.BACK,
    0x1B: Action.MENU,
    0x40000052: Action.UP,
    0x40000051: Action.DOWN,
    0x40000050: Action.PAGE_UP,
    0x4000004F: Action.PAGE_DOWN,
    0x4000004B: Action.LETTER_UP,  # Page Up.
    0x4000004E: Action.LETTER_DOWN,  # Page Down.
    0x4000003B: Action.EMULATOR,  # F2.
    0x40000049: Action.FAVORITE,  # Insert.
    0x7F: Action.REMOVE,  # Delete.
}
_SIDES = {Action.PAGE_UP, Action.PAGE_DOWN}
_REPEATING = {Action.UP, Action.DOWN, Action.LETTER_UP, Action.LETTER_DOWN, *_SIDES}
# The buttons that close the in-game menu. The game has them too, so it runs
# again only when they are let go. A button that is held longer than this is
# held for the game.
_CLOSING = {"a", "b", "back", "start"}
LET_GO_SECONDS = 1.0


class Window:
    """A window that fills the TV, with a 320x240 picture inside the picture area."""

    def __init__(self, library: Any, *, windowed: bool) -> None:
        self.sdl = library
        sdl.check(library, library.SDL_Init(sdl.INIT_VIDEO))
        properties, set_number = library.SDL_CreateProperties(), library.SDL_SetNumberProperty
        library.SDL_SetStringProperty(properties, b"SDL.window.create.title", b"tubeplay")
        if windowed:
            set_number(properties, b"SDL.window.create.width", 960)
            set_number(properties, b"SDL.window.create.height", 720)
        else:
            # The preloaded library puts the window on the TV before it appears.
            # The coordinates tell SDL what to expect.
            place = sdl.shortest_display(library)
            set_number(properties, b"SDL.window.create.x", place.x)
            set_number(properties, b"SDL.window.create.y", place.y)
            library.SDL_SetBooleanProperty(properties, b"SDL.window.create.fullscreen", True)
        self.window = library.SDL_CreateWindowWithProperties(properties)
        sdl.check(library, self.window)
        self.renderer = library.SDL_CreateRenderer(self.window, None)
        sdl.check(library, self.renderer)
        # Drawing happens only when something changes, so it need not wait.
        library.SDL_SetRenderVSync(self.renderer, 0)
        library.SDL_DisableScreenSaver()
        if not windowed:
            library.SDL_HideCursor()

    def close(self) -> None:
        self.sdl.SDL_DestroyRenderer(self.renderer)
        self.sdl.SDL_DestroyWindow(self.window)
        self.sdl.SDL_Quit()

    def size(self) -> tuple[int, int]:
        """Return the dots and the rows of the window. On the TV, a row is a line."""
        width, height = ctypes.c_int(), ctypes.c_int()
        self.sdl.SDL_GetWindowSizeInPixels(self.window, ctypes.byref(width), ctypes.byref(height))
        return max(1, width.value), max(1, height.value)

    def show(self, scene: Scene, area: Area, rows: float) -> None:
        """Draw a scene. `area` is in TV lines, and the window has `rows` rows for each."""
        across, down = area.width / WIDTH, area.height / HEIGHT * rows
        left, top = float(area.x), area.y * rows
        # The font keeps one font line per TV line, even in a shorter area.
        whole = max(1, round(down))
        for kind, *part in scene.parts:
            match kind:
                case "fill":
                    self._colour((0, 0, 0))
                    self.sdl.SDL_RenderClear(self.renderer)
                    self._box(left, top, WIDTH * across, HEIGHT * down, part[0])
                case "box":
                    x, y, width, height, colour, preview = part
                    start, wide = left + x * across, width * across
                    upper, lower = round(top + y * down), round(top + (y + height) * down)
                    if preview is not None:
                        (right, lines, share), dots = preview, float(self.size()[0])
                        start = dots / 2 + (start - dots / 2) * share + right / 1000 * dots
                        wide *= share
                        upper, lower = upper + round(lines * rows), lower + round(lines * rows)
                    self._box(start, upper, wide, max(1, lower - upper), colour)
                case "text":
                    x, y, text, colour, letter = part
                    scale = across * letter / 8
                    self._colour(colour)
                    self.sdl.SDL_SetRenderScale(self.renderer, scale, float(whole))
                    at = left / scale + x * 8 / letter, round(top + y * down) / whole
                    self.sdl.SDL_RenderDebugText(self.renderer, *at, text.encode())
                    self.sdl.SDL_SetRenderScale(self.renderer, 1.0, 1.0)
        self.sdl.SDL_RenderPresent(self.renderer)

    def _colour(self, colour: Colour) -> None:
        self.sdl.SDL_SetRenderDrawColor(self.renderer, *colour, 255)

    def _box(self, x: float, y: float, width: float, height: float, colour: Colour) -> None:
        """Draw a box on whole rows, so that no edge falls between two TV lines."""
        self._colour(colour)
        rect = sdl.FRect(x, round(y), width, max(1, round(y + height) - round(y)))
        self.sdl.SDL_RenderFillRect(self.renderer, ctypes.byref(rect))


def repeat_pause(action: Action, repeating: float, *, on_setting: bool = False) -> float:
    """Return the seconds until a held action repeats again.

    `repeating` is how long it has been repeating, in seconds. Only Up and
    Down speed up: a page or a letter is a long way already. `on_setting`
    says that the cursor stands on a setting, which Left and Right change.
    """
    if on_setting and action in _SIDES:
        return VALUE_REPEAT
    if action not in (Action.UP, Action.DOWN):
        return REPEAT_EVERY
    part = min(1.0, max(0.0, repeating) / FASTEST_AFTER)
    return 1 / (SLOWEST + (FASTEST - SLOWEST) * part * math.sqrt(part))


class Inputs:
    """Turn controllers and the keyboard into actions, with repeat while held.

    The controllers arrive from a process of their own, so nothing here waits
    for one. See pads.py.
    """

    def __init__(self, library: Any) -> None:
        self.sdl, self.client, self.tracker = library, PadClient(), Tracker()
        self.held: Action | None = None
        # When the held action repeats next, and when it began to repeat.
        self.next_repeat = self.repeats_from = 0.0
        # The cursor stands on a setting. See `repeat_pause`.
        self.on_setting = False
        # Something was pressed, with or without a meaning here. See saver.py.
        self.touched = False
        # The window has appeared, or has lost its picture, or has another size. Whoever
        # draws it again takes this back.
        self.window_changed = False
        # The controllers that were pressed since the last game ended, and
        # whether one of them went away.
        self.used: set[int] = set()
        self.lost_pad = self.lost_meanwhile = False

    @property
    def pads(self) -> list[Pad]:
        return self.client.pads

    def _press(self, action: Action) -> Action:
        if action in _REPEATING:
            self.held = action
            self.next_repeat = self.repeats_from = time.monotonic() + REPEAT_DELAY
        return action

    def _let_go(self, action: Action | None) -> None:
        if action is self.held:
            self.held = None

    def _keyboard(self) -> tuple[list[Action], bool]:
        actions: list[Action] = []
        event = sdl.Event()
        while self.sdl.SDL_PollEvent(ctypes.byref(event)):
            if event.type == sdl.QUIT:
                # When the desktop is gone, SDL reports this without end.
                return actions, True
            if event.type == sdl.KEY_DOWN_EVENT:
                self.touched = True
                if event.key.key in _KEYS and not event.key.repeat:
                    actions.append(self._press(_KEYS[event.key.key]))
            elif event.type in sdl.WINDOW_EVENTS:
                self.window_changed = True
            elif event.type == sdl.KEY_UP_EVENT:
                self._let_go(_KEYS.get(event.key.key))
        return actions, False

    def _controllers(self) -> list[Action]:
        actions = []
        changed, events = self.client.read()
        if changed:
            # A controller may have left with a button held down.
            self.held = None
        for pad, event in events:
            for role, pressed in self.tracker.feed(pad, event):
                self.touched |= pressed
                if pressed:
                    self.used.add(pad.number)
                partner = {"back": "start", "start": "back"}.get(role)
                both = (pad.number, partner) in self.tracker.pressed
                if pressed and (role == "guide" or both):
                    actions.append(Action.MENU)
                elif pressed and role in _ROLES:
                    actions.append(self._press(_ROLES[role]))
                elif role in _ROLES:
                    self._let_go(_ROLES[role])
        if changed:
            here = {pad.number for pad in self.client.pads}
            self.lost_pad |= not self.used <= here
            self.used &= here
            # Nobody lets go of a button on a controller that is gone.
            self.tracker.pressed = {key for key in self.tracker.pressed if key[0] in here}
        return actions

    def wait(self, seconds: float) -> tuple[list[Action], bool]:
        """Return the actions so far, and whether the window asked to close."""
        deadline, known = time.monotonic() + seconds, self.window_changed
        self.touched = False
        # A controller that went away while `let_go` waited is told now.
        self.lost_pad, self.lost_meanwhile = self.lost_meanwhile, False
        while True:
            actions, close = self._keyboard()
            actions += self._controllers()
            now = time.monotonic()
            if self.held is not None and now >= self.next_repeat:
                repeating = now - self.repeats_from
                pause = repeat_pause(self.held, repeating, on_setting=self.on_setting)
                # A repeat that came a little late does not delay the next one.
                self.next_repeat = max(now, self.next_repeat + pause)
                actions.append(self.held)
            news = actions or close or self.touched or self.lost_pad
            if news or self.window_changed > known or now >= deadline:
                return actions, close
            # The keyboard has no file to wait for, so look at it now and then.
            pause = min(0.01, deadline - now)
            if self.held is not None:
                pause = min(pause, max(0.0, self.next_repeat - now))
            select.select([self.client.fd] if self.client.alive else [], [], [], pause)

    def let_go(self) -> None:
        """Wait until the buttons that close the in-game menu are let go, for a second at most.

        What is pressed meanwhile is dropped. A controller that goes away
        meanwhile is told by the next `wait`.
        """
        deadline, lost = time.monotonic() + LET_GO_SECONDS, False
        while time.monotonic() < deadline:
            if not any(role in _CLOSING for _, role in self.tracker.pressed):
                break
            self.wait(0.01)
            lost |= self.lost_pad
        self.lost_meanwhile = lost

    def forget(self) -> None:
        """Drop everything that was pressed while a game had the controller."""
        self._keyboard()
        self._controllers()
        self.held = None
        self.used.clear()
