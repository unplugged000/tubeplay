# AGENTS.md

[docs/development.md](docs/development.md) has the commands, the code map, the tests and
the rules for testing on a real TV.
[README.md](README.md) and [docs/games.md](docs/games.md) are for players: keep how
tubeplay works inside out of them.

- Where a part is explained: [docs/design.md](docs/design.md). Decisions: [docs/adr](docs/adr).
- Before writing a fact into a document:
  [Where a fact goes](docs/development.md#where-a-fact-goes).
- Before changing a refresh rate, a CRT mode, the sound settings or
  `native/display/tvlease.c`, or when a game stutters: [docs/timing.md](docs/timing.md).
- Before changing how two programs talk or share a file, such as
  `native/display/tvborrow.c` or `settings.json`:
  [When programs depend on each other](docs/development.md#when-programs-depend-on-each-other).
- Notes for one machine: `AGENTS.local.md`, which git ignores. Read it when it exists.

## Mutation testing

When `./check` reports changed hotspot files (`[tool.mutmut].only_mutate` in
`pyproject.toml`), run `./check --mutate` before committing. Triage any
surviving mutants: add behavioral tests for real gaps and ignore equivalent or
wording-only mutants rather than chasing 100%.

## Real CRT testing

Test with `./check` and the simulated TV first ([docs/development.md](docs/development.md)).
Follow [Testing on a real TV](docs/development.md#testing-on-a-real-tv) for helper checks,
safe teardown (never `SIGKILL` `tvborrow`), and leaving the TV guard on.

### Run a game

For pacing/timing checks (and any run that should stay isolated from the user's
saves, settings, and caches), use `tools/pace_check.py` (`--help` lists options).

For ad-hoc checks against `Session`, run from the repository root with
`PYTHONPATH=. /usr/bin/python3 -u`:

```python
import signal
import sys
import time

from tubeplay.play.session import Session

# End through `finally`, so that the TV is switched off.
for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(number, lambda *_: sys.exit(1))

session = Session()
session.start()  # Switches the TV on.
try:
    game = session.library.find("<system folder>/<file name>")
    assert game is not None, "no such game"
    ready = session.prepare(game, print)
    assert not isinstance(ready, str), ready
    session.launch(ready, [], lambda: False, print)
    end = time.monotonic() + 10
    while time.monotonic() < end:
        session.adjust()  # Unmutes sound and advances recomp/port startup.
        time.sleep(0.05)
    print("not drawn directly:", session.slow)  # None when all is well.
finally:
    session.stop()  # Closes the game and switches the TV off.
```

- `start()` fails with "another tubeplay session is using the TV" when somebody
  is playing. Stop there and tell the user.
- The script uses the user's Library. Send only commands that leave their save
  states as they are.

### The TV browser

`/usr/bin/python3 -m tubeplay session` shows the TV browser on the CRT, and
SIGTERM ends it. It takes input from the real controllers, so ask the user to
press the buttons. `VirtualPad` (`tests/virtual_pad.py`) refuses to send while a
session has the TV: drive the browser with it on the simulated TV, as
`tools/play_check.py` does.

### Screenshots and signal

Work from the logs and the helper's status. When a picture or signal problem
needs more, ask the user first: they can look at the TV, or measure the signal
with a scaler or a capture device.
