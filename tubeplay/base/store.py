"""Files that are the only copy of what they hold.

The PC app and a session both change the settings. So nobody keeps a copy: `now` asks the
file, and `change` changes it while no other program can.
"""

import contextlib
import fcntl
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tubeplay.base import paths


class Store[T]:
    """A JSON file, and how to read and write what is in it. Damage reads as an empty file."""

    def __init__(
        self,
        path: Callable[[], Path],
        parse: Callable[[dict[str, Any]], T],
        pack: Callable[[T], Any],
    ) -> None:
        self.path, self.parse, self.pack = path, parse, pack
        # How the file looked when somebody last asked, and what it held. In one piece, as
        # threads ask too.
        self._seen: tuple[object, T] | None = None

    def now(self) -> T:
        """Return what the file holds now. Asking again costs a few microseconds."""
        path = self.path()
        try:
            found = path.stat()
        except OSError:
            return self.parse({})
        look = path, found.st_ino, found.st_size, found.st_mtime_ns
        seen = self._seen
        if seen is None or seen[0] != look:
            data = None
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(path.read_text())
            self._seen = seen = look, self.parse(data if isinstance(data, dict) else {})
        return seen[1]

    def change(self, update: Callable[[T], T]) -> T:
        """Replace what the file holds by `update` of it. Return that. Raises OSError."""
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # A file of its own, as a change replaces the other one.
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # Until it is closed.
            before = self.now()
            after = update(before)
            if after != before:
                paths.write_atomic(path, json.dumps(self.pack(after), indent=2) + "\n")
                self._seen = None
            return self.now()
