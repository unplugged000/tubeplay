"""Property-based and stateful invariant tests for CRT safety, scaling, and UI state machines."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test

from tubeplay.base import paths
from tubeplay.base.settings import (
    SIGNAL_WIDTH,
    SIGNAL_X,
    SIGNAL_Y,
    SIGNAL_Y_50,
    Filter,
    Handheld,
    PictureArea,
    Scaler,
    Settings,
)
from tubeplay.base.timing import (
    H_BACK_MIN_US,
    H_FREQ_WINDOW,
    H_FRONT_MIN_US,
    V_BACK_MIN,
    V_FRONT_MAX,
    V_FRONT_MIN,
    CrtMode,
    GameTiming,
    TvLimits,
    TvSignal,
    make_mode,
    nearest_mode,
    plan_modes,
    progressive_lines,
)
from tubeplay.crt import helper
from tubeplay.crt.edid import CAPACITY, MIN_PIXEL_CLOCK, build_edid, detailed_timing
from tubeplay.crt.picture import (
    TV_ASPECT,
    TV_LINES,
    UPRIGHT_SHARE,
    fsr_size,
    handheld_picture,
    picture_dots,
    place_area,
    shader_parameters,
)
from tubeplay.games import core_options
from tubeplay.games.library import Game, Library
from tubeplay.games.records import Lists
from tubeplay.games.systems import BY_FOLDER, SYSTEMS, System
from tubeplay.play.session import handheld_unscaled_reason, picture_for, stage_area
from tubeplay.play.stage import StageSpec
from tubeplay.screens.browser import (
    EXIT_AGAIN,
    REMOVE_AGAIN,
    Action,
    Browser,
    Exit,
    GameList,
    Setting,
)
from tubeplay.screens.ingame import (
    CLOSE_AGAIN,
    DELETE_AGAIN,
    LOAD_AGAIN,
    RELAUNCH_AGAIN,
    RESET_AGAIN,
    CommandKind,
    InGameMenu,
    MenuSetting,
    ScreenKind,
)
from tubeplay.screens.tuner import KEEP_SECONDS, Request, Tuner

# Deterministic, fast CI settings (override via `--hypothesis-seed` when exploring).
PBT = settings(max_examples=80, deadline=None, derandomize=True)
STATEFUL = settings(max_examples=25, stateful_step_count=30, deadline=None, derandomize=True)

# --- Strategies --------------------------------------------------------------

tv_limits_st = st.builds(
    lambda low, span, max_lines: TvLimits(low, min(65.0, low + span), max_lines),
    st.floats(min_value=48.0, max_value=60.0, allow_nan=False, allow_infinity=False),
    st.floats(min_value=0.5, max_value=15.0, allow_nan=False, allow_infinity=False),
    st.integers(min_value=240, max_value=288),
)

signal_60_st = st.builds(
    TvSignal,
    x=st.integers(SIGNAL_X[0], SIGNAL_X[1]),
    y=st.integers(SIGNAL_Y[0], SIGNAL_Y[1]),
    width=st.integers(SIGNAL_WIDTH[0], SIGNAL_WIDTH[1]),
)

signal_50_st = st.builds(
    TvSignal,
    x=st.integers(SIGNAL_X[0], SIGNAL_X[1]),
    y=st.integers(SIGNAL_Y_50[0], SIGNAL_Y_50[1]),
    width=st.integers(SIGNAL_WIDTH[0], SIGNAL_WIDTH[1]),
)

game_timing_st = st.builds(
    GameTiming,
    refresh=st.floats(min_value=45.0, max_value=70.0, allow_nan=False, allow_infinity=False),
    lines=st.integers(min_value=160, max_value=1920),
)

picture_area_st = st.builds(
    PictureArea,
    shift_x=st.integers(-150, 150),
    shift_y=st.integers(-40, 40),
    width=st.integers(60, 100),
    height=st.integers(180, 288),
)


# --- CRT timing & EDID safety ------------------------------------------------


@PBT
@given(
    timings=st.lists(game_timing_st, min_size=1, max_size=120),
    limits=tv_limits_st,
    width=st.sampled_from((2560, 3840)),
    signal=signal_60_st,
    slow_signal=st.one_of(st.none(), signal_50_st),
)
def test_planned_modes_always_produce_valid_15khz_edid(
    timings: list[GameTiming],
    limits: TvLimits,
    width: int,
    signal: TvSignal,
    slow_signal: TvSignal | None,
) -> None:
    modes = plan_modes(
        timings, limits, width=width, capacity=CAPACITY, signal=signal, slow_signal=slow_signal
    )
    assert 1 <= len(modes) <= CAPACITY
    for mode in modes:
        assert mode.width == width
        assert mode.lines >= 240 and mode.lines % 2 == 0
        assert H_FREQ_WINDOW[0] <= mode.h_freq <= H_FREQ_WINDOW[1]
        assert 40.0 <= mode.refresh <= 80.0
        assert mode.pixel_clock >= MIN_PIXEL_CLOCK
        assert V_FRONT_MIN <= mode.v_front <= V_FRONT_MAX
        assert mode.v_back >= V_BACK_MIN
        clock_mhz = mode.pixel_clock / 1_000_000
        assert mode.h_front / clock_mhz >= H_FRONT_MIN_US - 1e-6
        assert mode.h_back / clock_mhz >= H_BACK_MIN_US - 1e-6

    edid = build_edid(modes)
    assert helper.check_edid(edid) == len(modes)

    # `nearest_mode` never drops vertical lines when any planned mode has enough lines.
    for timing in timings[:10]:
        needed = progressive_lines(timing.lines)
        chosen = nearest_mode(modes, timing)
        if any(mode.lines >= needed for mode in modes):
            assert chosen.lines >= needed


@PBT
@given(
    refresh=st.floats(min_value=48.0, max_value=62.0, allow_nan=False, allow_infinity=False),
    lines=st.integers(min_value=240, max_value=288),
    width=st.sampled_from((2560, 3840)),
    place=st.builds(
        TvSignal,
        x=st.integers(-500, 500),
        y=st.integers(-100, 100),
        width=st.integers(80, 100),
    ),
)
def test_moving_signal_preserves_rates_and_stays_within_edid_and_porch_limits(
    refresh: float, lines: int, width: int, place: TvSignal
) -> None:
    mode = make_mode(GameTiming(refresh, lines), width=width, signal=TvSignal(width=place.width))
    moved = mode.moved(place)
    assert (moved.h_total, moved.v_total) == (mode.h_total, mode.v_total)
    assert (moved.h_sync, moved.v_sync, moved.pixel_clock) == (
        mode.h_sync,
        mode.v_sync,
        mode.pixel_clock,
    )
    assert (moved.h_freq, moved.refresh) == (mode.h_freq, mode.refresh)
    clock_mhz = moved.pixel_clock / 1_000_000
    assert moved.h_front / clock_mhz >= H_FRONT_MIN_US - 1e-6
    assert moved.h_back / clock_mhz >= H_BACK_MIN_US - 1e-6
    assert V_FRONT_MIN <= moved.v_front <= V_FRONT_MAX
    assert moved.v_back >= V_BACK_MIN
    assert helper.check_edid(build_edid([moved])) == 1


@PBT
@given(
    width=st.integers(min_value=320, max_value=3840),
    h_front=st.integers(min_value=1, max_value=1023),
    h_sync=st.integers(min_value=1, max_value=1023),
    h_back=st.integers(min_value=1, max_value=1023),
    lines=st.integers(min_value=160, max_value=1080),
    v_front=st.integers(min_value=1, max_value=63),
    v_sync=st.integers(min_value=1, max_value=63),
    v_back=st.integers(min_value=1, max_value=200),
    target_h_freq=st.one_of(
        st.floats(min_value=10_000.0, max_value=14_950.0, allow_nan=False, allow_infinity=False),
        st.floats(min_value=16_550.0, max_value=70_000.0, allow_nan=False, allow_infinity=False),
        st.floats(min_value=15_000.0, max_value=16_500.0, allow_nan=False, allow_infinity=False),
    ),
    interlaced=st.booleans(),
)
def test_helper_rejects_every_out_of_window_or_interlaced_mode(
    width: int,
    h_front: int,
    h_sync: int,
    h_back: int,
    lines: int,
    v_front: int,
    v_sync: int,
    v_back: int,
    target_h_freq: float,
    interlaced: bool,
) -> None:
    h_total = width + h_front + h_sync + h_back
    v_total = lines + v_front + v_sync + v_back
    clock_10k = max(1, min(0xFFFF, round(target_h_freq * h_total / 10_000)))
    h_freq = (clock_10k * 10_000) / h_total
    v_freq = h_freq / v_total
    in_window = H_FREQ_WINDOW[0] <= h_freq <= H_FREQ_WINDOW[1] and 40.0 <= v_freq <= 80.0
    assume(interlaced or not in_window)
    mode = CrtMode(
        width, h_front, h_sync, h_back, lines, v_front, v_sync, v_back, clock_10k * 10_000
    )
    raw = bytearray(detailed_timing(mode))
    if interlaced:
        raw[17] |= 0x80
    edid = bytearray(build_edid([make_mode(GameTiming(59.94, 240))]))
    edid[54:72] = raw
    edid[127] = -sum(edid[:127]) % 256
    with pytest.raises(helper.HelperError):
        helper.check_edid(bytes(edid))


# --- Scaling & picture geometry correctness ----------------------------------


@PBT
@given(
    system=st.sampled_from(SYSTEMS),
    vertical=st.booleans(),
    area_cfg=picture_area_st,
    mode_width=st.sampled_from((2560, 3840)),
    mode_lines=st.integers(min_value=240, max_value=288),
    gba_mode=st.sampled_from(list(Handheld)),
    gb_mode=st.sampled_from(list(Handheld)),
    scaler=st.sampled_from(list(Scaler)),
    analog=st.sampled_from(list(Filter)),
    sharp=st.booleans(),
    data=st.data(),
)
def test_picture_for_enforces_scaling_and_filter_invariants(
    system: System,
    vertical: bool,
    area_cfg: PictureArea,
    mode_width: int,
    mode_lines: int,
    gba_mode: Handheld,
    gb_mode: Handheld,
    scaler: Scaler,
    analog: Filter,
    sharp: bool,
    data: st.DataObject,
) -> None:
    choices = {
        option.key: data.draw(st.sampled_from(list(option.values)))
        for option in system.offered
        if option.values
    }
    chosen = Settings(
        area=area_cfg,
        sharp=sharp,
        gba_picture=gba_mode,
        gb_picture=gb_mode,
        handheld_scaler=scaler,
        filters={} if analog is Filter.OFF else {system.folder: analog},
    )
    game = Game(system, Path("game.bin"), "Game", vertical=vertical)
    area = place_area(area_cfg, mode_width, mode_lines)
    picture = picture_for(chosen, game, area.height, choices)

    # Vertical games stand upright with no analog filter and no handheld upscaler.
    if vertical:
        assert picture.width_share == UPRIGHT_SHARE
        assert picture.filter is Filter.OFF
        assert picture.scaler is Scaler.BOX
        assert picture.lines == 0
    else:
        active_mode = gba_mode if system.folder == "nintendo_gba" else gb_mode
        expected_upscaled = (
            system.screen is not None
            and not core_options.fills_tv(system, choices)
            and active_mode is not Handheld.ORIGINAL
            and handheld_picture(active_mode, *system.screen, area.height).lines > system.screen[1]
        )
        expected_scaler = scaler if expected_upscaled else Scaler.BOX
        assert picture.scaler is expected_scaler
        assert (handheld_unscaled_reason(chosen, system, area.height, choices) == "") is (
            expected_upscaled
        )
        if expected_upscaled:
            assert picture.lines > 0

        # Never combine analog filter with native higher-resolution cores, core cable filters,
        # or Edge-adaptive FSR (ADR 0006).
        assert not (picture.filter is not Filter.OFF and picture.scaler is Scaler.FSR)
        filter_blocked = (
            bool(system.native_width)
            or core_options.cable_filter_on(system, choices)
            or expected_scaler is Scaler.FSR
        )
        assert picture.filter is (Filter.OFF if filter_blocked else analog)
        if system.screen is None or core_options.fills_tv(system, choices):
            assert picture.lines == 0
            assert picture.width_share == 1.0

    # Geometry and shader parameter bounds match crt.slang's `#pragma parameter` limits.
    assert 0.1 <= picture.width_share <= 1.0
    assert 0 <= picture.lines <= area.height
    assert 64 <= area.width <= mode_width
    assert 64 <= area.height <= mode_lines
    assert 1 <= picture_dots(area, picture) <= area.width
    if picture.lines > 0:
        fsr_w, fsr_h = fsr_size(area, picture)
        assert fsr_w >= 1
        assert fsr_h == picture.lines

    params = shader_parameters(area, picture)
    assert -4096 <= int(params["TP_AREA_X"]) <= 4096
    assert -288 <= int(params["TP_AREA_Y"]) <= 288
    assert 64 <= int(params["TP_AREA_W"]) <= 4096
    assert 64 <= int(params["TP_AREA_H"]) <= 288
    assert 0.1 <= float(params["TP_WIDTH"]) <= 1.0
    assert 0 <= int(params["TP_LINES"]) <= 288


@PBT
@given(
    dots=st.integers(min_value=120, max_value=320),
    rows=st.integers(min_value=100, max_value=240),
    area_lines=st.integers(min_value=180, max_value=288),
    mode=st.sampled_from(list(Handheld)),
)
def test_handheld_picture_preserves_aspect_and_bounds(
    dots: int, rows: int, area_lines: int, mode: Handheld
) -> None:
    pic = handheld_picture(mode, dots, rows, area_lines)
    aspect = dots / rows
    if mode is Handheld.ORIGINAL:
        assert pic.lines == 0
        displayed_aspect = pic.width_share * TV_ASPECT / (rows / TV_LINES)
        assert math.isclose(displayed_aspect, aspect, rel_tol=1e-9)
    elif mode is Handheld.FULL:
        assert 0.0 < pic.width_share <= 1.0
        assert 1 <= pic.lines <= area_lines
        assert pic.width_share == 1.0 or pic.lines == area_lines
        displayed_aspect = pic.width_share * TV_ASPECT * (area_lines / pic.lines)
        # Aspect matches within 1 scanline quantization of height.
        tolerance = aspect / max(pic.lines - 1, 1) + 1e-6
        assert abs(displayed_aspect - aspect) <= tolerance
    else:
        assert pic.width_share == 1.0
        assert pic.lines == area_lines


@PBT
@given(
    width=st.sampled_from((2560, 3840)),
    lines=st.integers(min_value=240, max_value=288),
    area_cfg=picture_area_st,
    overscan=st.integers(min_value=70, max_value=100),
    crop=st.integers(min_value=0, max_value=24),
)
def test_stage_area_centers_and_keeps_vertical_lines_on_crop(
    width: int, lines: int, area_cfg: PictureArea, overscan: int, crop: int
) -> None:
    base = place_area(area_cfg, width, lines)
    spec = StageSpec(program=Path("/bin/true"), overscan=overscan, crop=crop)
    placed = stage_area(base, spec)
    uncropped = stage_area(base, StageSpec(program=Path("/bin/true"), overscan=overscan, crop=0))
    if overscan == 100 and crop == 0:
        assert placed == base
    # Cropping widens horizontally while keeping height and vertical position exact (1:1 lines).
    assert placed.height == uncropped.height
    assert placed.y == uncropped.y
    assert placed.width >= uncropped.width
    # Centered inside `base` within 1 pixel of rounding.
    assert abs((placed.x - base.x) - ((base.x + base.width) - (placed.x + placed.width))) <= 1
    assert abs((placed.y - base.y) - ((base.y + base.height) - (placed.y + placed.height))) <= 1


# --- Stateful tests for pure UI & option state machines ----------------------


def test_browser_state_machine(tmp_path: Path) -> None:
    """Verify cursor bounds, non-selectable headers, scrolling, and two-press safety."""
    for folder, files in (
        ("nintendo_nes", ("Contra.nes", "Mario.nes", "Zelda.nes")),
        ("nintendo_snes", ("ActRaiser.sfc", "Alpha.sfc", "Beta.sfc", "Hacks/Mod.sfc")),
        ("nintendo_n64", ("Banjo.z64", "FZero.z64")),
        ("sega_smd", ("Aladdin.md", "Sonic.md", "Streets.md")),
    ):
        for rel in files:
            path = tmp_path / "roms" / folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
    library = Library(tmp_path)

    class BrowserMachine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            self.lists = Lists(
                favorites=[
                    "nintendo_nes/Contra.nes",
                    "nintendo_snes/Alpha.sfc",
                    "sega_smd/Aladdin.md",
                    "sega_smd/Sonic.md",
                ],
                recents=["nintendo_n64/Banjo.z64", "nintendo_nes/Zelda.nes"],
            )
            self.has_audio = True
            self.browser = Browser(
                library,
                self.lists,
                visible=5,
                save=lambda _: None,
                values=lambda: (
                    {Setting.VOLUME: "100%", Setting.SOUND: "On"} if self.has_audio else {}
                ),
            )

        @rule(action=st.sampled_from(list(Action)))
        def press(self, action: Action) -> None:
            prior_notice = self.browser.notice
            prior_selected = self.browser.selected
            prior_place = self.browser.page.place
            prior_favs = list(self.lists.favorites)
            prior_recents = list(self.lists.recents)

            result = self.browser.act(action)

            # Exit must never fire without the immediately preceding EXIT_AGAIN prompt on Exit.
            if result is Exit.EXIT:
                assert prior_notice == EXIT_AGAIN
                assert prior_selected is not None and prior_selected.open is Exit.EXIT

            # Removing a favorite or recent requires the matching confirmation notice.
            if len(self.lists.favorites) < len(prior_favs):
                assert prior_notice == REMOVE_AGAIN.format("Favorites")
            if len(self.lists.recents) < len(prior_recents):
                assert prior_notice == REMOVE_AGAIN.format("Recents")
                assert prior_place == GameList("recents")

        @rule()
        def refresh(self) -> None:
            self.browser.refresh()

        @rule()
        def inject_external_notice(self) -> None:
            self.browser.notice = "Volume 105%"

        @rule(enabled=st.booleans())
        def toggle_tv_audio(self, enabled: bool) -> None:
            self.has_audio = enabled

        @invariant()
        def cursor_and_scroll_stay_valid(self) -> None:
            assert self.browser.stack
            page = self.browser.page
            if not page.rows:
                return
            assert 0 <= page.cursor < len(page.rows)
            assert not page.rows[page.cursor].header
            room = self.browser.room(page)
            max_top = max(0, page.scrolled - room)
            assert 0 <= page.top <= max_top
            if page.cursor < page.scrolled:
                assert page.top <= page.cursor < page.top + room

    run_state_machine_as_test(BrowserMachine, settings=STATEFUL)


def test_ingame_menu_state_machine(tmp_path: Path) -> None:
    """Verify screen cursors, live section updates, two-press guards, and renderer safety."""
    sample_options = [
        core_options.LiveOption("opt_a", "Blending", "merge", (("off", "Off"), ("merge", "Merge"))),
        core_options.LiveOption(
            "opt_b", "Audio", "on", (("off", "Off"), ("on", "On")), restart=True
        ),
    ]
    sample_settings = [
        MenuSetting("filter", "Analog filter", "Off"),
        MenuSetting("volume", "Volume", "100%"),
        MenuSetting("fixed", "Locked", "Off", info="Unavailable", fixed=True),
    ]

    class InGameMenuMachine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            for old in tmp_path.iterdir():
                old.unlink()
            (tmp_path / "Super Mario World.state").write_bytes(b"state")
            self.menu = InGameMenu(
                "Super Mario World",
                "Super Nintendo",
                tmp_path,
                "Super Mario World",
                has_options=True,
                fast_forward=True,
                has_states=True,
                has_reset=True,
            )
            self.menu.set_options(sample_options, {}, per_game=False)
            self.menu.set_discs(["Disc 1", "Disc 2", "Disc 3"], 0)
            self.menu.set_cheats([f"Cheat {i}" for i in range(12)], [0, 3])
            self.menu.set_settings(sample_settings)

        @rule(action=st.sampled_from(list(Action)))
        def press(self, action: Action) -> None:
            prior_notice = self.menu.notice
            prior_slot = self.menu.slot_cursor
            cmd = self.menu.act(action)
            if cmd is None:
                return
            expected_confirm = {
                CommandKind.CONSOLE_RESET: RESET_AGAIN,
                CommandKind.RELAUNCH: RELAUNCH_AGAIN,
                CommandKind.CLOSE: CLOSE_AGAIN,
                CommandKind.LOAD_SLOT: LOAD_AGAIN.format(prior_slot),
                CommandKind.DELETE_SLOT: DELETE_AGAIN.format(prior_slot),
            }.get(cmd.kind)
            if expected_confirm is not None:
                assert prior_notice == expected_confirm

        @rule(slot=st.integers(0, 9), present=st.booleans())
        def toggle_slot_file(self, slot: int, present: bool) -> None:
            suffix = ".state" if slot == 0 else f".state{slot}"
            path = tmp_path / f"Super Mario World{suffix}"
            if present:
                path.write_bytes(b"state")
            else:
                path.unlink(missing_ok=True)
            self.menu.refresh()

        @rule(present=st.booleans())
        def toggle_current_slot(self, present: bool) -> None:
            self.toggle_slot_file(self.menu.slot_cursor, present)

        @rule(
            has_options=st.booleans(),
            disc_count=st.integers(0, 3),
            has_cheats=st.booleans(),
            has_settings=st.booleans(),
        )
        def update_live_sections(
            self, has_options: bool, disc_count: int, has_cheats: bool, has_settings: bool
        ) -> None:
            self.menu.set_options(sample_options if has_options else [], {}, per_game=False)
            self.menu.set_discs([f"Disc {i + 1}" for i in range(disc_count)], 0)
            self.menu.set_cheats(
                ["Cheat 0", "Cheat 1"] if has_cheats else [], [0] if has_cheats else []
            )
            self.menu.set_settings(sample_settings[:1] if has_settings else [])

        @rule()
        def inject_external_notice(self) -> None:
            self.menu.notice = "Controller disconnected"

        @rule()
        def render_frame(self) -> None:
            pixels = self.menu.render()
            assert len(pixels) == 320 * 240 * 4

        @invariant()
        def active_cursor_is_in_bounds(self) -> None:
            screen = self.menu.screen
            if screen is ScreenKind.MAIN:
                assert 0 <= self.menu.main_cursor < len(self.menu.main_items)
            elif screen in (ScreenKind.SAVE, ScreenKind.LOAD):
                assert 0 <= self.menu.slot_cursor < 10
            elif screen is ScreenKind.OPTIONS:
                assert 0 <= self.menu.option_cursor < self.menu._option_row_count()
            elif screen is ScreenKind.DISCS:
                assert 0 <= self.menu.disc_cursor < len(self.menu.discs)
            elif screen is ScreenKind.CHEATS:
                assert 0 <= self.menu.cheat_cursor < len(self.menu.cheats)
            elif screen is ScreenKind.SETTINGS:
                assert 0 <= self.menu.setting_cursor < len(self.menu.settings)

    run_state_machine_as_test(InGameMenuMachine, settings=STATEFUL)


def test_tuner_state_machine() -> None:
    """Verify signal preview bounds, unconfirmed revert, and 15 s timeout safety."""

    class TunerMachine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            self.tuner = Tuner(TvSignal())
            self.now = 100.0

        @rule(action=st.sampled_from(list(Action)))
        def press(self, action: Action) -> None:
            was_deciding = self.tuner.deciding
            prior_applied = self.tuner.applied
            prior_previous = self.tuner.previous
            req = self.tuner.act(action)

            if req is Request.KEEP:
                assert was_deciding and prior_previous is not None
                assert not self.tuner.deciding and self.tuner.deadline is None
            elif was_deciding and req is Request.APPLY:
                # Back while deciding always restores the prior signal verbatim.
                assert self.tuner.applied == prior_previous
                assert not self.tuner.deciding and self.tuner.deadline is None
            elif not was_deciding and req is not Request.APPLY:
                # Preview moves never alter the applied signal until Confirm applies it.
                assert self.tuner.applied == prior_applied
            if not was_deciding and action is Action.CONFIRM and self.tuner.chosen == prior_applied:
                assert req is None

        @rule()
        def tv_shows_signal(self) -> None:
            self.tuner.shown(self.now)

        @rule(delta=st.floats(min_value=0.0, max_value=20.0, allow_nan=False, allow_infinity=False))
        def advance_clock(self, delta: float) -> None:
            self.now += delta
            if self.tuner.expired(self.now):
                prior_previous = self.tuner.previous
                assert self.tuner.undo() is Request.APPLY
                assert self.tuner.applied == prior_previous
                assert not self.tuner.deciding and self.tuner.deadline is None

        @rule(slow=st.booleans())
        def switch_mode_when_idle(self, slow: bool) -> None:
            if not self.tuner.deciding:
                self.tuner = Tuner(TvSignal(), slow=slow)

        @invariant()
        def signal_stays_within_bounds(self) -> None:
            low_y, high_y = SIGNAL_Y_50 if self.tuner.slow else SIGNAL_Y
            for sig in (self.tuner.applied, self.tuner.chosen):
                assert SIGNAL_X[0] <= sig.x <= SIGNAL_X[1]
                assert low_y <= sig.y <= high_y
                assert SIGNAL_WIDTH[0] <= sig.width <= SIGNAL_WIDTH[1]
            if self.tuner.deadline is not None:
                assert self.tuner.deciding
                left = self.tuner.seconds_left(self.now)
                assert left is not None and 0 <= left <= round(KEEP_SECONDS)

    run_state_machine_as_test(TunerMachine, settings=STATEFUL)


def test_core_options_state_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify per-game vs system precedence, invalid-value rejection, and default cleanup."""
    monkeypatch.setattr(paths, "CORE_OPTIONS", tmp_path)
    system = BY_FOLDER["nintendo_snes"]
    game = Game(system, Path("roms/nintendo_snes/Demo.sfc"), "Demo")
    core_title = "Snes9x"
    live = core_options.read_live_options(Path("/nonexistent"), system.offered)
    sys_file = core_options.choices_file(system)
    game_file = core_options.game_choices_file(game, core_title)

    class CoreOptionsMachine(RuleBasedStateMachine):
        def __init__(self) -> None:
            super().__init__()
            sys_file.unlink(missing_ok=True)
            game_file.unlink(missing_ok=True)

        @rule(
            option_idx=st.integers(0, len(live) - 1),
            value_idx=st.integers(0, 10),
            per_game=st.booleans(),
        )
        def set_option(self, option_idx: int, value_idx: int, per_game: bool) -> None:
            opt = live[option_idx]
            value = opt.values[value_idx % len(opt.values)][0]
            saved, _ = core_options.saved_map(game, core_title)
            updated = {**saved, opt.key: value}
            core_options.save_choices(game, core_title, live, updated, per_game=per_game)

        @rule()
        def clear_per_game(self) -> None:
            core_options.clear_game_choices(game, core_title)

        @rule()
        def forget_system_defaults(self) -> None:
            _, is_per_game = core_options.saved_map(game, core_title)
            before = core_options.active(game, core_title)
            core_options.forget_defaults(system)
            if not is_per_game:
                assert core_options.active(game, core_title) == before

        @rule(per_game=st.booleans())
        def inject_unknown_saved_value(self, per_game: bool) -> None:
            opt = live[0]
            target = game_file if per_game else sys_file
            target.parent.mkdir(parents=True, exist_ok=True)
            existing = target.read_text() if target.exists() else ""
            target.write_text(existing + f'{opt.key} = "bogus_invalid_value"\n')

        @invariant()
        def active_values_and_derived_flags_stay_valid(self) -> None:
            active = core_options.active(game, core_title)
            for opt in system.offered:
                assert opt.key in active
                assert active[opt.key] in opt.values
            _, is_per_game = core_options.saved_map(game, core_title)
            assert is_per_game is game_file.exists()
            rate = core_options.stated_rate(system, active)
            expected_rates = [
                opt.rates[active[opt.key]] for opt in system.offered if active[opt.key] in opt.rates
            ]
            assert rate == (expected_rates[0] if expected_rates else None)

    run_state_machine_as_test(CoreOptionsMachine, settings=STATEFUL)
