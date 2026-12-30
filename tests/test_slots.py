"""Commands that RetroArch takes only in the right frame: save state slots, and a reset."""

import io
import time
from pathlib import Path

import pytest

from tubeplay.play.retroarch import RetroArch


class FramedRetroArch:
    """RetroArch's side of the pipe, as runloop.c and command.c of 1.22.2 work.

    It reads all waiting commands once a frame. A slot step counts in a frame
    that read the command, and only when the frame before read none.

    A game that is reset while it is paused stays paused, whatever comes after.
    That was seen with four cores: 0 of 42 games ran again.
    """

    def __init__(self, answers: Path | None) -> None:
        self.answers = answers
        self.stdin = io.BytesIO()
        self.slot = 0
        self.saved: list[int] = []
        self.loaded: list[int] = []
        self.read = 0
        self.stepped = {"STATE_SLOT_PLUS": False, "STATE_SLOT_MINUS": False}
        self.paused = self.stuck = False
        self.resets = 0

    def poll(self) -> None:
        return None

    def frame(self) -> None:
        waiting = self.stdin.getvalue()[self.read :].decode().split()
        self.read = len(self.stdin.getvalue())
        for name, change in (("STATE_SLOT_PLUS", 1), ("STATE_SLOT_MINUS", -1)):
            if name in waiting and not self.stepped[name]:
                self.slot = max(-1, self.slot + change)
            self.stepped[name] = name in waiting
        if "RESET" in waiting:
            self.resets += 1
            self.stuck |= self.paused
        if "PAUSE_TOGGLE" in waiting and not self.stuck:
            self.paused = not self.paused
        if "SAVE_STATE" in waiting:
            self.saved.append(self.slot)
        if "LOAD_STATE" in waiting:
            self.loaded.append(self.slot)
        if self.answers is not None:
            with self.answers.open("ab") as answers:
                answers.write(b"1.22.2\n" * waiting.count("VERSION"))


def running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, answers: bool = True
) -> tuple[RetroArch, FramedRetroArch]:
    game = RetroArch.__new__(RetroArch)
    game.answers = tmp_path / "answers"
    game.answers.write_bytes(b"A core's own line\n")
    model = FramedRetroArch(game.answers if answers else None)
    game.process = model  # type: ignore[assignment]
    game.slot = 0
    game._answered, game._read, game._unfinished, game._silent = 0, 0, b"", False
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds
        model.frame()

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    return game, model


def test_steps_sent_together_count_as_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game, model = running(tmp_path, monkeypatch)
    for _ in range(5):
        game.command("STATE_SLOT_PLUS")
    game.command("SAVE_STATE")
    model.frame()
    assert model.saved == [1]  # What tubeplay did before, and why it waits now.


def test_a_state_goes_to_the_slot_asked_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game, model = running(tmp_path, monkeypatch)
    game.save_state(5)
    model.frame()
    game.save_state(9)
    model.frame()
    game.load_state(2)
    model.frame()
    game.save_state(2)
    model.frame()
    game.load_state(0)
    model.frame()
    assert (model.saved, model.loaded) == ([5, 9, 2], [2, 0])
    assert (game.slot, model.slot) == (0, 0)
    assert not game._silent


def test_a_game_that_was_reset_runs_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for folder, answers in (("a", True), ("b", False)):
        (tmp_path / folder).mkdir()
        game, model = running(tmp_path / folder, monkeypatch, answers=answers)
        model.paused = True
        game.resume(reset=True)
        model.frame()
        assert (model.resets, model.paused) == (1, False)
        game.command("PAUSE_TOGGLE")
        model.frame()
        game.resume()
        model.frame()
        assert (model.resets, model.paused) == (1, False)


def test_a_retroarch_that_does_not_answer_still_gets_spaced_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    game, model = running(tmp_path, monkeypatch, answers=False)
    game.save_state(4)
    model.frame()
    assert model.saved == [4]
    assert game._silent


def test_only_whole_answers_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    game, _model = running(tmp_path, monkeypatch)
    assert game._count_answers() == 0
    with game.answers.open("ab") as answers:
        answers.write(b"1.22.2\n1.2")
    assert game._count_answers() == 1
    with game.answers.open("ab") as answers:
        answers.write(b"2.2\nversion 3 of a core\n")
    assert game._count_answers() == 2
    game.answers.unlink()
    assert game._count_answers() == 2
