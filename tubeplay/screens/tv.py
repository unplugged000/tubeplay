"""Run a session from the TV: the TV browser, a game, and the in-game menu.

The PC app starts this as `python3 -m tubeplay session`. It sends one
command per line on standard input: `reload`, `pattern on`, `pattern on 50`,
`pattern off` and `stop`. Closed input means that the PC app is gone,
and also stops the session. Status goes to standard output as one JSON object
per line.

There is one loop (`turn`). It takes in what happened, brings the TV, the game and the
controllers to what should be now, and shows a picture of that.
"""

import json
import os
import select
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tubeplay.base import paths, sdl, settings
from tubeplay.base.settings import Settings
from tubeplay.crt.picture import place_area
from tubeplay.games.library import Game
from tubeplay.games.records import LISTS
from tubeplay.play.overlay import Overlay
from tubeplay.play.retroarch import RetroArch
from tubeplay.play.session import Output, Prepared, Session, SessionError
from tubeplay.play.stage import Stage
from tubeplay.screens import draw, live, tuner
from tubeplay.screens.browser import Browser
from tubeplay.screens.draw import Scene
from tubeplay.screens.menu import Menu
from tubeplay.screens.pages import Pages
from tubeplay.screens.palettes import PALETTES, Palette
from tubeplay.screens.saver import Saver
from tubeplay.screens.tuner import Request, Tuner
from tubeplay.screens.window import Action, Inputs, Window

SLOW_MESSAGE = (
    "Not running the best way\n\n"
    "This game has extra input lag. It could not be drawn directly on the TV.\n\n"
    "See the tubeplay window on the PC."
)
SLOW_SECONDS = 3.0
LOST_PAD = "Controller disconnected"
# How often to look whether the TV is still there, and again after it was not.
LOOK_SECONDS, LOOK_AGAIN_SECONDS = 1.0, 0.3
LIBRARY_SECONDS = 2.0
# Draw the window again this often in any case, if it ever loses its picture unnoticed.
DRAW_SECONDS = 1.0
# One press of a volume button on the controller, in percent.
VOLUME_STEP = 5


def report(state: str, **details: object) -> None:
    print(json.dumps({"state": state, **details}), flush=True)


def report_settings() -> None:
    """Tell the PC app that the player changed settings on the TV.

    Without a state: the session goes on with what it does.
    """
    print(json.dumps({"settings": "changed"}), flush=True)


class Commands:
    """Lines on standard input from the PC app."""

    def __init__(self, *, follow: bool) -> None:
        self.follow = follow
        self.buffer = b""

    def read(self) -> list[str]:
        if not self.follow or not select.select([0], [], [], 0)[0]:
            return []
        data = os.read(0, 4096)
        if not data:
            self.follow = False
            return ["stop"]
        *lines, self.buffer = (self.buffer + data).split(b"\n")
        return [line.decode(errors="replace").strip() for line in lines]


class TvApp:
    """The TV, from Start to Stop."""

    def __init__(self, session: Session, commands: Commands, *, windowed: bool = False) -> None:
        self.session, self.commands, self.windowed = session, commands, windowed
        self.stopping = False
        # End this session for a new one with new code. The text is the key of the
        # game that starts there at once, or empty for the game list.
        self.again: str | None = None
        # The test pattern, and the one for the signal of 50 Hz modes.
        self.pattern = self.pattern_slow = False
        # The screen that places the signal, while the player has it open.
        self.tuner: Tuner | None = None
        self.sdl = sdl.load()
        self.window: Window | None = None
        self._open_window()
        self.inputs = Inputs(self.sdl)
        self.browser = Browser(session.library, self)
        self.browser.pages.message = "\n\n".join(session.warnings) or None
        session.warnings = []
        # The menu of the game that runs, and whether it is open. The game is paused then.
        self.menu: Menu | None = None
        self.in_menu = False
        self.relaunch = False  # The player chose Relaunch: the game that ends starts again.
        self.saver = Saver()
        # What is on the TV, and since when the cursor stands where it stands.
        self.shown: Scene | None = None
        self.drawn = 0.0
        self.standing: tuple[object, float] = (None, 0.0)
        self.told: dict[str, object] = {}  # What the PC app knows about the game.
        self.rumble = -1
        self.next_look, self.misses = 0.0, 0
        self.library_stamp, self.next_library_look = session.library.stamp(), 0.0
        # tubeplay's own code, and the version that the in-game menu has. See live.py.
        self.code = live.Code()
        self.menu_code: live.Version | None = None

    # --- The loop ---

    def run(self, first: str = "") -> None:
        """Show the game list until the end. `first` is the key of a game to start with."""
        report("browsing")
        self.show()
        game = self.session.library.find(first) if first else None
        if game is not None:
            self.play(game)
        while not self.stopping and self.again is None:
            self.turn()
        self._end_game()

    def turn(self) -> None:
        playing, hurry = self.session.game, self.shown is not None and self.shown.slides
        idle = 0.1 if playing is None else 0.05
        actions, close = self.inputs.wait(0.02 if self.inputs.held or hurry else idle)
        told = self._listen()
        self.stopping |= close and (playing is None or self.windowed)
        if actions or told or self.inputs.touched or (playing and not self.in_menu):
            if self.saver.touch():
                # The first press only brings the picture back.
                actions, self.standing = [], (None, 0.0)
        else:
            self.saver.rest(settings.load().screen_saver)
        try:
            self.session.adjust()
            self._limit_rumble()
            if playing is not None:
                self._in_game(playing, actions)
            else:
                self._in_list(actions)
            self.show()
        except Exception as error:
            # `finish` has taken the game away already when the TV does not come back.
            if playing is None and self.session.game is None:
                raise
            # Whatever it was, one game must not take the session with it.
            traceback.print_exc()
            self.session.abandon()
            self._after_game(None, f"The game failed.\n\n{error}")
            self.show()

    def _listen(self) -> bool:
        """Follow the PC app. Return whether it said anything."""
        commands = self.commands.read()
        for command in commands:
            match command:
                case "stop":
                    self.stopping = True
                case "reload":
                    self._reload_library()
                    self.inputs.client.reload()
                    if self.tuner is not None:
                        # The PC app has the last word, also on a signal
                        # that was only being tried.
                        self._tune(slow=self.tuner.slow)
                case "pattern on" | "pattern on 50" | "pattern off":
                    self.pattern = command != "pattern off"
                    self.pattern_slow = command.endswith("50")
        return bool(commands)

    def _stopping(self) -> bool:
        self._listen()
        return self.stopping

    def _limit_rumble(self) -> None:
        """Let the controllers rumble as strongly as the player wants.

        Not at all in the menu: a game that is paused cannot stop a rumble that it began.
        """
        wanted = 0 if self.in_menu else settings.load().rumble
        if wanted != self.rumble:
            self.rumble = wanted
            self.inputs.client.rumble(wanted)

    # --- The picture ---

    def _stood(self, pages: Pages) -> float:
        """Return the seconds that the cursor has stood on its row."""
        page, level = pages.now()
        row = page.rows[level.cursor] if page.rows else None
        here = (level.place, level.cursor, len(page.rows), row and (row.label, row.value))
        if here != self.standing[0]:
            self.standing = here, time.monotonic()
        return time.monotonic() - self.standing[1]

    def _scene(self) -> Scene | None:
        """Return what belongs on the TV now, or None for the game's own picture."""
        playing, look = self.session.game, self._look()
        if self.saver.dark:
            return self.saver.scene()
        if playing is not None and self.session.playing is not None:
            if self.in_menu and self.menu is not None:
                return draw.menu(self.menu.pages, look, self._stood(self.menu.pages))
            said = playing.curtain() if isinstance(playing, Stage) else None
            return None if said is None else draw.curtain(self.session.playing.title, said, look)
        if self.tuner is not None:
            both = self.session.slow_mode is not None
            return tuner.scene(self.tuner, look, time.monotonic(), both=both)
        if self.pattern:
            return tuner.pattern(look)
        pages = self.browser.pages
        return draw.browser(pages, look, self._stood(pages), self.browser.words())

    def _look(self) -> Palette:
        """Return the player's colors: in their list, those under the cursor.

        So the player sees each one at once, and leaving the list brings the chosen one back.
        """
        row = self.browser.pages.selected if self.session.game is None else None
        tried = row.swatch if row is not None else None
        return PALETTES[tried if tried is not None else settings.load().scheme]

    def show(self, scene: Scene | None = None) -> None:
        """Bring the TV's picture up to date, or show another one for the moment."""
        scene, playing = scene or self._scene(), self.session.game
        lost, self.inputs.window_changed = self.inputs.window_changed, False
        lost |= playing is None and time.monotonic() - self.drawn > DRAW_SECONDS
        if scene == self.shown and not lost:
            return
        self.shown, self.drawn = scene, time.monotonic()
        if playing is not None:
            overlay = self.session.overlay
            if overlay is not None and scene is None:
                overlay.hide()
            elif overlay is not None and scene is not None:
                overlay.show(draw.pixels(scene))
        elif self.window is not None and scene is not None:
            dots, rows = self.window.size()
            lines = rows if rows < 400 else draw.HEIGHT  # A window on the PC has square pixels.
            self.window.show(scene, place_area(settings.load().area, dots, lines), rows / lines)

    def _open_window(self) -> None:
        self.shown = None
        if self.window is None:
            if not self.windowed:
                os.environ["TUBEPLAY_OUTPUT"] = str(self.session.output.position())
            self.window = Window(self.sdl, windowed=self.windowed)

    def _close_window(self) -> None:
        self.shown = None
        if self.window is not None and not self.windowed:
            self.window.close()
            self.window = None

    # --- The game list ---

    def _in_list(self, actions: list[Action]) -> None:
        if self.tuner is None and not self.pattern:
            if self._new_code():
                self.again = ""
                return
            self._look_at_library()
        if not self.windowed:
            if self._tv_is_gone():
                # GNOME has moved the window to the PC's monitor by now.
                raise SessionError("The TV output was disconnected")
            self._place_signal()
        if self.tuner is not None:
            self._follow_tuner(self.tuner, actions)
            return
        for action in [] if self.pattern else actions:
            self.browser.pages.press(action)
            if self.session.game is not None or self.tuner is not None or self.stopping:
                break
        row = self.browser.pages.selected
        self.inputs.on_setting = row is not None and row.step is not None

    def _place_signal(self) -> None:
        """Send the signal that the settings, the signal screen or the test pattern want."""
        slow = self.tuner.slow if self.tuner is not None else self.pattern and self.pattern_slow
        session, moved = self.session, self.session.signal_moved()
        if moved or (slow and session.slow_mode is not None) != session.slow_shown:
            self._close_window()
            if moved:
                session.move_signal()
            session.show_slow(slow)
            self._open_window()

    def _tv_is_gone(self) -> bool:
        """Look now and then whether the TV is still one of the monitors.

        One look is not enough: GNOME's list can be empty while it changes.
        """
        now = time.monotonic()
        if now < self.next_look:
            return False
        try:
            self.session.output.position()
            self.misses = 0
        except SessionError:
            self.misses += 1
        except OSError:
            pass  # No answer says nothing about the TV.
        self.next_look = now + (LOOK_AGAIN_SECONDS if self.misses else LOOK_SECONDS)
        return self.misses > 2

    def _look_at_library(self) -> None:
        """Read the Library again when a folder under `roms/` changes on disk."""
        now = time.monotonic()
        if now >= self.next_library_look:
            self.next_library_look = now + LIBRARY_SECONDS
            if self.session.library.stamp() != self.library_stamp:
                self._reload_library()

    def _reload_library(self) -> None:
        self.session.library.reload()
        self.library_stamp = self.session.library.stamp()

    def exit(self) -> None:
        self.stopping = True

    # --- The signal screen ---

    def open_tuner(self) -> None:
        self._tune(slow=False)

    def _tune(self, *, slow: bool) -> None:
        """Open the screen that places the signal of one kind of mode."""
        chosen, self.session.trial = settings.load(), {}
        self.tuner = Tuner((chosen.signal_50 if slow else None) or chosen.signal, slow)

    def _follow_tuner(self, screen: Tuner, actions: list[Action]) -> None:
        """Do what the player asks on the signal screen."""
        now = time.monotonic()
        if self.windowed or not self.session.signal_moved():
            screen.shown(now)  # The TV shows what was asked for.
        requests = [screen.undo()] if screen.expired(now) else []
        requests += [request for action in actions if (request := screen.act(action))]
        for request in requests:
            match request:
                case Request.APPLY:
                    self.session.trial = screen.setting
                case Request.KEEP:
                    try:
                        self.keep(**screen.setting)
                    except OSError as error:
                        self.browser.pages.fail("The setting could not be saved", error)
                        self.tuner = None  # The message is part of the game list.
                    self.session.trial = {}
                case Request.KIND if self.session.slow_mode is not None:
                    self._tune(slow=not screen.slow)
                case Request.LEAVE:
                    self.tuner, self.session.trial = None, {}

    # --- Settings, in both menus ---

    def keep(self, update: Callable[[Settings], Settings] | None = None, **values: Any) -> None:
        """Save what the player chose, show it at once, and tell the PC app. Raises OSError."""
        before = settings.load()
        if settings.change(update, **values) != before:
            self.session.show_choice()
            report_settings()

    def sound(self) -> tuple[str, str] | None:
        """Return the TV's volume and whether it is on. None while the PC plays the sound."""
        if self.session.audio.sink is None:
            return None
        return f"{settings.load().volume}%", "Off" if self.session.muted else "On"

    def turn_volume(self, step: int) -> None:
        if step:
            self.session.muted_at = None
            now, (low, high) = settings.load().volume, settings.VOLUME
            self.keep(volume=min(high, max(low, now + step * VOLUME_STEP)))
            self.session.show_choice()  # The volume can be the same, and no longer muted.

    def mute(self, _step: int) -> None:
        self.session.mute()
        self.session.show_choice()

    # --- A game ---

    def play(self, game: Game) -> None:
        """Get a game ready and start it."""
        game, session = self.session.in_emulator(game), self.session
        self.show(draw.notice(self._look(), "Loading..."))
        ready = self._prepare(game)
        if isinstance(ready, str):
            self._after_game(None, ready)
            return
        report("starting game", game=game.title)
        # The TV may leave the desktop now, and GNOME would move a window that
        # is still open to the main monitor. Ubuntu's dock also comes back in
        # front of a window that is fullscreen while the mode changes.
        self._close_window()
        try:
            session.launch(ready, self.inputs.pads, self._stopping, self._tell_slow)
        except Exception as error:
            traceback.print_exc()
            session.abandon()
            self._after_game(None, f"The game failed.\n\n{error}")
            return
        self.in_menu, self.shown, self.menu = False, None, None
        if session.game is None:  # Stopped before it began.
            self._after_game(None, session.finish(game))
            return
        if session.overlay is not None:
            self.menu = self._make_menu(game, session.game, session.overlay)
        self._tell_playing()

    def _prepare(self, game: Game) -> Prepared | str:
        """Prepare a game in the background, so that the window stays alive."""
        answer: list[Prepared | str] = []
        said: list[str] = []

        def work() -> None:
            answer.append(self.session.prepare(game, said.append))

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        while worker.is_alive():
            worker.join(0.05)
            self.inputs.wait(0)
            if said:
                self.show(draw.notice(self._look(), said[-1]))
            if self._stopping():
                return "Stopped."
        return answer[0] if answer else "The game could not be prepared."

    def _tell_slow(self, _reason: str) -> None:
        """Say on the TV that the game will not run the best way, then go on."""
        if self.stopping:
            return
        report("starting game", slow=self.session.slow)
        self._open_window()
        scene = Scene(self._look().background)
        draw.message(scene, self._look(), SLOW_MESSAGE)
        until = time.monotonic() + SLOW_SECONDS
        while time.monotonic() < until and not self._stopping():
            self.show(scene)
            self.inputs.wait(0.05)
        self._close_window()

    def _in_game(self, playing: RetroArch | Stage, actions: list[Action]) -> None:
        lost = self.session.lost_tv()
        if self.stopping or lost or playing.process.poll() is not None:
            self._end_game(lost=lost)
            return
        self._tell_playing()
        self._renew_menu()
        menu = self.menu
        if menu is None:
            return
        if self.inputs.lost_pad or (Action.MENU in actions and not self.in_menu):
            # The game must not go on without its player.
            self._open_menu(menu)
            if self.inputs.lost_pad:
                menu.pages.say(LOST_PAD)
        elif Action.MENU in actions:
            self._resume()
        elif self.in_menu:
            for action in actions:
                menu.pages.press(action)
                if not self.in_menu or self.session.game is not playing:
                    return
            row, here = menu.pages.selected, menu.pages.stack[-1].place
            # A value that Left and Right change, and not a list to run through.
            self.inputs.on_setting = here == "settings" and row is not None and bool(row.step)

    def _tell_playing(self) -> None:
        """Tell the PC app what runs, and when that has changed."""
        game = self.session.playing
        if game is None:
            return
        now: dict[str, object] = {
            "game": game.title,
            "slow": self.session.slow,
            "system": game.system.folder,
            "cable": self.session.cable_filter_on(),
        }
        if now != self.told:
            self.told = now
            report("playing", **now)

    def _make_menu(self, game: Game, running: RetroArch | Stage, overlay: Overlay) -> Menu:
        return Menu(
            self.session,
            game,
            running,
            overlay,
            self,
            resume=self._resume,
            close=self._close_game,
            draw=self.show,
            hands=self.inputs,
        )

    def _open_menu(self, menu: Menu) -> None:
        if not self.in_menu:
            menu.open()
            self.in_menu, self.standing = True, (None, 0.0)
            menu.running.pause()
            self._limit_rumble()

    def _resume(self, *, reset: bool = False) -> None:
        """Take the in-game menu away and let the game run again, from its start with `reset`.

        The game has the menu's buttons too: Back is its B button. The press that
        closed the menu is not for the game, so the game stays paused until the
        button is let go.
        """
        playing = self.session.game
        if playing is not None and self.in_menu:
            self.in_menu = False
            self.show()
            self.inputs.let_go()
            self._limit_rumble()
            playing.resume(reset=reset)

    def _close_game(self, again: bool) -> None:
        self.relaunch = again
        self._end_game()

    def _end_game(self, *, lost: bool = False) -> None:
        """Close the game if it still runs, and go back to the game list."""
        playing, game, overlay = self.session.game, self.session.playing, self.session.overlay
        if playing is None or game is None:
            return
        if overlay is not None:
            overlay.hide()
        if playing.process.poll() is None:
            playing.stop()
        problem = self.session.finish(game)
        if lost:
            problem = "The TV was taken away from the game. Its save was written."
        self._after_game(game, problem)

    def _after_game(self, game: Game | None, problem: str | None) -> None:
        """Show the game list again. `game` is the one that ran, if one did."""
        self.menu, self.in_menu, self.told = None, False, {}
        self._limit_rumble()
        if not self.stopping:
            self._open_window()
        warnings, self.session.warnings = self.session.warnings, []
        said = "\n\n".join([*([problem] if problem else []), *warnings])
        self.browser.pages.message = None if self.stopping else said or None
        if game is not None and problem is None:
            try:
                LISTS.change(lambda now: now.played(game.key))
            except OSError as error:
                self.browser.pages.fail("The list could not be saved", error)
        self.inputs.forget()
        self.saver.touch()
        again, self.relaunch = self.relaunch, False
        # A game that failed would fail again, and nobody would read why.
        if again and game is not None and problem is None and not self.stopping:
            if self._new_code():
                self.again = game.key
            else:
                self.play(game)
            return
        report("browsing", slow=self.session.slow, problem=problem)

    # --- Following changes in tubeplay's own code ---

    def _new_code(self) -> live.Version | None:
        """Return the version of new code that can run, while the player wants that."""
        return self.code.ready() if settings.load().live_code else None

    def _renew_menu(self) -> None:
        """Give the in-game menu its new code, and leave all as it was if that fails."""
        code = self._new_code()
        if code is None or code == self.menu_code:
            return
        self.menu_code, old = code, self.menu
        before = type(self)
        try:
            undo = live.reload_menu()
        except Exception:
            traceback.print_exc()
            return
        try:
            # From here on, the names in this module are those of the new code.
            self.__class__ = TvApp
            if old is not None:
                new = self._make_menu(old.game, old.running, old.overlay)
                new.stand_where(old)
                self.menu = new
                self._scene()
        except Exception:
            traceback.print_exc()
            undo()
            self.__class__, self.menu = before, old


class WindowOutput:
    """No TV at all: the TV browser in a window on the PC monitor."""

    def start(self, modes: object, first: object) -> None:
        """Do nothing."""

    def move(self, modes: object, first: object) -> None:
        """Do nothing."""

    def show(self, mode: object) -> None:
        """Do nothing."""

    def lend(self) -> dict[str, str]:
        raise SessionError("this is a window on the PC")

    def lent_to(self, returned: object) -> None:
        """Do nothing."""

    def stop(self) -> None:
        """Do nothing."""

    def position(self) -> int:
        return 0


def load_window_library() -> None:
    """Start this program again with native/display/tvwindow.c loaded into it.

    A library can only be preloaded when a program starts.
    """
    library = str(paths.NATIVE / "tvwindow.so")
    if not Path(library).is_file():
        # Linux goes on without it, and the TV browser opens on the PC monitor.
        raise SessionError("the window library is missing. Run ./install.sh again")
    if os.environ.get("LD_PRELOAD") == library:
        del os.environ["LD_PRELOAD"]  # It is loaded. Programs we start do not need it.
        return
    os.environ["LD_PRELOAD"] = library
    os.execv(sys.executable, sys.orig_argv)  # noqa: S606 - this very command


def run_session(*, windowed: bool = False, follow: bool = False) -> int:
    """Run a session until Exit or Stop. Return the exit status."""
    app: TvApp | None = None
    interrupted = False

    def stop(_signal: int, _frame: object) -> None:
        nonlocal interrupted
        if app is not None:
            app.stopping = True
        elif not interrupted:
            # Once only, so that nothing interrupts the switching off.
            interrupted = True
            raise KeyboardInterrupt

    problem, session = "", None
    try:
        if not windowed:
            load_window_library()
        output: Output | None = WindowOutput() if windowed else None
        session = Session(output)
        for name in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(name, stop)
        report("starting")
        session.start()
        app = TvApp(session, Commands(follow=follow), windowed=windowed)
        app.run(os.environ.pop(live.FIRST_GAME, ""))
        app.inputs.client.close()
        if app.window is not None:
            app.window.close()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        traceback.print_exc()
        problem = str(error) or repr(error)
    finally:
        interrupted = True
        try:
            if session is not None:
                session.stop()  # Does nothing when the start has cleaned up already.
        except Exception as error:
            traceback.print_exc()
            problem = f"The TV output may still be on: {error}"
    if problem:
        report("failed", message=problem)
        return 1
    if app is not None and app.again is not None and not app.stopping:
        live.start_again(app.again)
    report("stopped")
    return 0
