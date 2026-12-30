"""Ask the Wayland compositor for its monitors, in the order it lists them.

The preload library chooses the TV by its position in this list. This is a
minimal Wayland client: it binds every output, reads the maker and model, and
disconnects.
"""

import os
import socket
import struct
from pathlib import Path

_DISPLAY, _REGISTRY = 1, 2


def _message(target: int, opcode: int, body: bytes) -> bytes:
    return struct.pack("=IHH", target, opcode, 8 + len(body)) + body


def _string(text: str) -> bytes:
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw.ljust(-(-len(raw) // 4) * 4, b"\0")


def _read_string(body: bytes, at: int) -> tuple[str, int]:
    (size,) = struct.unpack_from("=I", body, at)
    text = body[at + 4 : at + 3 + size].decode(errors="replace")
    return text, at + 4 + -(-size // 4) * 4


class _Connection:
    def __init__(self) -> None:
        name = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        path = Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/" + str(os.getuid()))) / name
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(5)
        self.socket.connect(str(path))
        self.next_id = _REGISTRY

    def new_id(self) -> int:
        self.next_id += 1
        return self.next_id - 1

    def _exactly(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.socket.recv(size - len(data))
            if not chunk:
                raise ConnectionError("the compositor closed the connection")
            data += chunk
        return data

    def round_trip(self) -> list[tuple[int, int, bytes]]:
        """Send a sync request and return every event that comes before its reply."""
        callback = self.new_id()
        self.socket.sendall(_message(_DISPLAY, 0, struct.pack("=I", callback)))
        events: list[tuple[int, int, bytes]] = []
        while True:
            target, opcode, size = struct.unpack("=IHH", self._exactly(8))
            body = self._exactly(size - 8)
            if target == callback:
                return events
            if target == _DISPLAY and opcode == 0:
                raise ConnectionError("the compositor reported a protocol error")
            events.append((target, opcode, body))


def monitor_models() -> list[str]:
    """Return "maker model" for each monitor, in the compositor's order."""
    connection = _Connection()
    with connection.socket:
        registry = connection.new_id()
        connection.socket.sendall(_message(_DISPLAY, 1, struct.pack("=I", registry)))
        bound: list[int] = []
        for target, opcode, body in connection.round_trip():
            if target != registry or opcode != 0:
                continue
            interface, _ = _read_string(body, 4)
            if interface == "wl_output":
                new = connection.new_id()
                bound.append(new)
                request = body[:4] + _string(interface) + struct.pack("=II", 1, new)
                connection.socket.sendall(_message(registry, 0, request))
        models: dict[int, str] = {}
        for target, opcode, body in connection.round_trip():
            if target in bound and opcode == 0:
                maker, at = _read_string(body, 20)
                model, _ = _read_string(body, at)
                models[target] = f"{maker} {model}"
        return [models.get(output, "") for output in bound]
