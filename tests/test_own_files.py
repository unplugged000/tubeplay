"""Nothing that uses the tests can change the player's own files: see __init__.py."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tubeplay.base import paths

# What a script does that uses the stand-ins without pytest.
SCRIPTS = {
    "the menu": "from tests.player import MenuPlayer; MenuPlayer(Path(sys.argv[1]) / 'library')",
    "settings": "import tests; from tubeplay.base import settings; "
    "settings.change(lambda now: replace(now, volume=1))",
    "a file": "import tests; from tubeplay.base import paths; paths.SETTINGS.write_text('{}')",
    "a removal": "import tests; from tubeplay.base import paths; paths.SETTINGS.unlink()",
    "a new name": "import tests; from tubeplay.base import paths; "
    "paths.SETTINGS.rename(Path(sys.argv[1]) / 'elsewhere')",
}


@pytest.mark.parametrize("script", SCRIPTS)
def test_a_script_cannot_change_the_players_files(tmp_path: Path, script: str) -> None:
    own = tmp_path / "home/.config/tubeplay"
    own.mkdir(parents=True)
    (own / "settings.json").write_text(json.dumps({"volume": 70}))
    environment = {name: value for name, value in os.environ.items() if "XDG_" not in name}
    start = "import sys; from dataclasses import replace; from pathlib import Path; "
    done = subprocess.run(
        [sys.executable, "-c", start + SCRIPTS[script], str(tmp_path)],
        cwd=paths.PROJECT,
        env=environment | {"HOME": str(tmp_path / "home")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert "a test tried to change the player's own" in done.stderr
    assert [path.name for path in own.iterdir()] == ["settings.json"]
    assert json.loads((own / "settings.json").read_text()) == {"volume": 70}
