"""The PC app: settings, controllers, and Start and Stop."""

import faulthandler
import io
import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, GLibUnix, GObject, Gtk  # noqa: E402

from tubeplay.base import paths, settings  # noqa: E402
from tubeplay.base.lines import LineReader, write_line  # noqa: E402
from tubeplay.base.settings import (  # noqa: E402
    CORE_FILTER_ON,
    FILTER_CHOICES,
    SAVER_MINUTES,
    SCALER_CHOICES,
    Audio,
    Filter,
    Handheld,
    Scaler,
    Settings,
)
from tubeplay.base.timing import slow_timing  # noqa: E402
from tubeplay.crt.audio import pc_sinks  # noqa: E402
from tubeplay.crt.connectors import connectors  # noqa: E402
from tubeplay.games import cheats, portmaster, recomps  # noqa: E402
from tubeplay.games.core_options import saved_cable_filter_on  # noqa: E402
from tubeplay.games.library import Library  # noqa: E402
from tubeplay.games.originals import Found  # noqa: E402
from tubeplay.games.portmaster import FilesState, PortEntry  # noqa: E402
from tubeplay.games.recomps import Recomp  # noqa: E402
from tubeplay.games.systems import PORTS, RECOMPS, SYSTEMS, System  # noqa: E402
from tubeplay.input.controllers import (  # noqa: E402
    CHANGEABLE,
    ROLE_NAMES,
    ROLES,
    SYSTEM_TARGET_NAMES,
    TARGETS,
    Capture,
    Layout,
    Store,
)
from tubeplay.input.evdev import Event  # noqa: E402
from tubeplay.input.pads import Pad, PadClient, Tracker  # noqa: E402
from tubeplay.play import onpc  # noqa: E402
from tubeplay.play.session import (  # noqa: E402
    HELPER,
    clean_up,
    handheld_unscaled_reason,
    run_helper,
)

# The width of a list's options. Longer ones continue on the next line.
LIST_CHARACTERS = 32
SYSTEM_DEFAULT = "System default"
HANDHELD_CHOICES = (
    (Handheld.ORIGINAL, "Original size"),
    (Handheld.FULL, "Full screen, correct shape"),
    (Handheld.STRETCHED, "Full screen, stretched to 4:3"),
)


@dataclass(frozen=True)
class Counted:
    """What is in the Library."""

    games: dict[str, int]  # By the system's folder.
    missing: bool  # Some folders are not there.
    outlooks: dict[str, str]  # By the recomp's key. See recomps.outlook().
    originals: dict[str, Found]  # Of the recomps that can run.
    ports: int = 0  # PortMaster ports in roms/ports/.
    ports_need_files: int = 0  # Installed ports still missing game files.


def _allow(widget: Gtk.Widget, reason: str) -> None:
    """Let the player use a setting, or say in its tooltip why not now."""
    widget.set_sensitive(not reason)
    widget.set_tooltip_text(reason or None)


def _dispatch[T](work: Callable[[], T], deliver: Callable[[T | Exception], None]) -> None:
    """Run slow work off the GTK main thread and hand the result back to it."""

    def run() -> None:
        result: T | Exception
        try:
            result = work()
        except Exception as error:
            result = error
        GLib.idle_add(finish, result)

    def finish(result: T | Exception) -> bool:
        deliver(result)
        return False

    threading.Thread(target=run, daemon=True).start()


class _Latest:
    """One background slot where a newer run or cancel drops earlier results."""

    def __init__(self) -> None:
        self._closed = False
        self._generation = 0
        self.running = False

    def run[T](self, work: Callable[[], T], done: Callable[[T | Exception], None]) -> None:
        if self._closed:
            return
        self._generation += 1
        token = self._generation
        self.running = True

        def finish(result: T | Exception) -> None:
            if self._closed or self._generation != token:
                return
            self.running = False
            done(result)

        _dispatch(work, finish)

    def cancel(self) -> None:
        self._generation += 1
        self.running = False

    def close(self) -> None:
        self._closed = True
        self.cancel()


class _Serial:
    """One background slot that runs one worker at a time, coalescing bursts."""

    def __init__(self) -> None:
        self._closed = False
        self._busy = False
        self._pending: tuple[Callable[[], Any], Callable[[Any], None]] | None = None

    def run[T](self, work: Callable[[], T], done: Callable[[T | Exception], None]) -> None:
        if self._closed:
            return
        if self._busy:
            self._pending = (work, done)
            return
        self._busy = True
        _dispatch(work, lambda result: self._finish(done, result))

    def _finish[T](self, done: Callable[[T | Exception], None], result: T | Exception) -> None:
        if self._closed:
            self._busy = False
            self._pending = None
            return
        queued, self._pending = self._pending, None
        if queued is not None:
            next_work, next_done = queued
            _dispatch(next_work, lambda next_result: self._finish(next_done, next_result))
            return
        self._busy = False
        done(result)

    def close(self) -> None:
        self._closed = True
        self._pending = None


class SessionProcess:
    """The session, which runs as a program of its own."""

    def __init__(self, changed: Callable[[dict[str, Any]], None]) -> None:
        self.changed = changed
        self._cleanup = _Latest()
        self.process: subprocess.Popen[bytes] | None = None
        self.reader: LineReader | None = None
        self.watch = 0
        self.state = "stopped"

    def close(self) -> None:
        self._cleanup.close()

    def start(self) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tubeplay", "session", "--follow"],
            cwd=paths.PROJECT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,  # One group with its game. See `clean_up`.
        )
        assert self.process.stdin is not None  # noqa: S101
        assert self.process.stdout is not None  # noqa: S101
        os.set_blocking(self.process.stdin.fileno(), False)
        self.reader = LineReader(self.process.stdout.fileno())
        self.watch = GLibUnix.fd_add_full(
            GLib.PRIORITY_DEFAULT,
            self.reader.fd,
            GLib.IOCondition.IN | GLib.IOCondition.HUP,
            self._news,
        )
        GLib.child_watch_add(GLib.PRIORITY_DEFAULT_IDLE, self.process.pid, self._ended)

    def _news(self, *_: object) -> bool:
        """Take the lines that have arrived. This never waits for one."""
        if self.reader is None:
            return False
        for line in self.reader.read():
            try:
                status = json.loads(line)
            except ValueError:
                continue
            self.state = status.get("state", self.state)
            try:
                self.changed(status)
            except Exception:
                # GTK would never call this again.
                sys.excepthook(*sys.exc_info())
        if not self.reader.open:
            self.watch = 0
            return False
        return True

    def _ended(self, *_: object) -> None:
        self._news()  # Its last words may still be in the pipe.
        if self.watch:
            # Its number may soon belong to the next session's pipe.
            GLib.source_remove(self.watch)
            self.watch = 0
        if self.process is not None and self.state not in ("stopped", "failed"):
            self.state = "failed"
            message = "The session ended unexpectedly. Switching the TV off."
            self.changed({"state": "failed", "message": message})
            dead = self.process
            self._cleanup.run(lambda: clean_up(dead), self._cleaned_up)
            return
        self.process = self.reader = None
        if self.state == "stopped":
            self.changed({"state": "stopped"})
        self.changed({"state": "ended"})

    def _cleaned_up(self, result: Exception | None) -> None:
        self.process = self.reader = None
        tv = f"The TV may still be on: {result}" if result else "The TV is off."
        message = f"The session ended unexpectedly. {tv}"
        self.changed({"state": "failed", "message": message})
        self.changed({"state": "ended"})

    def send(self, command: str) -> None:
        if self.process is not None and self.process.stdin is not None:
            write_line(self.process.stdin.fileno(), command)

    @property
    def running(self) -> bool:
        return self.process is not None

    @property
    def in_game(self) -> bool:
        return self.running and self.state in ("starting game", "playing")


def _clean_instructions(entry: PortEntry) -> str:
    text = entry.instructions or entry.description
    if not text:
        return "Place your game files in this port's folder."
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


class PortMasterDialog(Adw.Dialog):
    """Browse and install x86_64 PortMaster ports."""

    def __init__(
        self, library_root: Path, on_changed: Callable[[], None], toast: Callable[[str], None]
    ) -> None:
        super().__init__(title="PortMaster (x86_64)", content_width=620, content_height=640)
        self.library_root = library_root
        self.on_changed = on_changed
        self.toast = toast
        self.entries: list[PortEntry] = []
        self.states: dict[str, FilesState] = {}
        self.open_dirs: dict[str, Path] = {}
        self.expanded: set[str] = set()
        self.busy: set[str] = set()
        self._active_signal: tuple[Gtk.Window, int] | None = None
        self._catalog = _Latest()
        self._local = _Latest()
        self._pending_entries: list[PortEntry] | None = None
        self._closed = False

        header = Adw.HeaderBar()
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh catalog")
        refresh.connect("clicked", lambda _: self._load(refresh=True))
        header.pack_end(refresh)

        self.search = Gtk.SearchEntry(placeholder_text="Search x86_64 ports...", hexpand=True)
        self.search.connect("search-changed", lambda _: self._render())
        self.kind = Gtk.DropDown.new_from_strings(
            ["All", "Ready to run", "Needs game files", "Installed"]
        )
        self.kind.connect("notify::selected", lambda *_: self._render())
        controls = Gtk.Box(spacing=8, margin_top=12, margin_start=12, margin_end=12)
        controls.append(self.search)
        controls.append(self.kind)

        self.status = Gtk.Label(
            label="Loading PortMaster x86_64 catalog...",
            xalign=0,
            css_classes=["dim-label"],
            margin_start=16,
            margin_end=16,
            margin_top=6,
            margin_bottom=6,
        )
        self.listbox = Gtk.ListBox(
            selection_mode=Gtk.SelectionMode.NONE,
            css_classes=["boxed-list"],
            margin_start=12,
            margin_end=12,
            margin_bottom=12,
        )
        scroller = Gtk.ScrolledWindow(vexpand=True, child=self.listbox)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for widget in (controls, self.status, scroller):
            body.append(widget)
        view = Adw.ToolbarView(content=body)
        view.add_top_bar(header)
        self.set_child(view)
        self.connect("map", self._watch_focus)
        self.connect("closed", self._on_closed)
        self.connect("unrealize", self._on_closed)
        self._load(refresh=False)

    def _watch_focus(self, *_: object) -> None:
        if self._active_signal is not None:
            return
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            handler = root.connect("notify::is-active", self._focus_changed)
            self._active_signal = (root, handler)

    @property
    def installed(self) -> frozenset[str]:
        return frozenset(self.states)

    def _on_closed(self, *_: object) -> None:
        self._closed = True
        self._pending_entries = None
        self._catalog.close()
        self._local.close()
        self._unwatch_focus()

    def _unwatch_focus(self, *_: object) -> None:
        if self._active_signal is None:
            return
        window, handler = self._active_signal
        window.disconnect(handler)
        self._active_signal = None

    def _focus_changed(self, window: Gtk.Window, _: object) -> None:
        if (
            window.is_active()
            and self.entries
            and not self.busy
            and not self._catalog.running
            and not self._local.running
        ):
            self._refresh_local()

    def _scan_local(
        self, entries: list[PortEntry]
    ) -> tuple[dict[str, FilesState], dict[str, Path]]:
        states: dict[str, FilesState] = {}
        open_dirs: dict[str, Path] = {}
        for entry in entries:
            if not portmaster.is_installed(entry, self.library_root):
                continue
            states[entry.key] = portmaster.files_state(entry, self.library_root)
            target = portmaster.open_target(entry, self.library_root)
            if target is not None:
                open_dirs[entry.key] = target
        return states, open_dirs

    def _load(self, *, refresh: bool) -> None:
        if self._closed:
            return
        self.status.set_label("Loading PortMaster x86_64 catalog...")
        self._catalog.run(lambda: portmaster.fetch_catalog(refresh=refresh), self._catalog_loaded)

    def _catalog_loaded(self, result: list[PortEntry] | Exception) -> None:
        if isinstance(result, Exception):
            self._pending_entries = None
            self._local.cancel()
            self.status.set_label(f"Could not load catalog: {result}")
            return
        self._pending_entries = result
        self._refresh_local(result)

    def _refresh_local(self, entries: list[PortEntry] | None = None) -> None:
        if self._closed:
            return
        target = self.entries if entries is None else entries

        def done(result: tuple[dict[str, FilesState], dict[str, Path]] | Exception) -> None:
            if isinstance(result, Exception):
                if entries is not None:
                    self._pending_entries = None
                    self.status.set_label(f"Could not load catalog: {result}")
                return
            states, open_dirs = result
            if entries is not None:
                self._pending_entries = None
                self.entries = entries
                self.states = states
                self.open_dirs = open_dirs
                self._render()
                return
            if states != self.states or open_dirs != self.open_dirs:
                self.states = states
                self.open_dirs = open_dirs
                self._render()
                self.on_changed()

        self._local.run(lambda: self._scan_local(target), done)

    def _after_port_change(self) -> None:
        if self._pending_entries is not None:
            self._refresh_local(self._pending_entries)
        else:
            self._local.cancel()

    def _rtr_subtitle(self, entry: PortEntry, installed: bool) -> str:
        tag = "Installed" if installed else "Ready to run"
        detail = " ".join(entry.description.split())
        return f"{tag} — {detail}" if detail else tag

    def _needs_files_subtitle(self, entry: PortEntry, installed: bool) -> str:
        rel_dir = portmaster.drop_relative(entry)
        if not installed:
            tag = "Needs game files"
        else:
            state = self.states.get(entry.key, FilesState.UNKNOWN)
            if state is FilesState.MISSING:
                tag = "Missing game files"
            elif state is FilesState.PRESENT:
                tag = "Files found"
            else:
                tag = "Installed"
        return f"{tag} · {rel_dir}"

    def _toggled(self, row: Adw.ExpanderRow, _: object, key: str) -> None:
        if row.get_expanded():
            self.expanded.add(key)
        else:
            self.expanded.discard(key)

    def _open_dir(self, path: Path) -> None:
        root = self.get_root()
        parent = root if isinstance(root, Gtk.Window) else None
        Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(parent, None, None)

    def _action_button(self, entry: PortEntry, installed: bool) -> Gtk.Button:
        working = entry.key in self.busy
        if installed:
            button = Gtk.Button(label="Working..." if working else "Remove")
            button.connect("clicked", lambda _, item=entry: self._confirm_remove(item))
        else:
            button = Gtk.Button(label="Working..." if working else "Install")
            button.connect("clicked", lambda _, item=entry: self._install(item))
        button.set_valign(Gtk.Align.CENTER)
        button.set_sensitive(not working)
        return button

    def _build_row(self, entry: PortEntry, installed: bool) -> Gtk.Widget:
        action = self._action_button(entry, installed)
        if entry.ready_to_run:
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(entry.title),
                subtitle=GLib.markup_escape_text(self._rtr_subtitle(entry, installed)),
                subtitle_lines=1,
            )
            row.add_suffix(action)
            return row

        expander = Adw.ExpanderRow(
            title=GLib.markup_escape_text(entry.title),
            subtitle=GLib.markup_escape_text(self._needs_files_subtitle(entry, installed)),
            subtitle_lines=1,
        )
        controls = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        target = self.open_dirs.get(entry.key) if installed else None
        if target is not None:
            open_btn = Gtk.Button(
                label="Open",
                valign=Gtk.Align.CENTER,
                tooltip_text=f"Open {portmaster.drop_relative(entry)}",
            )
            if self.states.get(entry.key) is FilesState.MISSING:
                open_btn.add_css_class("suggested-action")
            open_btn.connect("clicked", lambda _, folder=target: self._open_dir(folder))
            controls.append(open_btn)
        controls.append(action)
        expander.add_suffix(controls)

        detail = Gtk.Label(
            label=_clean_instructions(entry),
            xalign=0,
            wrap=True,
            selectable=True,
            css_classes=["dim-label"],
            margin_top=10,
            margin_bottom=10,
            margin_start=14,
            margin_end=14,
        )
        expander.add_row(Gtk.ListBoxRow(activatable=False, selectable=False, child=detail))
        expander.set_expanded(entry.key in self.expanded)
        expander.connect("notify::expanded", self._toggled, entry.key)
        return expander

    def _render(self) -> None:
        while (child := self.listbox.get_first_child()) is not None:
            self.listbox.remove(child)
        query = self.search.get_text().strip().casefold()
        mode = self.kind.get_selected()
        shown = 0
        for entry in self.entries:
            installed = entry.key in self.states
            if mode == 1 and not entry.ready_to_run:
                continue
            if mode == 2 and entry.ready_to_run:
                continue
            if mode == 3 and not installed:
                continue
            haystack = f"{entry.title} {entry.key} {entry.description}".casefold()
            if query and query not in haystack:
                continue
            self.listbox.append(self._build_row(entry, installed))
            shown += 1
        self.status.set_label(f"{shown} of {len(self.entries)} x86_64 ports")

    def _install(self, entry: PortEntry) -> None:
        if entry.key in self.busy:
            return
        self.busy.add(entry.key)
        self._render()

        def work() -> tuple[FilesState, Path | None]:
            portmaster.install_port(entry, self.library_root)
            return (
                portmaster.files_state(entry, self.library_root),
                portmaster.open_target(entry, self.library_root),
            )

        def done(result: tuple[FilesState, Path | None] | Exception) -> None:
            self.busy.discard(entry.key)
            if isinstance(result, Exception):
                self.toast(f"{entry.title}: {result}")
                if not self._closed:
                    self._render()
            else:
                state, target = result
                missing = not entry.ready_to_run and state is FilesState.MISSING
                if missing:
                    self.toast(f"Installed {entry.title} — add game files to play")
                else:
                    self.toast(f"Installed {entry.title}")
                self.on_changed()
                if not self._closed:
                    self.states[entry.key] = state
                    if target is not None:
                        self.open_dirs[entry.key] = target
                    else:
                        self.open_dirs.pop(entry.key, None)
                    if missing:
                        self.expanded.add(entry.key)
                    self._render()
                    self._after_port_change()

        _dispatch(work, done)

    def _confirm_remove(self, entry: PortEntry) -> None:
        body = (
            "Removes the port's launch script and folder under roms/ports/, including any "
            "game files placed inside it. Saves in saves/ports/ are kept."
        )
        alert = Adw.AlertDialog(heading=f"Remove {entry.title}?", body=body)
        alert.add_response("cancel", "Cancel")
        alert.add_response("remove", "Remove")
        alert.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response("cancel")
        alert.set_close_response("cancel")
        alert.connect(
            "response",
            lambda _, choice, item=entry: self._remove(item) if choice == "remove" else None,
        )
        alert.present(self)

    def _remove(self, entry: PortEntry) -> None:
        if entry.key in self.busy:
            return
        self.busy.add(entry.key)
        self._render()

        def work() -> None:
            portmaster.uninstall_port(entry, self.library_root)

        def done(result: Exception | None) -> None:
            self.busy.discard(entry.key)
            if isinstance(result, Exception):
                self.toast(f"Could not remove {entry.title}: {result}")
                if not self._closed:
                    self._render()
            else:
                self.toast(f"Removed {entry.title}")
                self.on_changed()
                if not self._closed:
                    self.states.pop(entry.key, None)
                    self.open_dirs.pop(entry.key, None)
                    self.expanded.discard(entry.key)
                    self._render()
                    self._after_port_change()

        _dispatch(work, done)


class MappingDialog(Adw.Dialog):
    """Ask for each button of one controller in turn."""

    def __init__(self, pad: Pad, done: Callable[[Layout], None]) -> None:
        super().__init__(title="Map controller", content_width=420)
        self.pad, self.done = pad, done
        self.capture = Capture(pad.device)
        self.layout: Layout = {}
        self.step = 0
        self.question = Gtk.Label(css_classes=["title-1"], wrap=True)
        self.progress = Gtk.Label(css_classes=["dim-label"])
        self.hint = Gtk.Label(css_classes=["dim-label"], wrap=True)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.back = Gtk.Button(label="Back")
        self.back.connect("clicked", lambda _: self._go(-1))
        skip = Gtk.Button(label="Skip")
        skip.connect("clicked", lambda _: self._skip())
        for button in (self.back, skip):
            button.add_css_class("pill")
            buttons.append(button)
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_top=24,
            margin_bottom=30,
            margin_start=24,
            margin_end=24,
        )
        for widget in (self.progress, self.question, self.hint, buttons):
            box.append(widget)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self._show()

    def _show(self) -> None:
        role, question = ROLES[self.step]
        self.progress.set_label(f"{self.step + 1} of {len(ROLES)}")
        self.question.set_label(question)
        self.hint.set_label(
            "Press and release it. Skip buttons that your controller does not have."
            if role not in ("a", "b", "x", "y")
            else "Match the button's position, not its letter."
        )
        self.back.set_sensitive(self.step > 0)

    def _go(self, step: int) -> None:
        self.step += step
        self.capture.pending = None
        if self.step < len(ROLES):
            self._show()
            return
        self.done(self.layout)
        self.close()

    def _skip(self) -> None:
        self.layout.pop(ROLES[self.step][0], None)
        self._go(1)

    def feed(self, event: Event) -> None:
        """Take one event of this controller."""
        if self.step >= len(ROLES):
            return
        role = ROLES[self.step][0]
        control = self.capture.feed(event, role)
        if control is None:
            return
        if control in (c for r, c in self.layout.items() if r != role):
            self.hint.set_label("Already used. Press another, or Skip.")
            return
        self.layout[role] = control
        self._go(1)


class PadRow(Adw.ActionRow):
    """One connected controller, with a live view of what is pressed."""

    def __init__(
        self, pad: Pad, map_it: Callable[[Pad], None], reset: Callable[[Pad], None]
    ) -> None:
        super().__init__(title=GLib.markup_escape_text(pad.device.name))
        self.pad = pad
        self.tracker = Tracker()
        self.idle = "Your mapping" if pad.custom else "Known controller"
        if not pad.mapping:
            self.idle = "Unknown. Map it to use it."
        self.set_subtitle(self.idle)
        if pad.custom:
            undo = Gtk.Button(
                icon_name="edit-undo-symbolic",
                valign=Gtk.Align.CENTER,
                tooltip_text="Delete this mapping",
            )
            undo.connect("clicked", lambda _: reset(pad))
            self.add_suffix(undo)
        button = Gtk.Button(label="Map", valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda _: map_it(pad))
        self.add_suffix(button)

    def feed(self, event: Event) -> None:
        """Show what is pressed."""
        if self.tracker.feed(self.pad, event):
            pressed = {role.rstrip("+-") for _, role in self.tracker.pressed}
            names = ", ".join(ROLE_NAMES[role] for role, _ in ROLES if role in pressed)
            self.set_subtitle(names or self.idle)


def _spin(title: str, low: float, high: float, value: float, subtitle: str = "") -> Adw.SpinRow:
    row = Adw.SpinRow.new_with_range(low, high, 1)
    row.set_title(title)
    row.set_subtitle(subtitle)
    row.set_value(value)
    return row


def _whole_labels(row: Adw.ComboRow, *, ticks: bool) -> Gtk.SignalListItemFactory:
    """Draw a list's options on as many lines as they need. GTK would cut long ones."""

    def setup(_: object, item: Gtk.ListItem) -> None:
        box = Gtk.Box(spacing=8)
        label = Gtk.Label(
            xalign=0, hexpand=True, wrap=True, natural_wrap_mode=Gtk.NaturalWrapMode.NONE
        )
        label.set_max_width_chars(LIST_CHARACTERS)
        box.append(label)
        if ticks:
            box.append(Gtk.Image(icon_name="object-select-symbolic"))
        item.set_child(box)

    def bind(_: object, item: Gtk.ListItem) -> None:
        box, chosen = item.get_child(), item.get_item()
        assert isinstance(box, Gtk.Box) and isinstance(chosen, Gtk.StringObject)  # noqa: S101
        label, text = box.get_first_child(), chosen.get_string()
        assert isinstance(label, Gtk.Label)  # noqa: S101
        label.set_label(text)
        # A label that may wrap asks for less room than it needs.
        label.set_width_chars(min(len(text), LIST_CHARACTERS))
        if ticks:
            tick, place = box.get_last_child(), item.get_position()
            assert tick is not None  # noqa: S101

            def show(*_: object) -> None:
                tick.set_opacity(row.get_selected() == place)

            show()
            following[box] = row.connect("notify::selected", show)

    def unbind(_: object, item: Gtk.ListItem) -> None:
        if ticks:
            box = item.get_child()
            assert box is not None  # noqa: S101
            row.disconnect(following.pop(box))

    following: dict[Gtk.Widget, int] = {}
    factory = Gtk.SignalListItemFactory()
    factory.connect("setup", setup)
    factory.connect("bind", bind)
    factory.connect("unbind", unbind)
    return factory


def _combo(title: str, labels: list[str], chosen: int, subtitle: str = "") -> Adw.ComboRow:
    row = Adw.ComboRow(
        title=title, subtitle=subtitle, model=Gtk.StringList.new(labels), selected=chosen
    )
    row.set_factory(_whole_labels(row, ticks=False))
    row.set_list_factory(_whole_labels(row, ticks=True))
    return row


class Window(Adw.ApplicationWindow):
    """The PC app."""

    def __init__(self, application: Adw.Application) -> None:
        super().__init__(application=application, title="tubeplay", default_width=640)
        self.set_default_size(640, 760)
        # `saved` is what the file had when the window last read or wrote it.
        self.settings = self.saved = settings.load()
        self.store = Store.load()
        self._destroyed = False
        self._filter_task = _Latest()
        self._sinks_task = _Latest()
        self._cheats_about = _Latest()
        self._library_task = _Serial()
        self._guard_task = _Serial()
        self.session = SessionProcess(self._session_changed)
        self.outputs = connectors()
        self.closing = False
        self.asked: set[str] = set()
        self.pad_rows: list[PadRow] = []
        self.mapping_dialog: MappingDialog | None = None
        self.locked: list[Gtk.Widget] = []  # Not during a session.
        self.next_game: list[Gtk.Widget] = []  # Not during a game.
        # The running game's system, and whether its core has a cable filter on.
        self.core_filter: tuple[str, bool] | None = None
        # The running game's system, once the session has named it. See `_follow_game`.
        self.playing_system: str | None = None

        self.toasts = Adw.ToastOverlay()
        stack = Adw.ViewStack()
        pages = (
            ("play", "Play", "media-playback-start-symbolic", self._play_page()),
            ("picture", "Picture", "video-display-symbolic", self._picture_page()),
            ("controllers", "Controllers", "input-gaming-symbolic", self._controllers_page()),
            ("tv", "TV output", "preferences-system-symbolic", self._tv_page()),
        )
        for name, title, icon, page in pages:
            stack.add_titled_with_icon(page, name, title, icon)
        self.stack = stack
        header = Adw.HeaderBar(
            title_widget=Adw.ViewSwitcher(stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        )
        view = Adw.ToolbarView(content=stack)
        view.add_top_bar(header)
        self.slow_banner = Adw.Banner(button_label="Why?")
        self.slow_banner.connect("button-clicked", lambda _: self._explain_slow())
        self.slow_reason = ""
        view.add_top_bar(self.slow_banner)
        self.waiting_banner = Adw.Banner(title="Close the game to apply the new signal")
        view.add_top_bar(self.waiting_banner)
        self.toasts.set_child(view)
        self.set_content(self.toasts)
        self.connect("close-request", self._close)
        self.connect("unrealize", self._on_destroy)
        self._show_status()
        self.stalls: io.TextIOWrapper | None = None
        self._stall_timer = 0
        self._sync_stall_watch()
        self.client = PadClient()
        GLibUnix.fd_add_full(
            GLib.PRIORITY_DEFAULT,
            self.client.fd,
            GLib.IOCondition.IN | GLib.IOCondition.HUP,
            self._controller_news,
        )
        self._bg(lambda: run_helper("status"), self._helper_status)
        self.connect("map", lambda _: self._ask_about_unknown())
        # Count again after the player added games in the file manager.
        self.connect("notify::is-active", self._focus_changed)

    def _bg[T](self, work: Callable[[], T], done: Callable[[T | Exception], None]) -> None:
        """Run one externally guarded background task, dropping its result after destroy."""
        _dispatch(work, lambda result: None if self._destroyed else done(result))

    def _sync_stall_watch(self) -> None:
        """Enable the UI stall watchdog only while developer live-code mode is on."""
        if self.settings.live_code:
            if self.stalls is None:
                paths.STATE.mkdir(parents=True, exist_ok=True)
                self.stalls = (paths.STATE / "stalls.log").open("w")
                self._still_alive()
                self._stall_timer = GLib.timeout_add(500, self._still_alive)
        else:
            self._stop_stall_watch()

    def _stop_stall_watch(self) -> None:
        if self._stall_timer:
            GLib.source_remove(self._stall_timer)
            self._stall_timer = 0
        if self.stalls is not None:
            faulthandler.cancel_dump_traceback_later()
            self.stalls.close()
            self.stalls = None

    def _still_alive(self) -> bool:
        """Put off a report that is written when the window stalls for two seconds."""
        if self.stalls is None:
            return False
        faulthandler.dump_traceback_later(2, repeat=False, file=self.stalls)
        return True

    # --- Settings ------------------------------------------------------------

    def _update(self, changed: Settings) -> None:
        if changed == self.settings:
            return
        self.settings = changed
        self._sync_stall_watch()
        self.settings = self.saved = settings.save_changes(self.saved, changed)
        self.session.send("reload")

    def _adopt(self) -> None:
        """Take over what the player changed on the TV. The session has saved it."""
        self.settings = self.saved = settings.load()
        self._show_signal()
        self._show_filter()
        self._show_scaler()
        self.volume.set_value(self.settings.volume)
        self.rumble.set_value(self.settings.rumble)

    def toast(self, text: str) -> None:
        if self._destroyed:
            return
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=6))

    # --- Play ----------------------------------------------------------------

    def _play_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        top = Adw.PreferencesGroup()
        self.headline = Gtk.Label(css_classes=["title-1"], margin_top=12)
        self.detail = Gtk.Label(
            css_classes=["dim-label"], wrap=True, justify=Gtk.Justification.CENTER
        )
        self.button = Gtk.Button(halign=Gtk.Align.CENTER, margin_top=18, margin_bottom=12)
        self.button.add_css_class("pill")
        self.button.connect("clicked", lambda _: self._start_or_stop())
        for widget in (self.headline, self.detail, self.button):
            top.add(widget)
        page.add(top)

        library = Adw.PreferencesGroup(title="Library")
        self.library_row = Adw.ActionRow(title="Folder", subtitle_selectable=True)
        choose = Gtk.Button(label="Choose", valign=Gtk.Align.CENTER)
        choose.connect("clicked", lambda _: self._choose_library())
        self.create = Gtk.Button(label="Create folders", valign=Gtk.Align.CENTER)
        self.create.connect("clicked", lambda _: self._create_folders())
        show = Gtk.Button(label="Open", valign=Gtk.Align.CENTER)
        show.connect("clicked", lambda _: self._open_folder(""))
        for button in (self.create, show, choose):
            self.library_row.add_suffix(button)
        library.add(self.library_row)
        self.games_row = Adw.ExpanderRow(title="Games")
        library.add(self.games_row)
        self.counts: dict[str, Gtk.Label] = {}
        for system in SYSTEMS:
            row = Adw.ActionRow(title=system.name, subtitle=f"roms/{system.folder}")
            row.set_activatable(True)
            row.set_tooltip_text("Open this folder")
            row.connect("activated", lambda _, name: self._open_folder(name), system.folder)
            count = Gtk.Label(css_classes=["dim-label"])
            row.add_suffix(count)
            self.games_row.add_row(row)
            self.counts[system.folder] = count
        self.recomps_row = Adw.ExpanderRow(title="Recomps")
        library.add(self.recomps_row)
        self.outlooks: dict[str, Adw.ActionRow] = {}
        # A recomp's own settings need a mouse, so they open on the PC. See onpc.py.
        self.recomp_settings: dict[str, Gtk.Button] = {}
        self.originals: dict[str, Found] = {}
        self.on_pc: Recomp | None = None  # It runs in a window on the PC.
        for recomp in recomps.RECOMPS:
            row = Adw.ActionRow(title=recomp.title)
            self.recomps_row.add_row(row)
            self.outlooks[recomp.key] = row
            change = Gtk.Button(label="Settings", valign=Gtk.Align.CENTER, visible=False)
            change.connect("clicked", lambda _, recomp: self._open_on_pc(recomp), recomp)
            row.add_suffix(change)
            self.recomp_settings[recomp.key] = change
        self.ports_row = Adw.ActionRow(title="Ports (PortMaster)")
        self.ports_button = Gtk.Button(label="Browse", valign=Gtk.Align.CENTER)
        self.ports_button.connect("clicked", lambda _: self._open_portmaster())
        self.ports_row.add_suffix(self.ports_button)
        library.add(self.ports_row)
        self.cheats_row = Adw.ActionRow(title="Cheats")
        self.cheats_button = Gtk.Button(valign=Gtk.Align.CENTER, sensitive=False)
        self.cheats_button.connect("clicked", lambda _: self._download_cheats())
        self.cheats_row.add_suffix(self.cheats_button)
        library.add(self.cheats_row)
        self._cheats_about.run(cheats.about, self._show_cheats)
        page.add(library)

        sound = Adw.PreferencesGroup(title="Sound")
        audio = _combo("Play sound on", ["The TV", "The PC"], int(self.settings.audio is Audio.PC))
        audio.connect(
            "notify::selected",
            lambda row, _: self._update(
                replace(self.settings, audio=Audio.PC if row.get_selected() else Audio.TV)
            ),
        )
        sound.add(audio)
        self.pc_sink = _combo("Output device", [SYSTEM_DEFAULT], 0)
        self.sinks, self.sink_labels = [""], [SYSTEM_DEFAULT]
        self.pc_sink.connect("notify::selected", self._sink_chosen)
        sound.add(self.pc_sink)
        self.locked += [audio, choose, self.pc_sink]
        low, high = settings.VOLUME
        hint = "Percent. Above 100 may distort"
        volume = self.volume = _spin("TV volume", low, high, self.settings.volume, hint)
        volume.get_adjustment().set_step_increment(5)
        volume.connect(
            "notify::value",
            lambda row, _: self._update(replace(self.settings, volume=int(row.get_value()))),
        )
        for row, place in ((volume, 0), (self.pc_sink, 1)):
            audio.bind_property(
                "selected",
                row,
                "visible",
                GObject.BindingFlags.SYNC_CREATE,
                lambda _, selected, place=place: selected == place,
            )
        sound.add(volume)
        page.add(sound)
        self._show_library()
        self._look_for_sinks()
        return page

    def _look_for_sinks(self) -> None:
        self._sinks_task.run(pc_sinks, self._show_sinks)

    def _show_sinks(self, found: dict[str, str] | Exception) -> None:
        if isinstance(found, Exception):
            return
        chosen = self.settings.pc_sink
        if chosen and chosen not in found:
            found = {**found, chosen: "The chosen device (not connected)"}
        names, labels = ["", *found], [SYSTEM_DEFAULT, *found.values()]
        if (names, labels) == (self.sinks, self.sink_labels):
            return
        self.sink_labels = labels
        # An empty list counts as "nothing chosen", which must not be saved.
        self.sinks = []
        self.pc_sink.set_model(Gtk.StringList.new(labels))
        self.pc_sink.set_selected(names.index(chosen))
        self.sinks = names

    def _sink_chosen(self, row: Adw.ComboRow, _: object) -> None:
        if row.get_selected() < len(self.sinks):
            self._update(replace(self.settings, pc_sink=self.sinks[row.get_selected()]))

    def _show_library(self) -> None:
        """Count the games in the background. A large Library takes a while."""
        self.library_row.set_subtitle(GLib.markup_escape_text(self.settings.library))
        library = Library(Path(self.settings.library).expanduser())

        def count() -> Counted:
            if library.root == settings.DEFAULT_LIBRARY:
                library.create_folders()
            counts = {system.folder: len(library.games(system)) for system in SYSTEMS}
            library.games(RECOMPS)  # This looks for the originals.
            ports_count = len(library.games(PORTS))
            ports_need_files = portmaster.missing_files_count(library.root)
            outlooks = {
                recomp.key: recomps.outlook(library.root, recomp, library.originals)
                for recomp in recomps.RECOMPS
            }
            return Counted(
                counts,
                bool(library.missing_folders()),
                outlooks,
                dict(library.originals),
                ports_count,
                ports_need_files,
            )

        self._library_task.run(count, self._counted)

    def _counted(self, result: Counted | Exception) -> None:
        if isinstance(result, Exception):
            self.games_row.set_subtitle(GLib.markup_escape_text(f"Could not be read: {result}"))
            return
        counts = result.games
        self.create.set_visible(result.missing)
        for key, text in result.outlooks.items():
            self.outlooks[key].set_subtitle(GLib.markup_escape_text(text))
        self.originals = result.originals
        for recomp in recomps.RECOMPS:
            ready = onpc.can_open(recomp, self.originals.get(recomp.key))
            self.recomp_settings[recomp.key].set_visible(ready)
            # Of the many arcade games of one program, only those in the Library.
            here = recomp.key in self.originals or not recomp.original.arcade
            self.outlooks[recomp.key].set_visible(here)
        self.recomps_row.set_subtitle(f"{len(result.originals)} of {len(result.outlooks)} can run")
        if not result.ports:
            ports_subtitle = "None installed yet"
        elif result.ports_need_files:
            verb = "needs" if result.ports_need_files == 1 else "need"
            need = (
                "needs game files"
                if result.ports == 1
                else f"{result.ports_need_files} {verb} game files"
            )
            ports_subtitle = f"{result.ports} installed · {need}"
        else:
            ports_subtitle = f"{result.ports} installed"
        self.ports_row.set_subtitle(ports_subtitle)
        for folder, label in self.counts.items():
            label.set_label(str(counts[folder] or ""))
        used = sum(count > 0 for count in counts.values())
        if used:
            self.games_row.set_subtitle(f"{sum(counts.values())} games in {used} systems")
        else:
            self.games_row.set_subtitle("No games yet")

    def _open_portmaster(self) -> None:
        root = Path(self.settings.library).expanduser()

        def changed() -> None:
            self._show_library()
            if self.session.running:
                self.session.send("reload")

        dialog = PortMasterDialog(root, changed, self.toast)
        dialog.present(self)

    def _open_on_pc(self, recomp: Recomp) -> None:
        """Open a recomp in a window, for its own settings."""
        found = self.originals.get(recomp.key)
        if found is None or self.on_pc is not None:
            return
        self.on_pc = recomp
        self._allow_recomps()
        self.toast(f"Press {recomp.menu_key} in the game for its settings")
        saves = Library(Path(self.settings.library).expanduser()).saves(RECOMPS) / recomp.key

        def done(result: Exception | None) -> None:
            self.on_pc = None
            self._allow_recomps()
            if isinstance(result, Exception):
                self.toast(f"{recomp.title} did not open: {result}")

        self._bg(lambda: onpc.play(recomp, found, saves), done)

    def _allow_recomps(self) -> None:
        """Let a recomp run on the PC or on the TV. Two would write the same saves."""
        reason = f"Close {self.on_pc.title} first" if self.on_pc is not None else ""
        if self.session.running:
            reason = "Stop to change this"
        else:
            _allow(self.button, reason)
        for change in self.recomp_settings.values():
            _allow(change, reason)

    def _focus_changed(self, *_: object) -> None:
        if self.is_active():
            self._show_library()
            self._look_for_sinks()

    def _create_folders(self) -> None:
        library = Library(Path(self.settings.library).expanduser())

        def done(result: Exception | None) -> None:
            if isinstance(result, Exception):
                self.toast(f"The folders could not be created: {result}")
            self._show_library()

        self._bg(library.create_folders, done)

    def _show_cheats(self, known: tuple[int, str] | Exception | None) -> None:
        """Say which cheat database is there. See cheats.py."""
        if isinstance(known, tuple):
            count, day = known
            said = f"{count:,} cheat files, {day}"
            self.cheats_button.set_label("Update")
        else:
            said = "Not downloaded"
            self.cheats_button.set_label("Download")
        self.cheats_row.set_subtitle(GLib.markup_escape_text(said))
        self.cheats_button.set_sensitive(True)

    def _download_cheats(self) -> None:
        self.cheats_button.set_sensitive(False)
        self.cheats_row.set_subtitle("Downloading...")

        def done(result: int | Exception) -> None:
            if isinstance(result, Exception):
                self.toast(f"The cheats could not be downloaded: {result}")
            self._cheats_about.run(cheats.about, self._show_cheats)

        self._bg(cheats.download, done)

    def _open_folder(self, system: str) -> None:
        root = Path(self.settings.library).expanduser()
        path = root / "roms" / system if system else root
        if path.is_dir():
            Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(self, None, None)
        else:
            self.toast("This folder does not exist yet")

    def _choose_library(self) -> None:
        dialog = Gtk.FileDialog(title="Choose the Library folder")

        def chosen(source: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                folder = source.select_folder_finish(result)
            except GLib.Error:
                return
            path = folder.get_path() if folder else None
            if path:
                self._update(replace(self.settings, library=path))
                self._show_library()

        dialog.select_folder(self, None, chosen)

    def _start_or_stop(self) -> None:
        if self.session.running:
            self.button.set_sensitive(False)
            self.session.send("stop")
            return
        self.session.state = "starting"
        self.session.start()
        self._show_status()

    def _session_changed(self, status: dict[str, Any]) -> None:
        if status.get("state") == "ended":
            if self.closing:
                self.client.close()
                self.destroy()
                return
            self.button.set_sensitive(True)
        if "settings" in status:
            self._adopt()
        if "state" in status:  # Otherwise the session goes on with what it does.
            self._show_status(status)

    def _show_status(self, status: dict[str, Any] | None = None) -> None:
        details = status or {}
        if details.get("state") != "ended":
            texts = {
                "stopped": ("Stopped", "The TV output is off."),
                "starting": ("Starting", "Switching the TV on."),
                "browsing": ("On the TV", "Choose a game on the TV."),
                "starting game": ("Starting", str(details.get("game", ""))),
                "playing": ("Playing", str(details.get("game", ""))),
                "failed": ("Stopped by an error", str(details.get("message", ""))),
            }
            headline, detail = texts.get(self.session.state, ("", ""))
            if self.session.state == "stopped" and not Path(HELPER).exists():
                detail = "Run ./install.sh once before the first start."
            self.headline.set_label(headline)
            self.detail.set_label(detail)
        running, in_game = self.session.running, self.session.in_game
        if "slow" in details:
            self.slow_reason = str(details["slow"] or "")
        if not self.session.in_game:
            self.waiting_banner.set_revealed(False)
        self.slow_banner.set_title("Extra input lag: games are not drawn directly on the TV")
        self.slow_banner.set_revealed(running and bool(self.slow_reason))
        self.button.set_label("Stop" if running else "Start")
        for name, wanted in (("suggested-action", not running), ("destructive-action", running)):
            (self.button.add_css_class if wanted else self.button.remove_css_class)(name)
        for row in self.locked:
            _allow(row, "Stop to change this" if running else "")
        self._allow_recomps()
        for row in self.next_game:
            _allow(row, "Close the game to change this" if in_game else "")
        _allow(self.pattern, "" if running else "Press Start to use it")
        if not running:
            self.pattern.set_active(False)
        playing = self.session.state == "playing"
        if "cable" in details:
            self.core_filter = str(details.get("system")), bool(details["cable"])
        elif not playing:
            self.core_filter = None
        self._check_core_filter()
        self._follow_game(details)

    def _explain_slow(self) -> None:
        dialog = Adw.AlertDialog(
            heading="Extra input lag",
            body=(
                f"Drawing directly on the TV failed: {self.slow_reason}.\n\n"
                "Games run through the desktop instead. That adds about one and a half frames "
                "of input lag, and scrolling can stutter. tubeplay tries again with the next game."
            ),
        )
        dialog.add_response("close", "Close")
        dialog.present(self)

    # --- Picture -------------------------------------------------------------

    def _picture_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        area = self.settings.area
        signal = Adw.PreferencesGroup(
            title="Signal",
            description="The TV goes dark for a few seconds after a change.",
        )
        self.pattern = Adw.SwitchRow(title="Test pattern", subtitle="Replaces the game list")
        self.pattern.connect("notify::active", lambda *_: self._send_pattern())
        signal.add(self.pattern)
        self.signal_kind = _combo("Position for", ["60 Hz games", "50 Hz games"], 0)
        self.signal_kind.connect("notify::selected", lambda *_: self._show_signal())
        signal.add(self.signal_kind)
        self.showing_signal = False
        place = self.settings.signal
        self.signal_rows = {
            "x": _spin("Left and right", *settings.SIGNAL_X, place.x, "Negative moves left"),
            "y": _spin("Up and down", *settings.SIGNAL_Y, place.y, "TV lines. Negative moves up"),
            "width": _spin("Width", *settings.SIGNAL_WIDTH, place.width, "Percent"),
        }
        for name, row in self.signal_rows.items():
            if name == "x":
                row.get_adjustment().set_step_increment(3)  # The smallest visible move.
            row.connect("notify::value", self._signal_changed, name)
            signal.add(row)
        self._show_signal()
        group = Adw.PreferencesGroup(
            title="Picture area",
            description="Moves the picture inside the signal. Can crop it.",
        )
        page.add(signal)
        rows = {
            "shift_x": _spin("Left and right", -150, 150, area.shift_x, "Positive moves right"),
            "shift_y": _spin("Up and down", -40, 40, area.shift_y, "TV lines. Positive moves down"),
            "width": _spin("Width", 60, 100, area.width, "Percent. Try the signal width first"),
            "height": _spin(
                "Height",
                180,
                288,
                area.height,
                "TV lines",
            ),
        }
        for name, row in rows.items():
            row.connect("notify::value", self._area_changed, name)
            group.add(row)
        fit = _combo(
            "Reduce the height by",
            ["Merging lines (sharp)", "Blending lines (even)"],
            int(not self.settings.sharp),
            "Merging can ripple in vertical scrolling",
        )
        fit.connect(
            "notify::selected",
            lambda row, _: self._update(replace(self.settings, sharp=row.get_selected() == 0)),
        )
        group.add(fit)
        page.add(group)
        page.add(self._filter_group())

        handhelds = Adw.PreferencesGroup(title="Handhelds")
        labels = [label for _, label in HANDHELD_CHOICES]
        values = [value for value, _ in HANDHELD_CHOICES]
        gba = _combo("Game Boy Advance", labels, values.index(self.settings.gba_picture))
        gba.connect("notify::selected", self._handheld_changed, "gba_picture", values)
        game_boy = _combo(
            "Game Boy and Game Boy Color", labels, values.index(self.settings.gb_picture)
        )
        game_boy.connect("notify::selected", self._handheld_changed, "gb_picture", values)
        handhelds.add(gba)
        handhelds.add(game_boy)
        scaler_values = list(SCALER_CHOICES)
        scaler_labels = [label for label, _ in SCALER_CHOICES.values()]
        self.scaler_row = _combo(
            "Full-screen scaling",
            scaler_labels,
            scaler_values.index(self.settings.handheld_scaler),
            SCALER_CHOICES[self.settings.handheld_scaler][1],
        )
        self.scaler_row.connect("notify::selected", self._scaler_chosen)
        handhelds.add(self.scaler_row)
        page.add(handhelds)

        lag = Adw.PreferencesGroup(title="Input lag")
        ahead = Adw.SwitchRow(
            title="Run ahead one frame",
            subtitle="Cuts one frame of lag. For fast emulators",
            active=self.settings.run_ahead,
        )
        ahead.connect(
            "notify::active",
            lambda row, _: self._update(replace(self.settings, run_ahead=row.get_active())),
        )
        lag.add(ahead)
        direct = Adw.SwitchRow(
            title="Draw games directly on the TV",
            subtitle="Halves input lag. Save your work first: GNOME may crash",
            active=self.settings.direct,
        )
        direct.connect(
            "notify::active",
            lambda row, _: self._update(replace(self.settings, direct=row.get_active())),
        )
        lag.add(direct)
        steady = Adw.SwitchRow(
            title="Follow the TV's own refresh",
            subtitle="Less input lag. Turn off if scrolling stutters",
            active=self.settings.real_refresh,
        )
        steady.connect(
            "notify::active",
            lambda row, _: self._update(replace(self.settings, real_refresh=row.get_active())),
        )
        direct.bind_property("active", steady, "visible", GObject.BindingFlags.SYNC_CREATE)
        lag.add(steady)
        self.next_game = [ahead, direct, steady]
        page.add(lag)
        return page

    def _filter_group(self) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(
            title="Analog filter",
            description="Softens the picture like a retro video signal.",
        )
        folders = [system.folder for system in SYSTEMS]
        self.filter_system = _combo(
            "System", [system.name for system in SYSTEMS], folders.index("sega_smd")
        )
        self.filter_row = _combo("Filter", [label for label, _ in FILTER_CHOICES.values()], 0)
        self.filter_system.connect("notify::selected", lambda *_: self._show_filter())
        self.filter_row.connect("notify::selected", self._filter_chosen)
        group.add(self.filter_system)
        group.add(self.filter_row)
        self._show_filter()
        return group

    def _show_filter(self) -> None:
        """Show the filter of the chosen system."""
        system = SYSTEMS[self.filter_system.get_selected()]
        chosen = self.settings.filters.get(system.folder, Filter.OFF)
        self.filter_row.set_selected(list(FILTER_CHOICES).index(chosen))
        self._check_core_filter()

    def _filter_chosen(self, row: Adw.ComboRow, _: object) -> None:
        folder = SYSTEMS[self.filter_system.get_selected()].folder
        chosen = list(FILTER_CHOICES)[row.get_selected()]
        filters = {key: value for key, value in self.settings.filters.items() if key != folder}
        if chosen is not Filter.OFF:
            filters[folder] = chosen
        self._update(replace(self.settings, filters=filters))
        self._check_core_filter()

    def _handheld_changed(
        self, row: Adw.ComboRow, _: object, field: str, values: list[Handheld]
    ) -> None:
        chosen = values[row.get_selected()]
        updated = (
            replace(self.settings, gba_picture=chosen)
            if field == "gba_picture"
            else replace(self.settings, gb_picture=chosen)
        )
        self._update(updated)
        self._check_core_filter()

    def _show_scaler(self) -> None:
        chosen = self.settings.handheld_scaler
        self.scaler_row.set_selected(list(SCALER_CHOICES).index(chosen))
        self.scaler_row.set_subtitle(SCALER_CHOICES[chosen][1])

    def _scaler_chosen(self, row: Adw.ComboRow, _: object) -> None:
        chosen = list(SCALER_CHOICES)[row.get_selected()]
        self.scaler_row.set_subtitle(SCALER_CHOICES[chosen][1])
        self._update(replace(self.settings, handheld_scaler=chosen))
        self._check_core_filter()

    def _fsr_blocks_filter(self, system: System) -> bool:
        return self.settings.handheld_scaler is Scaler.FSR and not handheld_unscaled_reason(
            self.settings, system, self.settings.area.height
        )

    def _check_core_filter(self) -> None:
        """Find out whether the filter can have an effect, and say so."""
        self._filter_task.cancel()
        system = SYSTEMS[self.filter_system.get_selected()]
        if system.native_width:
            self._allow_filter("Not available at higher resolutions")
        elif self._fsr_blocks_filter(system):
            self._allow_filter("Not available with Edge-adaptive (FSR)")
        elif self.core_filter is not None and self.core_filter[0] == system.folder:
            self._allow_filter(CORE_FILTER_ON if self.core_filter[1] else "")
        else:
            self._filter_task.run(
                lambda: saved_cable_filter_on(system),
                lambda on: self._allow_filter(CORE_FILTER_ON if on is True else ""),
            )

    def _allow_filter(self, reason: str) -> None:
        _allow(self.filter_row, reason)
        _, effect = list(FILTER_CHOICES.values())[self.filter_row.get_selected()]
        self.filter_row.set_subtitle(reason or effect)

    def _for_50(self) -> bool:
        """Return whether the signal rows show the position of 50 Hz modes."""
        return self.signal_kind.get_selected() == 1

    def _send_pattern(self) -> None:
        """Show the test pattern in a mode of the chosen kind, or take it away."""
        kind = " 50" if self._for_50() else ""
        self.session.send(f"pattern on{kind}" if self.pattern.get_active() else "pattern off")

    def _show_signal(self) -> None:
        """Show the signal position of the chosen kind of mode."""
        slow = self._for_50()
        place = (self.settings.signal_50 if slow else None) or self.settings.signal
        self.showing_signal = True
        down = self.signal_rows["y"].get_adjustment()
        low, high = settings.SIGNAL_Y_50 if slow else settings.SIGNAL_Y
        down.set_lower(low)
        down.set_upper(high)
        for name, row in self.signal_rows.items():
            row.set_value(getattr(place, name))
        self.showing_signal = False
        self._check_signal_kind()
        if self.pattern.get_active():
            self._send_pattern()

    def _check_signal_kind(self) -> None:
        """Say what the chosen kind of mode is, and whether the TV limits have one."""
        missing = self._for_50() and slow_timing(self.settings.limits) is None
        if missing:
            text = "Blocked by the lowest refresh rate under TV output"
        elif self._for_50():
            text = "Games below 54.7 Hz"
        else:
            text = "Most games, and the game list"
        self.signal_kind.set_subtitle(text)
        for row in self.signal_rows.values():
            _allow(row, "The TV limits allow no 50 Hz mode" if missing else "")

    def _signal_changed(self, row: Adw.SpinRow, _: object, name: str) -> None:
        if self.showing_signal:
            return
        change: dict[str, Any] = {name: int(row.get_value())}
        if self._for_50():
            # From now on this position no longer follows the 60 Hz one.
            start = self.settings.signal_50 or self.settings.signal
            self._update(replace(self.settings, signal_50=replace(start, **change)))
        else:
            signal = replace(self.settings.signal, **change)
            self._update(replace(self.settings, signal=signal))
        self.waiting_banner.set_revealed(self.session.in_game)

    def _area_changed(self, row: Adw.SpinRow, _: object, name: str) -> None:
        area = replace(self.settings.area, **{name: int(row.get_value())})
        self._update(replace(self.settings, area=area))
        if name == "height":
            self._check_core_filter()

    # --- Controllers ---------------------------------------------------------

    def _controllers_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        self.pad_group = Adw.PreferencesGroup(title="Connected controllers")
        self.no_pads = Adw.ActionRow(title="No controller is connected")
        self.pad_group.add(self.no_pads)
        page.add(self.pad_group)

        strength = Adw.PreferencesGroup()
        hint = "Percent of what a game asks for. 0 switches it off"
        low, high = settings.RUMBLE
        rumble = self.rumble = _spin("Rumble", low, high, self.settings.rumble, hint)
        rumble.get_adjustment().set_step_increment(10)
        rumble.connect(
            "notify::value",
            lambda row, _: self._update(replace(self.settings, rumble=int(row.get_value()))),
        )
        strength.add(rumble)
        page.add(strength)

        self.changes = Adw.PreferencesGroup(
            title="Button changes per system",
            description="Applies when a game starts.",
        )
        self.system_row = _combo("System", [system.name for system in SYSTEMS], 0)
        folders = [system.folder for system in SYSTEMS]
        self.system_row.set_selected(folders.index("nintendo_n64"))
        self.system_row.connect("notify::selected", lambda *_: self._show_changes())
        self.changes.add(self.system_row)
        self.change_rows: list[Adw.ComboRow] = []
        page.add(self.changes)
        self._show_changes()
        return page

    def _show_changes(self) -> None:
        for row in self.change_rows:
            self.changes.remove(row)
        folder = SYSTEMS[self.system_row.get_selected()].folder
        names = SYSTEM_TARGET_NAMES.get(folder, {})
        targets = list(TARGETS)
        labels = ["No change"]
        for target in targets:
            label = TARGETS[target][0]
            labels.append(f"{names[target]} ({label.lower()})" if target in names else label)
        current = self.store.systems.get(folder, {})
        self.change_rows = []
        for role in CHANGEABLE:
            chosen = targets.index(current[role]) + 1 if role in current else 0
            row = _combo(ROLE_NAMES[role], labels, chosen)
            row.connect("notify::selected", self._change_chosen, folder, role, targets)
            self.changes.add(row)
            self.change_rows.append(row)
        self._lock_changes()

    def _lock_changes(self) -> None:
        """Lock the button changes of the system whose game runs: it would not take them."""
        folder = SYSTEMS[self.system_row.get_selected()].folder
        # Until the session names the system, it may be any.
        ours = self.session.in_game and self.playing_system in (None, folder)
        for row in self.change_rows:
            _allow(row, "Close the game to change this" if ours else "")

    def _follow_game(self, details: dict[str, Any]) -> None:
        """Show the button changes of the system whose game has started.

        Once for each game: the player may choose another system meanwhile.
        """
        system = details.get("system")
        if not self.session.in_game:
            self.playing_system = None
        elif isinstance(system, str) and system != self.playing_system:
            self.playing_system = system
            folders = [known.folder for known in SYSTEMS]
            if system in folders:
                self.system_row.set_selected(folders.index(system))
        self._lock_changes()

    def _change_chosen(
        self, row: Adw.ComboRow, _: object, folder: str, role: str, targets: list[str]
    ) -> None:
        changes = self.store.systems.setdefault(folder, {})
        if row.get_selected():
            changes[role] = targets[row.get_selected() - 1]
        else:
            changes.pop(role, None)
        self._save_store()

    def _save_store(self) -> None:
        self.store.save()
        self.client.reload()
        self.session.send("reload")

    def _controller_news(self, *_: object) -> bool:
        """Take what the controller process has to say. This never waits."""
        changed, events = self.client.read()
        try:
            if changed:
                self._show_pads()
            for pad, event in events:
                self._feed(pad, event)
        except Exception:
            sys.excepthook(*sys.exc_info())  # GTK would never call this again.
        return self.client.alive

    def _feed(self, pad: Pad, event: Event) -> None:
        dialog = self.mapping_dialog
        if dialog is not None and dialog.pad.number == pad.number:
            dialog.feed(event)
            return
        for row in self.pad_rows:
            if row.pad.number == pad.number:
                row.feed(event)

    def _show_pads(self) -> None:
        pads = self.client.pads
        if [row.pad for row in self.pad_rows] != pads:
            for row in self.pad_rows:
                self.pad_group.remove(row)
            self.pad_rows = [PadRow(pad, self._map, self._forget) for pad in pads]
            for row in self.pad_rows:
                self.pad_group.add(row)
        self.no_pads.set_visible(not pads)
        dialog = self.mapping_dialog
        if dialog is not None and dialog.pad.number not in {pad.number for pad in pads}:
            dialog.close()
            self.toast("The controller was disconnected")
        self._ask_about_unknown()

    def _ask_about_unknown(self) -> None:
        """Open the mapping screen once for a controller nobody knows."""
        unknown = next(
            (
                pad
                for pad in self.client.pads
                if pad.settled and not pad.mapping and pad.device.identity not in self.asked
            ),
            None,
        )
        if unknown is None or self.mapping_dialog is not None or not self.get_mapped():
            return
        self.asked.add(unknown.device.identity)
        self.stack.set_visible_child_name("controllers")
        self._map(unknown)

    def _map(self, pad: Pad) -> None:
        def done(layout: Layout) -> None:
            if layout:
                self.store.mappings[pad.device.identity] = layout
                self._save_store()
                self.toast("Mapping saved")

        def closed(_: object) -> None:
            self.mapping_dialog = None
            self._ask_about_unknown()

        self.mapping_dialog = MappingDialog(pad, done)
        self.mapping_dialog.connect("closed", closed)
        self.mapping_dialog.present(self)

    def _forget(self, pad: Pad) -> None:
        self.store.mappings.pop(pad.device.identity, None)
        self._save_store()

    # --- TV output -----------------------------------------------------------

    def _tv_page(self) -> Gtk.Widget:
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title="Output")
        output_row = _combo(
            "The TV is wired to",
            [output.label for output in self.outputs] or ["No output found"],
            0,
            "Needs your password",
        )
        output_row.set_sensitive(False)
        group.add(output_row)
        self.guard = Adw.SwitchRow(
            title="TV guard",
            subtitle="Keeps the output off outside sessions. Turn off for a normal monitor",
            active=True,
            sensitive=False,
        )
        group.add(self.guard)
        page.add(group)

        signal = Adw.PreferencesGroup(title="Resolution")
        width = _combo(
            "Super resolution",
            ["2560 dots", "3840 dots"],
            int(self.settings.width == 3840),
            "Use 3840 if columns look uneven",
        )
        width.connect(
            "notify::selected",
            lambda row, _: self._update(
                replace(self.settings, width=3840 if row.get_selected() else 2560)
            ),
        )
        signal.add(width)
        page.add(signal)

        limits = Adw.PreferencesGroup(
            title="TV limits",
            description="Games outside these use the nearest mode.",
        )
        now = self.settings.limits
        slowest = _spin("Lowest refresh rate", 48, 60, round(now.min_refresh), "Hz")
        fastest = _spin("Highest refresh rate", 60, 65, round(now.max_refresh), "Hz")
        tallest = _spin("Most lines", 240, 288, now.max_lines, "Above 240, some TVs crop the edges")
        for row, name, kind in (
            (slowest, "min_refresh", float),
            (fastest, "max_refresh", float),
            (tallest, "max_lines", int),
        ):
            row.connect("notify::value", self._limit_changed, name, kind)
            limits.add(row)
        page.add(limits)

        rest = Adw.PreferencesGroup(
            title="Screen saver",
            description="Darkens menus and the test pattern to protect the tube.",
        )
        labels = ["Never", *(f"{minutes} min" for minutes in SAVER_MINUTES[1:])]
        dark = _combo("Go dark after", labels, SAVER_MINUTES.index(self.settings.screen_saver))
        dark.connect(
            "notify::selected",
            lambda row, _: self._update(
                replace(self.settings, screen_saver=SAVER_MINUTES[row.get_selected()])
            ),
        )
        rest.add(dark)
        page.add(rest)
        self.saver_row = dark

        development = Adw.PreferencesGroup(title="Development")
        live = Adw.SwitchRow(
            title="Follow code changes",
            subtitle="For developers. Restarts the game list when tubeplay's code changes",
            active=self.settings.live_code,
        )
        live.connect(
            "notify::active",
            lambda row, _: self._update(replace(self.settings, live_code=row.get_active())),
        )
        development.add(live)
        page.add(development)
        self.output_group, self.output_row = group, output_row
        self.locked += [width, slowest, fastest, tallest]
        return page

    def _helper_status(self, status: dict[str, object] | Exception) -> None:
        """Fill in the output and the guard once the helper has answered."""
        if isinstance(status, Exception):
            self.output_group.set_description(str(status))
            return
        names = [(output.pci, output.name) for output in self.outputs]
        current = (status.get("pci"), status.get("connector"))
        self.output_row.set_selected(next((i for i, n in enumerate(names) if n == current), 0))
        self.guard.set_active(status.get("guard") is not False)
        self.output_row.connect("notify::selected", self._output_chosen)
        self.guard.connect("notify::active", self._guard_changed)
        self.locked += [self.output_row, self.guard]
        self._show_status()

    def _limit_changed(
        self, row: Adw.SpinRow, _: object, name: str, kind: Callable[[float], float]
    ) -> None:
        change: dict[str, Any] = {name: kind(row.get_value())}
        limits = replace(self.settings.limits, **change)
        self._update(replace(self.settings, limits=limits))
        self._check_signal_kind()

    def _output_chosen(self, row: Adw.ComboRow, _: object) -> None:
        if not self.outputs:
            return
        chosen = self.outputs[row.get_selected()]
        guard = "on" if self.guard.get_active() else "off"
        command = ["pkexec", HELPER, "configure", chosen.pci, chosen.name, guard]
        process = Gio.Subprocess.new(command, Gio.SubprocessFlags.NONE)

        def finished(source: Gio.Subprocess, result: Gio.AsyncResult) -> None:
            source.wait_finish(result)
            good = source.get_if_exited() and source.get_exit_status() == 0
            self.toast(f"The TV output is {chosen.label}" if good else "The output was not changed")

        process.wait_async(None, finished)

    def _guard_changed(self, row: Adw.SwitchRow, _: object) -> None:
        value = "on" if row.get_active() else "off"

        def done(result: dict[str, object] | Exception) -> None:
            if isinstance(result, Exception):
                self.toast(str(result))

        self._guard_task.run(lambda: run_helper("guard", value), done)

    # --- Closing -------------------------------------------------------------

    def _on_destroy(self, *_: object) -> None:
        self._destroyed = True
        for slot in (
            self._filter_task,
            self._sinks_task,
            self._cheats_about,
            self._library_task,
            self._guard_task,
        ):
            slot.close()
        self.session.close()
        self._stop_stall_watch()

    def _close(self, _: object) -> bool:
        if not self.session.running:
            self._stop_stall_watch()
            self.client.close()
            return False
        self.closing = True
        self.headline.set_label("Stopping")
        self.session.send("stop")
        return True


class Application(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id="io.github.unplugged000.tubeplay")

    def do_activate(self) -> None:
        window = self.get_active_window() or Window(self)
        window.present()


def main() -> int:
    return int(Application().run([]))
