"""Run RetroArch for one game, with a configuration of its own."""

import contextlib
import os
import re
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from tubeplay.base import paths
from tubeplay.base.settings import Filter, Scaler
from tubeplay.base.timing import CrtMode, GameTiming
from tubeplay.crt.connectors import vulkan_driver_select
from tubeplay.crt.picture import Area, Picture, fsr_size, picture_dots, shader_parameters
from tubeplay.games import core_options
from tubeplay.games.option_lists import Option
from tubeplay.play import failures
from tubeplay.play.priority import raise_priority

_ENVIRONMENT = {
    # No window frame, not even for an instant.
    "LIBDECOR_PLUGIN_DIR": "/nonexistent",
    # RetroArch 1.22.2 sets PW_KEY_NODE_LATENCY to audio_latency (64+ ms), which
    # makes PipeWire drain in 1024-sample (21.3 ms) quanta and stall video frames.
    # A 256-sample (5.3 ms) quantum drains the ringbuffer smoothly without stalls.
    # Before you change this or audio_latency, measure a Nintendo 64 and a 50 Hz game.
    "PIPEWIRE_LATENCY": "256/48000",
}

# RetroArch reads its commands once a frame, and answers VERSION in that frame
# with a line such as `1.22.2`. How long tubeplay waits for the answer, and how
# long it takes a frame to be once an answer did not come.
# Do not ask with GET_STATUS: RetroArch 1.22.2 crashes on it in a tubeplay game.
ANSWER_SECONDS = 0.5
SILENT_FRAME_SECONDS = 0.05
_ANSWER = re.compile(rb"\d+(\.\d+)+")
_GEOMETRY = re.compile(r"\[Core\] Geometry: \d+x(\d+), .*?FPS: ([\d.]+)")
_AV_INFO = re.compile(
    r"\[(?:Core\] Geometry|Environ\] SET_SYSTEM_AV_INFO): \d+x(\d+), .*?FPS: ([\d.]+)"
)


def parse_timing(log: str) -> GameTiming | None:
    """Return the timing a core reported in RetroArch's log, or None if it did not start.

    Cores such as Flycast log a placeholder rate in `[Core] Geometry` at boot and
    announce the game's real rate afterwards via `SET_SYSTEM_AV_INFO`.
    """
    if not _GEOMETRY.search(log):
        return None
    found = [
        (int(lines), float(refresh))
        for lines, refresh in _AV_INFO.findall(log)
        if int(lines) > 0 and float(refresh) > 0
    ]
    if not found:
        return None
    lines, refresh = found[-1]
    return GameTiming(refresh, lines)


# Where RetroArch keeps core options that tubeplay does not use. See `settings_for`.
_OWN_OPTIONS = Path("own-options/core-options.cfg")

_MENU_ENTRIES = (
    "resume_content",
    "restart_content",
    "close_content",
    "save_load_state",
)
_QUICK_MENU = (
    *_MENU_ENTRIES,
    *("savestate_submenu", "replay", "take_screenshot", "undo_save_load_state"),
    *("add_to_favorites", "add_to_playlist", "start_recording", "start_streaming"),
    *("set_core_association", "reset_core_association", "options", "core_options_flush"),
    *("controls", "cheats", "shaders", "save_core_overrides", "save_content_dir_overrides"),
    *("save_game_overrides", "information", "download_thumbnails", "game_ai"),
)
_MAIN_MENU = (
    *("load_core", "load_content", "load_disc", "dump_disc", "eject_disc", "information"),
    *("configurations", "latency", "rewind", "overlays", "help", "quit_retroarch"),
    *("restart_retroarch", "reboot", "shutdown", "online_updater", "core_updater"),
    *("legacy_thumbnail_updater", "advanced_settings", "sublabels"),
)
_MAIN_LISTS = (
    *("favorites", "history", "playlists", "playlist_tabs", "netplay", "settings", "images"),
    *("music", "video", "explore", "contentless_cores", "add_entry"),
)
_NO_KEYS = (
    *("toggle_fast_forward", "hold_fast_forward", "toggle_slowmotion", "hold_slowmotion"),
    *("exit_emulator", "toggle_fullscreen", "rewind", "pause_toggle", "frame_advance", "reset"),
    *("cheat_index_plus", "cheat_index_minus", "cheat_toggle", "screenshot", "audio_mute"),
    *("osk_toggle", "netplay_game_watch", "netplay_player_chat", "volume_up", "volume_down"),
    *("shader_next", "shader_prev", "shader_toggle", "disk_eject_toggle", "disk_next"),
    *("disk_prev", "grab_mouse_toggle", "game_focus_toggle", "desktop_menu_toggle"),
    *("fps_toggle", "state_slot_increase", "state_slot_decrease", "save_state", "load_state"),
    *("movie_record_toggle", "recording_toggle", "streaming_toggle", "runahead_toggle"),
    *("preempt_toggle", "ai_service", "close_content", "statistics_toggle"),
)
START_SELECT = 4  # INPUT_COMBO_START_SELECT
FULL_WINDOW = 24  # ASPECT_RATIO_FULL
FILL_SCREEN = 3  # RGUI_ASPECT_RATIO_LOCK_FILL_SCREEN
POLL_LATE = 2
# How many frames a game runs for each one shown while Select and R2 are held.
# Nintendo 64 games reach only 2 to 3.
# See native/libretro/coreoptions.c.
FAST_FORWARD = 4
# native/display/tvborrow.c needs less than this to end a game that hangs, and to give
# the TV back to GNOME.
GIVE_BACK_SECONDS = 10.0


@dataclass(frozen=True)
class Launch:
    """Everything RetroArch needs to run one game."""

    core: Path
    content: Path | None
    mode: CrtMode
    area: Area
    picture: Picture
    monitor: int  # Position in `outputs.monitor_models()`.
    saves: Path
    states: Path
    bios: Path
    audio_device: str | None = None
    # Start without sound, until `unmute`.
    muted: bool = False
    run_ahead: bool = False
    options: Mapping[str, str] = field(default_factory=dict)
    # Core options in the in-game menu, and the file that keeps the choices.
    offered: Sequence[Option] = ()
    choices: Path | None = None
    remap: Mapping[str, str] = field(default_factory=dict)
    core_title: str = ""  # RetroArch files remaps under the core's own name.
    # Draw directly on the borrowed TV, with this environment. None: on the desktop.
    lease: Mapping[str, str] | None = None
    # Shared memory file for tubeplay's in-game menu overlay. None: use RetroArch's menu.
    overlay: Path | None = None
    # The disc to start with, counted from 0. See native/libretro/coreoptions.c.
    disc: int = 0
    # The cheat codes that are on from the start, and the length of the longest
    # code that the core's parser takes. See cheats.py.
    cheats: Sequence[str] = ()
    cheat_length: int = 255
    extra: Mapping[str, str] = field(default_factory=dict)


def settings_for(launch: Launch, folder: Path) -> dict[str, str]:
    """Return the RetroArch settings for a launch."""
    settings = {
        "video_driver": "vulkan",
        "vulkan_gpu_index": "0",
        "video_fullscreen": "true",
        "video_windowed_fullscreen": "true",
        # The preload library chooses the monitor. See native/display/tvwindow.c.
        "video_monitor_index": "0",
        "video_refresh_rate": f"{launch.mode.refresh:.6f}",
        "video_vsync": "true",
        "video_threaded": "false",
        "video_smooth": "false",
        "video_scale_integer": "false",
        "aspect_ratio_index": str(FULL_WINDOW),
        "video_shader_enable": "true",
        "auto_shaders_enable": "false",
        "video_font_enable": "false",
        # RetroArch stands a vertical arcade game upright. data/crt.slang places it.
        "video_allow_rotate": "true",
        # Input lag.
        "video_max_swapchain_images": "2",
        "video_frame_delay": "0",
        "video_frame_delay_auto": "true",
        "input_poll_type_behavior": str(POLL_LATE),
        "run_ahead_enabled": "false",
        "preemptive_frames_enable": str(launch.run_ahead).lower(),
        "run_ahead_frames": "1",
        "run_ahead_hide_warnings": "true",
        # Sound. A 96 ms ringbuffer keeps 48 ms (2304 samples) free at the 50%
        # rate-control target, above even Mupen64Plus-Next's 33.5 ms (1606-sample)
        # even-frame bursts, while PIPEWIRE_LATENCY keeps the drain quantum at 5.3 ms.
        "audio_driver": "pipewire",
        "audio_device": launch.audio_device or "",
        "audio_latency": "96",
        "audio_sync": "true",
        "audio_mute_enable": str(launch.muted).lower(),
        # Input. The Wayland driver reads the keyboard only while the game has
        # the focus, so typing on the PC monitor does not reach the game.
        "input_driver": "wayland",
        "input_joypad_driver": "udev",
        "input_autodetect_enable": "true",
        "joypad_autoconfig_dir": str(folder / "autoconfig"),
        "input_remapping_directory": str(folder / "remaps"),
        "input_menu_toggle": "escape",
        # Any controller opens the menu and moves in it, not only the first.
        "input_all_users_control_menu": "true",
        "input_menu_toggle_gamepad_combo": str(START_SELECT),
        "pause_nonactive": "false",
        # The in-game menu.
        "menu_driver": "rgui",
        "rgui_aspect_ratio": "0",
        "rgui_aspect_ratio_lock": str(FILL_SCREEN),
        "rgui_show_start_screen": "false",
        "menu_enable_widgets": "false",
        "menu_pause_libretro": "true",
        "menu_linear_filter": "false",
        "menu_timedate_enable": "false",
        "menu_core_enable": "false",
        # The right button confirms, as in the TV browser.
        "menu_swap_ok_cancel_buttons": "false",
        "menu_battery_level_enable": "false",
        "kiosk_mode_enable": "true",
        # The Qt window for the desktop slows the start down.
        "desktop_menu_enable": "false",
        "ui_companion_enable": "false",
        "ui_companion_start_on_boot": "false",
        "quit_on_close_content": "1",
        "quit_press_twice": "false",
        # Files.
        "config_save_on_exit": "false",
        "savefile_directory": str(launch.saves),
        "savestate_directory": str(launch.states),
        "system_directory": str(launch.bios),
        "libretro_info_path": str(paths.CORES / "info"),
        "cache_directory": str(folder / "cache"),
        "screenshot_directory": str(folder / "screenshots"),
        "core_options_path": str(folder / "core-options.cfg"),
        "global_core_options": "true",
        "history_list_enable": "false",
        "savestate_auto_save": "false",
        "savestate_auto_load": "false",
        "savestate_auto_index": "false",
        "savestate_thumbnail_enable": "false",
        "state_slot": "0",
        "autosave_interval": "10",
        "sort_savefiles_enable": "false",
        "sort_savestates_enable": "false",
        "content_runtime_log": "false",
        "content_runtime_log_aggregate": "false",
        # Commands arrive only on standard input. The network port stays shut.
        "stdin_cmd_enable": "true",
        "network_cmd_enable": "false",
    }
    settings |= {f"input_{name}": "nul" for name in _NO_KEYS}
    settings |= {
        f"quick_menu_show_{name}": str(name in _MENU_ENTRIES).lower() for name in _QUICK_MENU
    }
    settings |= {f"menu_show_{name}": "false" for name in _MAIN_MENU}
    settings |= {f"content_show_{name}": "false" for name in _MAIN_LISTS}
    if os.environ.get("TUBEPLAY_SIMULATED"):  # See tools/simtv.py.
        settings |= {"video_vsync": "false", "vrr_runloop_enable": "true", "audio_enable": "false"}
    if launch.offered and launch.overlay is not None:
        # Discs change in tubeplay's menu, behind RetroArch's back. Its record of
        # the disc for the next time would be wrong, so tubeplay keeps one.
        settings["initial_disk_change_enable"] = "false"
    if launch.offered and launch.choices is not None:
        # RetroArch writes its options when the game closes. With tubeplay's own
        # menu it never hears of a change, and would put the values it started
        # with over the player's choices. So it then gets files of its own.
        kept = launch.choices if launch.overlay is None else folder / _OWN_OPTIONS
        settings |= {
            # Kiosk mode would hide the core options.
            "kiosk_mode_enable": "false",
            "quick_menu_show_options": "true",
            # Words instead of small switches, and an explanation at the bottom.
            "rgui_switch_icons": "false",
            "menu_show_sublabels": "true",
            "core_options_path": str(kept),
            # Options for a single game go here, in a folder named after the core.
            "rgui_config_directory": str(kept.parent),
        }
    if launch.overlay is not None:
        settings |= {
            # tubeplay handles the menu button and shows its own save/load state UI.
            "input_menu_toggle": "nul",
            "input_menu_toggle_gamepad_combo": "0",
            # RetroArch's menu is used only when Core Options is opened from tubeplay's menu.
            "quick_menu_show_restart_content": "false",
            "quick_menu_show_close_content": "false",
            "quick_menu_show_save_load_state": "false",
        }
    if launch.lease is not None:
        settings |= {
            "video_context_driver": "khr_display",
            # Controllers only. Other drivers would hear what is typed on the PC.
            "input_driver": "null",
            "video_vsync": "true",
            "vrr_runloop_enable": "false",
            # native/display/tvlease.c times each frame, closer than RetroArch can.
            "video_frame_delay_auto": "false",
        }
    return settings | dict(launch.extra)


def _config_text(values: Mapping[str, str]) -> str:
    for key, value in values.items():
        if '"' in value or "\n" in value:
            raise ValueError(f"RetroArch cannot store this value for {key}: {value!r}")
    return "".join(f'{key} = "{value}"\n' for key, value in values.items())


def write_preset(launch: Launch, folder: Path) -> Path:
    """Write the shader preset, which filters, places and scales the picture."""
    parameters = shader_parameters(launch.area, launch.picture)
    passes = [{"shader": str(paths.DATA_FILES / "crt.slang"), "scale_type": "viewport"}]
    if launch.picture.scaler is Scaler.SHARP:
        parameters["TP_SCALE"] = "1"
    if launch.picture.filter is not Filter.OFF:
        parameters["TP_FILTER"] = str(list(Filter).index(launch.picture.filter))
        analog = {
            "shader": str(paths.DATA_FILES / "filter.slang"),
            # As wide as the picture on the TV, so that crt.slang only copies the dots.
            "scale_type_x": "absolute",
            "scale_x": str(picture_dots(launch.area, launch.picture)),
            "scale_type_y": "source",
            "scale_y": "1.0",
            "float_framebuffer": "true",
        }
        passes.insert(0, analog)
    if launch.picture.scaler is Scaler.FSR:
        if launch.picture.lines < 1:
            raise ValueError("FSR scaling requires a target line count")
        if launch.picture.filter is not Filter.OFF:
            raise ValueError("FSR scaling cannot be combined with an analog filter")
        fsr_w, fsr_h = fsr_size(launch.area, launch.picture)
        passes = [
            {
                "shader": str(paths.DATA_FILES / "fsr_easu.slang"),
                "scale_type_x": "absolute",
                "scale_x": str(fsr_w),
                "scale_type_y": "absolute",
                "scale_y": str(fsr_h),
            },
            {
                "shader": str(paths.DATA_FILES / "fsr_rcas.slang"),
                "scale_type": "source",
                "scale": "1.0",
            },
            *passes,
        ]
    preset = {
        "shaders": str(len(passes)),
        **{f"filter_linear{at}": "false" for at in range(len(passes))},
        **{f"{key}{at}": value for at, one in enumerate(passes) for key, value in one.items()},
        "parameters": ";".join(parameters),
        **parameters,
    }
    path = folder / "crt.slangp"
    paths.write_atomic(path, _config_text(preset))
    return path


def write_files(launch: Launch, folder: Path | None = None) -> Path:
    """Write the configuration, shader preset and core options."""
    folder = folder or paths.RETROARCH
    for path in (folder / "autoconfig", folder / "remaps", launch.saves, launch.states):
        path.mkdir(parents=True, exist_ok=True)
    write_preset(launch, folder)
    paths.write_atomic(folder / "core-options.cfg", _config_text(launch.options))
    if launch.offered:
        # RetroArch looks up the core's description by the name of the file. A
        # game that is running keeps the library it started with.
        shield = folder / launch.core.name
        shutil.copyfile(paths.NATIVE / "coreoptions.so", shield.with_suffix(".new"))
        shield.with_suffix(".new").replace(shield)
        text = core_options.entries(launch.options, launch.offered)
        paths.write_atomic(folder / "offered-options.txt", text)
        if launch.choices is not None:
            launch.choices.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree((folder / _OWN_OPTIONS).parent, ignore_errors=True)
        (folder / _OWN_OPTIONS).parent.mkdir(parents=True, exist_ok=True)
    if launch.core_title:
        # An empty file clears the changes of an earlier start.
        name = launch.core_title
        paths.write_atomic(folder / "remaps" / name / f"{name}.rmp", _config_text(launch.remap))
    config = folder / "retroarch.cfg"
    paths.write_atomic(config, _config_text(settings_for(launch, folder)))
    return config


# Names the file that keeps the TV on. native/display/tvborrow.c has it open until GNOME
# has the TV back, and does not give it to the game.
HOLD = "TUBEPLAY_HOLD_FD"


def holding(lease: Mapping[str, str] | None) -> list[int]:
    """Return the files that a program needs to borrow the TV."""
    return [int(lease[HOLD])] if lease is not None and HOLD in lease else []


def read_status(folder: Path) -> str:
    """Return what became of the TV that the game in this folder borrowed."""
    try:
        return (folder / "lease").read_text(errors="replace").strip()
    except OSError:
        return ""


class RetroArch:
    """One running game."""

    def __init__(self, launch: Launch, folder: Path | None = None) -> None:
        folder = folder or paths.RETROARCH
        self.launch, self.folder = launch, folder
        config = write_files(launch, folder)
        self.log = folder / "retroarch.log"
        self.log.unlink(missing_ok=True)
        command: list[str | Path] = [
            *("retroarch", "--config", config, "--verbose", "--log-file", self.log),
            *("--set-shader", folder / "crt.slangp", "-L"),
            folder / launch.core.name if launch.offered else launch.core,
        ]
        if launch.content is not None:
            command.append(launch.content)
        self.lease = folder / "lease"
        self.lease.unlink(missing_ok=True)
        self.cable_value = folder / "cable-filter"
        self.cable_value.unlink(missing_ok=True)
        self.live_options = folder / "live-options.txt"
        self.live_options.unlink(missing_ok=True)
        self.live_choices = folder / "live-choices.txt"
        # Which disc is in the drive. See `disc`.
        self.disc_file = folder / "disc.txt"
        self.disc_file.unlink(missing_ok=True)
        # The cheat codes that are on. The last game's must not reach this one.
        self.cheats_file = folder / "cheats.txt"
        self.cheats_file.unlink(missing_ok=True)
        if launch.cheats:
            self.set_cheats(launch.cheats)
        # RetroArch answers VERSION on its standard output. See `_next_frame`.
        self.answers = folder / "answers"
        self.answers.unlink(missing_ok=True)
        layers: list[str] = []
        if launch.overlay is not None and all(
            (paths.NATIVE / name).is_file() for name in ("tvoverlay.so", "tvoverlay.json")
        ):
            layers.append("VK_LAYER_TUBEPLAY_overlay")
        if launch.lease is None:
            chosen = {
                "LD_PRELOAD": str(paths.NATIVE / "tvwindow.so"),
                "TUBEPLAY_OUTPUT": str(launch.monitor),
            }
        else:
            mode = launch.mode
            # This program holds the TV, and gives it back however the game ends.
            command.insert(0, paths.NATIVE / "tvborrow")
            layers.append("VK_LAYER_TUBEPLAY_lease")
            chosen = {
                "LD_PRELOAD": str(paths.NATIVE / "tvlease.so"),
                "TUBEPLAY_LEASE_MODE": f"{mode.width}x{mode.lines}@{mode.refresh:.4f}",
                "TUBEPLAY_LEASE_STATUS": str(self.lease),
                **launch.lease,
            }
        if layers:
            chosen |= {
                "VK_ADD_LAYER_PATH": str(paths.NATIVE),
                "VK_INSTANCE_LAYERS": ":".join(layers),
            }
        if launch.overlay is not None:
            chosen["TUBEPLAY_OVERLAY"] = str(launch.overlay)
        if launch.offered:
            chosen |= {
                "TUBEPLAY_CORE": str(launch.core),
                "TUBEPLAY_CORE_OPTIONS": str(folder / "offered-options.txt"),
                "TUBEPLAY_CABLE_FILTER": str(self.cable_value),
                "TUBEPLAY_FAST_FORWARD": str(FAST_FORWARD),
            }
            if launch.overlay is not None:
                chosen |= {
                    "TUBEPLAY_LIVE_OPTIONS": str(self.live_options),
                    "TUBEPLAY_LIVE_CHOICES": str(self.live_choices),
                    "TUBEPLAY_DISC": str(self.disc_file),
                    "TUBEPLAY_DISC_START": str(launch.disc),
                    "TUBEPLAY_CHEATS": str(self.cheats_file),
                    "TUBEPLAY_CHEAT_LENGTH": str(launch.cheat_length),
                }
        with self.answers.open("ab") as answers:
            self.process = subprocess.Popen(
                command,
                env=os.environ | _ENVIRONMENT | vulkan_driver_select() | chosen,
                stdin=subprocess.PIPE,
                stdout=answers,
                stderr=subprocess.DEVNULL,
                # In a group of its own, no signal for the session's group kills tvborrow.
                process_group=None if launch.lease is None else 0,
                pass_fds=holding(launch.lease),
            )
        self.started = time.monotonic()
        self.slot = 0
        self._answered, self._read, self._unfinished = 0, 0, b""
        self._silent = False

    def command(self, text: str) -> None:
        """Send one command, for example `MENU_TOGGLE`."""
        if self.process.stdin is None or self.process.poll() is not None:
            return
        try:
            self.process.stdin.write(text.encode() + b"\n")
            self.process.stdin.flush()
        except BrokenPipeError:
            pass

    def unmute(self) -> None:
        """Give a game that started muted its sound. Only once: RetroArch switches."""
        if self.launch.muted:
            self.launch = replace(self.launch, muted=False)
            self.command("MUTE")

    def _count_answers(self) -> int:
        try:
            with self.answers.open("rb") as answers:
                answers.seek(self._read)
                new = answers.read()
        except OSError:
            return self._answered
        self._read += len(new)
        lines = (self._unfinished + new).split(b"\n")
        self._unfinished = lines.pop()
        self._answered += sum(bool(_ANSWER.fullmatch(line)) for line in lines)
        return self._answered

    def _next_frame(self) -> None:
        """Wait until RetroArch has read every command sent so far.

        It answers VERSION in the frame that reads it.
        """
        if self._silent:
            time.sleep(SILENT_FRAME_SECONDS)
            return
        before = self._count_answers()
        self.command("VERSION")
        deadline = time.monotonic() + ANSWER_SECONDS
        while self._count_answers() == before and self.process.poll() is None:
            if time.monotonic() > deadline:
                # Many frames have passed by now. Do not wait this long again.
                self._silent = True
                return
            time.sleep(0.002)

    def pause(self) -> None:
        self.command("PAUSE_TOGGLE")

    def resume(self, *, reset: bool = False) -> None:
        """Let a paused game run again, and press the console's reset button if asked.

        RetroArch 1.22.2 also resets a game that is paused, but then ignores the
        command to go on, and the old picture stays. So the game runs first.
        """
        self.command("PAUSE_TOGGLE")
        if reset:
            self._next_frame()
            self.command("RESET")

    def select_slot(self, slot: int) -> None:
        """Move RetroArch's active state slot from the tracked slot to `slot`.

        RetroArch takes a step in a frame that reads the command, and only when
        the frame before read none. Steps sent together count as one step, and
        the state then goes to another slot. So each step waits for the frame
        that reads it, and for one more frame that reads no step.
        """
        if slot == self.slot:
            return
        step = "STATE_SLOT_PLUS" if slot > self.slot else "STATE_SLOT_MINUS"
        for _ in range(abs(slot - self.slot)):
            self.command(step)
            self._next_frame()
            self._next_frame()
        self.slot = slot

    def save_state(self, slot: int) -> None:
        """Save the running game's state into `slot`."""
        self.select_slot(slot)
        self.command("SAVE_STATE")

    def load_state(self, slot: int) -> None:
        """Load the running game's state from `slot`."""
        self.select_slot(slot)  # LOAD_STATE_SLOT does not reset the preemptive frames.
        self.command("LOAD_STATE")

    def place(self, area: Area, picture: Picture) -> None:
        """Move or resize the picture of the running game."""
        changed = replace(self.launch, area=area, picture=picture)
        if changed != self.launch:
            self.launch = changed
            self.command(f"SET_SHADER {write_preset(changed, self.folder)}")

    def set_cheats(self, codes: Sequence[str]) -> None:
        """Write the cheat codes that are on, for native/libretro/coreoptions.c.

        It reads them when the game starts, and again when it is told of a
        change: see `Overlay.bump_options`.
        """
        paths.write_atomic(self.cheats_file, "".join(f"{code}\n" for code in codes))

    def disc(self) -> tuple[int, int] | None:
        """Return which disc is in the drive, counted from 0, and how many there are.

        None for a game without a drive. native/libretro/coreoptions.c writes the file.
        """
        try:
            disc, discs = (int(part) for part in self.disc_file.read_text().split())
        except OSError, ValueError:
            return None
        return (disc, discs) if 0 <= disc < discs else None

    def cable_filter(self) -> str:
        """Return the value of the core's own cable filter, or nothing so far."""
        try:
            return self.cable_value.read_text(errors="replace")
        except OSError:
            return ""

    def stop(self, timeout: float = 5.0) -> None:
        """Quit, so that the game's save is written, and insist if needed."""
        self.command("QUIT")
        if self.launch.lease is not None:
            self._stop_borrower(timeout)
            return
        for insist in (self.process.terminate, self.process.kill):
            try:
                self.process.wait(timeout)
            except subprocess.TimeoutExpired:
                insist()
            else:
                return
        self.process.wait()

    def go_first(self) -> None:
        """Let the game go before other programs. A slow frame costs input lag."""
        game = self.process.pid
        if self.launch.lease is not None:  # native/display/tvborrow.c runs it.
            try:
                children = Path(f"/proc/{game}/task/{game}/children").read_text().split()
            except OSError:
                return
            if not children:
                return
            game = int(children[0])
        raise_priority(game)

    def _stop_borrower(self, timeout: float) -> None:
        """Let native/display/tvborrow.c end the game, and never kill tvborrow itself.

        That could crash GNOME. It outlasts the wait when GNOME hangs or is off the
        screen, and as a rule ends by itself later.
        """
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout)
            return
        self.process.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(GIVE_BACK_SECONDS)

    def lease_status(self) -> str:
        """Return "shown", "failed: " and the reason, "returned", or nothing so far."""
        return read_status(self.lease.parent)

    def returned_tv(self) -> bool:
        """Return whether GNOME confirmed that it has the TV back."""
        return self.lease_status() == "returned"

    def problems(self) -> Sequence[str]:
        """Return the errors from RetroArch's log."""
        return failures.errors(self.log_text())

    def timing(self) -> GameTiming | None:
        """Return the timing the core reported."""
        return parse_timing(self.log_text())

    def log_text(self) -> str:
        """Return RetroArch's log so far. See failures.py for what it can say."""
        try:
            return self.log.read_text(errors="replace")
        except OSError:
            return ""
