"""The analog filters: which one runs, and when none may. docs/adr/0006 has the rules.

`tools/shader_check.py` checks what they do to a picture.
"""

import re
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_core_options import Frontend
from tubeplay.base import paths, settings
from tubeplay.base.settings import Filter, Handheld, PictureArea, Scaler, Settings
from tubeplay.base.timing import GameTiming, make_mode
from tubeplay.crt.picture import Area, Picture, picture_dots, place_area
from tubeplay.games import core_options
from tubeplay.games.library import Game
from tubeplay.games.option_lists import Option
from tubeplay.games.systems import BY_FOLDER, SYSTEMS
from tubeplay.play import session
from tubeplay.play.retroarch import Launch, write_preset
from tubeplay.play.session import Session, picture_for

SNES = BY_FOLDER["nintendo_snes"]
BLARGG = "snes9x_blargg"
CHOSEN = Settings(filters={system.folder: Filter.GENESIS_COMPOSITE for system in SYSTEMS})


def game_of(folder: str) -> Game:
    return Game(BY_FOLDER[folder], Path("A"), "A")


def test_the_shader_has_the_numbers_of_the_settings() -> None:
    text = (paths.DATA_FILES / "filter.slang").read_text()
    numbers = dict(re.findall(r"^const int (\w+) = (\d+);", text, re.MULTILINE))
    del numbers["LAST"]
    assert len(numbers) == 2
    for name, number in numbers.items():
        assert list(Filter).index(Filter[name]) == int(number), (
            f"filter.slang {name}={number} disagrees with Filter enum index in settings.py."
        )
    assert f"1.0 1.0 {len(Filter) - 1}.0 1.0" in text


def test_filters_are_kept_per_system(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    chosen = Settings(filters={"sega_smd": Filter.GENESIS_NOTCH_LOW})
    settings.save(chosen, path)
    assert settings.load(path) == chosen
    broken = {"filters": {"sega_smd": "gone", "nintendo_nes": "off", "sega_cd": 3}}
    assert settings.parse(broken).filters == {}
    assert settings.parse({"filters": ["genesis-composite"]}).filters == {}


def test_every_core_filter_that_imitates_a_cable_is_marked() -> None:
    marked = 0
    for system in SYSTEMS:
        for option in system.offered:
            names = {name.lower() for name in option.values.values()}
            # A palette only sets the colors, so it can go together with a filter.
            imitates = "composite" in names and "Palette" not in option.label
            assert option.cable == imitates, option.key
            if option.cable:
                assert option.values[option.default] == "Off"
                marked += 1
        assert sum(option.cable for option in system.offered) <= 1
    assert marked == 5  # Nintendo, Super Nintendo, and three from Sega.


def test_never_two_filters_and_none_in_a_higher_resolution() -> None:
    snes = game_of("nintendo_snes")
    assert picture_for(CHOSEN, snes, 240).filter is Filter.GENESIS_COMPOSITE
    assert picture_for(CHOSEN, snes, 240, {BLARGG: "disabled"}).filter is Filter.GENESIS_COMPOSITE
    for value in ("composite", "rgb", "monochrome"):
        assert picture_for(CHOSEN, snes, 240, {BLARGG: value}).filter is Filter.OFF
    assert picture_for(CHOSEN, game_of("nintendo_n64"), 240).filter is Filter.OFF
    assert picture_for(CHOSEN, game_of("sega_dc"), 240).filter is Filter.OFF
    assert picture_for(CHOSEN, game_of("sega_st"), 240).filter is Filter.GENESIS_COMPOSITE
    assert picture_for(CHOSEN, game_of("nintendo_gba"), 240).filter is Filter.GENESIS_COMPOSITE
    assert picture_for(Settings(), snes, 240).filter is Filter.OFF


def test_the_preset_gets_a_second_pass_only_for_a_filter(tmp_path: Path) -> None:
    mode = make_mode(GameTiming(60, 240))
    area = place_area(PictureArea(width=90), 2560, 240)
    launch = Launch(Path("x.so"), None, mode, area, Picture(), 1, tmp_path, tmp_path, tmp_path)
    plain = write_preset(launch, tmp_path).read_text()
    assert 'shaders = "1"' in plain
    assert "filter.slang" not in plain and "TP_FILTER" not in plain
    picture = Picture(width_share=0.75, filter=Filter.NTSC_NOTCH_LOW)
    text = write_preset(replace(launch, picture=picture), tmp_path).read_text()
    assert 'shaders = "2"' in text
    assert re.search(r'shader0 = ".*filter.slang"', text)
    assert re.search(r'shader1 = ".*crt.slang"', text)
    assert 'scale_x0 = "1728"' in text
    assert 'TP_FILTER = "4"' in text
    assert picture_dots(Area(0, 0, 2560, 240), Picture(1 / 3)) == 853


def test_the_preset_chains_handheld_scalers(tmp_path: Path) -> None:
    mode = make_mode(GameTiming(60, 240))
    area = place_area(PictureArea(), 2560, 240)
    launch = Launch(Path("x.so"), None, mode, area, Picture(), 1, tmp_path, tmp_path, tmp_path)
    sharp = Picture(width_share=1.0, lines=213, scaler=Scaler.SHARP)
    sharp_text = write_preset(replace(launch, picture=sharp), tmp_path).read_text()
    assert 'shaders = "1"' in sharp_text
    assert 'TP_SCALE = "1"' in sharp_text
    assert "fsr_easu.slang" not in sharp_text

    fsr = Picture(width_share=1.0, lines=213, scaler=Scaler.FSR)
    fsr_text = write_preset(replace(launch, picture=fsr), tmp_path).read_text()
    assert 'shaders = "3"' in fsr_text
    assert re.search(r'shader0 = ".*fsr_easu.slang"', fsr_text)
    assert 'scale_x0 = "320"' in fsr_text and 'scale_y0 = "213"' in fsr_text
    assert re.search(r'shader1 = ".*fsr_rcas.slang"', fsr_text)
    assert re.search(r'shader2 = ".*crt.slang"', fsr_text)
    assert "TP_SCALE" not in fsr_text

    both = Picture(width_share=1.0, lines=213, filter=Filter.SNES_COMPOSITE, scaler=Scaler.SHARP)
    both_text = write_preset(replace(launch, picture=both), tmp_path).read_text()
    assert 'shaders = "2"' in both_text
    assert re.search(r'shader0 = ".*filter.slang"', both_text)
    assert re.search(r'shader1 = ".*crt.slang"', both_text)
    assert 'TP_SCALE = "1"' in both_text

    with pytest.raises(ValueError, match="target line count"):
        write_preset(replace(launch, picture=Picture(scaler=Scaler.FSR)), tmp_path)
    with pytest.raises(ValueError, match="analog filter"):
        bad = Picture(lines=213, filter=Filter.SNES_COMPOSITE, scaler=Scaler.FSR)
        write_preset(replace(launch, picture=bad), tmp_path)


def test_the_core_tells_which_cable_filter_it_got(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = tmp_path / "cable-filter"
    monkeypatch.setenv("TUBEPLAY_CABLE_FILTER", str(told))
    values = {"slow": "Off", "fast": "Composite"}
    cable = Option("test_speed", "Filter", "slow", values, cable=True)
    system = replace(SNES, options={}, offered=(cable, Option("test_hidden", "Other", "a")))
    frontend = Frontend(tmp_path, monkeypatch, system, {})
    frontend.value("test_hidden")
    assert not told.exists()
    assert frontend.value("test_speed") == b"slow"
    assert told.read_text() == "slow"
    frontend.chosen[b"test_speed"] = b"fast"
    assert frontend.hears_of_a_change()
    assert told.read_text() == "fast"


def test_a_cable_filter_waits_for_the_next_start_if_the_core_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = tmp_path / "cable-filter"
    monkeypatch.setenv("TUBEPLAY_CABLE_FILTER", str(told))
    values = {"slow": "Off", "fast": "Composite"}
    cable = Option("test_speed", "Filter", "slow", values, restart=True, cable=True)
    system = replace(SNES, options={}, offered=(cable,))
    frontend = Frontend(tmp_path, monkeypatch, system, {})
    assert frontend.value("test_speed") == b"slow"
    frontend.chosen[b"test_speed"] = b"fast"
    assert not frontend.hears_of_a_change()
    assert told.read_text() == "slow"


class Running:
    """A game whose core has a cable filter."""

    def __init__(self, launch: Launch) -> None:
        self.launch = launch
        self.value = ""
        self.shown: list[Filter] = []

    def cable_filter(self) -> str:
        return self.value

    def place(self, _area: Area, picture: Picture) -> None:
        self.shown.append(picture.filter)


def test_the_core_filter_wins_during_a_game(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("SETTINGS", "TIMINGS", "CORE_OPTIONS", "STATE", "RETROARCH"):
        if hasattr(paths, name):
            monkeypatch.setattr(paths, name, tmp_path / name.lower())
    monkeypatch.setattr(session, "ADJUST_SECONDS", 0.0)
    monkeypatch.setenv("TUBEPLAY_SIMULATED", "1")
    settings.save(replace(CHOSEN, library=str(tmp_path)))
    current = Session()
    mode = make_mode(GameTiming(60, 240))
    area = place_area(PictureArea(), 2560, 240)
    game = Running(
        Launch(Path("x.so"), None, mode, area, Picture(), 1, tmp_path, tmp_path, tmp_path)
    )
    current.game = game  # type: ignore[assignment]
    current.playing = game_of("nintendo_snes")
    current.choices = {BLARGG: "disabled"}
    assert not current.adjust()  # Nothing heard so far.
    for value, changed in (("disabled", False), ("composite", True), ("rgb", False)):
        game.value = value
        assert current.adjust() == changed
    assert current.cable_filter_on()
    assert game.shown == [Filter.OFF]
    current.reload()
    time.sleep(0.01)
    assert not current.adjust()  # Changed settings do not bring the filter back,
    game.value = ""  # and neither does a file that is being written.
    assert not current.adjust()
    game.value = "disabled"
    assert current.adjust()
    assert game.shown == [Filter.OFF, Filter.OFF, Filter.GENESIS_COMPOSITE]


def test_a_super_game_boy_is_filtered_as_a_tv_picture() -> None:
    game = game_of("nintendo_gb")
    key, value = next((o.key, o.for_tv[0]) for o in game.system.offered if o.for_tv)
    large = replace(CHOSEN, gb_picture=Handheld.FULL)
    picture = picture_for(large, game, 240, {key: value})
    assert (picture.width_share, picture.filter) == (1.0, Filter.GENESIS_COMPOSITE)


def test_the_saved_core_filter_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(paths, "CORE_OPTIONS", tmp_path)
    assert not core_options.saved_cable_filter_on(SNES)
    core_options.choices_file(SNES).write_text(f'{BLARGG} = "rf"\n')
    assert core_options.saved_cable_filter_on(SNES)
    core_options.choices_file(SNES).write_text(f'{BLARGG} = "gone"\n')
    assert not core_options.saved_cable_filter_on(SNES)
