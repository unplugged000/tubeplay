"""Send a session's sound to the TV, through PipeWire."""

import contextlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, replace
from typing import Any

from tubeplay.crt.edid import MONITOR_NAME

# How long to wait until the sound card has its own settings back: a little more than the two
# programs of `_KEEPER` may take.
GIVE_BACK_SECONDS = 21.0
# Gives the sound card its profile back, and before that the output its volume, when the
# session closes its end of the pipe. The kernel does that for a session that was killed.
# It reads the output and its volume, and the last line counts. What ends the session, such
# as a closed terminal, must not end this one. Its programs ignore TERM for that reason, too.
_KEEPER = """
trap '' HUP INT TERM
while read -r number level; do sink=$number volume=$level; done
[ -z "$sink" ] || timeout -s KILL 10 wpctl set-volume "$sink" "$volume"
timeout -s KILL 10 wpctl set-profile "$1" "$2"
"""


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


def _keep(route: Route) -> subprocess.Popen[bytes]:
    """Start the program that gives the sound card its profile back: see `_KEEPER`.

    It is not in the session's group, which the PC app ends after a session that died.
    """
    return subprocess.Popen(
        ["/bin/sh", "-c", _KEEPER, "sh", str(route.device), str(route.previous)],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,  # The output can be gone, and its volume with it.
        bufsize=0,
        start_new_session=True,
    )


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
        self.before: dict[int, int] = {}
        self.route: Route | None = None
        self.sink: str | None = None
        self.sink_id = 0
        self.previous_volume: float | None = None
        self.keeper: subprocess.Popen[bytes] | None = None
        # The output whose volume was set last, and to what.
        self.volume: tuple[int, int] | None = None

    def look(self) -> None:
        """Note what the sound cards have, while the TV is still off.

        WirePlumber can choose the TV's profile by itself as soon as the card notices the TV.
        After that, nobody can tell any more what the card had.
        """
        self.before = {
            int(item["id"]): int(profile["index"])
            for item in _dump()
            for profile in _part(item, "params").get("Profile", [])[:1]
        }

    def _find(self) -> Route | None:
        route = find_route(_dump())
        return route and replace(route, previous=self.before.get(route.device, route.previous))

    def start(self, volume: int, timeout: float = 2.0) -> bool:
        """Open the output. The driver needs a moment after the TV appears.

        On NVIDIA, the card can also miss the TV until the first game borrows it, above all
        after a restart of the PC. So a game looks again: see `back`.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._open(volume):
                return True
            time.sleep(0.3)
        return False

    def _open(self, volume: int) -> bool:
        self.route = self.route or self._find()
        if self.route is None:
            return False
        try:
            self.keeper = self.keeper or _keep(self.route)  # Before anything changes.
        except OSError:
            return False
        _set_profile(self.route.device, self.route.profile)
        time.sleep(0.3)
        found = find_sink(_dump(), self.route)
        if found is None:
            return False
        self.sink_id, self.sink = found
        self.previous_volume = _volume(self.sink_id)
        self._tell_keeper()
        self.set_volume(volume)
        return True

    def back(self, volume: int) -> bool:
        """Return whether the TV's output is there. Open it if it was not there before.

        It goes away for about a second when a game borrows the TV.
        """
        if self.sink is None or self.route is None:
            return self._open(volume)
        found = find_sink(_dump(), self.route)
        if found is not None and found != (self.sink_id, self.sink):
            self.sink_id, self.sink = found
            self._tell_keeper()
        return found is not None

    def _tell_keeper(self) -> None:
        """Say which output has to get which volume back."""
        if self.keeper is None or self.previous_volume is None:
            return
        assert self.keeper.stdin is not None  # noqa: S101
        with contextlib.suppress(BrokenPipeError):
            self.keeper.stdin.write(f"{self.sink_id} {self.previous_volume:.2f}\n".encode())

    def set_volume(self, percent: int) -> None:
        """Set the output's level. Linux starts a new output at 40%, or -24 dB."""
        if self.sink is not None and self.volume != (self.sink_id, percent):
            self.volume = self.sink_id, percent
            _set_volume(self.sink_id, percent / 100)

    def stop(self) -> None:
        """Give the sound card back its previous volume and profile."""
        keeper, self.keeper = self.keeper, None
        self.route = self.sink = self.volume = self.previous_volume = None
        if keeper is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                keeper.communicate(timeout=GIVE_BACK_SECONDS)
        elif self.before and (route := self._find()):
            _set_profile(route.device, route.previous)  # WirePlumber may have changed it.
