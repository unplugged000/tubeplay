"""Send a session's sound to the TV, through PipeWire."""

import contextlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from tubeplay.crt.edid import MONITOR_NAME


@dataclass(frozen=True)
class Route:
    """The sound card profile that leads to the TV."""

    device: int
    profile: int
    previous: int
    # The card's own numbers for the port of the TV. Its outputs carry one of them.
    ports: tuple[int, ...] = ()


def _dump() -> list[dict[str, Any]]:
    try:
        result = subprocess.run(["pw-dump"], capture_output=True, timeout=10, check=True)
        data = json.loads(result.stdout)
    except OSError, subprocess.SubprocessError, ValueError:
        return []
    return data if isinstance(data, list) else []


def _part(item: dict[str, Any], key: str) -> dict[str, Any]:
    value = (item.get("info") or {}).get(key)
    return value if isinstance(value, dict) else {}


def find_route(items: list[dict[str, Any]]) -> Route | None:
    """Return the route whose monitor announces itself with our EDID."""
    for item in items:
        parameters = _part(item, "params")
        names = {p["index"]: p["name"] for p in parameters.get("EnumProfile", [])}
        for route in parameters.get("EnumRoute", []):
            details = [str(value) for value in route.get("info") or []]
            if MONITOR_NAME not in details or route.get("available") == "no":
                continue
            # The EDID offers two channels.
            stereo = [
                index
                for index in route.get("profiles", [])
                if "stereo" in names.get(index, "") and "+input" not in names[index]
            ]
            current = [p["index"] for p in parameters.get("Profile", [])]
            if stereo:
                ports = tuple(int(port) for port in route.get("devices") or [])
                return Route(int(item["id"]), stereo[0], current[0] if current else 0, ports)
    return None


def find_sink(items: list[dict[str, Any]], route: Route) -> tuple[int, str] | None:
    """Return the number and name of the TV's output, once the sound card offers it.

    The card of the TV can be that of a PC monitor, too, and offers one of the two
    at a time. For a moment after the switch, the monitor's output is still there. A
    game sent to that one plays on the PC once it goes away.
    """
    for item in items:
        properties = _part(item, "props")
        if properties.get("media.class") != "Audio/Sink":
            continue
        if properties.get("device.id") != route.device:
            continue
        if not route.ports or properties.get("card.profile.device") in route.ports:
            return int(item["id"]), str(properties["node.name"])
    return None


def pc_sinks(items: list[dict[str, Any]] | None = None) -> dict[str, str]:
    """Return the sound outputs: the name PipeWire uses, and the one people know.

    This runs a program, so the window must not call it on its own thread.
    """
    found = {}
    for item in _dump() if items is None else items:
        properties = _part(item, "props")
        name = properties.get("node.name")
        if properties.get("media.class") == "Audio/Sink" and name:
            found[str(name)] = str(properties.get("node.description") or name)
    return dict(sorted(found.items(), key=lambda sink: sink[1].casefold()))


def _wpctl(*arguments: str) -> str:
    """Return what the tool prints. A session goes on without sound if it fails."""
    command = ["wpctl", *arguments]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
    except OSError, subprocess.SubprocessError:
        return ""
    return result.stdout


def _set_profile(device: int, profile: int) -> None:
    _wpctl("set-profile", str(device), str(profile))


def _volume(sink: int) -> float | None:
    """Return an output's volume, where 1 is 100%."""
    match = re.search(r"Volume:\s*([\d.]+)", _wpctl("get-volume", str(sink)))
    return float(match[1]) if match else None


def _set_volume(sink: int, volume: float) -> None:
    _wpctl("set-volume", str(sink), f"{volume:.2f}")


def streams_of(items: list[dict[str, Any]], group: int) -> list[int]:
    """Return the numbers of the sounds that a group of processes plays."""
    found = []
    for item in items:
        properties = _part(item, "props")
        if properties.get("media.class") != "Stream/Output/Audio":
            continue
        try:
            if os.getpgid(int(properties["application.process.id"])) == group:
                found.append(int(item["id"]))
        except KeyError, ValueError, OSError:
            continue  # It does not say, or it has just ended.
    return found


def send_streams(group: int, sink: str) -> bool:
    """Send what a group of processes plays to an output. Return whether there was any."""
    items = _dump()
    streams = streams_of(items, group)
    serial = next(
        (
            _part(item, "props").get("object.serial")
            for item in items
            if _part(item, "props").get("node.name") == sink
        ),
        None,
    )
    if serial is None:
        return False
    for stream in streams:
        command = ["pw-metadata", str(stream), "target.object", str(serial), "Spa:Id"]
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(command, capture_output=True, timeout=10, check=False)
    return bool(streams)


class TvAudio:
    """The TV's sound output, for the length of a session."""

    def __init__(self) -> None:
        self.route: Route | None = None
        self.sink: str | None = None
        self.sink_id = 0
        self.previous_volume: float | None = None
        # The output whose volume was set last, and to what.
        self.volume: tuple[int, int] | None = None

    def start(self, volume: int, timeout: float = 5.0) -> bool:
        """Open the output. The driver needs a moment after the TV appears."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.route = self.route or find_route(_dump())
            if self.route is not None:
                _set_profile(self.route.device, self.route.profile)
                time.sleep(0.3)
                found = find_sink(_dump(), self.route)
                if found is not None:
                    self.sink_id, self.sink = found
                    self.previous_volume = _volume(self.sink_id)
                    self.set_volume(volume)
                    return True
            time.sleep(0.3)
        return False

    def back(self) -> bool:
        """Return whether the TV's output is there.

        It goes away for about a second when a game borrows the TV.
        """
        found = find_sink(_dump(), self.route) if self.route is not None else None
        if found is not None:
            self.sink_id, self.sink = found
        return found is not None

    def set_volume(self, percent: int) -> None:
        """Set the output's level. Linux starts a new output at 40%, or -24 dB."""
        if self.sink is not None and self.volume != (self.sink_id, percent):
            self.volume = self.sink_id, percent
            _set_volume(self.sink_id, percent / 100)

    def stop(self) -> None:
        """Give the sound card back its previous volume and profile."""
        if self.sink is not None and self.previous_volume is not None:
            _set_volume(self.sink_id, self.previous_volume)
        if self.route is not None:
            _set_profile(self.route.device, self.route.previous)
        self.route = self.sink = self.volume = None
