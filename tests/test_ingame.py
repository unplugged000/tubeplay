"""In-game menu state machine, rendering, shared-memory overlay, and RetroArch wiring."""

import os
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_controllers import XPAD, XPAD_SDL
from tests.test_tv import PAD, FakeClient, FakeSdl
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt.picture import Area, Picture
from tubeplay.games import core_options, states
from tubeplay.input import controllers
from tubeplay.input.evdev import EV_KEY, Event
from tubeplay.play import retroarch
from tubeplay.play.overlay import (
    CAPTURE_BYTES,
    CAPTURE_H,
    CAPTURE_W,
    HEADER_SIZE,
    MAGIC,
    MENU_BYTES,
    OVERLAY_H,
    OVERLAY_W,
    Overlay,
    capture_area,
)
from tubeplay.screens import icons, tv
from tubeplay.screens.browser import Action
from tubeplay.screens.ingame import (
    CHEAT_COLUMNS,
    CLOSE_AGAIN,
    DELETE_AGAIN,
    FOOTER,
    LOAD_AGAIN,
    RELAUNCH_AGAIN,
    RESET_AGAIN,
    SLIDE_STEP,
    SLIDE_WAIT,
    TEXT_COLUMNS,
    Canvas,
    CommandKind,
    InGameMenu,
    MenuCommand,
    MenuSetting,
    ScreenKind,
)


def _screen(menu: InGameMenu) -> ScreenKind:
    return menu.screen


def _menu(tmp_path: Path, *, has_options: bool = True) -> InGameMenu:
    return InGameMenu(
        "Super Mario World",
        "Super Nintendo",
        tmp_path,
        "Super Mario World",
        has_options=has_options,
    )


def test_the_main_screen_names_the_buttons_that_run_the_game_faster(tmp_path: Path) -> None:
    plain = _menu(tmp_path, has_options=True)
    tipped = InGameMenu(
        "Super Mario World",
        "Super Nintendo",
        tmp_path,
        "Super Mario World",
        has_options=True,
        fast_forward=True,
    )
    without, with_tip = plain.render(), tipped.render()
    row = 320 * 4
    changed = {
        at // row
        for at in range(0, len(without), 4)
        if without[at : at + 4] != with_tip[at : at + 4]
    }
    # One line of text, under the screenshot.
    assert changed
    assert changed <= set(range(159, 168))


def test_main_menu_navigation_and_commands(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    assert [label for label, _ in menu.main_items] == [
        "Resume",
        "Save State",
        "Load State",
        "Core Options",
        "Console Reset",
        "Relaunch",
        "Close Game",
    ]
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.RESUME)
    assert menu.act(Action.BACK) == MenuCommand(CommandKind.RESUME)

    menu.act(Action.DOWN)
    menu.act(Action.DOWN)
    menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    assert _screen(menu) is ScreenKind.OPTIONS
    assert menu.act(Action.BACK) is None
    assert _screen(menu) is ScreenKind.MAIN
    menu.act(Action.DOWN)
    for kind, question in (
        (CommandKind.CONSOLE_RESET, RESET_AGAIN),
        (CommandKind.RELAUNCH, RELAUNCH_AGAIN),
        (CommandKind.CLOSE, CLOSE_AGAIN),
    ):
        # The first press asks, because the game's progress would be lost.
        assert menu.act(Action.CONFIRM) is None
        assert (menu.notice, menu.notice_danger) == (question, True)
        # Anything else is an answer too: no.
        menu.act(Action.DOWN)
        assert (menu.notice, menu.notice_danger) == (None, False)
        menu.act(Action.UP)
        assert menu.act(Action.CONFIRM) is None
        # Other news took the place of the question.
        menu.notice = "Controller disconnected"
        assert menu.act(Action.CONFIRM) is None
        assert menu.notice == question
        assert menu.act(Action.CONFIRM) == MenuCommand(kind)
        menu.act(Action.DOWN)

    plain_menu = _menu(tmp_path, has_options=False)
    assert "Core Options" not in [label for label, _ in plain_menu.main_items]


def test_the_last_line_has_room_for_every_text(tmp_path: Path) -> None:
    menu = _menu(tmp_path)
    menu.set_options([core_options.LiveOption("a", "A", "1", (("1", "One"),))], {}, per_game=False)
    menu.set_discs(["Game (Disc 1)", "Game (Disc 2)"], 0)
    menu.set_cheats(["Infinite Lives"], [])
    menu.set_settings([MenuSetting("sound", "Sound", "On")])
    lines: list[str] = []

    def draw_footer(canvas: Canvas, tips: str) -> None:  # noqa: ARG001 - its name is needed
        lines.append(tips)

    menu._draw_footer = draw_footer  # type: ignore[method-assign]
    for screen in ScreenKind:
        menu.screen = screen
        menu.render()
    assert len(lines) == len(ScreenKind)
    lines += [
        RESET_AGAIN,
        RELAUNCH_AGAIN,
        CLOSE_AGAIN,
        LOAD_AGAIN.format(9),
        DELETE_AGAIN.format(9),
    ]
    assert max(icons.width(line) for line in lines) <= 8 * TEXT_COLUMNS


def test_all_text_keeps_away_from_the_edges(tmp_path: Path) -> None:
    """A TV hides them. The rows' text begins and ends where that of the TV browser does."""
    menu = _menu(tmp_path)
    canvas = menu._canvas = RecordingCanvas()
    menu.set_options([core_options.LiveOption("a", "A", "1", (("1", "One"),))], {}, per_game=False)
    menu.set_discs(["A Long Name of a Game with Many Discs (Disc 1)", "Game (Disc 2)"], 0)
    menu.set_cheats([f"Infinite Lives in Every Stage {n}" for n in range(20)], [])
    menu.set_settings([MenuSetting("sound", "Sound", "On", "Some words about it. " * 6)])
    for screen in ScreenKind:
        menu.screen = screen
        menu.render()
        for x, _, text in canvas.drawn:
            assert x >= tv.MARGIN_X, (screen, text)
            assert x + 8 * len(text) <= OVERLAY_W - tv.MARGIN_X, (screen, text)


def test_all_entries_stand_above_the_footer(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    menu.set_discs(["Game (Disc 1)", "Game (Disc 2)"], 0)
    menu.set_cheats(["Infinite Lives"], [])
    menu.set_settings([MenuSetting("sound", "Sound", "On")])
    assert len(menu.main_items) == 10
    menu.act(Action.UP)  # Around to the last.
    picture, row = menu.render(), OVERLAY_W * 4
    bar = bytes((*menu.palette.bar, 255))
    lines = [y for y in range(OVERLAY_H) if picture[y * row + 16 * 4 :][:4] == bar]
    assert len(lines) == 16
    assert lines[-1] < FOOTER


def test_tubeplays_settings_change_in_the_menu(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    assert "Settings" not in [label for label, _ in menu.main_items]
    why = "Not for this system."
    menu.set_settings(
        [MenuSetting("filter", "Filter", "-", why, fixed=True), MenuSetting("sound", "Sound", "On")]
    )
    assert menu.main_items[4][0] == "Settings"
    for _ in range(4):
        menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    assert _screen(menu) is ScreenKind.SETTINGS
    with_reason = menu.render()
    # What cannot change here gives no command, and the menu says why.
    for action in (Action.CONFIRM, Action.PAGE_UP, Action.PAGE_DOWN):
        assert menu.act(action) is None
    assert menu.act(Action.DOWN) is None
    assert menu.render() != with_reason
    for action, step in ((Action.CONFIRM, 0), (Action.PAGE_UP, -1), (Action.PAGE_DOWN, 1)):
        wanted = MenuCommand(CommandKind.CHANGE_SETTING, key="sound", step=step)
        assert menu.act(action) == wanted
    menu.set_settings([MenuSetting("filter", "Filter", "-", why, fixed=True)])
    assert menu.setting_cursor == 0  # The sound went to the PC: its rows are gone.
    menu.act(Action.BACK)
    assert _screen(menu) is ScreenKind.MAIN
    assert menu.main_items[menu.main_cursor][0] == "Settings"


def test_a_game_with_several_discs_can_change_them(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    menu.set_discs(["Game (Disc 1)"], 0)
    assert "Change Disc" not in [label for label, _ in menu.main_items]
    menu.set_discs(["Game (Disc 1)", "Game (Disc 2)", "Game (Disc 3)"], 1)
    assert menu.main_items[3] == ("Change Disc", "2/3")
    assert menu.main_items[4][0] == "Core Options"
    for _ in range(3):
        menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    assert _screen(menu) is ScreenKind.DISCS
    assert menu.disc_cursor == 1  # On the disc that is in the drive.
    assert menu.act(Action.CONFIRM) is None
    assert menu.notice == "Disc 2 is in the drive"
    assert menu.act(Action.DOWN) is None
    assert menu.notice is None
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.SET_DISC, 2)
    menu.act(Action.DOWN)  # Around to the first.
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.SET_DISC, 0)
    assert menu.act(Action.BACK) is None
    assert _screen(menu) is ScreenKind.MAIN


def test_cheats_are_switched_one_by_one_and_off_all_at_once(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    assert "Cheats" not in [label for label, _ in menu.main_items]
    menu.set_cheats(["Infinite Lives", "Infinite Energy", "Level Select"], [])
    assert menu.main_items[3] == ("Cheats", "")
    assert menu.main_items[4][0] == "Core Options"
    for _ in range(3):
        menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    assert _screen(menu) is ScreenKind.CHEATS
    assert menu.act(Action.REMOVE) is None
    assert menu.notice == "No cheat is on"
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.SET_CHEATS)
    assert menu.cheats_on == {0}
    assert not menu.notice
    menu.act(Action.UP)  # Around to the last.
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.SET_CHEATS)
    assert menu.cheats_on == {0, 2}
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.SET_CHEATS)
    assert menu.cheats_on == {0}  # Off again.
    menu.act(Action.CONFIRM)
    assert menu.act(Action.BACK) is None
    assert _screen(menu) is ScreenKind.MAIN
    assert menu.main_items[3] == ("Cheats", "2 on")
    # The cursor is where it was, and Select switches every cheat off.
    assert menu.act(Action.CONFIRM) is None
    assert menu.cheat_cursor == 2
    assert menu.act(Action.REMOVE) == MenuCommand(CommandKind.SET_CHEATS)
    assert (menu.cheats_on, menu.notice) == (set(), "All cheats are off")


def test_a_long_list_of_cheats_is_paged_through(tmp_path: Path) -> None:
    menu = _menu(tmp_path)
    long = "Infinite Energy for Player One and Player Two in Every Stage (Game Genie)"
    menu.set_cheats([long, *[f"Cheat {number}" for number in range(2, 31)]], [0, 29, 99])
    assert menu.cheats_on == {0, 29}
    for _ in range(3):
        menu.act(Action.DOWN)
    menu.act(Action.CONFIRM)
    first = menu.render()
    assert len(first) == MENU_BYTES
    menu.act(Action.PAGE_DOWN)
    assert (menu.cheat_cursor, menu.cheat_top) == (8, 1)
    assert menu.render() != first
    for _ in range(4):
        menu.act(Action.LETTER_DOWN)
    assert (menu.cheat_cursor, menu.cheat_top) == (29, 22)  # No further than the last.
    menu.act(Action.DOWN)
    assert (menu.cheat_cursor, menu.cheat_top) == (0, 0)
    menu.act(Action.PAGE_UP)
    assert menu.cheat_cursor == 0
    menu.act(Action.UP)
    menu.act(Action.PAGE_UP)
    assert (menu.cheat_cursor, menu.cheat_top) == (21, 21)
    # The game's cheats went away while their screen was open: back to the main menu.
    menu.set_cheats([], [])
    assert _screen(menu) is ScreenKind.MAIN
    assert len(menu.render()) == MENU_BYTES
    menu.set_cheats(["One"], [0])
    assert menu.cheat_cursor == 0


def test_the_disc_screen_shows_the_end_of_a_long_name(tmp_path: Path) -> None:
    menu = _menu(tmp_path)
    long = "Metal Gear Solid - Integral (Japan) (En,Ja) (Disc 2) (Rev 1)"
    menu.set_discs(["Short (Disc 1)", long, *[f"Disc {n}" for n in range(3, 13)]], 0)
    menu.act(Action.DOWN)
    menu.act(Action.DOWN)
    menu.act(Action.DOWN)
    menu.act(Action.CONFIRM)
    first = menu.render()
    menu.act(Action.DOWN)
    second = menu.render()
    assert len(first) == len(second) == MENU_BYTES
    assert first != second
    # Twelve discs do not fit: the list follows the cursor.
    menu.act(Action.UP)
    menu.act(Action.UP)
    assert (menu.disc_cursor, menu.disc_top) == (11, 4)
    assert menu.render() != first
    # Fewer discs than the cursor knows: back to the main menu.
    menu.set_discs([], 0)
    assert _screen(menu) is ScreenKind.MAIN
    assert len(menu.render()) == MENU_BYTES


def test_save_and_load_slot_screens(tmp_path: Path) -> None:
    slot1 = states.state_path(tmp_path, "Super Mario World", 1)
    slot5 = states.state_path(tmp_path, "Super Mario World", 5)
    slot1.write_bytes(b"old")
    slot5.write_bytes(b"new")
    os.utime(slot1, (1_700_000_000, 1_700_000_000))
    os.utime(slot5, (1_700_001_000, 1_700_001_000))

    menu = _menu(tmp_path)
    # Open Load State: cursor lands on the newest occupied slot (Slot 5).
    menu.act(Action.DOWN)
    menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    assert _screen(menu) is ScreenKind.LOAD
    assert menu.slot_cursor == 5
    # The first press asks: the game goes back to where it was then.
    assert menu.act(Action.CONFIRM) is None
    assert (menu.notice, menu.notice_danger) == (LOAD_AGAIN.format(5), True)
    menu.act(Action.UP)
    menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    # Select asks about something else, and that is no answer to the first question.
    assert menu.act(Action.REMOVE) is None
    assert menu.notice == DELETE_AGAIN.format(5)
    assert menu.act(Action.CONFIRM) is None
    assert (menu.notice, menu.confirm_delete) == (LOAD_AGAIN.format(5), None)
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.LOAD_SLOT, 5)
    assert menu.notice is None

    # Empty slot in Load State does not emit a load command.
    menu.act(Action.DOWN)
    assert menu.slot_cursor == 6
    assert menu.act(Action.CONFIRM) is None
    assert menu.notice == "Slot 6 is empty"

    # Back to main, open Save State: remembers last_slot (5), can save to empty slot 7.
    menu.act(Action.BACK)
    assert _screen(menu) is ScreenKind.MAIN
    menu.act(Action.UP)  # From Load State to Save State.
    menu.act(Action.CONFIRM)
    assert _screen(menu) is ScreenKind.SAVE
    assert menu.slot_cursor == 5
    menu.act(Action.DOWN)
    menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.SAVE_SLOT, 7)


def test_delete_requires_two_presses_and_cancels_on_move(tmp_path: Path) -> None:
    states.state_path(tmp_path, "Super Mario World", 2).write_bytes(b"data")
    menu = _menu(tmp_path)
    menu.act(Action.DOWN)
    menu.act(Action.CONFIRM)  # Save State
    menu.act(Action.DOWN)
    menu.act(Action.DOWN)  # Slot 2

    # First press arms confirmation.
    assert menu.act(Action.REMOVE) is None
    assert menu.confirm_delete == 2
    assert menu.notice_danger

    # Moving cancels confirmation.
    menu.act(Action.DOWN)
    assert menu.confirm_delete is None
    assert menu.act(Action.REMOVE) is None  # Slot 3 is empty.
    assert menu.confirm_delete is None

    # Returning to Slot 2: an external notice disarms delete confirmation.
    menu.act(Action.UP)
    assert menu.act(Action.REMOVE) is None
    assert menu.confirm_delete == 2
    menu.notice = "Controller disconnected"
    assert menu.confirm_delete is None
    assert menu.act(Action.REMOVE) is None  # Re-prompts instead of deleting.
    assert menu.confirm_delete == 2
    assert menu.act(Action.REMOVE) == MenuCommand(CommandKind.DELETE_SLOT, 2)
    assert (menu.notice, menu.notice_danger, menu.confirm_delete) == ("Deleted Slot 2", False, None)


def test_render_produces_full_320x240_rgba_frames(tmp_path: Path) -> None:
    states.state_path(tmp_path, "Super Mario World", 0).write_bytes(b"data")
    shot = bytes((64, 128, 192, 255)) * (CAPTURE_W * CAPTURE_H)
    states.write_png(
        states.screenshot_path(tmp_path, "Super Mario World", 0), CAPTURE_W, CAPTURE_H, shot
    )
    menu = _menu(tmp_path)
    menu.set_live_capture(shot)
    main_frame = menu.render()
    assert len(main_frame) == MENU_BYTES

    menu.act(Action.DOWN)
    menu.act(Action.CONFIRM)
    save_frame = menu.render()
    assert len(save_frame) == MENU_BYTES
    assert save_frame != main_frame


def test_core_options_screen_navigation_and_actions(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    options = [
        core_options.LiveOption(
            "snes9x_audio_interpolation",
            "Audio Interpolation",
            "gaussian",
            (("gaussian", "Gaussian"), ("sinc", "Sinc"), ("none", "None")),
            info="Original is a little dull.",
            restart=False,
        ),
        core_options.LiveOption(
            "snes9x_region",
            "Console Region (Relaunch)",
            "auto",
            (("auto", "Auto"), ("ntsc", "NTSC")),
            info="European games at 60 Hz.",
            restart=True,
        ),
    ]
    menu.set_options(options, {"snes9x_audio_interpolation": "gaussian"}, per_game=False)
    for _ in range(3):
        menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) is None
    assert _screen(menu) is ScreenKind.OPTIONS
    assert len(menu.render()) == MENU_BYTES

    # Right cycles value and emits SET_OPTION.
    cmd = menu.act(Action.PAGE_DOWN)
    assert cmd == MenuCommand(
        CommandKind.SET_OPTION, key="snes9x_audio_interpolation", value="sinc"
    )
    assert menu.notice is None

    # An option that waits for Relaunch says so in its name, and nowhere else.
    menu.act(Action.DOWN)
    cmd = menu.act(Action.PAGE_DOWN)
    assert cmd == MenuCommand(CommandKind.SET_OPTION, key="snes9x_region", value="ntsc")
    assert menu.notice is None

    # Change for This Game and Reset to Defaults rows.
    menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.TOGGLE_GAME_OPTIONS)
    menu.act(Action.DOWN)
    assert menu.act(Action.CONFIRM) == MenuCommand(CommandKind.RESET_OPTIONS)

    # Back returns directly to tubeplay's main menu.
    assert menu.act(Action.BACK) is None
    assert _screen(menu) is ScreenKind.MAIN


def test_overlay_shared_memory_protocol(tmp_path: Path) -> None:
    path = tmp_path / "overlay.bin"
    overlay = Overlay(path)
    try:
        overlay.set_rects(Area(10, 20, 2500, 220), Area(100, 30, 1800, 160))
        frame = bytes((12, 34, 56, 255)) * (320 * 240)
        overlay.show(frame)

        raw = path.read_bytes()
        header = struct.unpack_from("<16I", raw, 0)
        assert header[0] == MAGIC
        assert header[1] == 1  # visible
        assert header[2] == 1  # generation
        assert header[3:7] == (10, 20, 2500, 220)
        assert header[9:13] == (100, 30, 1800, 160)
        assert raw[HEADER_SIZE : HEADER_SIZE + 4] == bytes((12, 34, 56, 255))

        token = overlay.request_capture()
        assert not overlay.capture_ready(token)
        # Simulate tvoverlay.c writing capture pixels and bumping capture_gen.
        cap = bytes((9, 8, 7, 255)) * (CAPTURE_W * CAPTURE_H)
        overlay._mem[HEADER_SIZE + MENU_BYTES : HEADER_SIZE + MENU_BYTES + CAPTURE_BYTES] = cap
        struct.pack_into("<I", overlay._mem, 32, token)
        struct.pack_into("<I", overlay._mem, 52, 42)
        assert overlay.capture_ready(token)
        assert overlay.read_capture() == cap
        assert overlay.core_frames() == 42

        overlay.hide()
        assert struct.unpack_from("<I", path.read_bytes(), 4)[0] == 0
    finally:
        overlay.close()


def test_the_wish_for_a_disc_is_one_number_in_the_shared_memory(tmp_path: Path) -> None:
    overlay = Overlay(tmp_path / "overlay.bin")
    try:
        raw = (tmp_path / "overlay.bin").read_bytes
        assert struct.unpack_from("<I", raw(), 60) == (0,)
        overlay.want_disc(0)
        assert struct.unpack_from("<I", raw(), 60) == (1,)  # Zero means no wish.
        overlay.want_disc(4)
        assert struct.unpack_from("<I", raw(), 60) == (5,)
    finally:
        overlay.close()
    overlay.want_disc(1)  # Closed: nothing happens.


def test_retroarch_says_which_disc_is_in(tmp_path: Path) -> None:
    game = retroarch.RetroArch.__new__(retroarch.RetroArch)
    game.disc_file = tmp_path / "disc.txt"
    assert game.disc() is None
    for text, drive in (
        ("1 3\n", (1, 3)),
        ("0 1\n", (0, 1)),
        ("3 3\n", None),
        ("0 0\n", None),
        ("", None),
        ("one two", None),
        ("1", None),
    ):
        game.disc_file.write_text(text)
        assert game.disc() == drive, text


def test_tubeplay_remembers_the_disc_in_the_drive(tmp_path: Path) -> None:
    folder = tmp_path / "states"
    assert states.read_disc(folder, "Game") == 0
    states.write_disc(folder, "Game", 0)
    assert not folder.exists()  # The first disc needs no file.
    states.write_disc(folder, "Game", 2)
    assert states.disc_path(folder, "Game").read_text() == "2\n"
    assert states.read_disc(folder, "Game") == 2
    assert states.read_disc(folder, "Other") == 0
    states.write_disc(folder, "Game", 0)
    assert not states.disc_path(folder, "Game").exists()
    for text in ("", "two", "-3"):
        states.disc_path(folder, "Game").write_text(text)
        assert states.read_disc(folder, "Game") == 0


def test_capture_area_crops_handheld_picture() -> None:
    area = Area(0, 0, 2560, 240)
    assert capture_area(area, Picture()) == area
    gb = capture_area(area, Picture(width_share=0.5, lines=144))
    assert gb == Area(640, 48, 1280, 144)


def test_retroarch_config_and_profiles_for_overlay(tmp_path: Path) -> None:
    launch = retroarch.Launch(
        core=tmp_path / "core.so",
        content=None,
        mode=make_mode(GameTiming(60, 240)),
        area=Area(0, 0, 2560, 240),
        picture=Picture(),
        monitor=1,
        saves=tmp_path / "saves",
        states=tmp_path / "states",
        bios=tmp_path / "bios",
        overlay=tmp_path / "overlay.bin",
    )
    cfg = retroarch.settings_for(launch, tmp_path)
    assert cfg["input_menu_toggle"] == "nul"
    assert cfg["input_menu_toggle_gamepad_combo"] == "0"
    assert cfg["quick_menu_show_save_load_state"] == "false"
    assert cfg["quick_menu_show_restart_content"] == "false"
    assert cfg["quick_menu_show_close_content"] == "false"
    assert cfg["state_slot"] == "0"
    assert cfg["savestate_auto_index"] == "false"
    # Otherwise frames come late: half of the buffer must hold the longest burst of sound
    # of a Nintendo 64 game, and PipeWire must empty it in steps far below a frame.
    samples, rate = map(int, retroarch._ENVIRONMENT["PIPEWIRE_LATENCY"].split("/"))
    assert int(cfg["audio_latency"]) / 2 > 33.5 and samples / rate < 1 / 120

    controllers.write_profiles(
        tmp_path, [(XPAD, controllers.from_sdl(XPAD_SDL, XPAD))], menu_toggle=False
    )
    profile_text = (tmp_path / "udev/tubeplay-0.cfg").read_text()
    assert "input_menu_toggle" not in profile_text
    assert 'input_a_btn = "1"' in profile_text


def test_menu_button_from_home_and_select_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tv, "PadClient", FakeClient)
    inputs = tv.Inputs(FakeSdl())
    try:
        client = inputs.client
        assert isinstance(client, FakeClient)
        # Home button opens menu.
        client.events = [(PAD, Event(EV_KEY, 0x13C, 1)), (PAD, Event(EV_KEY, 0x13C, 0))]
        assert inputs.wait(0.05)[0] == [Action.MENU]
        # Start held then Select pressed opens menu without emitting REMOVE.
        client.events = [
            (PAD, Event(EV_KEY, 0x13B, 1)),
            (PAD, Event(EV_KEY, 0x13A, 1)),
            (PAD, Event(EV_KEY, 0x13A, 0)),
            (PAD, Event(EV_KEY, 0x13B, 0)),
        ]
        assert inputs.wait(0.05)[0] == [Action.MENU]
    finally:
        os.close(inputs.client.fd)
        os.close(inputs.client.writer)  # type: ignore[attr-defined]


class RecordingCanvas(Canvas):
    """Records every drawn string with its coordinates."""

    def __init__(self) -> None:
        super().__init__()
        self.drawn: list[tuple[int, int, str]] = []

    def clear(self, colour: tuple[int, int, int] = (0, 0, 0)) -> None:
        self.drawn.clear()
        super().clear(colour)

    def text(
        self, x: int, y: int, label: str, colour: tuple[int, int, int], letter: int = 8
    ) -> None:
        self.drawn.append((x, y, label))
        super().text(x, y, label, colour, letter)


def _row_texts(canvas: RecordingCanvas, row: int) -> list[str]:
    """Return the strings drawn on list row `row` (0-indexed)."""
    y = 35 + row * 18 + 5
    return [label for _, ty, label in canvas.drawn if ty == y]


def test_core_option_names_and_values_scroll_when_hovered(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    canvas = RecordingCanvas()
    menu._canvas = canvas
    options = [
        core_options.LiveOption(
            "slowdown",
            "Reduce Slowdown (Hack, Unsafe)",
            "compatible",
            (("compatible", "Compatible"), ("off", "Off")),
        ),
        core_options.LiveOption(
            "palette",
            "Color Palette",
            "fbx",
            (("fbx", "FBX's NES Classic (fixed)"), ("default", "Default")),
        ),
        core_options.LiveOption(
            "both",
            "Very Long Option Name (Relaunch)",
            "long",
            (("long", "Very Long Option Value Name"),),
        ),
        core_options.LiveOption(
            "short",
            "Hi-Res Blending",
            "merge",
            (("merge", "Merge"),),
        ),
    ]
    menu.set_options(options, {}, per_game=False)
    menu.screen = ScreenKind.OPTIONS

    # Row 0: long option name scrolls while hovered; short value stays put.
    assert menu.slides()
    first_frame = menu.render(0.0)
    assert _row_texts(canvas, 0) == ["Reduce Slowdown (H..", "< Compatible >"]
    assert _row_texts(canvas, 1) == ["Color Palette", "FBX's NES Classic (.."]

    mid_frame = menu.render(SLIDE_WAIT + 2.5 * SLIDE_STEP)
    assert mid_frame != first_frame
    assert _row_texts(canvas, 0) == ["duce Slowdown (Hac..", "< Compatible >"]
    # Unhovered row 1 does not scroll.
    assert _row_texts(canvas, 1) == ["Color Palette", "FBX's NES Classic (.."]

    menu.render(SLIDE_WAIT + 10.5 * SLIDE_STEP)
    assert _row_texts(canvas, 0) == ["wdown (Hack, Unsafe)", "< Compatible >"]

    # Row 1: short option name stays still; long value scrolls inside < ... >.
    menu.act(Action.DOWN)
    assert menu.slides()
    before_standing = menu.standing()
    menu.render(0.0)
    assert _row_texts(canvas, 1) == ["Color Palette", "< FBX's NES Class.. >"]
    menu.render(SLIDE_WAIT + 8.5 * SLIDE_STEP)
    assert _row_texts(canvas, 1) == ["Color Palette", "< S Classic (fixed) >"]

    # Changing the option value updates standing() so scrolling resets.
    menu.act(Action.PAGE_DOWN)
    assert menu.standing() != before_standing
    assert not menu.slides()
    menu.render(0.0)
    assert _row_texts(canvas, 1) == ["Color Palette", "< Default >"]

    # Row 2: both label and value scroll without colliding.
    menu.act(Action.DOWN)
    assert menu.slides()
    menu.render(SLIDE_WAIT + 5.5 * SLIDE_STEP)
    left, right = _row_texts(canvas, 2)
    assert right.startswith("< ")
    assert right.endswith(" >")
    assert len(left) + len(right) <= 35

    # Row 3 (short) and action rows do not slide.
    menu.act(Action.DOWN)
    assert not menu.slides()
    menu.act(Action.DOWN)
    assert not menu.slides()


def test_long_cheat_and_setting_names_scroll_when_hovered(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    canvas = RecordingCanvas()
    menu._canvas = canvas

    long_cheat = "Infinite Energy for Player One and Player Two in Every Stage"
    assert len(long_cheat) > CHEAT_COLUMNS
    menu.set_cheats([long_cheat, "Short Cheat"], [])
    menu.screen = ScreenKind.CHEATS

    assert menu.slides()
    standing_before = menu.standing()
    menu.render(0.0)
    assert _row_texts(canvas, 0) == [long_cheat[: CHEAT_COLUMNS - 2] + "..", "Off"]

    menu.render(SLIDE_WAIT + 3.5 * SLIDE_STEP)
    assert _row_texts(canvas, 0) == [long_cheat[3 : 3 + CHEAT_COLUMNS - 2] + "..", "Off"]

    end_offset = len(long_cheat) - CHEAT_COLUMNS
    menu.render(SLIDE_WAIT + (end_offset + 0.5) * SLIDE_STEP)
    assert _row_texts(canvas, 0) == [long_cheat[end_offset:], "Off"]

    # Toggling the cheat does not reset scroll position.
    menu.act(Action.CONFIRM)
    assert menu.standing() == standing_before

    # Moving to a short cheat stops scrolling; long cheat goes back to its start.
    menu.act(Action.DOWN)
    assert not menu.slides()
    menu.render(SLIDE_WAIT + 5.5 * SLIDE_STEP)
    assert _row_texts(canvas, 0) == [long_cheat[: CHEAT_COLUMNS - 2] + "..", "On"]

    # Settings with a long label or value also scroll when hovered.
    menu.set_settings(
        [
            MenuSetting("long", "Very Long Setting Name That Overflows", "Genesis Notch + Low"),
            MenuSetting("short", "Sound", "On"),
        ]
    )
    menu.screen = ScreenKind.SETTINGS
    assert menu.slides()
    menu.render(0.0)
    left0, right0 = _row_texts(canvas, 0)
    assert right0.startswith("< ")
    assert right0.endswith(" >")
    assert len(left0) + len(right0) <= 35
    menu.render(SLIDE_WAIT + 4.5 * SLIDE_STEP)
    left1, right1 = _row_texts(canvas, 0)
    assert left1 != left0
    assert right1 != right0
    assert len(left1) + len(right1) <= 35


def test_tv_app_tracks_in_game_menu_sliding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [10.0]
    monkeypatch.setattr(tv, "time", SimpleNamespace(monotonic=lambda: now[0]))
    app = tv.TvApp.__new__(tv.TvApp)
    app.menu_standing = ()
    app.menu_standing_since = 0.0
    initial_slid: tuple[int, ...] = ()
    app.menu_slid = initial_slid

    shown: list[bytes] = []
    overlay: Any = SimpleNamespace(show=shown.append)
    menu = _menu(tmp_path, has_options=True)
    menu.set_options(
        [
            core_options.LiveOption(
                "slowdown",
                "Reduce Slowdown (Hack, Unsafe)",
                "compatible",
                (("compatible", "Compatible"), ("off", "Off")),
            )
        ],
        {},
        per_game=False,
    )
    menu.screen = ScreenKind.OPTIONS

    app._show_menu(overlay, menu)
    assert app.menu_slid == (0, 0)
    assert len(shown) == 1

    # Advancing past SLIDE_WAIT + SLIDE_STEP shifts the hovered label.
    now[0] += SLIDE_WAIT + 1.5 * SLIDE_STEP
    assert menu.slid(app._menu_stood(menu)) == (1, 0)
    app._show_menu(overlay, menu)
    assert app.menu_slid == (1, 0)
    assert shown[-1] != shown[0]

    # Changing the value resets standing time so the new text starts at offset 0.
    menu.act(Action.PAGE_DOWN)
    assert app._menu_stood(menu) == 0.0
    app._show_menu(overlay, menu)
    assert app.menu_slid == (0, 0)


def test_shrinking_menu_sections_clamps_cursors_and_exits_empty_screens(tmp_path: Path) -> None:
    menu = _menu(tmp_path, has_options=True)
    opt = core_options.LiveOption("opt", "Opt", "a", (("a", "A"), ("b", "B")))
    menu.set_options([opt], {}, per_game=False)
    menu.set_discs(["Disc 1", "Disc 2", "Disc 3"], 2)
    menu.set_cheats(["Cheat 1"], [])
    menu.set_settings([MenuSetting("volume", "Volume", "100%")])

    # Stand on the last main row ("Close Game") and remove every optional section.
    menu.act(Action.UP)
    assert menu.main_cursor == len(menu.main_items) - 1
    menu.disc_cursor = 2
    menu.set_discs(["Disc 1", "Disc 2"], 0)
    assert menu.disc_cursor == 1
    menu.set_discs(["Disc 1"], 0)
    assert menu.disc_cursor == 0
    assert menu.main_cursor == len(menu.main_items) - 1

    menu.set_cheats([], [])
    assert menu.main_cursor == len(menu.main_items) - 1

    menu.set_settings([])
    assert menu.main_cursor == len(menu.main_items) - 1

    # Emptying options while on ScreenKind.OPTIONS returns to MAIN and keeps main_cursor in bounds.
    menu.screen = ScreenKind.OPTIONS
    menu.set_options([], {}, per_game=False)
    assert menu.screen is ScreenKind.MAIN
    assert menu.main_cursor == len(menu.main_items) - 1
    assert menu.act(Action.CONFIRM) is None  # Prompts CLOSE_AGAIN instead of IndexError.
    assert menu.notice == CLOSE_AGAIN
