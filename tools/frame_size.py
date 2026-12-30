"""Print the frame size a core delivers, as the scaling shader sees it.

    python3 tools/simtv.py -- python3 tools/frame_size.py SYSTEM GAME [OPTION=VALUE...]

It runs the game with a shader that paints the size as two colours. A core
option can be given, for example mupen64plus-parallel-rdp-upscaling=8x.
"""

import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tools.shader_check import AREA, MODE, picture_from  # noqa: E402
from tubeplay.base import paths  # noqa: E402
from tubeplay.crt.picture import Picture  # noqa: E402
from tubeplay.games.cores import Cores  # noqa: E402
from tubeplay.games.systems import BY_FOLDER  # noqa: E402
from tubeplay.play.retroarch import Launch, RetroArch  # noqa: E402


def main() -> None:
    system, content = BY_FOLDER[sys.argv[1]], Path(sys.argv[2]).resolve()
    source = (paths.DATA_FILES / "crt.slang").read_text()
    paint = """void main()
{
   float size = vTexCoord.x < 0.5 ? params.SourceSize.x : params.SourceSize.y;
   FragColor = vec4(floor(size / 256.0) / 255.0, mod(size, 256.0) / 255.0, 0.0, 1.0);
}
"""
    changed = re.sub(r"void main\(\)\n\{\n   FragColor = .*\Z", paint, source, flags=re.DOTALL)
    if changed == source:
        raise SystemExit("the shader has changed; update this tool")
    with tempfile.TemporaryDirectory(prefix="frame-size-") as name:
        folder = Path(name)
        (folder / "crt.slang").write_text(changed)
        paths.DATA_FILES = folder
        (folder / "screenshots").mkdir()
        launch = Launch(
            core=Cores().path(system.core),
            content=content,
            mode=MODE,
            area=AREA,
            picture=Picture(),
            monitor=1,
            saves=folder / "saves",
            states=folder / "states",
            bios=folder,
            options=system.options | dict(pair.split("=", 1) for pair in sys.argv[3:]),
            extra={"video_gpu_screenshot": "true"},
        )
        game = RetroArch(launch, folder)
        try:
            time.sleep(3)
            image = picture_from(game, content.name)
        finally:
            game.stop(3)
        if image is None:
            raise SystemExit(1)
        row, step = image.get_pixels(), image.get_n_channels()
        width, height = (row[x * step] * 256 + row[x * step + 1] for x in (100, 2000))
        print(f"{content.name}: {width}x{height}", flush=True)


if __name__ == "__main__":
    main()
