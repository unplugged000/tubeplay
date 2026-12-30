"""What tubeplay says about a game that did not run.

The log lines are RetroArch 1.22.2's and its cores', taken in December 2026
from games that cannot start. Only the folders were renamed.
"""

import signal
import textwrap
from pathlib import Path

import pytest

from tubeplay.base.timing import GameTiming
from tubeplay.games.library import Game
from tubeplay.games.systems import BY_FOLDER
from tubeplay.play import failures
from tubeplay.play.retroarch import parse_timing
from tubeplay.screens import tv

GEOMETRY = "[INFO] [Core] Geometry: 256x224, Aspect: 1.333, FPS: 60.10, Sample rate: 32040.00 Hz.\n"
UNREADABLE = """\
[INFO] [Content] Loading content file: "/library/roms/empty.sfc".
[ERROR] [Content] Could not read content file: "/library/roms/empty.sfc".
"""
REFUSED = """\
[INFO] [Content] Loading content file: "/library/roms/garbage.z64".
[libretro ERROR] mupen64plus: failed to load ROM
[ERROR] [Content] Failed to load content.
"""
SEGA_CD_BIOS = """\
[INFO] [Content] Content loading skipped. Implementation will load it on its own.
[libretro ERROR] Unable to open CD BIOS: "/library/bios/bios_CD_U.bin".
[ERROR] [Content] Failed to load content.
"""
PC_ENGINE_BIOS = """\
[INFO] [Content] Content loading skipped. Implementation will load it on its own.
[INFO] [Environ] SET_MESSAGE: Uncorrectable data at sector 1
[INFO] [Environ] SET_MESSAGE: Firmware not found: '/library/bios/syscard3.pce'
[ERROR] [Content] Failed to load content.
"""
SATURN_BIOS = """\
[INFO] [Content] Content loading skipped. Implementation will load it on its own.
[libretro ERROR] Cannot open BIOS file "/library/bios/sega_101.bin".
[ERROR] [Content] Failed to load content.
"""
NO_CORE = """\
[ERROR] [Core] Failed to open libretro core: "/cores/snes9x_libretro.so"
[ERROR] [Core] Error(s): /cores/snes9x_libretro.so: file too short
[ERROR] [Core] Failed to open libretro core: "/cores/snes9x_libretro.so"
Error(s): /cores/snes9x_libretro.so: file too short
"""
# FinalBurn Neo goes on with a picture of its own when a romset is not complete.
ARCADE = """\
[libretro INFO] [FBNeo] Romset name: sf2
[libretro INFO] [FBNeo] Searching all possible locations for romset sf2
[libretro INFO] [FBNeo] No patched romset found at /library/bios/fbneo/patched/sf2
[libretro INFO] [FBNeo] Romset found at /library/roms/sf2
[libretro INFO] [FBNeo] No romset found at /library/bios/fbneo/sf2
[libretro INFO] [FBNeo] No romset found at /library/bios/sf2
{required}\
[INFO] [Core] Geometry: 640x480, Aspect: 1.333, FPS: 60.00, Sample rate: 48000.00 Hz.
"""
REQUIRED = """\
[libretro ERROR] [FBNeo] ROM at index 0 with name sf2e_30g.11e and CRC 0xfe39ee33 is required
[libretro ERROR] [FBNeo] ROM at index 1 with name sf2e_37g.11f and CRC 0xfb92cd74 is required
[libretro ERROR] [FBNeo] ROM at index 2 with name sf2e_31g.12e and CRC 0x69a0a301 is required
"""
NEO_GEO = """\
[libretro INFO] [FBNeo] Romset name: mslug
[libretro INFO] [FBNeo] Searching all possible locations for romset mslug
[libretro INFO] [FBNeo] No patched romset found at /library/bios/fbneo/patched/mslug
[libretro INFO] [FBNeo] Romset found at /library/roms/mslug
[libretro INFO] [FBNeo] No romset found at /library/bios/fbneo/mslug
[libretro INFO] [FBNeo] No romset found at /library/bios/mslug
[libretro INFO] [FBNeo] Searching all possible locations for romset neogeo
[libretro INFO] [FBNeo] No patched romset found at /library/bios/fbneo/patched/neogeo
[libretro INFO] [FBNeo] No romset found at /library/roms/neogeo
[libretro INFO] [FBNeo] No romset found at /library/bios/fbneo/neogeo
[libretro INFO] [FBNeo] No romset found at /library/bios/neogeo
[libretro ERROR] [FBNeo] ROM at index 166 with name sfix.sfix and CRC 0xc2ea0cfd is required
[INFO] [Core] Geometry: 640x480, Aspect: 1.333, FPS: 60.00, Sample rate: 48000.00 Hz.
"""

GAME = Game(BY_FOLDER["nintendo_snes"], Path("Game.sfc"), "Game")
ARCADE_GAME = Game(BY_FOLDER["arcade_fbneo"], Path("sf2.zip"), "Street Fighter II")
FILE = Path("/library/roms/Game.sfc")


def said(log: str, code: int | None = 1, game: Game = GAME, content: Path = FILE) -> str | None:
    started = "[Core] Geometry: " in log
    message = failures.explain(log, game, content, code, started=started)
    if message is not None:
        # The box on the TV has 16 lines, and the session may add a sentence of its own.
        lines = [
            line
            for paragraph in message.split("\n")
            for line in textwrap.wrap(paragraph, tv.TEXT_COLUMNS - 4) or [""]
        ]
        assert len(lines) <= 14, lines
    return message


def test_a_game_that_ran_has_nothing_to_explain() -> None:
    assert said(GEOMETRY, 0) is None
    assert said(GEOMETRY, None) is None
    # An error in the log of a game that ran and ended well is not the player's concern.
    assert said(GEOMETRY + "[ERROR] [Input] A controller went away.\n", 0) is None


def test_a_file_that_cannot_be_read_or_is_no_game() -> None:
    assert said(UNREADABLE) == (
        "The game did not start.\n\nIts file is empty or cannot be read.\n\n"
        "Copy the game into the Library again."
    )
    assert said(REFUSED) == (
        "The game did not start.\n\nThe core for Super Nintendo could not read it. "
        "The file may be damaged, or made for another system.\n\nTry another copy of the game."
    )


def test_the_bios_file_that_a_core_looked_for_is_named() -> None:
    for log, name in (
        (SEGA_CD_BIOS, "bios_CD_U.bin"),
        (PC_ENGINE_BIOS, "syscard3.pce"),
        (SATURN_BIOS, "sega_101.bin"),
    ):
        assert said(log) == (
            f"The game did not start.\n\nIt needs the BIOS file {name}.\n\n"
            "Add it to the Library's bios folder."
        )


def test_a_disc_names_the_file_that_it_lacks(tmp_path: Path) -> None:
    (tmp_path / "Track 1.bin").touch()
    cue = tmp_path / "Game.cue"
    cue.write_text('FILE "Track 1.bin" BINARY\n  TRACK 01 MODE1/2352\nFILE "Track 2.bin" BINARY\n')
    expected = (
        "The game did not start.\n\nIts disc is not complete: the file {} is missing.\n\n"
        "A disc needs every file that its .cue or .m3u names."
    )
    game = Game(BY_FOLDER["sega_cd"], Path("Game.cue"), "Game")
    assert said(REFUSED, game=game, content=cue) == expected.format("Track 2.bin")
    playlist = tmp_path / "Game.m3u"
    playlist.write_text("Game.cue\nDisc 2.cue\n")
    assert said(REFUSED, content=playlist) == expected.format("Track 2.bin")
    (tmp_path / "Track 2.bin").touch()
    assert said(REFUSED, content=playlist) == expected.format("Disc 2.cue")
    # A complete disc that the core refuses is like any other game.
    assert "could not read it" in (said(REFUSED, game=game, content=cue) or "")
    # A core that names the BIOS it lacks knows better than the files do.
    cue.write_text('FILE "Track 9.bin" BINARY\n')
    assert "bios_CD_U.bin" in (said(SEGA_CD_BIOS, game=game, content=cue) or "")


def test_an_arcade_game_without_its_files_counts_as_not_started() -> None:
    def arcade(log: str, code: int | None = 0) -> str | None:
        return said(log, code, ARCADE_GAME, Path("/library/roms/sf2.zip"))

    assert arcade(ARCADE.format(required="")) is None
    assert arcade(GEOMETRY) is None
    assert "sf2e_30g.11e" in (arcade(REQUIRED) or "")  # Whatever else the log has.
    assert arcade(ARCADE.format(required=REQUIRED)) == (
        "The game did not start.\n\n"
        "3 of its files are missing or from another version, such as sf2e_30g.11e.\n\n"
        "FinalBurn Neo needs the romset of its own version."
    )
    one = REQUIRED.splitlines(keepends=True)[0]
    assert arcade(ARCADE.format(required=one * 2)) == (
        "The game did not start.\n\n"
        "Its file sf2e_30g.11e is missing or from another version.\n\n"
        "FinalBurn Neo needs the romset of its own version."
    )
    # A romset that the game needs beside it comes first: its files are only a result.
    assert arcade(NEO_GEO) == (
        "The game did not start.\n\nIt needs neogeo.zip, which is missing.\n\n"
        "Put it beside the game, or into the Library's bios folder."
    )
    # A name that the core does not know: it says so by leaving a line out.
    unknown = "[libretro INFO] [FBNeo] Timing set to 60.000000 Hz\n" + GEOMETRY
    assert arcade(unknown) == (
        "The game did not start.\n\n"
        "FinalBurn Neo knows no arcade game with the file name sf2.zip.\n\n"
        "An arcade game must keep the name of its romset."
    )
    # Only the arcade core is read this way.
    assert said(ARCADE.format(required=REQUIRED), 0) is None


def test_a_mame_game_without_its_files_explains_what_is_missing() -> None:
    mame_game = Game(BY_FOLDER["arcade_mame"], Path("lostwsga.zip"), "The Lost World")

    def mame(log: str, game: Game = mame_game) -> str | None:
        return said(log, 1, game, Path("/library/roms/arcade_mame") / game.path)

    companion = (
        "[libretro ERROR] epr-18022.ic2 NOT FOUND (tried in segabill lostwsga)\n"
        "[libretro ERROR] Fatal error: Required files are missing, the machine cannot be run.\n"
        "[ERROR] [Content] Failed to load content.\n"
    )
    assert mame(companion) == (
        "The game did not start.\n\n"
        "It needs segabill.zip (for epr-18022.ic2), or an updated romset.\n\n"
        "Put it beside the game, or into bios/mame/roms."
    )
    single = (
        "[libretro ERROR] rom1.bin NOT FOUND (tried in lostwsga)\n"
        "[ERROR] [Content] Failed to load content.\n"
    )
    assert mame(single) == (
        "The game did not start.\n\n"
        "Its file rom1.bin is missing or from another version.\n\n"
        "MAME needs the romset of its own version."
    )
    several = single + "[libretro ERROR] rom2.bin NOT FOUND (tried in lostwsga)\n"
    assert mame(several) == (
        "The game did not start.\n\n"
        "2 of its files are missing or from another version, such as rom1.bin.\n\n"
        "MAME needs the romset of its own version."
    )
    unknown = (
        "[libretro ERROR] Driver not found: raveracw\n"
        "[libretro ERROR] Unknown system 'raveracw'\n"
        "[ERROR] [Content] Failed to load content.\n"
    )
    old_name = Game(BY_FOLDER["arcade_mame"], Path("raveracw.zip"), "Rave Racer")
    assert mame(unknown, old_name) == (
        "The game did not start.\n\n"
        "MAME knows no arcade game with the file name raveracw.zip.\n\n"
        "An arcade game must keep the name of its romset."
    )


def test_a_core_that_cannot_be_opened_and_a_picture_that_cannot() -> None:
    assert said(NO_CORE) == (
        "The game did not start.\n\nThe core for Super Nintendo could not be opened.\n\n"
        "file too short"
    )
    assert said("[ERROR] [Video] Cannot open video driver. Exiting...\n") == (
        "The game did not start.\n\nRetroArch could not open its picture on the TV."
    )


@pytest.mark.parametrize("by_shell", [False, True])
def test_how_retroarch_ended_says_what_its_log_cannot(by_shell: bool) -> None:
    def code(number: int) -> int:
        # native/display/tvborrow.c reports a signal as the shell does.
        return 128 + number if by_shell else -number

    crashed = code(signal.SIGSEGV)
    assert said("", crashed) == "The game crashed while starting."
    assert said(GEOMETRY, crashed) == "The game crashed."
    for number in (signal.SIGTERM, signal.SIGKILL):
        assert said(GEOMETRY, code(number)) == (
            "The game did not close when it was asked to, so it was closed by force.\n\n"
            "What it had not saved yet is lost."
        )


def test_a_log_that_says_nothing_known_is_shown_as_it_is() -> None:
    assert said("") == "The game did not start."
    assert said("", None) == "The game did not start."
    log = "[ERROR] Something new.\n[ERROR] And " + "long " * 40 + "\n"
    answer = said(log)
    assert answer is not None
    assert answer.startswith("The game did not start.\n\nAnd long long")
    assert answer.endswith("..")
    assert said(GEOMETRY + "[ERROR] Something new.\n", 1) == (
        "The game stopped by itself.\n\nSomething new."
    )
    assert said(GEOMETRY, 1) == "The game stopped by itself."


def test_parse_timing_follows_set_system_av_info_after_boot() -> None:
    assert parse_timing("") is None
    # SET_SYSTEM_AV_INFO alone without initial Geometry must not count as started.
    av_only = (
        "[INFO] [Environ] SET_SYSTEM_AV_INFO: 640x480, Aspect: 1.333, "
        "FPS: 59.95, Sample rate: 44100.00 Hz.\n"
    )
    assert parse_timing(av_only) is None
    assert parse_timing(GEOMETRY) == GameTiming(60.1, 224)
    # Flycast boots with a 59.83 Hz placeholder and updates to 59.95 Hz once the game starts.
    flycast_log = (
        "[INFO] [Core] Geometry: 640x480, Aspect: 1.333, FPS: 59.83, Sample rate: 44100.00 Hz.\n"
        + av_only
    )
    assert parse_timing(flycast_log) == GameTiming(59.95, 480)
    # Degenerate zero FPS updates are ignored.
    zero_fps = (
        "[INFO] [Environ] SET_SYSTEM_AV_INFO: 640x480, Aspect: 1.333, "
        "FPS: 0.00, Sample rate: 44100.00 Hz.\n"
    )
    assert parse_timing(flycast_log + zero_fps) == GameTiming(59.95, 480)
