"""Run installed PortMaster `.sh` ports on tubeplay's stage without a TV.

    python3 tools/port_check.py LIBRARY OUT [SCRIPT_STEM...]

Reuses tools/recomp_check.py's Check harness: launches each port through
portmaster.prepare() and Stage (with TUBEPLAY_LEASE_DRY=1 and sound off),
saves PNG screenshots, checks frame rate, pause/resume, and clean shutdown.
"""

import argparse
import os
import shutil
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from tools.recomp_check import Check  # noqa: E402
from tubeplay.games import portmaster  # noqa: E402
from tubeplay.play.awake import Awake  # noqa: E402
from tubeplay.play.stage import StageSpec  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("names", nargs="*", metavar="NAME")
    parser.add_argument("--seconds", type=float, default=16)
    parser.add_argument("--every", type=float, default=8)
    parser.add_argument("--capture", choices=("", "vulkan", "x11", "auto"), default="")
    options = parser.parse_args()
    out = options.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.environ["TUBEPLAY_SIMULATED"] = "1"
    library = options.library.expanduser().resolve()
    scripts = portmaster.installed_scripts(library)
    if options.names:
        wanted = set(options.names)
        scripts = [s for s in scripts if s.stem in wanted]
    if not scripts:
        print("No matching ports found in", portmaster.ports_dir(library))
        return 1
    awake = Awake()
    awake.start()
    failed = False
    for script in scripts:
        key = script.stem
        print(key, flush=True)
        try:
            ready = portmaster.prepare(script, library, out / "saves" / key)
            spec = StageSpec.from_port(script, *ready)
            if options.capture:
                env = dict(spec.environment)
                if options.capture == "x11":
                    for var in (
                        "__GLX_VENDOR_LIBRARY_NAME",
                        "MESA_LOADER_DRIVER_OVERRIDE",
                        "GALLIUM_DRIVER",
                        "LIBGL_KOPPER_DRI2",
                    ):
                        env.pop(var, None)
                spec = replace(spec, capture=options.capture, environment=env)
        except portmaster.PortError as error:
            print("BAD", key, error, flush=True)
            failed = True
            continue
        check = Check(key, spec, out, desktop=False)
        try:
            wrong = check.run(options.seconds, options.every)
            if check.stage.process.returncode not in (0, None):
                wrong.append(f"exited with {check.stage.process.returncode}")
        finally:
            check.stage.stop()
        shutil.copyfile(out / "stage/stage.log", out / f"{key}.log")
        print("BAD" if wrong else "ok ", key, "; ".join(wrong), flush=True)
        failed |= bool(wrong)
    awake.stop()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
