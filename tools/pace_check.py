"""Measure frame rate, frame pacing and core work time on real games and recomps.

Runs games through tubeplay's real Session on the real CRT TV (or with --dry on a
software clock), with copies of the player's settings and BIOS folder and an empty
saves folder, so nothing in the player's Library or settings is modified.
Run `make` first. docs/timing.md has the rules for a measurement.

    PYTHONPATH=. /usr/bin/python3 -u tools/pace_check.py [OPTIONS] GAME_KEY...

Examples:
    tools/pace_check.py "nintendo_n64/Game (USA).zip"
    tools/pace_check.py --state 1 --two-pass "sega_dc/Game (USA).chd"
    tools/pace_check.py --first-launch "nintendo_nes/Game (Europe).zip"
    tools/pace_check.py recomps/super-mario-64

In the report:
    late        frames that came more than 1.5 refreshes after the one before. The cause:
                budget: it took longer than a refresh. margin: tvlease.c held it back too
                long. clock: it left in time, and the driver showed it a refresh later
    dupe        frames without a new picture: every second one in a 30 Hz game
    core_time   the time inside the core. For a recomp, its own sleep counts too
    lease_work  the whole frame, from the end of the hold to the finished picture
    audio_wait  RetroArch's wait for the sound. Above 1 ms it costs frames
    tv_clock    lead: how much earlier a picture must be ready. extra: time added after
                late frames. faults: frames that left in time and came late in close
                succession. moved: how often the refresh was found in a new place
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any

ROOT = Path(__file__).parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# BIOS subdirectories where cores write caches or NVRAM. Copied into the temp
# Library instead of symlinked so runs never touch the player's BIOS folder.
_WRITABLE_BIOS_DIRS = ("dc", "swanstation", "Mupen64plus")
_SHADER_CACHE_FILES = (
    "dc/vulkan_pipeline.cache",
    "swanstation/shaders.bin",
    "swanstation/vulkan_pipelines.bin",
)


@dataclass(frozen=True)
class PaceMode:
    width: int
    lines: int
    refresh: float
    h_freq_hz: float
    clock_khz: int
    h_total: int
    v_total: int
    dry: bool


@dataclass(frozen=True)
class PaceFrame:
    seq: int
    hold_ns: int
    work_ns: int
    gpu_wait_ns: int
    sent_ns: int
    raw_flip_ns: int
    shown_ns: int
    period_ns: int
    steady: bool
    in_time: bool
    misjudged: bool
    lead_ns: int
    extra_ns: int
    faults: int
    moved: int


@dataclass(frozen=True)
class CoreAvInfo:
    tag: str
    width: int
    height: int
    max_width: int
    max_height: int
    fps: float
    sample_rate: float


@dataclass(frozen=True)
class CoreFrame:
    seq: int
    began_ns: int
    core_ns: int
    away_video_ns: int
    away_audio_ns: int
    video_kind: int  # 0: none, 1: dupe (NULL), 2: HW buffer, 3: pixel buffer
    width: int
    height: int
    audio_frames: int


@dataclass(frozen=True)
class StageFrame:
    seq: int
    kind: int  # 1: Vulkan STAGE_FRAME, 2: X11 capture, 3: menu/again
    arrived_ns: int
    game_ns: int
    stage_draw_ns: int
    frame_hash: str


@dataclass(frozen=True)
class Percentiles:
    p50: float
    p95: float
    p99: float
    worst: float


@dataclass(frozen=True)
class PaceReport:
    game_key: str
    label: str
    where: str
    rate_source: str
    requested_hz: float
    core_fps_boot: float | None
    core_fps: float | None
    tv_mode_hz: float
    tv_hfreq_khz: float
    measured_tv_fps: float
    measured_core_fps: float | None
    tv_frames: int
    late_frames: int
    late_pct: float
    repeated_refreshes: int
    late_over_budget: int
    late_margin_miss: int
    late_clock_fault: int
    core_dupe_frames: int
    core_skipped_frames: int
    x11_repeated_frames: int
    dropped_frames: int
    core_ms: Percentiles | None
    work_ms: Percentiles
    gpu_wait_ms: Percentiles
    audio_wait_ms: Percentiles | None
    stage_draw_ms: Percentiles | None
    steady_clock: bool
    lead_ms: float
    faults: int
    extra_ms: float
    moved: int
    all_late_frames: int
    all_max_core_ms: float | None
    all_max_work_ms: float
    recorded_timing: list[float | int] | None
    worst_frames: list[dict[str, Any]] = field(default_factory=list)


def percentile(values: Sequence[float], pct: float) -> float:
    """Return the `pct` (0..100) percentile of `values`, or 0.0 when empty."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * pct / 100.0)))
    return ordered[index]


def percentiles(values: Sequence[float]) -> Percentiles:
    if not values:
        return Percentiles(0.0, 0.0, 0.0, 0.0)
    return Percentiles(
        p50=statistics.median(values),
        p95=percentile(values, 95.0),
        p99=percentile(values, 99.0),
        worst=max(values),
    )


def parse_pace_log(path: Path) -> tuple[PaceMode | None, list[PaceFrame]]:
    """Parse `TUBEPLAY_PACE_LOG` written by `native/display/tvlease.c`."""
    if not path.is_file():
        return None, []
    mode: PaceMode | None = None
    frames: list[PaceFrame] = []
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("# mode "):
            parts = line.split()
            if len(parts) >= 9:
                w_str, h_str = parts[2].split("x")
                mode = PaceMode(
                    width=int(w_str),
                    lines=int(h_str),
                    refresh=float(parts[3]),
                    h_freq_hz=float(parts[4]),
                    clock_khz=int(parts[5]),
                    h_total=int(parts[6]),
                    v_total=int(parts[7]),
                    dry=parts[8] == "1",
                )
            continue
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 15:
            continue
        frames.append(
            PaceFrame(
                seq=int(parts[0]),
                hold_ns=int(parts[1]),
                work_ns=int(parts[2]),
                gpu_wait_ns=int(parts[3]),
                sent_ns=int(parts[4]),
                raw_flip_ns=int(parts[5]),
                shown_ns=int(parts[6]),
                period_ns=int(parts[7]),
                steady=parts[8] == "1",
                in_time=parts[9] == "1",
                misjudged=parts[10] == "1",
                lead_ns=int(parts[11]),
                extra_ns=int(parts[12]),
                faults=int(parts[13]),
                moved=int(parts[14]),
            )
        )
    return mode, frames


def parse_core_log(path: Path) -> tuple[list[CoreAvInfo], list[CoreFrame]]:
    """Parse `TUBEPLAY_CORE_LOG` written by `native/libretro/coreoptions.c`."""
    if not path.is_file():
        return [], []
    infos: list[CoreAvInfo] = []
    frames: list[CoreFrame] = []
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("# av_info ") or line.startswith("# set_av_info "):
            parts = line.split()
            if len(parts) >= 9:
                bw, bh = parts[2].split("x")
                mw, mh = parts[4].split("x")
                infos.append(
                    CoreAvInfo(
                        tag=parts[1],
                        width=int(bw),
                        height=int(bh),
                        max_width=int(mw),
                        max_height=int(mh),
                        fps=float(parts[6]),
                        sample_rate=float(parts[8]),
                    )
                )
            continue
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 9:
            continue
        frames.append(
            CoreFrame(
                seq=int(parts[0]),
                began_ns=int(parts[1]),
                core_ns=int(parts[2]),
                away_video_ns=int(parts[3]),
                away_audio_ns=int(parts[4]),
                video_kind=int(parts[5]),
                width=int(parts[6]),
                height=int(parts[7]),
                audio_frames=int(parts[8]),
            )
        )
    return infos, frames


def parse_stage_log(path: Path) -> list[StageFrame]:
    """Parse `TUBEPLAY_STAGE_LOG` written by `native/stage/tvstage.c`."""
    if not path.is_file():
        return []
    frames: list[StageFrame] = []
    for line in path.read_text(errors="replace").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 6:
            continue
        frames.append(
            StageFrame(
                seq=int(parts[0]),
                kind=int(parts[1]),
                arrived_ns=int(parts[2]),
                game_ns=int(parts[3]),
                stage_draw_ns=int(parts[4]),
                frame_hash=parts[5],
            )
        )
    return frames


def _window_slice[T](items: Sequence[T], timestamps: Sequence[int], settle_s: float) -> list[T]:
    """Drop frames inside the initial `settle_s` seconds (always keeping at least 1 if present)."""
    if not items:
        return []
    cutoff = timestamps[0] + int(settle_s * 1e9)
    kept = [item for item, ts in zip(items, timestamps, strict=True) if ts >= cutoff]
    return kept if len(kept) >= 2 else list(items)


def summarize_run(
    *,
    game_key: str,
    label: str,
    where: str,
    rate_source: str,
    requested_hz: float,
    mode: PaceMode | None,
    pace_frames: Sequence[PaceFrame],
    av_infos: Sequence[CoreAvInfo],
    core_frames: Sequence[CoreFrame],
    stage_frames: Sequence[StageFrame],
    settle_s: float,
    recorded_timing: list[float | int] | None = None,
) -> PaceReport:
    """Compute a full pacing report from the captured native logs."""
    tv_mode_hz = mode.refresh if mode else 0.0
    tv_hfreq_khz = (mode.h_freq_hz / 1000.0) if mode else 0.0

    # Full-run metrics (skip only the first 10 frames of video-driver bring-up).
    post_boot_pace = list(pace_frames[10:]) if len(pace_frames) > 10 else list(pace_frames)
    all_late = 0
    for prev, cur in pairwise(post_boot_pace):
        if cur.period_ns > 0 and (cur.shown_ns - prev.shown_ns) > 1.5 * cur.period_ns:
            all_late += 1
    all_max_work = max((f.work_ns / 1e6 for f in post_boot_pace), default=0.0)

    post_boot_core = list(core_frames[10:]) if len(core_frames) > 10 else list(core_frames)
    post_boot_stage = list(stage_frames[10:]) if len(stage_frames) > 10 else list(stage_frames)
    all_max_core: float | None = None
    if post_boot_core:
        all_max_core = max(f.core_ns / 1e6 for f in post_boot_core)
    elif post_boot_stage:
        vk_stage = [f for f in post_boot_stage if f.kind == 1 and f.game_ns > 0]
        if vk_stage:
            all_max_core = max(f.game_ns / 1e6 for f in vk_stage)

    # Steady-state window (after settle_s). Align core/stage to the same monotonic
    # window as steady_pace when available so frame counts are directly comparable.
    steady_pace = _window_slice(pace_frames, [f.shown_ns for f in pace_frames], settle_s)
    if len(steady_pace) >= 2:
        win_start = steady_pace[0].sent_ns or (steady_pace[0].shown_ns - steady_pace[0].period_ns)
        win_end = steady_pace[-1].sent_ns or steady_pace[-1].shown_ns
        steady_core = [f for f in core_frames if win_start <= f.began_ns <= win_end]
        steady_stage = [f for f in stage_frames if win_start <= f.arrived_ns <= win_end]
    else:
        steady_core = _window_slice(core_frames, [f.began_ns for f in core_frames], settle_s)
        steady_stage = _window_slice(stage_frames, [f.arrived_ns for f in stage_frames], settle_s)

    late_frames = 0
    repeated_refreshes = 0
    late_over_budget = 0
    late_margin_miss = 0
    late_clock_fault = 0
    worst_candidates: list[tuple[tuple[int, float, float], dict[str, Any]]] = []

    for prev, cur in pairwise(steady_pace):
        gap_ns = cur.shown_ns - prev.shown_ns
        raw_gap_ns = cur.raw_flip_ns - prev.raw_flip_ns
        period = cur.period_ns or 1
        is_late = int(gap_ns > 1.5 * period)
        if is_late:
            late_frames += 1
            repeated_refreshes += max(1, round(gap_ns / period) - 1)
            if cur.misjudged:
                late_clock_fault += 1
            elif cur.work_ns > period:
                late_over_budget += 1
            else:
                late_margin_miss += 1
        worst_candidates.append(
            (
                (is_late, gap_ns / 1e6 if is_late else 0.0, cur.work_ns / 1e6),
                {
                    "seq": cur.seq,
                    "shown_gap_ms": round(gap_ns / 1e6, 2),
                    "raw_gap_ms": round(raw_gap_ns / 1e6, 2),
                    "work_ms": round(cur.work_ns / 1e6, 2),
                    "gpu_wait_ms": round(cur.gpu_wait_ns / 1e6, 2),
                    "hold_ms": round(cur.hold_ns / 1e6, 2),
                    "misjudged": cur.misjudged,
                    "faults": cur.faults,
                },
            )
        )

    tv_gaps = max(0, len(steady_pace) - 1)
    late_pct = (100.0 * late_frames / tv_gaps) if tv_gaps else 0.0
    if len(steady_pace) >= 2 and steady_pace[-1].shown_ns > steady_pace[0].shown_ns:
        elapsed_tv_s = (steady_pace[-1].shown_ns - steady_pace[0].shown_ns) / 1e9
        measured_tv_fps = (len(steady_pace) - 1) / elapsed_tv_s
    else:
        measured_tv_fps = 0.0

    measured_core_fps: float | None = None
    core_ms_stats: Percentiles | None = None
    audio_wait_stats: Percentiles | None = None
    stage_draw_stats: Percentiles | None = None
    core_dupe_frames = 0
    core_skipped_frames = 0
    x11_repeated_frames = 0
    dropped_frames = 0

    if steady_core:
        if len(steady_core) >= 2 and steady_core[-1].began_ns > steady_core[0].began_ns:
            elapsed_core_s = (steady_core[-1].began_ns - steady_core[0].began_ns) / 1e9
            measured_core_fps = (len(steady_core) - 1) / elapsed_core_s
        core_ms_stats = percentiles([f.core_ns / 1e6 for f in steady_core])
        audio_wait_stats = percentiles([f.away_audio_ns / 1e6 for f in steady_core])
        core_dupe_frames = sum(1 for f in steady_core if f.video_kind == 1)
        core_skipped_frames = sum(1 for f in steady_core if f.video_kind == 0)
        # Frames the core produced beyond what reached the TV display.
        if steady_pace:
            dropped_frames = core_skipped_frames + max(
                0, len(steady_core) - core_dupe_frames - len(steady_pace) - 2
            )
    elif steady_stage:
        vk_frames = [f for f in steady_stage if f.kind == 1]
        x11_frames = [f for f in steady_stage if f.kind == 2]
        again_frames = [f for f in steady_stage if f.kind == 3]
        stage_draw_stats = percentiles([f.stage_draw_ns / 1e6 for f in steady_stage])
        if vk_frames:
            if len(vk_frames) >= 2 and vk_frames[-1].arrived_ns > vk_frames[0].arrived_ns:
                elapsed_s = (vk_frames[-1].arrived_ns - vk_frames[0].arrived_ns) / 1e9
                measured_core_fps = (len(vk_frames) - 1) / elapsed_s
            core_ms_stats = percentiles([f.game_ns / 1e6 for f in vk_frames if f.game_ns > 0])
            dropped_frames = len(again_frames)
        elif x11_frames:
            if len(x11_frames) >= 2 and x11_frames[-1].arrived_ns > x11_frames[0].arrived_ns:
                elapsed_s = (x11_frames[-1].arrived_ns - x11_frames[0].arrived_ns) / 1e9
                measured_core_fps = (len(x11_frames) - 1) / elapsed_s
            for prev_s, cur_s in pairwise(x11_frames):
                if cur_s.frame_hash == prev_s.frame_hash:
                    x11_repeated_frames += 1

    last_pace = steady_pace[-1] if steady_pace else (pace_frames[-1] if pace_frames else None)
    worst_candidates.sort(key=lambda item: item[0], reverse=True)
    return PaceReport(
        game_key=game_key,
        label=label,
        where=where,
        rate_source=rate_source,
        requested_hz=requested_hz,
        core_fps_boot=av_infos[0].fps if av_infos else None,
        core_fps=av_infos[-1].fps if av_infos else None,
        tv_mode_hz=tv_mode_hz,
        tv_hfreq_khz=tv_hfreq_khz,
        measured_tv_fps=measured_tv_fps,
        measured_core_fps=measured_core_fps,
        tv_frames=len(steady_pace),
        late_frames=late_frames,
        late_pct=late_pct,
        repeated_refreshes=repeated_refreshes,
        late_over_budget=late_over_budget,
        late_margin_miss=late_margin_miss,
        late_clock_fault=late_clock_fault,
        core_dupe_frames=core_dupe_frames,
        core_skipped_frames=core_skipped_frames,
        x11_repeated_frames=x11_repeated_frames,
        dropped_frames=dropped_frames,
        core_ms=core_ms_stats,
        work_ms=percentiles([f.work_ns / 1e6 for f in steady_pace]),
        gpu_wait_ms=percentiles([f.gpu_wait_ns / 1e6 for f in steady_pace]),
        audio_wait_ms=audio_wait_stats,
        stage_draw_ms=stage_draw_stats,
        steady_clock=last_pace.steady if last_pace else False,
        lead_ms=(last_pace.lead_ns / 1e6) if last_pace else 0.0,
        faults=last_pace.faults if last_pace else 0,
        extra_ms=(last_pace.extra_ns / 1e6) if last_pace else 0.0,
        moved=last_pace.moved if last_pace else 0,
        all_late_frames=all_late,
        all_max_core_ms=all_max_core,
        all_max_work_ms=all_max_work,
        recorded_timing=recorded_timing,
        worst_frames=[entry for _, entry in worst_candidates[:5]],
    )


def _copy_bios(real_bios: Path, temp_bios: Path, *, cold_cache: bool) -> None:
    """Symlink read-only BIOS files and isolate writable cache/NVRAM folders."""
    temp_bios.mkdir(parents=True, exist_ok=True)
    if not real_bios.is_dir():
        return
    for entry in real_bios.iterdir():
        dest = temp_bios / entry.name
        if entry.name in _WRITABLE_BIOS_DIRS and entry.is_dir():
            shutil.copytree(entry, dest, symlinks=True)
        else:
            dest.symlink_to(entry)
    if cold_cache:
        for rel in _SHADER_CACHE_FILES:
            (temp_bios / rel).unlink(missing_ok=True)
        mupen = temp_bios / "Mupen64plus"
        if mupen.is_dir():
            for cache_file in mupen.rglob("*"):
                if cache_file.is_file() and "cache" in cache_file.name.lower():
                    cache_file.unlink(missing_ok=True)


def _setup_isolated_env(
    work: Path,
    source_home: Path,
    *,
    cold_cache: bool,
    first_launch_keys: set[str],
    use_defaults: bool,
    direct: bool,
    real_refresh: bool,
    audio_mode: str | None,
    state_slot: int | None,
    game_keys: Sequence[str],
    extra_cores: Path | None = None,
) -> tuple[Path, Path]:
    """Create an isolated config/data/state/cache/Library tree under `work`."""
    src_cfg = source_home / ".config" / "tubeplay"
    src_data = source_home / ".local" / "share" / "tubeplay"
    cfg_root = work / "config"
    data_root = work / "data"
    state_root = work / "state"
    cache_root = work / "cache"
    lib_root = work / "library"
    for folder in (
        cfg_root / "tubeplay",
        data_root / "tubeplay",
        state_root / "tubeplay",
        cache_root / "nvidia",
        cache_root / "mesa",
        lib_root / "saves",
    ):
        folder.mkdir(parents=True, exist_ok=True)

    # Point XDG_* at the isolated tree before any `tubeplay.*` module imports `paths.py`.
    os.environ["XDG_CONFIG_HOME"] = str(cfg_root)
    os.environ["XDG_DATA_HOME"] = str(data_root)
    os.environ["XDG_STATE_HOME"] = str(state_root)
    if cold_cache:
        os.environ["XDG_CACHE_HOME"] = str(cache_root)
        os.environ["__GL_SHADER_DISK_CACHE_PATH"] = str(cache_root / "nvidia")
        os.environ["MESA_SHADER_CACHE_DIR"] = str(cache_root / "mesa")

    # Settings: copy from player, redirect library to our isolated wrapper.
    raw_settings: dict[str, Any] = {}
    if (src_cfg / "settings.json").is_file():
        raw_settings = json.loads((src_cfg / "settings.json").read_text())
    real_library = Path(str(raw_settings.get("library") or (source_home / "tubeplay"))).expanduser()
    raw_settings["library"] = str(lib_root)
    raw_settings["direct"] = direct
    raw_settings["real_refresh"] = real_refresh
    if audio_mode is not None:
        raw_settings["audio"] = audio_mode
    (cfg_root / "tubeplay" / "settings.json").write_text(json.dumps(raw_settings, indent=2) + "\n")
    if (src_cfg / "controllers.json").is_file():
        shutil.copy2(src_cfg / "controllers.json", cfg_root / "tubeplay" / "controllers.json")

    # Library wrapper: roms symlinked read-only, bios isolated, saves fresh in temp.
    if (real_library / "roms").exists():
        (lib_root / "roms").symlink_to(real_library / "roms")
    _copy_bios(real_library / "bios", lib_root / "bios", cold_cache=cold_cache)

    # Optional copy of a specific save state so we can measure real mid-game scenes.
    if state_slot is not None:
        suffix = ".state" if state_slot == 0 else f".state{state_slot}"
        for key in game_keys:
            sys_folder, _, rel = key.partition("/")
            if sys_folder in ("recomps", "ports"):
                continue
            stem = Path(rel).stem
            src_states = real_library / "saves" / sys_folder / "tubeplay"
            src_state = src_states / f"{stem}{suffix}"
            if src_state.is_file():
                dst_states = lib_root / "saves" / sys_folder / "tubeplay"
                dst_states.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_state, dst_states / src_state.name)

    # Data: symlink read-only cheats; isolate cores dir so missing cores can be
    # downloaded without touching the player's folder; copy timings & core-options.
    if (src_data / "cheats").exists():
        (data_root / "tubeplay" / "cheats").symlink_to(src_data / "cheats")
    dst_cores = data_root / "tubeplay" / "cores"
    dst_cores.mkdir(parents=True, exist_ok=True)
    checksums: dict[str, str] = {}
    for src_cores in (src_data / "cores", extra_cores):
        if src_cores is None or not src_cores.is_dir():
            continue
        for entry in src_cores.iterdir():
            if entry.name == "checksums.json":
                checksums.update(json.loads(entry.read_text()))
            elif not (dst_cores / entry.name).exists():
                (dst_cores / entry.name).symlink_to(entry)
    if checksums:
        (dst_cores / "checksums.json").write_text(json.dumps(checksums, indent=2) + "\n")
    if (src_data / "timings.json").is_file():
        timings_data = json.loads((src_data / "timings.json").read_text())
        for key in first_launch_keys:
            timings_data.pop(key, None)
        (data_root / "tubeplay" / "timings.json").write_text(
            json.dumps(timings_data, indent=2) + "\n"
        )
    if not use_defaults and (src_data / "core-options").is_dir():
        shutil.copytree(src_data / "core-options", data_root / "tubeplay" / "core-options")

    # Recomps: share read-only downloaded programs, isolate per-game data/caches/saves.
    # Recomps with `writes` mutate inside their program folder, so copy those instead.
    from tubeplay.games import recomps

    writable_programs = {r.family or r.key for r in recomps.RECOMPS if r.writes}
    src_recomps = src_data / "recomps"
    dst_recomps = data_root / "tubeplay" / "recomps"
    if src_recomps.is_dir():
        dst_recomps.mkdir(parents=True, exist_ok=True)
        for entry in src_recomps.iterdir():
            if not entry.is_dir():
                continue
            target = dst_recomps / entry.name
            target.mkdir(parents=True, exist_ok=True)
            if (entry / "program").exists():
                if entry.name in writable_programs:
                    shutil.copytree(entry / "program", target / "program", symlinks=True)
                else:
                    (target / "program").symlink_to(entry / "program")
            # Copy non-save game data when warming, or precompiled AOT artifacts for TWINE.
            src_game_data = entry / "data"
            if src_game_data.is_dir():
                if not cold_cache:
                    _copy_recomp_data(src_game_data, target / "data")
                elif (src_game_data / "cache" / "local-aot").is_dir():
                    shutil.copytree(
                        src_game_data / "cache" / "local-aot",
                        target / "data" / "cache" / "local-aot",
                    )

    return lib_root, state_root


def _copy_recomp_data(src: Path, dst: Path) -> None:
    """Copy a recomp's data folder, skipping symlinks that point into the player's saves."""
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if item.is_symlink():
            continue
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target, symlinks=True)
        else:
            shutil.copy2(item, target)


def _apply_option_overrides(
    shared: Path, game_key: str, core_title: str, overrides: Sequence[str]
) -> None:
    """Write `--option KEY=VAL` overrides into the isolated system/game core-options file.

    `shared` is the file for all games of the system in the emulator that runs them.
    """
    if not overrides:
        return
    sys_folder, _, rel = game_key.partition("/")
    if sys_folder in ("recomps", "ports"):
        return
    parsed: dict[str, str] = {}
    for spec in overrides:
        key, sep, value = spec.partition("=")
        if not sep:
            raise SystemExit(f"invalid --option {spec!r}; expected KEY=VALUE")
        parsed[key.strip()] = value.strip()
    # Apply to both system .cfg and per-game .opt if one exists so overrides always win.
    targets = [shared]
    if core_title:
        per_game = shared.parent / core_title / f"{Path(rel).stem}.opt"
        if per_game.is_file():
            targets.append(per_game)
    for path in targets:
        existing: dict[str, str] = {}
        if path.is_file():
            for line in path.read_text(errors="replace").splitlines():
                if " = " in line:
                    k, _, v = line.partition(" = ")
                    existing[k.strip()] = v.strip().strip('"')
        existing.update(parsed)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(f'{k} = "{v}"\n' for k, v in sorted(existing.items())))


def _check_real_tv_lock(source_home: Path) -> int:
    """Lock the player's real tv.lock so we never touch the TV while they are playing."""
    lock_path = source_home / ".local" / "state" / "tubeplay" / "tv.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise SystemExit("another tubeplay session is using the TV") from None
    return fd


def _check_helper_off() -> str:
    """Check `tubeplay-helper status` after stopping a real-TV session."""
    result = subprocess.run(
        ["sudo", "-n", "/usr/local/libexec/tubeplay-helper", "status"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return result.stdout.strip() or result.stderr.strip()


def _rate_source_for(
    game: Any, recorded: Any, choices: dict[str, str], arcade_db: dict[str, Any]
) -> tuple[str, float]:
    from tubeplay.games import core_options
    from tubeplay.games.library import game_timing, is_european
    from tubeplay.games.systems import PORTS, RECOMPS

    gt = game_timing(game, recorded)
    stated = core_options.stated_rate(game.system, choices)
    if stated is not None:
        return "core_option", stated
    if game.system is RECOMPS:
        return "recomp", gt.refresh
    if game.system is PORTS:
        return "port", gt.refresh
    if recorded is not None:
        known = arcade_db.get(game.path.stem.lower()) if game.system.arcade else None
        default = known.timing if known is not None else game.system.timing
        if abs(recorded.refresh - default.refresh) < 0.02:
            return ("arcade_db" if known is not None else "default"), gt.refresh
        if game.system.pal_rate is not None and abs(recorded.refresh - game.system.pal_rate) < 0.02:
            return "pal_rate", gt.refresh
        return "recorded", gt.refresh
    if game.system.arcade and game.path.stem.lower() in arcade_db:
        return "arcade_db", gt.refresh
    if game.system.pal_rate and is_european(game.name):
        return "pal_rate", gt.refresh
    return "default", gt.refresh


def _print_report(report: PaceReport) -> None:
    core_fps_s = f"{report.core_fps:.6f}" if report.core_fps is not None else "n/a"
    boot_note = (
        f" (boot {report.core_fps_boot:.4f})"
        if report.core_fps_boot is not None
        and report.core_fps is not None
        and abs(report.core_fps_boot - report.core_fps) > 0.001
        else ""
    )
    core_ms_s = (
        f"p50={report.core_ms.p50:.2f} p95={report.core_ms.p95:.2f} "
        f"p99={report.core_ms.p99:.2f} max={report.core_ms.worst:.2f} ms"
        if report.core_ms
        else "n/a"
    )
    print(f"\n=== {report.game_key} [{report.label}] ({report.where}) ===", flush=True)
    print(
        f"  rate: source={report.rate_source} req={report.requested_hz:.4f} Hz  "
        f"core={core_fps_s}{boot_note} Hz  tv_mode={report.tv_mode_hz:.6f} Hz "
        f"({report.tv_hfreq_khz:.3f} kHz)",
        flush=True,
    )
    print(
        f"  measured: tv={report.measured_tv_fps:.3f} fps ({report.tv_frames} frames)  "
        + (
            f"core={report.measured_core_fps:.3f} fps  "
            if report.measured_core_fps is not None
            else ""
        )
        + f"late={report.late_frames} ({report.late_pct:.2f}%, +{report.repeated_refreshes} rep) "
        f"[budget={report.late_over_budget} margin={report.late_margin_miss} "
        f"clock={report.late_clock_fault}]  "
        f"dupe={report.core_dupe_frames} skip={report.core_skipped_frames} "
        f"x11_rep={report.x11_repeated_frames} drop={report.dropped_frames}",
        flush=True,
    )
    print(f"  core_time: {core_ms_s}", flush=True)
    print(
        f"  lease_work: p50={report.work_ms.p50:.2f} p95={report.work_ms.p95:.2f} "
        f"p99={report.work_ms.p99:.2f} max={report.work_ms.worst:.2f} ms  "
        f"gpu_wait p95={report.gpu_wait_ms.p95:.2f} max={report.gpu_wait_ms.worst:.2f} ms",
        flush=True,
    )
    if report.audio_wait_ms is not None:
        print(
            f"  audio_wait: p50={report.audio_wait_ms.p50:.2f} "
            f"p95={report.audio_wait_ms.p95:.2f} max={report.audio_wait_ms.worst:.2f} ms",
            flush=True,
        )
    if report.stage_draw_ms is not None:
        print(
            f"  stage_draw: p50={report.stage_draw_ms.p50:.2f} "
            f"p95={report.stage_draw_ms.p95:.2f} max={report.stage_draw_ms.worst:.2f} ms",
            flush=True,
        )
    print(
        f"  tv_clock: steady={report.steady_clock} lead={report.lead_ms:.1f}ms "
        f"extra={report.extra_ms:.2f}ms faults={report.faults} moved={report.moved}  "
        f"full_run(late={report.all_late_frames}, "
        f"max_core={report.all_max_core_ms or 0:.2f}ms, max_work={report.all_max_work_ms:.2f}ms)",
        flush=True,
    )
    if report.worst_frames:
        top = ", ".join(
            f"#{w['seq']}(gap={w['shown_gap_ms']}ms work={w['work_ms']}ms"
            + (" MISJ" if w["misjudged"] else "")
            + ")"
            for w in report.worst_frames[:3]
        )
        print(f"  worst: {top}", flush=True)


def _live_log_root(work: Path) -> Path:
    """Return a tmpfs directory for live pace/core/stage logs, or work/logs as fallback.

    Keeping per-frame benchmark log writes off disk prevents storage flushes from
    perturbing the frame-pacing measurements.
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and Path(runtime).is_dir():
        try:
            return Path(tempfile.mkdtemp(prefix="tubeplay-pace-logs-", dir=runtime))
        except OSError:
            pass
    logs = work / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs


def pass_labels(args: argparse.Namespace) -> list[str]:
    if args.two_pass:
        return ["cold", "warm"]
    if args.two_launch:
        return ["launch1", "launch2"]
    return ["cold" if args.cold_cache else "run"]


def run_benchmark(args: argparse.Namespace) -> list[PaceReport]:
    work = Path(tempfile.mkdtemp(prefix="tubeplay-pace-"))
    live_logs = _live_log_root(work)
    tv_lock_fd: int | None = None
    reports: list[PaceReport] = []
    try:
        first_keys = set(args.games) if (args.first_launch or args.two_launch) else set()
        _setup_isolated_env(
            work,
            args.source_home.expanduser(),
            cold_cache=args.cold_cache or args.two_pass,
            first_launch_keys=first_keys,
            use_defaults=args.defaults,
            direct=not args.desktop,
            real_refresh=not args.driver_reports,
            audio_mode="pc" if args.dry else None,
            state_slot=args.state,
            game_keys=args.games,
            extra_cores=args.cores_dir.expanduser() if args.cores_dir else None,
        )
        if args.dry:
            os.environ["TUBEPLAY_SIMULATED"] = "1"
            os.environ["TUBEPLAY_TEST_LEASE"] = "1"
        else:
            tv_lock_fd = _check_real_tv_lock(args.source_home.expanduser())

        # Import tubeplay after XDG_* variables point to the isolated directory.
        from tubeplay.games import core_options
        from tubeplay.games.library import arcade_games
        from tubeplay.play.retroarch import RetroArch
        from tubeplay.play.session import Session, SessionError
        from tubeplay.play.stage import Stage

        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(number, lambda *_: sys.exit(1))

        arcade_db = arcade_games()

        def run_one_session(pass_list: list[str], *, restart_between: bool) -> None:
            if restart_between:
                for p_label in pass_list:
                    run_one_session([p_label], restart_between=False)
                return

            session = Session()
            session.start()
            try:
                for p_label in pass_list:
                    for key in args.games:
                        game = session.library.find(key)
                        if game is None:
                            print(f"ERROR: game not found in Library: {key}", flush=True)
                            continue
                        game = session.in_emulator(game)
                        ready = session.prepare(game, print)
                        if isinstance(ready, str):
                            print(f"ERROR: prepare {key}: {ready}", flush=True)
                            continue
                        core_title = (
                            session.cores.title(game.system.core)
                            if game.system.core
                            else game.system.emulator
                        )
                        if args.option:
                            _apply_option_overrides(
                                core_options.choices_file(game.system),
                                key,
                                core_title,
                                args.option,
                            )
                        choices = core_options.active(game, core_title)
                        rate_source, req_hz = _rate_source_for(
                            game, session.recorded(game), choices, arcade_db
                        )
                        run_name = f"{len(reports):03d}-{p_label}"
                        log_dir = live_logs / run_name
                        log_dir.mkdir(parents=True, exist_ok=True)
                        pace_path = log_dir / "pace.log"
                        core_path = log_dir / "core.log"
                        stage_path = log_dir / "stage.log"
                        os.environ["TUBEPLAY_PACE_LOG"] = str(pace_path)
                        os.environ["TUBEPLAY_CORE_LOG"] = str(core_path)
                        os.environ["TUBEPLAY_STAGE_LOG"] = str(stage_path)
                        try:
                            try:
                                session.launch(ready, [], lambda: False, print)
                            except SessionError as error:
                                print(f"ERROR: {key}: {error}", flush=True)
                                continue
                            running = session.game
                            if running is None:
                                print(f"ERROR: {key} failed to launch", flush=True)
                                continue
                            if isinstance(running, Stage):
                                # Tick stage through launcher / curtain before measuring.
                                ready_deadline = time.monotonic() + args.start_timeout
                                while (
                                    running.curtain() is not None
                                    and running.process.poll() is None
                                    and time.monotonic() < ready_deadline
                                ):
                                    session.adjust()
                                    time.sleep(0.05)
                            elif isinstance(running, RetroArch) and args.state is not None:
                                time.sleep(args.state_delay)
                                running.load_state(args.state)
                            measure_end = time.monotonic() + args.settle + args.seconds
                            while time.monotonic() < measure_end and running.process.poll() is None:
                                session.adjust()
                                time.sleep(0.05)
                            if running.process.poll() is None:
                                running.stop()
                            finish_problem = session.finish(game)
                            if finish_problem:
                                print(f"NOTE ({key}): {finish_problem}", flush=True)
                        finally:
                            for var in (
                                "TUBEPLAY_PACE_LOG",
                                "TUBEPLAY_CORE_LOG",
                                "TUBEPLAY_STAGE_LOG",
                            ):
                                os.environ.pop(var, None)

                        mode, pace_frames = parse_pace_log(pace_path)
                        av_infos, core_frames = parse_core_log(core_path)
                        stage_frames = parse_stage_log(stage_path)
                        if args.keep and live_logs != work / "logs":
                            shutil.copytree(log_dir, work / "logs" / run_name, dirs_exist_ok=True)
                        if args.dry:
                            where = "dry-clock"
                        elif session.slow is None and not args.desktop:
                            where = "real-tv-direct"
                        else:
                            where = f"real-tv-desktop ({session.slow})"
                        rec = session.recorded(game)
                        rec_list: list[float | int] | None = (
                            [rec.refresh, rec.lines] if rec is not None else None
                        )
                        report = summarize_run(
                            game_key=key,
                            label=p_label,
                            where=where,
                            rate_source=rate_source,
                            requested_hz=req_hz,
                            mode=mode,
                            pace_frames=pace_frames,
                            av_infos=av_infos,
                            core_frames=core_frames,
                            stage_frames=stage_frames,
                            settle_s=args.settle,
                            recorded_timing=rec_list,
                        )
                        reports.append(report)
                        _print_report(report)
            finally:
                session.stop()

        run_one_session(pass_labels(args), restart_between=args.restart_session)
    finally:
        if tv_lock_fd is not None:
            os.close(tv_lock_fd)
        if live_logs != work / "logs":
            shutil.rmtree(live_logs, ignore_errors=True)
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"\nKept temporary logs in {work}", flush=True)

    if not args.dry:
        status = _check_helper_off()
        print(f"\nTV helper status: {status}", flush=True)
        if '"disconnected"' not in status:
            print("WARNING: TV output did not return to disconnected!", file=sys.stderr)
    return reports


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("games", nargs="+", metavar="GAME_KEY", help="Library game key(s)")
    parser.add_argument(
        "--source-home",
        type=Path,
        default=Path.home(),
        help="Home directory holding the player's tubeplay config/data (default: ~)",
    )
    parser.add_argument(
        "--cores-dir",
        type=Path,
        default=None,
        help="Optional extra directory of pre-downloaded libretro cores",
    )
    parser.add_argument(
        "--seconds", type=float, default=15.0, help="Steady measurement window in seconds (15)"
    )
    parser.add_argument(
        "--settle", type=float, default=5.0, help="Warm-up seconds skipped for steady stats (5)"
    )
    parser.add_argument(
        "--start-timeout", type=float, default=45.0, help="Max seconds for recomp launcher (45)"
    )
    parser.add_argument("--dry", action="store_true", help="Software clock, without sound")
    parser.add_argument("--desktop", action="store_true", help="Run through GNOME desktop")
    parser.add_argument(
        "--driver-reports", action="store_true", help="Disable real_refresh clock model"
    )
    parser.add_argument(
        "--cold-cache", action="store_true", help="Start with empty GPU/core shader caches"
    )
    parser.add_argument(
        "--two-pass", action="store_true", help="Run pass 1 cold-cache then pass 2 warm-cache"
    )
    parser.add_argument(
        "--first-launch", action="store_true", help="Drop game(s) from timings.json before launch"
    )
    parser.add_argument(
        "--two-launch", action="store_true", help="Run first launch then immediate second launch"
    )
    parser.add_argument(
        "--restart-session",
        action="store_true",
        help="Restart Session (rebuilding EDID) between passes",
    )
    parser.add_argument(
        "--defaults", action="store_true", help="Ignore player's saved core-options"
    )
    parser.add_argument(
        "--option", action="append", default=[], metavar="KEY=VAL", help="Override a core option"
    )
    parser.add_argument("--state", type=int, default=None, help="Load save state slot N after boot")
    parser.add_argument(
        "--state-delay", type=float, default=3.0, help="Seconds after launch before LOAD_STATE (3)"
    )
    parser.add_argument("--json", type=Path, default=None, help="Write JSON report list to path")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if rate drift, PipeWire audio waits, or steady over-budget frames fail",
    )
    parser.add_argument("--keep", action="store_true", help="Keep temp directory with raw logs")
    return parser


def check_report(report: PaceReport) -> list[str]:
    """Return regression failures for one run, or an empty list when clean."""
    failures: list[str] = []
    if report.core_fps is not None and abs(report.core_fps - report.requested_hz) > 0.05:
        failures.append(
            f"rate drift: core reported {report.core_fps:.4f} Hz vs requested "
            f"{report.requested_hz:.4f} Hz ({report.rate_source})"
        )
    if report.audio_wait_ms is not None and report.audio_wait_ms.p95 > 1.0:
        failures.append(
            f"audio_wait p95 {report.audio_wait_ms.p95:.2f} ms > 1.00 ms "
            f"(max {report.audio_wait_ms.worst:.2f} ms)"
        )
    if report.label != "cold":
        if report.late_over_budget > 0:
            failures.append(f"{report.late_over_budget} over-budget late frames")
        if report.where == "dry-clock" and report.late_pct > 1.0:
            failures.append(f"dry-clock late frames {report.late_pct:.2f}% > 1.00%")
    return failures


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    reports = run_benchmark(args)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps([asdict(r) for r in reports], indent=2) + "\n")
    if args.check:
        # A game that ends before its first picture leaves a report without a frame.
        measured = {
            (r.game_key, r.label) for r in reports if r.tv_frames or r.measured_core_fps is not None
        }
        wanted = [(key, label) for key in args.games for label in pass_labels(args)]
        missing = [pair for pair in wanted if pair not in measured]
        for key, label in missing:
            print(f"FAIL {key} [{label}]: it was not measured", file=sys.stderr)
        failed = bool(missing)
        for report in reports:
            problems = check_report(report)
            if problems:
                failed = True
                print(
                    f"FAIL {report.game_key} [{report.label}]: " + "; ".join(problems),
                    file=sys.stderr,
                )
        if failed:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
