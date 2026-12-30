"""The part of SDL3 that tubeplay uses, through ctypes."""

import ctypes
import os
from ctypes import (
    POINTER,
    Structure,
    Union,
    c_bool,
    c_char_p,
    c_float,
    c_int,
    c_uint8,
    c_uint32,
    c_uint64,
    c_void_p,
)
from typing import Any

INIT_VIDEO, INIT_GAMEPAD = 0x20, 0x2000
QUIT = 0x100
WINDOW_EVENTS = range(0x202, 0x300)
KEY_DOWN_EVENT, KEY_UP_EVENT = 0x300, 0x301


class GUID(Structure):
    _fields_ = [("data", c_uint8 * 16)]


class Rect(Structure):
    _fields_ = [("x", c_int), ("y", c_int), ("w", c_int), ("h", c_int)]


class FRect(Structure):
    _fields_ = [("x", c_float), ("y", c_float), ("w", c_float), ("h", c_float)]


class KeyEvent(Structure):
    _fields_ = [
        ("type", c_uint32),
        ("reserved", c_uint32),
        ("timestamp", c_uint64),
        ("window", c_uint32),
        ("which", c_uint32),
        ("scancode", c_uint32),
        ("key", c_uint32),
        ("mod", ctypes.c_uint16),
        ("raw", ctypes.c_uint16),
        ("down", c_bool),
        ("repeat", c_bool),
    ]


class Event(Union):
    _fields_ = [
        ("type", c_uint32),
        ("key", KeyEvent),
        ("padding", c_uint8 * 128),
    ]


class SDLError(RuntimeError):
    pass


_SIGNATURES: dict[str, tuple[Any, list[Any]]] = {
    "SDL_Init": (c_bool, [c_uint32]),
    "SDL_Quit": (None, []),
    "SDL_GetError": (c_char_p, []),
    "SDL_SetHint": (c_bool, [c_char_p, c_char_p]),
    "SDL_free": (None, [c_void_p]),
    "SDL_GetDisplays": (POINTER(c_uint32), [POINTER(c_int)]),
    "SDL_GetDisplayBounds": (c_bool, [c_uint32, POINTER(Rect)]),
    "SDL_CreateProperties": (c_uint32, []),
    "SDL_SetNumberProperty": (c_bool, [c_uint32, c_char_p, ctypes.c_int64]),
    "SDL_SetStringProperty": (c_bool, [c_uint32, c_char_p, c_char_p]),
    "SDL_SetBooleanProperty": (c_bool, [c_uint32, c_char_p, c_bool]),
    "SDL_CreateWindowWithProperties": (c_void_p, [c_uint32]),
    "SDL_DestroyWindow": (None, [c_void_p]),
    "SDL_GetWindowSizeInPixels": (c_bool, [c_void_p, POINTER(c_int), POINTER(c_int)]),
    "SDL_HideCursor": (c_bool, []),
    "SDL_DisableScreenSaver": (c_bool, []),
    "SDL_CreateRenderer": (c_void_p, [c_void_p, c_char_p]),
    "SDL_DestroyRenderer": (None, [c_void_p]),
    "SDL_SetRenderVSync": (c_bool, [c_void_p, c_int]),
    "SDL_SetRenderDrawColor": (c_bool, [c_void_p, c_uint8, c_uint8, c_uint8, c_uint8]),
    "SDL_SetRenderScale": (c_bool, [c_void_p, c_float, c_float]),
    "SDL_RenderClear": (c_bool, [c_void_p]),
    "SDL_RenderFillRect": (c_bool, [c_void_p, POINTER(FRect)]),
    "SDL_RenderDebugText": (c_bool, [c_void_p, c_float, c_float, c_char_p]),
    "SDL_RenderPresent": (c_bool, [c_void_p]),
    "SDL_PollEvent": (c_bool, [POINTER(Event)]),
    "SDL_GUIDToString": (None, [GUID, c_char_p, c_int]),
    "SDL_GetGamepadMappingForGUID": (c_void_p, [GUID]),
}


def load() -> Any:
    """Load SDL3 with its hints set for tubeplay."""
    library = ctypes.CDLL("libSDL3.so.0")
    for name, (result, arguments) in _SIGNATURES.items():
        function = getattr(library, name)
        function.restype, function.argtypes = result, arguments
    hints = {
        # Read every controller through the same event devices as RetroArch.
        "SDL_JOYSTICK_HIDAPI": "0",
        "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS": "1",
        "SDL_VIDEO_DRIVER": os.environ.get("SDL_VIDEO_DRIVER", "wayland"),
        "SDL_APP_ID": "io.github.unplugged000.tubeplay",
    }
    for key, value in hints.items():
        library.SDL_SetHint(key.encode(), value.encode())
    return library


def check(library: Any, good: object) -> None:
    if not good:
        raise SDLError(library.SDL_GetError().decode(errors="replace"))


def display_ids(library: Any) -> list[int]:
    count = c_int()
    items = library.SDL_GetDisplays(ctypes.byref(count))
    if not items:
        return []
    ids = [int(items[i]) for i in range(count.value)]
    library.SDL_free(items)
    return ids


def shortest_display(library: Any) -> Rect:
    """Return the place of the TV: the one monitor with fewer than 300 lines."""
    places = []
    for display in display_ids(library):
        place = Rect()
        if library.SDL_GetDisplayBounds(display, ctypes.byref(place)):
            places.append(place)
    tv = min(places, key=lambda place: int(place.h), default=None)
    if tv is None or tv.h >= 300:
        raise SDLError("the TV is not among the monitors")
    return tv


def take_text(library: Any, pointer: int | None) -> str:
    """Copy a string that SDL made for us, and free it."""
    if not pointer:
        return ""
    text = ctypes.string_at(pointer).decode(errors="replace")
    library.SDL_free(pointer)
    return text
