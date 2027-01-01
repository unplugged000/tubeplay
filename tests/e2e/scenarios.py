"""The end-to-end tests. Each does what a player does, and checks what comes of it.

It never looks at how tubeplay does it. `World.harm` in desktop.py is checked in all of them.
"""

import contextlib
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCENARIOS: dict[str, Callable[[Any], None]] = {}
# The TV browser's first list: Favorites, Recents, then the systems of the Library.
ARCADE, SNES, N64, GB, GBA, MEGA_DRIVE, PSX = range(2, 9)


def scenario(play: Callable[[Any], None]) -> Callable[[Any], None]:
    SCENARIOS[play.__name__] = play
    return play


def plan(run: Any, **what: object) -> None:
    """Say how the next game behaves. See programs.py."""
    Path(run.environment["E2E_WORLD"]).with_name("game.json").write_text(json.dumps(what))


def launch(run: Any, system: int, row: int = 0) -> None:
    run.press(*["down"] * system, "ok", *["down"] * row, "ok")
    run.wait("playing")
    run.settle(0.4)


@scenario
def browse(run: Any) -> None:
    """Walk through every list of the TV browser."""
    run.start()
    run.wait("browsing")
    run.shot("home")
    run.press(*["down"] * SNES, "ok")
    run.shot("snes")
    run.press("ok")
    run.shot("folder")
    run.press("back", "down", "favorite")
    run.shot("favorite added")
    run.press("back", "up", "up", "up", "ok")
    run.shot("favorites")
    assert run.saved("lists")["favorites"] == ["nintendo_snes/Alpha (USA).sfc"]
    run.press("remove")
    run.shot("remove asks")
    assert run.saved("lists")["favorites"]
    run.press("remove", "back", "up")
    assert not run.saved("lists")["favorites"]
    run.shot("exit")
    run.press("ok")
    run.shot("exit asks")
    run.press("up", "ok")
    run.shot("settings")
    run.press("down", "ok")
    run.shot("audio")
    run.press("left", "left", "right")
    run.shot("volume")
    assert run.saved("settings")["volume"] == 95
    assert run.heard("wpctl", "set-volume")[-1][-1] == "0.95"
    run.press("down", "right")
    run.shot("muted")
    assert run.heard("wpctl", "set-volume")[-1][-1] == "0.00"
    run.press("back", "down", "ok", "down", "down")
    run.shot("colors")
    run.press("ok")
    run.shot("color chosen")
    run.press("back", "down", "ok")
    run.shot("filters")
    run.press("down", "ok", "down", "ok")
    run.shot("filter chosen")
    run.press("back", "back", "back", "up", "up", "letter down")
    run.shot("letters")
    chosen = run.saved("settings")
    assert chosen["scheme"] != "tubeplay"
    assert list(chosen["filters"].values()) == ["snes-composite"]
    run.stop()


@scenario
def play(run: Any) -> None:
    """Play a game, and use every screen of its menu."""
    run.start()
    run.wait("browsing")
    launch(run, SNES, 1)
    run.press("menu")
    run.shot("menu")
    run.press("down", "ok", "down", "down")
    run.shot("save")
    run.press("ok")
    run.shot("saved")
    run.press("up", "ok")
    run.shot("saved lower")
    run.press("back", "down", "ok")
    run.shot("load")
    run.press("ok")
    run.shot("load asks")
    run.press("ok")
    run.settle(0.4)
    run.press("menu", *["down"] * 3, "ok", "ok")
    run.shot("cheats")
    run.press("down", "ok", "back", "down", "ok")
    run.shot("options")
    run.press("right")
    run.shot("option changed")
    run.press("up", "up", "ok")
    run.shot("options of the game")
    run.press("back", "down", "ok")
    run.shot("menu settings")
    run.press("right")
    run.shot("filter changed")
    run.press("down", "left")
    run.shot("volume changed")
    run.press("down", "ok", "down", "left")
    run.shot("rumble changed")
    run.press("back", "down", "ok")
    run.shot("reset asks")
    run.press("ok")
    run.settle(0.4)
    run.press("menu", "up", "ok")
    run.shot("close asks")
    run.press("ok")
    run.wait("browsing")
    run.shot("after")
    run.press("back", "up", "up", "ok")
    run.shot("recents")
    assert run.saved("lists")["recents"] == ["nintendo_snes/Alpha (USA).sfc"]
    states = sorted(path.name for path in run.library.rglob("*.state*"))
    shots = ["Alpha (USA).state1", "Alpha (USA).state1.png"]
    assert states == [*shots, *(name.replace("1", "2") for name in shots)]
    assert run.heard("game", "loaded") == [["Alpha (USA).state1", True]]
    chosen = run.saved("settings")
    assert (chosen["volume"], chosen["rumble"]) == (95, 40)
    assert list(chosen["filters"]) == ["nintendo_snes"]
    commands = [command for (command,) in run.heard("game", "command")]
    assert commands.count("RESET") == 1
    options = [
        (tuple(offered.values()), cheats) for offered, cheats in run.heard("game", "options")
    ]
    assert len({offered for offered, _ in options}) > 1
    assert len({cheats for _, cheats in options}) > 1
    run.stop()


@scenario
def discs(run: Any) -> None:
    """Change discs, relaunch, and start with the disc that is in the drive."""
    plan(run, disc="0 2\n", log="[INFO] [Core] Geometry: 320x240, Aspect: 1.333, FPS: 59.82\n")
    run.start()
    run.wait("browsing")
    launch(run, PSX)
    run.press("menu")
    run.shot("menu")
    run.press("down", "down", "down", "ok")
    run.shot("discs")
    run.press("down", "ok")
    run.settle(0.4)
    run.press("menu", "up", "up", "ok")
    run.shot("relaunch asks")
    run.press("ok")
    run.settle(1.0)
    run.wait("playing")
    run.press("menu")
    run.shot("menu again")
    assert run.heard("game", "disc") == [[1]]
    assert len(run.heard("game", "starts")) == 2
    assert [path.read_text() for path in run.library.rglob("*.disc")] == ["1\n"]
    run.press("back")
    run.stop("close")


@scenario
def handheld(run: Any) -> None:
    """Play a handheld game full screen, and change its scaling while it runs."""
    settings = json.loads(run.settings.read_text()) | {"gba_picture": "full"}
    run.settings.write_text(json.dumps(settings))
    plan(run, log="[INFO] [Core] Geometry: 240x160, Aspect: 1.5, FPS: 59.73\n")
    run.start()
    run.wait("browsing")
    launch(run, GBA)
    run.press("menu", *["down"] * 4, "ok", "down")
    run.shot("scaling")
    run.press("right")
    run.shot("sharp")
    run.press("right")
    run.shot("fsr")
    run.press("back", "back")
    run.settle(0.6)
    assert run.saved("settings")["handheld_scaler"] == "fsr"
    assert len(run.heard("game", "preset")) >= 2  # The running game got each of them.
    run.stop("terminate")


@scenario
def zipped(run: Any) -> None:
    """Play a game from a zip, an arcade game, and a Nintendo 64 game."""
    run.start()
    run.wait("browsing")
    launch(run, SNES, 3)
    run.press("menu", "up", "ok", "ok")
    run.wait("browsing")
    run.press("back", *["up"] * SNES)
    launch(run, ARCADE)
    run.press("menu")
    run.shot("arcade menu")
    run.press("up", "ok", "ok")
    run.wait("browsing")
    run.press("back", *["up"] * ARCADE)
    launch(run, N64)
    run.press("menu")
    run.shot("n64 menu")
    run.press("up", "ok", "ok")
    run.wait("browsing")
    recents = run.saved("lists")["recents"]
    assert recents == [
        *("nintendo_n64/Theta (USA).z64", "arcade_fbneo/pacman.zip", "nintendo_snes/Iota.zip")
    ]
    run.stop()


@scenario
def told(run: Any) -> None:
    """Change settings from the PC app while the session runs, also during a game."""
    slow = {"limits": {"min_refresh": 49.0, "max_refresh": 62.0, "max_lines": 240}}
    run.settings.write_text(json.dumps(run.saved("settings") | slow))
    run.start()
    run.wait("browsing")
    run.tell("pattern on")
    run.shot("pattern")
    run.tell("pattern on 50")
    run.settle(1.0)
    run.shot("pattern 50")
    assert round(run.world.refresh) == 50
    run.tell("pattern off")
    run.settle(1.0)
    settings = json.loads(run.settings.read_text())
    run.settings.write_text(
        json.dumps(settings | {"volume": 60, "signal": {"x": 10, "y": -2, "width": 96}})
    )
    loads = len(run.heard("helper", "load"))
    run.tell("reload")
    run.settle(1.6)
    run.shot("moved")
    assert round(run.world.refresh) == 60
    assert len(run.heard("helper", "load")) == loads + 1  # The signal has moved.
    assert run.heard("wpctl", "set-volume")[-1][-1] == "0.60"
    launch(run, SNES, 1)
    settings = json.loads(run.settings.read_text())
    run.settings.write_text(json.dumps(settings | {"area": {"width": 90, "height": 224}}))
    run.tell("reload")
    run.settle(0.8)
    run.press("menu")
    run.shot("menu")
    run.stop()


@scenario
def broken(run: Any) -> None:
    """Start games that do not run, one after the other."""
    run.start()
    run.wait("browsing")
    run.press(*["down"] * SNES, "ok", "down")
    run.shot("list")
    for name, game in (
        ("crash", {"exit": 139, "log": ""}),
        ("no lease", {"status": "failed: no display"}),
        ("bad content", {"exit": 1, "log": "[ERROR] [Content] Failed to load content.\n"}),
    ):
        plan(run, **game)
        run.press("ok")
        run.settle(1.5, 20)
        run.wait("browsing" if name != "no lease" else "playing")
        run.shot(name)
        assert run.last["slow" if name == "no lease" else "problem"], "the player hears why"
        assert run.shots[name] != run.shots["list"], "the TV says why"
        if name == "no lease":
            run.press("menu")
            run.shot("menu on the desktop")
            run.press("up", "ok", "ok")
            run.wait("browsing")
        else:
            run.press("ok")
    run.stop()


@scenario
def tuner(run: Any) -> None:
    """Move the signal on the TV, try it, undo it, and keep another."""
    run.start()
    run.wait("browsing")
    run.press("up", "up", "ok", "ok")
    run.shot("tuner")
    run.press("right", "right", "down", "letter down")
    run.shot("moved")
    run.press("ok")
    run.settle(2.5, 8)
    run.press("back")
    run.settle(2.5, 8)
    run.shot("undone")
    first, tried, undone = run.heard("helper", "load")
    assert undone == first != tried
    assert "signal" not in run.saved("settings")
    run.press("left", "ok")
    run.settle(2.5, 8)
    run.press("ok")
    run.settle(1.0)
    run.shot("kept")
    run.press("back")
    run.shot("left")
    assert run.saved("settings")["signal"]
    assert len(run.heard("helper", "load")) == 4
    run.stop()


@scenario
def odd_names(run: Any) -> None:
    """Play a game whose file name is not UTF-8, as old discs have them, and save its state."""
    folder = run.library / "roms/nintendo_snes"
    shutil.rmtree(folder)
    folder.mkdir()
    for name in (b"Caf\xe9 (Europe).sfc", b"Caf\xe9 (Europe).ips"):
        (folder / os.fsdecode(name)).write_bytes(name)
    run.start()
    run.wait("browsing")
    launch(run, SNES)
    run.press("menu", "down", "ok")
    run.shot("save")
    run.press("ok")
    run.settle(0.5)
    run.press("back", "down", "ok")
    run.shot("load")
    run.press("ok", "ok")
    run.settle(0.5)
    run.press("menu", "up", "ok", "ok")
    run.wait("browsing")
    run.press("back", *["up"] * 8)
    run.press("ok")
    run.shot("recents")
    assert [there for _, there in run.heard("game", "loaded")] == [True]
    run.stop("close")


@scenario
def no_library(run: Any) -> None:
    """Start a game without build/tvlease.so, as after a build that broke off. See run.sh."""
    run.start()
    run.wait("browsing")
    launch(run, SNES, 1)
    assert run.last["slow"], "the PC app hears why the game is slower"
    run.stop("close")


@scenario
def added(run: Any) -> None:
    """Copy games into the Library while the list of games is on the TV."""
    run.start()
    run.wait("browsing")
    run.press(*["down"] * SNES, "ok")
    for name in ("New One (USA).sfc", "Hacks/New Two.sfc", "Hacks/Deep/New Three.sfc"):
        path = run.library / "roms/nintendo_snes" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(name)
        run.settle(3.0, 8)
    run.shot("games")
    run.press("ok")
    run.shot("folder")
    run.press("ok", "ok")
    run.wait("playing")
    assert run.last["game"] == "New Three"
    run.settle(0.4)
    run.press("menu", "up", "ok", "ok")
    run.wait("browsing")
    # None of the other games has the rate of this one. It gets a mode of its own.
    (run.library / "roms/arcade_fbneo/1942.zip").write_text("1942")
    run.settle(3.0, 8)
    run.press("back", "back", "back", *["up"] * (SNES - ARCADE), "ok", "ok")
    run.wait("playing")
    assert run.last["game"].startswith("1942")
    rates = [round(rate, 2) for *_, rate in run.world.modes]
    assert any(abs(rate - 59.64) < 0.02 for rate in rates), rates
    run.stop("close")


# --- One thing goes wrong ---

FAULTS = ("stop", "terminate", "unplug", "kill game", "hang", "refuse", "pc app dies", "tool hangs")


def with_fault(run: Any, at: int, what: str) -> None:
    """Play a short run in which one thing goes wrong, at its step number `at`."""
    world, count = run.world, [0]

    def strike() -> None:
        time.sleep(0.005)  # After the program has its answer.
        if what in ("stop", "terminate"):
            run.stop(what)
        elif what == "pc app dies":
            run.stop("close")
        elif what == "unplug":
            world.unplug()
        elif what == "kill game":
            subprocess.run(["pkill", "-KILL", "-x", "retroarch"], check=False)
        elif what == "hang":
            subprocess.run(["pkill", "-STOP", "-x", "retroarch"], check=False)
        elif what == "tool hangs":
            world.hangs.add("pw-dump")
        elif what == "refuse":
            for name in ("gnome apply", "helper load", "gnome lend"):
                world.refuse[name] = 1

    def watch(event: list[Any]) -> None:
        if event[0] in ("key", "shot", "tell", "fault"):
            return
        count[0] += 1
        if count[0] == at:
            world.note("fault", what)
            threading.Thread(target=strike, daemon=True).start()

    world.watcher = watch
    try:
        run.start()
        run.wait("browsing", 6)
        launch(run, SNES, 1)
        run.press("menu", "down", "ok", "ok")
        run.settle(0.4)
        run.press("back", "up", "up", "ok", "ok")
        run.wait("browsing", 4)
        run.press("back")
    except TimeoutError, OSError:
        pass
    if run.process.poll() is None:
        with contextlib.suppress(OSError):
            run.stop("terminate")


# --- Random buttons ---

NAMES = ("Axe", "Bat", "Cat", "Dog", "Elk", "Fox", "Gnu", "Hen", "Ibis", "Jay", "Kite", "Lynx")
REGIONS = (
    "",
    " (USA)",
    " (Europe)",
    " (Japan)",
    " (Germany, France)",
    " (USA, Europe)",
    " (Brazil)",
)
SYSTEMS = {
    **{"nintendo_snes": "sfc", "nintendo_nes": "nes", "nintendo_gb": "gb", "nintendo_gbc": "gbc"},
    **{"nintendo_gba": "gba", "sega_sms": "sms", "sega_smd": "md", "sega_cd": "chd"},
    **{"sega_st": "chd", "sega_dc": "gdi", "nec_pce": "pce", "sony_psx": "chd", "snk_ngcd": "chd"},
    **{"nintendo_n64": "z64"},
}
ARCADE_NAMES = (
    "pacman",
    "frogger",
    "joust",
    "digdug",
    "qix",
    "rtype",
    "mspacman",
    "xevious",
    "1942",
)
FILTERS = ("snes-composite", "genesis-composite", "genesis-notch-low", "ntsc-notch-low", "odd")
SCHEMES = ("fuji", "sony", "nes", "n64", "dreamcast", "virtual-boy", "no such scheme")


def random_settings(chance: random.Random, library: str) -> dict[str, Any]:
    """Return settings as a file can hold them: also wrong ones, and some left out."""

    def signal(down: int) -> dict[str, int]:
        x, y = chance.randint(-70, 40), chance.randint(-down, down)
        return {"x": x, "y": y, "width": chance.choice((100, 96, 88, 70))}

    every = {
        "library": library,
        "screen_saver": 0,
        "width": chance.choice((2560, 3840, 100)),
        "audio": chance.choice(("tv", "pc", "both")),
        "volume": chance.choice((5, 60, 100, 150, 400, "loud")),
        "rumble": chance.choice((0, 30, 100, -4)),
        "signal": signal(12),
        "signal_50": chance.choice((None, signal(40))),
        "area": {
            "shift_x": chance.randint(-160, 160),
            "shift_y": chance.randint(-45, 45),
            "width": chance.randint(55, 105),
            "height": chance.randint(170, 290),
        },
        "limits": {
            "min_refresh": chance.choice((49.0, 55.0, 48, 20)),
            "max_refresh": chance.choice((60.5, 62.0, 65)),
            "max_lines": chance.choice((240, 256, 288)),
        },
        "gba_picture": chance.choice(("original", "full", "stretched")),
        "gb_picture": chance.choice(("original", "full", "stretched")),
        "handheld_scaler": chance.choice(("box", "sharp", "fsr")),
        "sharp": chance.choice((True, False)),
        "filters": {one: chance.choice(FILTERS) for one in chance.sample(sorted(SYSTEMS), 5)},
        "emulators": chance.choice(({}, {"nintendo_n64": "gopher64"})),
        "run_ahead": chance.choice((True, False)),
        "real_refresh": chance.choice((True, False)),
        "scheme": chance.choice(SCHEMES),
    }
    kept = {key: value for key, value in every.items() if chance.random() < 0.8}
    return kept | {"library": library, "screen_saver": 0}


def random_library(run: Any, chance: random.Random) -> None:
    roms = run.library / "roms"
    shutil.rmtree(roms)
    for system in chance.sample(sorted(SYSTEMS), chance.randint(3, 9)):
        folder = roms / system
        for name in chance.sample(NAMES, chance.randint(1, 7)):
            inside = folder / chance.choice((".", ".", ".", "Hacks", "Hacks/More", "_private"))
            inside.mkdir(parents=True, exist_ok=True)
            title = name + chance.choice(REGIONS)
            (inside / f"{title}.{SYSTEMS[system]}").write_text(title)
    arcade = roms / "arcade_fbneo"
    arcade.mkdir(parents=True, exist_ok=True)
    for name in chance.sample(ARCADE_NAMES, 4):
        (arcade / f"{name}.zip").write_text(name)
    (roms / "nintendo_snes").mkdir(exist_ok=True)
    with zipfile.ZipFile(roms / "nintendo_snes/Pack.zip", "w") as archive:
        for name in chance.sample(NAMES, chance.randint(1, 3)):
            archive.writestr(f"{name}.sfc", name)
    bios = ("bios_CD_U.bin", "mpr-17933.bin", "neocd/neocd.bin", "syscard3.pce", "scph5502.bin")
    for name in chance.sample(bios, 3):
        path = run.library / "bios" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    data = run.home / "data/tubeplay"
    timings = {
        str(path.relative_to(roms)): [
            round(chance.uniform(48, 62), 2),
            chance.choice((224, 240, 480)),
        ]
        for path in chance.sample(sorted(roms.rglob("*.*")), 3)
    }
    (data / "timings.json").write_text(json.dumps(timings))
    keys = [str(path.relative_to(roms)) for path in sorted(roms.rglob("*.*"))]
    lists = {
        "favorites": chance.sample(keys, 3),
        "recents": [*chance.sample(keys, 3), "nintendo_snes/gone.sfc"],
        "group_favorites": chance.choice((True, False)),
    }
    (data / "lists.json").write_text(json.dumps(lists))


def random_buttons(run: Any, seed: int) -> None:
    """Press buttons at random in a random Library with random settings."""
    chance = random.Random(seed)  # noqa: S311
    random_library(run, chance)
    run.settings.write_text(json.dumps(random_settings(chance, str(run.library))))
    run.start()
    run.wait("browsing")
    keys: tuple[str, ...] = (
        ("down",) * 6 + ("up",) * 3 + ("ok",) * 6 + ("back",) * 2 + ("left", "right") * 2
    )
    keys += ("letter up", "letter down", "emulator", "favorite", "remove", "menu", "menu")
    for number in range(60):
        run.press(chance.choice(keys))
        run.shot(f"{number:02}")
        if run.process.poll() is not None:
            break
    else:
        run.stop(chance.choice(("stop", "close", "terminate")))


@scenario
def failures(run: Any) -> None:
    """Show each message about a game that did not run."""
    run.start()
    run.wait("browsing")
    run.press(*["down"] * SNES, "ok", "down")
    for number, line in enumerate(LOGS):
        plan(run, exit=1, log=line)
        run.press("ok")
        run.settle(1.0, 20)
        run.wait("browsing")
        run.shot(f"{number:02}")
        run.press("ok")
    run.shot("list")
    messages = {shot for name, shot in run.shots.items() if name != "list"}
    assert run.shots["list"] not in messages
    assert len(messages) == len(LOGS) - 1  # The last two have the same one.
    run.stop()


LOGS = (
    "",
    "[ERROR] [Core] Failed to open libretro core: /x/snes9x_libretro.so\n",
    '[ERROR] [Content] Could not read content file: "/x/y.sfc".\n',
    "[ERROR] [Vulkan] Failed to create instance.\n[ERROR] [Video] Cannot open video driver.\n",
    "[libretro ERROR] ROM needs 16 files that are not there\n",
    "[INFO] [Core] Geometry: 256x224, Aspect: 1.333, FPS: 60.10\n[ERROR] lost it\n",
)


def killed(run: Any, *, in_game: bool) -> None:
    """Kill the session, with nobody there to tidy up. All must go back by itself."""
    run.start()
    run.wait("browsing")
    if in_game:
        launch(run, SNES, 1)
    run.stop("kill")
    deadline = time.monotonic() + 15
    while run.world.plugged or run.world.loan is not None:
        assert time.monotonic() < deadline, "the TV is still on"
        time.sleep(0.02)
    # The sound card has its own profile again, and that output its volume.
    assert (run.world.profile, run.world.volume) == (1, 0.4)


@scenario
def killed_in_the_list(run: Any) -> None:
    killed(run, in_game=False)


@scenario
def late_sound(run: Any) -> None:
    """Play right after a restart of the PC. The sound card misses the TV until a game has it."""
    run.world.deaf = True
    run.start()
    run.wait("browsing")
    assert (run.world.profile, run.heard("wpctl")) == (1, [])
    launch(run, SNES, 1)
    deadline = time.monotonic() + 5
    while ["MUTE"] not in run.heard("game", "command"):
        assert time.monotonic() < deadline, "the game stays silent"
        time.sleep(0.02)
    assert run.world.profile == 7
    assert run.heard("wpctl", "set-volume")[-1][-1] == "1.00"
    run.stop()


@scenario
def killed_in_a_game(run: Any) -> None:
    killed(run, in_game=True)


# --- Recomps, ports and gopher64: games that are programs of their own ---


def with_sum(wanted: int) -> bytes:
    """Return four bytes whose CRC-32 is `wanted`, as the chip of an arcade game."""
    table = []
    for at in range(256):
        value = at
        for _ in range(8):
            value = value >> 1 ^ (0xEDB88320 if value & 1 else 0)
        table.append(value)
    state, places = wanted ^ 0xFFFFFFFF, []
    for _ in range(4):
        at = next(number for number in range(256) if table[number] >> 24 == state >> 24)
        places.append(at)
        state = (state ^ table[at]) << 8 & 0xFFFFFFFF
    now, data = 0xFFFFFFFF, bytearray()
    for at in reversed(places):
        data.append((now ^ at) & 0xFF)
        now = now >> 8 ^ table[at]
    assert zlib.crc32(bytes(data)) == wanted
    return bytes(data)


def install(run: Any) -> None:
    """Put recomps and gopher64 where tubeplay would have unpacked them, and the originals."""
    # Of the tubeplay that is tested, which can be another one than this file's.
    sys.path.insert(0, str(Path.cwd()))
    from tubeplay.games import gopher64, recomps

    roms = run.library / "roms"
    for recomp in (*(recomps.BY_KEY[key] for key in INSTALLED), gopher64.PROGRAM):
        release = recomp.release
        place = recomp.family or recomp.key
        folder = run.home / "data/tubeplay/recomps" / place / "program" / release.version
        program = folder / release.program
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text(recomp.key)
        program.chmod(0o755)
        known = hashlib.sha256(recomp.key.encode()).hexdigest()
        (folder / "tubeplay.json").write_text(json.dumps({"program": known}))
        system, code = recomp.original.folders[0], min(recomp.original.codes, default="")
        (roms / system).mkdir(parents=True, exist_ok=True)
        if recomp.original.arcade:
            name = (recomp.sets or (recomp.key,))[-1]
            with zipfile.ZipFile(roms / system / f"{name}.zip", "w") as archive:
                archive.writestr("program.chip", with_sum(int(code, 16)))
        elif system == "nintendo_gc":
            disc = code[:6].encode() + b"\0" + bytes([int(code[7:])])
            (roms / system / "disc.iso").write_bytes(disc)
        elif system == "nintendo_3ds":
            card = bytearray(0x400)
            card[0x100:0x104], card[0x120], card[0x300:0x304] = b"NCSD", 1, b"NCCH"
            card[0x108:0x110], card[0x38F] = bytes.fromhex(code)[::-1], 4
            (roms / system / "card.3ds").write_bytes(card)
        elif code:
            cartridge = bytearray(64)
            cartridge[:2], cartridge[0x3B:0x3F] = b"\x80\x37", code[:4].encode()
            (roms / system / f"{recomp.key}.z64").write_bytes(cartridge)
    (roms / "ports").mkdir()
    (roms / "ports/Quiet Port.sh").write_text("#!/bin/bash\necho hello\n")


# One of each kind of original. The TV browser lists them by its system: Kid Icarus first,
# then the cartridge, the disc, and the three arcade games.
INSTALLED = (
    *("kid-icarus-uprising", "diddy-kong-racing", "twilight-princess"),
    *("rave-racer", "model2-vf2", "scud-race-plus"),
)
# Where they are in the TV browser's first list.
RECOMPS = 9


def each_recomp(run: Any, first: int) -> None:
    """Start and close three of the recomps."""
    install(run)
    run.start()
    run.wait("browsing")
    run.press(*["down"] * RECOMPS, "ok")
    run.shot("recomps")
    run.press(*["down"] * first)
    for at in range(first, first + 3):
        run.press("ok", "ok")
        run.wait("playing")
        run.settle(0.8, 12)
        run.press("menu")
        run.shot(f"menu {at}")
        run.press("up", "ok", "ok")
        run.wait("browsing")
        run.press("back", "down")
    run.stop()


@scenario
def recomps_one(run: Any) -> None:
    each_recomp(run, 0)


@scenario
def recomps_two(run: Any) -> None:
    each_recomp(run, 3)


@scenario
def first_start(run: Any) -> None:
    """A recomp makes its files first, and its launcher needs some keys. Then a crash."""
    install(run)
    data = run.home / "data/tubeplay/recomps/scud-race-plus/data"
    plan(run, made=str(data / "data/scudplus/logo.version"))
    run.start()
    run.wait("browsing")
    run.press(*["down"] * RECOMPS, "ok", *["down"] * 5, "ok", "ok")
    run.wait("playing")
    run.shot("curtain")
    run.press("menu")
    run.shot("menu over the curtain")
    run.press("ok")
    time.sleep(7)
    run.press("menu")
    run.shot("menu of the game")
    plan(
        run,
        crash="error while loading shared libraries: libGL.so.1: cannot open shared object file",
    )
    run.press("up", "up", "ok", "ok")
    run.wait("browsing")
    run.shot("missing library")
    run.press("ok")
    plan(run, crash="Segmentation fault somewhere")
    run.press("ok")
    run.wait("browsing")
    run.shot("crashed")
    run.stop()


@scenario
def quick_states(run: Any) -> None:
    """Save and load with a recomp that has one quick save, and run a port."""
    install(run)
    quick = run.home / "data/tubeplay/recomps/model2-vf2/data/vf2/saves/quick.save"
    plan(run, quick={"save": "F5", "load": "F9", "file": str(quick)})
    run.start()
    run.wait("browsing")
    run.press(*["down"] * RECOMPS, "ok", *["down"] * 4, "ok")
    run.shot("which")
    run.press("ok")
    run.wait("playing")
    run.settle(0.8)
    run.press("menu", "down", "ok", "down", "ok")
    run.shot("saved")
    run.press("back", "down", "ok")
    run.shot("load")
    run.press("ok", "ok")
    run.settle(0.5)
    run.press("menu", *["down"] * 3, "ok")
    run.shot("settings")
    run.press("right", "back", "down", "down", "ok", "ok")
    run.wait("browsing")
    run.press("back", "back", "down", "ok")
    run.shot("ports")
    run.press("ok")
    run.wait("playing")
    run.settle(0.8)
    run.press("menu")
    run.shot("port menu")
    run.press("up", "ok", "ok")
    run.wait("browsing")
    run.stop()


@scenario
def second_emulator(run: Any) -> None:
    """Switch the Nintendo 64 to gopher64, and use its options and its save states."""
    install(run)
    run.start()
    run.wait("browsing")
    run.press(*["down"] * N64, "ok", "emulator")
    run.shot("gopher64")
    run.press("letter down", "ok")
    run.wait("playing")
    run.settle(0.8)
    run.press("menu")
    run.shot("menu")
    run.press("down", "down", "down", "ok")
    run.shot("options")
    run.press("right", "down", "right", "down", "right")
    run.shot("options changed")
    run.press("back", "down", "down", "down", "ok", "ok")
    run.wait("playing")
    run.settle(0.8)
    run.press("menu", "down", "down", "down", "down", "down", "ok", "ok")
    run.settle(0.5)
    run.press("menu", "up", "ok", "ok")
    run.wait("browsing")
    run.press("emulator")
    run.shot("the first one again")
    run.stop()
