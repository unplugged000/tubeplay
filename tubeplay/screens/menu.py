"""The in-game menu: what is in each list, and what the buttons do there."""

import contextlib
import time
from collections.abc import Callable, Mapping
from functools import lru_cache, partial
from pathlib import Path
from typing import Protocol

from tubeplay.base import settings
from tubeplay.base.settings import (
    CORE_FILTER_ON,
    FILTER_CHOICES,
    RUMBLE,
    SCALER_CHOICES,
    Filter,
    Scaler,
)
from tubeplay.games import core_options, states
from tubeplay.games.core_options import LiveOption
from tubeplay.games.library import Game
from tubeplay.games.states import SlotInfo
from tubeplay.play.overlay import CAPTURE_H, CAPTURE_W, Overlay
from tubeplay.play.retroarch import RetroArch
from tubeplay.play.session import Session
from tubeplay.play.stage import Stage
from tubeplay.screens import icons
from tubeplay.screens.browser import App
from tubeplay.screens.draw import INSIDE, Image
from tubeplay.screens.pages import Page, Pages, Row

# One step of the rumble, in percent.
RUMBLE_STEP = 10
# How long to wait for the picture of a save state, and for the state itself, in seconds.
CAPTURE_SECONDS, SAVE_SECONDS = 0.3, 1.0


def _other[T](every: list[T], now: T, step: int) -> T:
    """Return the next choice, or the one before. The button that confirms goes on, too."""
    return every[(every.index(now) + (step or 1)) % len(every)]


@lru_cache(maxsize=2)
def _fitted(capture: bytes, aspect: float) -> Image:
    size = states.fit_size(CAPTURE_W, CAPTURE_H, *INSIDE[2:], aspect)
    return states.scale_rgba(CAPTURE_W, CAPTURE_H, capture, *size)


@lru_cache(maxsize=states.SLOTS)
def _screenshot(path: Path, _modified: float | None, aspect: float) -> Image | None:
    return states.load_thumbnail(path, *INSIDE[2:], aspect=aspect)


class Hands(Protocol):
    """What the player holds. See window.Inputs."""

    def let_go(self) -> None: ...
    def forget(self) -> None: ...


class Menu:
    """The menu of one game. `resume` closes it, and lets the game run again."""

    def __init__(
        self,
        session: Session,
        game: Game,
        running: RetroArch | Stage,
        overlay: Overlay,
        app: App,
        resume: Callable[..., None],
        close: Callable[[bool], None],
        draw: Callable[[], None],
        hands: Hands,
    ) -> None:
        self.session, self.game, self.running = session, game, running
        self.overlay, self.app = overlay, app
        # `close` ends the game, to start it again or not. `draw` shows the menu at once.
        self.resume, self.close, self.draw, self.hands = resume, close, draw, hands
        self.last_slot = 0
        self.states = session.library.states(game.system)
        self.pages = Pages(self.build, "main", covers=False)
        # The picture of the game as it was paused, and the request for it.
        self._picture: bytes | None = None
        self._asked = 0

    def stand_where(self, other: Menu) -> None:
        """Show the list of another menu of this game, which can come from older code."""
        self.last_slot, self._picture, self._asked = other.last_slot, other.picture, other._asked
        self.pages.stack, self.pages.kept = other.pages.stack, other.pages.kept

    def open(self) -> None:
        """Begin at the first list, with a new picture of the game."""
        self.pages.restart()
        self._picture, self._asked = None, self.overlay.request_capture()

    @property
    def picture(self) -> bytes | None:
        if self._picture is None and self._asked and self.overlay.capture_ready(self._asked):
            self._picture = self.overlay.read_capture()
        return self._picture

    def build(self, place: object) -> Page:
        """Make a list from what is true now."""
        match place:
            case "main":
                return self._main()
            case "save" | "load":
                return self._slots(save=place == "save")
            case "discs":
                return self._discs()
            case "cheats":
                return self._cheats()
            case "options":
                return self._options()
        return Page(
            "Settings",
            self._settings(),
            turn=0,
            shoulders=False,
            tips=f"{icons.BACK} Back",
            lines=slice(0, 5),
            low=False,
        )

    def _main(self) -> Page:
        game, session = self.game, self.session
        core, stage = bool(game.system.core), self.running
        # A recomp has no reset button, and only some can save states.
        spec = stage.launch.spec if not core and isinstance(stage, Stage) else None
        drive, on = stage.disc(), len(session.cheats_on)
        rows = [Row("Resume", act=self.resume)]
        if core or (spec is not None and spec.quick_save is not None):
            rows += [Row("Save State", open="save"), Row("Load State", open="load")]
        if drive is not None and drive[1] > 1:
            rows.append(Row("Change Disc", open="discs", value=f"{drive[0] + 1}/{drive[1]}"))
        if session.cheats:
            rows.append(Row("Cheats", open="cheats", value=f"{on} on" if on else ""))
        if game.system.offered:
            rows.append(Row("Core Options", open="options"))
        rows.append(Row("Settings", open="settings"))
        if core or (spec is not None and spec.reset):
            # As the button on the console: the core stays loaded.
            reset = partial(self.resume, reset=True)
            rows.append(Row("Console Reset", act=reset, sure="reset the console"))
        rows += [
            Row("Relaunch", act=partial(self.close, True), sure="relaunch the game"),
            Row("Close Game", act=partial(self.close, False), sure="close the game"),
        ]
        picture, aspect = self.picture, session.thumbnail_aspect(game)
        # The wrapper core runs a game faster. Nothing can name its buttons in the game.
        faster = (f"{icons.SELECT}+{icons.R2} Faster", "dim")
        return Page(
            game.title,
            rows,
            turn=0,
            shoulders=False,
            leave=self.resume,
            tips=f"{icons.CONFIRM} Open   {icons.BACK} Resume",
            side=True,
            preview=_fitted(picture, aspect) if picture is not None else None,
            placeholder="Paused",
            notes=(faster,) if core and game.system.offered else (),
        )

    # --- Save states ---

    def _slots(self, *, save: bool) -> Page:
        slots = states.list_slots(self.states, self.game.name)
        times = [slot.modified or 0.0 for slot in slots]
        start = self.last_slot
        if not save and any(times):
            start = times.index(max(times))

        def row(slot: SlotInfo) -> Row:
            number = slot.slot

            def delete() -> str:
                if not slot.exists:
                    return f"Slot {number} is already empty"
                try:
                    states.delete_slot(self.states, self.game.name, number)
                except OSError:
                    self.pages.say(f"Could not delete Slot {number}", danger=True)
                    return ""
                return f"Deleted Slot {number}"

            def empty() -> str:
                return f"Slot {number} is empty"

            act = partial(self._save if save else self._load, number)
            return Row(
                f"{number} {states.format_short_time(slot.modified)}",
                key=number,
                act=act if slot.exists or save else empty,
                sure=f"load Slot {number}" if slot.exists and not save else "",
                remove=delete,
                sure_remove=f"delete Slot {number}" if slot.exists else "",
                used=slot.exists,
            )

        cursor = self.pages.stack[-1].cursor
        here = slots[cursor if cursor >= 0 else start]
        notes: tuple[tuple[str, str], ...] = ()
        shot = None
        if here.exists:
            if here.has_screenshot:
                aspect = self.session.thumbnail_aspect(self.game)
                shot = _screenshot(here.screenshot, here.modified, aspect)
            notes = ((states.format_full_time(here.modified), "text"),)
            if self.pages.asked == (here.slot, "remove"):
                notes += (("Deletes slot", "danger"),)
            elif save:
                notes += (("Overwrites slot", "accent"),)
        verb = "Save" if save else "Load"
        return Page(
            f"{verb} State",
            [row(slot) for slot in slots],
            right=self.game.title,
            start=start,
            room=len(slots),
            turn=5,
            tips=f"{icons.CONFIRM} {verb}   {icons.SELECT} Delete   {icons.BACK} Back",
            side=True,
            preview=shot,
            placeholder="No screenshot" if here.exists else "",
            notes=notes,
        )

    def _save(self, slot: int) -> str:
        self.last_slot = slot
        deadline = time.monotonic() + CAPTURE_SECONDS
        while self.picture is None and time.monotonic() < deadline and self._alive():
            time.sleep(0.01)
        picture = self.picture
        self.pages.say(f"Saving to Slot {slot}...")
        self.draw()
        if not self._write(slot):
            self.pages.say(f"Could not save Slot {slot}", danger=True)
            return ""
        if picture is not None:
            shot = states.screenshot_path(self.states, self.game.name, slot)
            try:
                states.write_png(shot, CAPTURE_W, CAPTURE_H, picture)
            except OSError:
                return f"Saved Slot {slot} (no screenshot)"
        return f"Saved to Slot {slot}"

    def _alive(self) -> bool:
        return self.running.process.poll() is None

    def _write(self, slot: int) -> bool:
        """Let the game save its state. Return whether it did."""
        target = states.state_path(self.states, self.game.name, slot)
        if isinstance(self.running, Stage):
            # It runs while it saves, for up to three seconds, and must not see the press
            # that chose the slot. What the player presses meanwhile is not for the menu.
            self.hands.let_go()
            try:
                return self.running.save_state(target)
            except OSError:
                return False
            finally:
                self.hands.forget()
        before = _written(target)
        self.running.save_state(slot)
        deadline = time.monotonic() + SAVE_SECONDS
        while _written(target) in (0, before) and time.monotonic() < deadline and self._alive():
            time.sleep(0.02)
        return _written(target) not in (0, before)

    def _load(self, slot: int) -> str | None:
        self.last_slot = slot
        if isinstance(self.running, Stage):
            source = states.state_path(self.states, self.game.name, slot)
            if not source.is_file():
                self.pages.say(f"Could not load Slot {slot}", danger=True)
                return None
            self.resume()  # It takes a state only while it runs.
            with contextlib.suppress(OSError):
                self.running.load_state(source)
        else:
            self.running.load_state(slot)
            self.resume()
        return None

    # --- Discs and cheats ---

    def _discs(self) -> Page:
        here, count = self.running.disc() or (0, 0)
        names = self.session.library.discs(self.game)
        if len(names) != count:  # Not from a playlist that tubeplay can read.
            names = [f"Disc {number + 1}" for number in range(count)]

        def put_in(disc: int) -> str | None:
            if disc == here:
                return f"Disc {disc + 1} is in the drive"
            # The tray opens and closes while the game runs, as with a console.
            self.overlay.want_disc(disc)
            self.resume()
            return None

        rows = [
            Row(
                f"Disc {disc + 1}",
                act=partial(put_in, disc),
                value="In the drive" if disc == here else "",
                shade="here",
                info=name,
            )
            for disc, name in enumerate(names)
        ]
        return Page(
            "Change Disc",
            rows,
            right=self.game.title,
            start=here,
            turn=0,
            shoulders=False,
            tips=f"{icons.CONFIRM} Put it in   {icons.BACK} Back",
            # A disc's name is often too long for its row, and differs only at its end.
            lines=slice(-2, None),
        )

    def _cheats(self) -> Page:
        session, every = self.session, self.session.cheats

        def switch(chosen: set[str]) -> bool:
            on = {at for at, cheat in enumerate(every) if cheat.code in chosen}
            failed = session.switch_cheats(self.game, on)
            if failed is None:
                self.overlay.bump_options()  # Its core reads the codes when it runs again.
            else:
                self.pages.say(failed, danger=True)
            return failed is None

        def one(code: str) -> None:
            switch(set(session.cheats_on) ^ {code})

        def all_off() -> str:
            if not session.cheats_on:
                return "No cheat is on"
            return "All cheats are off" if switch(set()) else ""

        rows = [
            Row(
                cheat.name,
                key=at,
                act=partial(one, cheat.code),
                remove=all_off,
                value="On" if cheat.code in session.cheats_on else "Off",
                shade="on" if cheat.code in session.cheats_on else "",
                info=cheat.name,
            )
            for at, cheat in enumerate(every)
        ]
        cursor = max(0, self.pages.stack[-1].cursor)
        return Page(
            "Cheats",
            rows,
            right=f"{cursor + 1}/{len(rows)}",
            keeps=True,  # The list can be long.
            tips=f"{icons.CONFIRM} On/Off  {icons.SELECT} All off  {icons.BACK} Back",
        )

    # --- Core options ---

    def _options(self) -> Page:
        game, title = self.game, self.session.core_title
        options = core_options.read_live_options(self.running.live_options, game.system.offered)
        saved, own = core_options.saved_map(game, title)

        def value_of(option: LiveOption, chosen: Mapping[str, str]) -> str:
            value = chosen.get(option.key, option.default)
            return value if value in dict(option.values) else option.default

        values = {option.key: value_of(option, saved) for option in options}

        def tell(chosen: Mapping[str, str]) -> None:
            """Let native/libretro/coreoptions.c have them in the game at once."""
            every = {option.key: value_of(option, chosen) for option in options}
            core_options.write_live_choices(self.running.live_choices, every)
            self.overlay.bump_options()

        def choose(option: LiveOption, step: int) -> None:
            every = [value for value, _ in option.values]
            chosen = {**values, option.key: _other(every, values[option.key], step)}
            core_options.save_choices(game, title, options, chosen, per_game=own)
            tell(chosen)

        def scope() -> str:
            if own:
                core_options.clear_game_choices(game, title)
                tell(core_options.saved_map(game, title)[0])
                return "Using system options"
            core_options.save_choices(game, title, options, values, per_game=True)
            return "Changes now apply to this game only"

        def reset() -> str:
            core_options.clear_game_choices(game, title)
            defaults = {option.key: option.default for option in options}
            core_options.save_choices(game, title, options, defaults, per_game=False)
            tell(defaults)
            return "Reset to defaults"

        rows = [
            Row(
                option.label,
                key=option.key,
                step=partial(choose, option) if len(option.values) > 1 else None,
                value=dict(option.values)[values[option.key]],
                info=option.info,
            )
            for option in options
        ]
        drops, keeps = "Drops this game's own choices.", "Keep separate choices for this game only."
        label = "Use System Options" if own else "Change for This Game"
        rows += [
            Row(label, key="scope", act=scope, accent=True, info=drops if own else keeps),
            Row("Reset to Defaults", act=reset, info="Also resets the system's choices."),
        ]
        right = "This game" if own else game.system.name
        return Page("Core Options", rows, right, turn=0, tips=f"{icons.BACK} Back")

    # --- tubeplay's own settings, which hold for more than this game ---

    def _settings(self) -> list[Row]:
        """Return them, or why one cannot be changed here.

        The signal position is not among them: moving it takes a new mode, and the game has
        the TV.
        """
        game, chosen, keep = self.game, settings.load(), self.app.keep
        folder = game.system.folder
        now = chosen.filters.get(folder, Filter.OFF)

        def turn_filter(step: int) -> None:
            new = _other(list(FILTER_CHOICES), now, step)
            keep(lambda kept: kept.with_filter(folder, new))

        def turn_scaler(step: int) -> None:
            keep(handheld_scaler=_other(list(SCALER_CHOICES), chosen.handheld_scaler, step))

        def turn_rumble(step: int) -> None:
            low, high = RUMBLE
            keep(rumble=min(high, max(low, chosen.rumble + step * RUMBLE_STEP)))

        def row(
            label: str, value: str, step: Callable[[int], None], info: str, why: str = ""
        ) -> Row:
            if why:
                return Row(label, value="-", info=why)
            return Row(label, step=step, value=value, info=info)

        name, effect = FILTER_CHOICES[now]
        about = f"{effect}. " if effect else ""
        unscaled = self.session.handheld_unscaled_reason(game)
        why = self._no_filter(unscaled)
        rows = [row("Filter", name, turn_filter, f"{about}All {game.system.name} games.", why)]
        if game.system.screen is not None:
            name, effect = SCALER_CHOICES[chosen.handheld_scaler]
            rows.append(row("Scaling", name, turn_scaler, f"{effect}. All handhelds.", unscaled))
        if sound := self.app.sound():
            rows += [
                row("Volume", sound[0], self.app.turn_volume, ""),
                row("Sound", sound[1], self.app.mute, "Back on at the next Start."),
            ]
        strength = f"{chosen.rumble}%" if chosen.rumble else "Off"
        return [*rows, row("Rumble", strength, turn_rumble, "Of the controller. All games.")]

    def _no_filter(self, unscaled: str) -> str:
        """Return why the game cannot have a filter, as `picture_for` decides, or nothing."""
        system = self.game.system
        if system.native_width:
            return "Not available at higher resolutions."
        if self.game.vertical:
            return "Not available for vertical games."
        if self.session.cable_filter_on():
            return CORE_FILTER_ON
        fsr = settings.load().handheld_scaler is Scaler.FSR
        if system.screen is not None and fsr and not unscaled:
            return "Not available with Edge-adaptive (FSR)."
        return ""


def _written(path: Path) -> int:
    """Return when a file was written last, or 0 while there is none."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0
