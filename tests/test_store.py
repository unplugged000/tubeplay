"""Settings, lists and rates: the file is the only copy, whoever changes it."""

import json
import multiprocessing
import operator
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tubeplay.base import paths, settings
from tubeplay.base.store import Store
from tubeplay.games.records import LISTS, MAX_RECENTS, TIMINGS, Lists


def plain(path: Path) -> Store[dict[str, Any]]:
    return Store(lambda: path, lambda data: data, lambda data: data)


def add(path: Path, number: int) -> None:
    for at in range(50):
        plain(path).change({f"{number}-{at}": at}.__or__)


def test_no_program_undoes_what_another_one_changes(tmp_path: Path) -> None:
    path = tmp_path / "facts.json"
    programs = [multiprocessing.Process(target=add, args=(path, number)) for number in range(6)]
    for program in programs:
        program.start()
    for program in programs:
        program.join()
    assert len(json.loads(path.read_text())) == 6 * 50


def test_a_change_by_another_program_is_seen_at_once(tmp_path: Path) -> None:
    ours, theirs = (plain(tmp_path / "facts.json") for _ in range(2))
    for number in range(20):
        theirs.change({"number": number}.__ror__)
        assert ours.now() == {"number": number}


def test_threads_that_ask_at_the_same_time_get_what_the_file_holds(tmp_path: Path) -> None:
    store, done, wrong = plain(tmp_path / "facts.json"), threading.Event(), []

    def ask() -> None:
        last = 0
        while not done.is_set():
            now = store.now().get("number", 0)
            wrong.extend([(last, now)] if now < last else [])
            last = now

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for thread in threads:
        thread.start()
    other = plain(tmp_path / "facts.json")
    for number in range(1, 100):
        other.change({"number": number}.__ror__)
    done.set()
    for thread in threads:
        thread.join()
    assert not wrong
    assert store.now() == {"number": 99}


def test_nothing_is_written_when_nothing_changes(tmp_path: Path) -> None:
    path = tmp_path / "facts.json"
    plain(path).change(lambda _: {"a": 1})
    before = path.stat().st_mtime_ns
    time.sleep(0.01)
    plain(path).change(lambda data: {**data, "a": 1})
    assert path.stat().st_mtime_ns == before


@pytest.mark.parametrize(
    "damage", ["", "{", "[1]", "null", "\0\0", '{"recents": 5, "favorites": {}}']
)
def test_a_damaged_file_reads_as_empty_and_can_be_changed(damage: str) -> None:
    LISTS.change(lambda now: now.played("x"))
    paths.LISTS.write_text(damage)
    assert LISTS.now() == Lists()
    LISTS.change(lambda now: now.played("a/b"))
    assert LISTS.now().recents == ("a/b",)


def test_a_value_out_of_range_is_the_same_for_everybody() -> None:
    """Whoever changed it must not go on with the one that the others never see."""
    assert settings.change(volume=900).volume == settings.load().volume == settings.VOLUME[1]


def test_lists() -> None:
    for number in range(MAX_RECENTS + 5):
        LISTS.change(operator.methodcaller("played", str(number)))
    LISTS.change(lambda now: now.played("20").with_favorite("a").with_favorite("b"))
    now = LISTS.now()
    assert (now.recents[:2], len(now.recents)) == (("20", "54"), MAX_RECENTS)
    assert now.favorites == ("a", "b")
    assert now.without("favorites", "a").favorites == ("b",)
    paths.LISTS.write_text('{"favorites": ["a"], "group_favorites": "yes"}')
    assert LISTS.now() == Lists(("a",))


def test_rates_that_no_core_can_have_told_are_ignored() -> None:
    TIMINGS.change(lambda _: {})
    paths.TIMINGS.write_text(
        '{"a": [59.9, 224], "b": [5, 224], "c": "x", "d": [59.9], "e": ["60", 240]}'
    )
    assert {key: (one.refresh, one.lines) for key, one in TIMINGS.now().items()} == {
        "a": (59.9, 224)
    }
