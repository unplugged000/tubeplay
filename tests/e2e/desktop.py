"""A desktop that exists only for one test: GNOME, PipeWire, the helper and RealtimeKit.

They stand in at the level of protocols and programs: D-Bus calls, Wayland messages, started
programs and files. So nothing here depends on how tubeplay works inside. `World.trace` has
what happened, in order, and `World.harm` what must never happen.
"""

import array
import contextlib
import json
import os
import select
import socket
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gi.repository import Gio, GLib

TV_NAME = "TUBEPLAY CRT"
PC = ("eDP-1", "PC", "Laptop", "1")
TV = ("HDMI-1", "TUB", TV_NAME, "")
PC_MODE = ("1920x1200@60.000", 1920, 1200, 60.0)


def edid_modes(edid: bytes) -> list[tuple[str, int, int, float]]:
    """Read the modes out of an EDID, as the kernel would."""
    found = []
    blocks = [edid[at : at + 128] for at in range(0, len(edid), 128)]
    places = [(blocks[0], range(54, 126, 18))] if blocks else []
    places += [(block, range(block[2], 110, 18)) for block in blocks[1:]]
    for block, starts in places:
        for at in starts:
            one = block[at : at + 18]
            clock = int.from_bytes(one[:2], "little") * 10_000
            if not clock:
                continue
            width, blank = one[2] | (one[4] >> 4) << 8, one[3] | (one[4] & 15) << 8
            lines, v_blank = one[5] | (one[7] >> 4) << 8, one[6] | (one[7] & 15) << 8
            refresh = clock / (width + blank) / (lines + v_blank)
            found.append((f"{width}x{lines}@{refresh:.3f}", width, lines, refresh))
    return found


@dataclass
class World:
    """What is true on the desktop now, and what happened on it."""

    lock: threading.RLock = field(default_factory=threading.RLock)
    trace: list[list[Any]] = field(default_factory=list)
    harm: list[str] = field(default_factory=list)
    began: float = field(default_factory=time.monotonic)
    serial: int = 1
    modes: list[tuple[str, int, int, float]] = field(default_factory=list)
    shown: str = ""  # The TV's mode on the desktop, or nothing.
    lent: bool = False  # GNOME offers the TV to other programs.
    loan: socket.socket | None = None  # Our end of a loan's file.
    calibrating: bool = False
    inhibited: bool = False
    profile: int = 1
    volume: float = 0.4
    deaf: bool = False  # The sound card misses the TV until the first loan.
    named: float | None = None  # Since when it names the TV.
    clients: list[Any] = field(default_factory=list)
    # Called with each note, for a fault at a certain step.
    watcher: Callable[[list[Any]], None] | None = None
    refuse: dict[str, int] = field(default_factory=dict)  # What fails, and how often.
    hangs: set[str] = field(default_factory=set)  # Programs that never answer again.

    def note(self, *what: Any) -> None:
        with self.lock:
            self.trace.append([round(time.monotonic() - self.began, 3), *what])
        if self.watcher is not None:
            self.watcher(list(what))

    def fails(self, what: str) -> bool:
        with self.lock:
            left = self.refuse.get(what, 0)
            self.refuse[what] = left - 1
            return left > 0

    @property
    def plugged(self) -> bool:
        return bool(self.modes)

    @property
    def refresh(self) -> float:
        """Return the rate of the mode that the desktop shows on the TV, or 0."""
        return float(self.shown.rpartition("@")[2] or 0)

    # --- The helper ---

    def helper(self, command: str, data: bytes) -> tuple[int, str]:
        if self.fails(f"helper {command}"):
            self.note("helper", command, "refused")
            return 1, "the helper refused"
        with self.lock:
            if self.loan is not None:
                self.harm.append(f"helper {command} while a game had the TV")
            if command == "load":
                self.modes = edid_modes(data)
                self.name_tv()
                self.note("helper", "load", data.hex())
            elif command == "unload":
                self.modes, self.shown, self.lent, self.calibrating = [], "", False, False
                self.note("helper", "unload")
            elif command == "status":
                return 0, json.dumps({"state": "connected" if self.plugged else "disconnected"})
            self.serial += 1
        for client in list(self.clients):
            client.offers_changed()
        return 0, json.dumps({"modes": len(self.modes)} if command == "load" else {})

    def unplug(self) -> None:
        with self.lock:
            self.modes, self.shown, self.lent = [], "", False
            self.serial += 1

    # --- PipeWire ---

    def name_tv(self, after: float = 0) -> None:
        """Tell the sound card of the TV. WirePlumber can then choose its profile by itself."""
        if not self.deaf:
            self.named, self.profile = time.monotonic() + after, 7

    def pw_dump(self) -> list[Any]:
        # A loan takes the output away for a moment. Otherwise the card goes on naming the TV.
        present = self.named is not None and time.monotonic() >= self.named
        card = {
            "EnumProfile": [{"index": 1, "name": "off"}, {"index": 7, "name": "hdmi-stereo"}],
            "EnumRoute": [{"info": [1, TV_NAME], "profiles": [7]}] if present else [],
            "Profile": [{"index": self.profile}],
        }
        items: list[Any] = [{"id": 40, "info": {"params": card}}]
        if self.profile == 7:
            sink = {"media.class": "Audio/Sink", "device.id": 40, "node.name": "tv-sink"}
            items.append({"id": 50, "info": {"props": sink | {"object.serial": 950}}})
        return items

    def wpctl(self, arguments: list[str]) -> str:
        if arguments[0] == "set-profile":
            self.profile = int(arguments[2])
        elif arguments[0] == "set-volume":
            self.volume = float(arguments[2])
        elif arguments[0] == "get-volume":
            return f"Volume: {self.volume:.2f}\n"
        self.note("wpctl", *arguments)
        return ""


# --- GNOME on D-Bus -----------------------------------------------------------

_DISPLAY_XML = """<node><interface name="org.gnome.Mutter.DisplayConfig">
<method name="GetCurrentState"><arg type="u" direction="out"/>
<arg type="a((ssss)a(siiddada{sv})a{sv})" direction="out"/>
<arg type="a(iiduba(ssss)a{sv})" direction="out"/><arg type="a{sv}" direction="out"/></method>
<method name="ApplyMonitorsConfig"><arg type="u" direction="in"/><arg type="u" direction="in"/>
<arg type="a(iiduba(ssa{sv}))" direction="in"/><arg type="a{sv}" direction="in"/></method>
</interface></node>"""
_COLOR_XML = """<node><interface name="org.gnome.Mutter.ColorManager">
<method name="CalibrateMonitor"><arg type="s" direction="in"/><arg type="o" direction="out"/>
</method></interface></node>"""
_CALIBRATION_XML = """<node><interface name="org.gnome.Mutter.ColorManager.Calibration">
<method name="Stop"/></interface></node>"""
_SESSION_XML = """<node><interface name="org.gnome.SessionManager">
<method name="Inhibit"><arg type="s" direction="in"/><arg type="u" direction="in"/>
<arg type="s" direction="in"/><arg type="u" direction="in"/><arg type="u" direction="out"/>
</method><method name="Uninhibit"><arg type="u" direction="in"/></method></interface></node>"""
_RTKIT_XML = """<node><interface name="org.freedesktop.RealtimeKit1">
<method name="MakeThreadHighPriorityWithPID"><arg type="t" direction="in"/>
<arg type="t" direction="in"/><arg type="i" direction="in"/></method></interface></node>"""
_CALIBRATION = "/org/gnome/Mutter/ColorManager/Calibration/u1"


class Gnome:
    """GNOME's services on a bus of their own."""

    def __init__(self, world: World, address: str) -> None:
        self.world = world
        flags = (
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        )
        self.loop = GLib.MainLoop()
        ready = threading.Event()

        def serve() -> None:
            context = GLib.MainContext.new()
            context.push_thread_default()
            self.loop = GLib.MainLoop.new(context, False)
            bus = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
            self.bus = bus
            for path, xml, handler in (
                ("/org/gnome/Mutter/DisplayConfig", _DISPLAY_XML, self._display),
                ("/org/gnome/Mutter/ColorManager", _COLOR_XML, self._colour),
                (_CALIBRATION, _CALIBRATION_XML, self._colour),
                ("/org/gnome/SessionManager", _SESSION_XML, self._session),
                ("/org/freedesktop/RealtimeKit1", _RTKIT_XML, self._rtkit),
            ):
                info = Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0]
                bus.register_object(path, info, handler, None, None)
            for name in (
                "org.gnome.Mutter.DisplayConfig",
                "org.gnome.Mutter.ColorManager",
                "org.gnome.SessionManager",
                "org.freedesktop.RealtimeKit1",
            ):
                service = "org.freedesktop.DBus"
                arguments = GLib.Variant("(su)", (name, 4))
                bus.call_sync(
                    service,
                    "/org/freedesktop/DBus",
                    service,
                    "RequestName",
                    arguments,
                    None,
                    Gio.DBusCallFlags.NONE,
                    1000,
                    None,
                )
            ready.set()
            self.loop.run()

        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        if not ready.wait(5):
            raise TimeoutError("no stand-in for GNOME")

    def _state(self) -> GLib.Variant:
        world = self.world
        with world.lock:
            current = {"is-current": GLib.Variant("b", True)}
            monitors: list[Any] = [(PC, [(*PC_MODE, 1.0, [1.0], current)], {})]
            if world.plugged:
                modes = []
                for name, width, height, refresh in world.modes:
                    now = current if name == world.shown else {}
                    modes.append((name, width, height, refresh, 1.0, [1.0], now))
                monitors.append((TV, modes, {}))
            layout: list[Any] = [(0, 0, 1.0, 0, True, [PC], {})]
            if world.shown:
                layout.append((1920, 1199, 1.0, 0, False, [TV], {}))
            return GLib.Variant(
                "(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})",
                (world.serial, monitors, layout, {"layout-mode": GLib.Variant("u", 1)}),
            )

    def _display(self, *call: Any) -> None:
        _, _, _, _, method, arguments, answer = call
        world = self.world
        if method == "GetCurrentState":
            answer.return_value(self._state())
            return
        if world.fails("gnome apply"):
            answer.return_dbus_error("org.gnome.Error", "no")
            return
        serial, _, logical, properties = arguments.unpack()
        with world.lock:
            if serial != world.serial:
                answer.return_dbus_error("org.gnome.Error", "The monitors have changed")
                return
            places = {
                connector: (x, y, scale, transform, primary, mode)
                for x, y, scale, transform, primary, shown in logical
                for connector, mode, _ in shown
            }
            lease = [tuple(one) for one in properties.get("monitors-for-lease", [])]
            if world.loan is not None and (TV[0] in places or not lease):
                world.harm.append("GNOME had to end the loan by itself")
            if TV[0] in places and places[TV[0]][5] not in {mode[0] for mode in world.modes}:
                answer.return_dbus_error("org.gnome.Error", "no such mode")
                return
            world.shown = places[TV[0]][5] if TV[0] in places else ""
            world.lent = TV in lease
            if not world.shown:
                world.calibrating = False
            world.serial += 1
            world.note("gnome", "apply", {k: list(v) for k, v in sorted(places.items())}, lease)
        for client in list(world.clients):
            client.offers_changed()
        answer.return_value(None)

    def _colour(self, *call: Any) -> None:
        _, _, _, _, method, arguments, answer = call
        world = self.world
        if method == "Stop":
            world.calibrating = False
            world.note("gnome", "calibration stops")
            answer.return_value(None)
        elif not world.shown:
            if world.plugged:  # Otherwise its cable has just come out.
                world.harm.append("calibrated a TV that is not on the desktop")
            answer.return_dbus_error("org.gnome.Error", "Unknown monitor")
        else:
            world.calibrating = True
            world.note("gnome", "calibrate", *arguments.unpack())
            answer.return_value(GLib.Variant("(o)", (_CALIBRATION,)))

    def _session(self, *call: Any) -> None:
        bus, sender, _, _, method, arguments, answer = call
        self.world.inhibited = method == "Inhibit"
        if method == "Inhibit":
            # GNOME forgets the promise when the program that got it is gone.
            Gio.bus_watch_name_on_connection(
                bus,
                sender,
                Gio.BusNameWatcherFlags.NONE,
                None,
                lambda *_: setattr(self.world, "inhibited", False),
            )
        self.world.note("gnome", method, *arguments.unpack())
        answer.return_value(GLib.Variant("(u)", (7,)) if method == "Inhibit" else None)

    def _rtkit(self, *call: Any) -> None:
        _, _, _, _, _, arguments, answer = call
        process, thread, nice = arguments.unpack()
        try:
            name = Path(f"/proc/{process}/comm").read_text().strip()
        except OSError:
            name = "gone"
        self.world.note("rtkit", name, process == thread, nice)
        answer.return_value(None)


# --- GNOME on Wayland ----------------------------------------------------------


def _text(text: str) -> bytes:
    raw = text.encode() + b"\0"
    return struct.pack("=I", len(raw)) + raw.ljust(-(-len(raw) // 4) * 4, b"\0")


class WaylandClient:
    """One program that is connected to the stand-in for GNOME's Wayland side."""

    def __init__(self, world: World, connection: socket.socket) -> None:
        self.world, self.connection = world, connection
        self.kinds = {1: "wl_display"}
        self.next_id = 0xFF000000
        self.devices: list[int] = []
        self.offer: int | None = None  # The connector object that stands for the TV.
        self.lease: int | None = None
        self.lock = threading.RLock()
        world.clients.append(self)
        threading.Thread(target=self._serve, daemon=True).start()

    def send(
        self, target: int, opcode: int, body: bytes = b"", files: tuple[int, ...] = ()
    ) -> None:
        message = struct.pack("=IHH", target, opcode, 8 + len(body)) + body
        extra = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", files))] if files else []
        with contextlib.suppress(OSError):
            self.connection.sendmsg([message], extra)

    def _serve(self) -> None:
        data = b""
        while True:
            try:
                more = self.connection.recv(4096)
            except OSError:
                more = b""
            if not more:
                break
            data += more
            while len(data) >= 8:
                target, opcode, size = struct.unpack("=IHH", data[:8])
                if len(data) < size:
                    break
                with self.lock:
                    self._request(target, opcode, data[8:size])
                data = data[size:]
        world = self.world
        world.clients.remove(self)
        if self.lease is not None and world.loan is not None:
            # GNOME ends the loans of a program that disconnects, and can crash on it.
            world.harm.append("a program left GNOME while it still had the TV")
        self.connection.close()

    def _request(self, target: int, opcode: int, body: bytes) -> None:
        kind = self.kinds.get(target, "")
        if kind == "wl_display" and opcode == 0:  # sync
            (callback,) = struct.unpack("=I", body)
            self.send(callback, 0, struct.pack("=I", 1))
            self.send(1, 1, struct.pack("=I", callback))
        elif kind == "wl_display":  # get_registry
            (registry,) = struct.unpack("=I", body)
            self.kinds[registry] = "wl_registry"
            self.send(registry, 0, struct.pack("=I", 1) + _text("wl_output") + struct.pack("=I", 4))
            if self.world.shown:
                body = struct.pack("=I", 2) + _text("wl_output") + struct.pack("=I", 4)
                self.send(registry, 0, body)
            body = struct.pack("=I", 3) + _text("wp_drm_lease_device_v1") + struct.pack("=I", 1)
            self.send(registry, 0, body)
        elif kind == "wl_registry":  # bind
            (name, size) = struct.unpack("=II", body[:8])
            at = 8 + -(-size // 4) * 4
            interface = body[8 : 7 + size].decode()
            (_, new) = struct.unpack("=II", body[at : at + 8])
            self.kinds[new] = interface
            if interface == "wl_output":
                maker, model = ("PC", "Laptop") if name == 1 else ("TUB", TV_NAME)
                place = struct.pack("=iiiii", 0, 0, 400, 300, 0)
                self.send(new, 0, place + _text(maker) + _text(model) + struct.pack("=i", 0))
            elif interface == "wp_drm_lease_device_v1":
                self.devices.append(new)
                null = os.open("/dev/null", os.O_RDWR)
                self.send(new, 0, files=(null,))
                os.close(null)
                self._offer()
                self.send(new, 2)
        elif kind == "wp_drm_lease_device_v1" and opcode == 0:
            self.kinds[struct.unpack("=I", body)[0]] = "wp_drm_lease_request_v1"
        elif kind == "wp_drm_lease_request_v1" and opcode == 1:  # submit
            (lease,) = struct.unpack("=I", body)
            self.kinds[lease] = "wp_drm_lease_v1"
            self._lend(lease)
        elif kind in ("wp_drm_lease_v1", "wp_drm_lease_connector_v1") and opcode == 0:
            if target == self.lease:
                if self.world.loan is not None:
                    self.world.harm.append("a program asked GNOME to end the loan")
                self.lease = None
            self.send(1, 1, struct.pack("=I", target))

    def offers_changed(self) -> None:
        with self.lock:
            if not self.world.lent and self.offer is not None:
                self.send(self.offer, 4)
                self.offer = None
            elif self.world.lent and self.offer is None and self.world.loan is None:
                self._offer()

    def _offer(self) -> None:
        if not self.world.lent or self.world.loan is not None or not self.devices:
            return
        self.offer, self.next_id = self.next_id, self.next_id + 1
        self.kinds[self.offer] = "wp_drm_lease_connector_v1"
        self.send(self.devices[0], 1, struct.pack("=I", self.offer))
        self.send(self.offer, 0, _text("HDMI-A-1"))
        self.send(self.offer, 2, struct.pack("=I", 77))
        self.send(self.offer, 3)
        self.send(self.devices[0], 2)

    def _lend(self, lease: int) -> None:
        world = self.world
        if not world.lent or world.loan is not None or world.fails("gnome lend"):
            self.send(lease, 1)
            return
        ours, theirs = socket.socketpair()
        world.loan, self.lease = ours, lease
        self.send(lease, 0, files=(theirs.fileno(),))
        theirs.close()
        if self.offer is not None:
            self.send(self.offer, 4)
            self.offer = None
        world.note("loan", "begins")
        world.deaf = False
        world.name_tv(after=0.5)

        def wait() -> None:
            # The kernel tells GNOME when the last copy of the loan's file is closed.
            select.select([ours], [], [])
            world.note("loan", "ends")
            world.loan = None
            ours.close()
            with self.lock:
                if self.lease is not None:
                    self.send(self.lease, 1)
                self._offer()

        threading.Thread(target=wait, daemon=True).start()


def serve_wayland(world: World, path: Path) -> None:
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def accept() -> None:
        while True:
            connection, _ = server.accept()
            WaylandClient(world, connection)

    threading.Thread(target=accept, daemon=True).start()


# --- The programs that tubeplay starts -------------------------------------------


def serve_programs(world: World, path: Path, play: Callable[[Any, Any], None]) -> None:
    """Answer programs.py, which stands in for sudo, pw-dump, wpctl and RetroArch."""
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()

    def answer(connection: socket.socket) -> None:
        with connection, connection.makefile("rwb") as talk:
            request = json.loads(talk.readline())
            name, arguments = request["name"], request["arguments"]
            code, text = 0, ""
            if name in world.hangs:
                threading.Event().wait()
            if name == "sudo":
                code, text = world.helper(arguments[2], bytes.fromhex(request["input"]))
            elif name == "pw-dump":
                text = json.dumps(world.pw_dump())
            elif name == "wpctl":
                text = world.wpctl(arguments)
            elif name == "retroarch":
                play(talk, request)
                return
            else:
                world.note(name, *arguments)
            talk.write(json.dumps({"code": code, "text": text}).encode() + b"\n")

    def accept() -> None:
        while True:
            connection, _ = server.accept()
            threading.Thread(target=answer, args=(connection,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
