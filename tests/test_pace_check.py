import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools import pace_check
from tools.pace_check import (
    PaceFrame,
    PaceReport,
    _live_log_root,
    check_report,
    parse_core_log,
    parse_pace_log,
    parse_stage_log,
    summarize_run,
)


def test_parse_and_summarize_retroarch_logs(tmp_path: Path) -> None:
    period = 16_683_350
    pace_lines = [
        "# mode 2560x240 59.940412 15704.388 54400 3464 262 0",
        "# columns: seq hold_ns work_ns gpu_wait_ns sent_ns raw_flip_ns shown_ns period_ns "
        "steady in_time misjudged lead_ns extra_ns faults moved",
    ]
    core_lines = [
        "# columns: seq began_ns core_ns away_video_ns away_audio_ns "
        "video_kind width height audio_frames",
        "# av_info 640x480 max 640x480 fps 59.830000000 sample_rate 44100.000",
        "# set_av_info 640x480 max 640x480 fps 59.947000000 sample_rate 44100.000",
    ]
    t = 1_000_000_000
    for i in range(120):
        # Frame 80 misses a refresh due to work over budget; frame 95 is a clock fault.
        if i == 80:
            t += 2 * period
            work, misj, faults = 19_500_000, 0, 0
        elif i == 95:
            t += 2 * period
            work, misj, faults = 3_200_000, 1, 1
        else:
            t += period
            work, misj, faults = 3_000_000, 0, 0
        pace_lines.append(
            f"{i} 9000000 {work} 400000 {t - 2_000_000} {t + 1_000_000} {t} {period} "
            f"1 1 {misj} 2000000 0 {faults} 1"
        )
        kind = 1 if i % 2 == 1 else 2
        core_lines.append(f"{i} {t - 10_000_000} 2500000 500000 100000 {kind} 640 480 735")

    pace_path = tmp_path / "pace.log"
    core_path = tmp_path / "core.log"
    pace_path.write_text("\n".join(pace_lines) + "\n")
    core_path.write_text("\n".join(core_lines) + "\n")

    mode, pframes = parse_pace_log(pace_path)
    infos, cframes = parse_core_log(core_path)
    report = summarize_run(
        game_key="sega_dc/Soulcalibur (USA).chd",
        label="warm",
        where="real-tv-direct",
        rate_source="default",
        requested_hz=59.94,
        mode=mode,
        pace_frames=pframes,
        av_infos=infos,
        core_frames=cframes,
        stage_frames=[],
        settle_s=0.5,
    )
    assert mode is not None and mode.width == 2560 and not mode.dry
    assert report.core_fps_boot == 59.83
    assert report.core_fps == 59.947
    assert report.late_frames == 2
    assert report.late_over_budget == 1
    assert report.late_clock_fault == 1
    assert report.late_margin_miss == 0
    assert report.repeated_refreshes == 2
    assert report.moved == 1
    assert report.core_ms is not None and abs(report.core_ms.p50 - 2.5) < 0.01
    assert report.core_dupe_frames > 0


def test_parse_and_summarize_stage_x11_repeats(tmp_path: Path) -> None:
    period = 16_683_350
    stage_lines = ["# columns: seq kind arrived_ns game_ns stage_draw_ns hash"]
    pace_lines = [
        "# mode 2560x240 59.940412 15704.388 54400 3464 262 0",
    ]
    hashes = ["aaaa", "bbbb", "bbbb", "cccc", "dddd", "dddd"]
    t = 1_000_000_000
    for i, h in enumerate(hashes):
        t += period
        stage_lines.append(f"{i} 2 {t} 0 400000 {h}")
        pace_lines.append(f"{i} 0 1200000 300000 {t} {t} {t} {period} 1 1 0 2000000 0 0 0")

    stage_path = tmp_path / "stage.log"
    pace_path = tmp_path / "pace.log"
    stage_path.write_text("\n".join(stage_lines) + "\n")
    pace_path.write_text("\n".join(pace_lines) + "\n")

    mode, pframes = parse_pace_log(pace_path)
    sframes = parse_stage_log(stage_path)
    report = summarize_run(
        game_key="recomps/am2r",
        label="run",
        where="real-tv-direct",
        rate_source="recomp",
        requested_hz=59.94,
        mode=mode,
        pace_frames=pframes,
        av_infos=[],
        core_frames=[],
        stage_frames=sframes,
        settle_s=0.0,
    )
    assert report.x11_repeated_frames == 2
    assert report.stage_draw_ms is not None and abs(report.stage_draw_ms.p50 - 0.4) < 0.01


def test_default_and_pal_rates_match_cores() -> None:
    from tubeplay.base.timing import GameTiming
    from tubeplay.games.library import Game, game_timing, is_european
    from tubeplay.games.systems import BY_FOLDER

    # Core-verified NTSC defaults and PAL rates for first launch.
    assert (
        game_timing(Game(BY_FOLDER["nintendo_n64"], Path("Game (USA).z64"), "Game")).refresh == 60.0
    )
    assert (
        game_timing(Game(BY_FOLDER["nintendo_n64"], Path("Game (Europe).z64"), "Game")).refresh
        == 50.0
    )
    assert (
        game_timing(Game(BY_FOLDER["nintendo_nes"], Path("Game (Europe).nes"), "Game")).refresh
        == 50.007
    )
    assert (
        game_timing(Game(BY_FOLDER["sega_cd"], Path("Game (Europe).chd"), "Game")).refresh
        == 49.7015
    )
    assert (
        game_timing(Game(BY_FOLDER["sega_dc"], Path("Game (USA).chd"), "Game")).refresh == 59.9453
    )
    assert (
        game_timing(Game(BY_FOLDER["sony_psx"], Path("Game (USA).chd"), "Game")).refresh == 59.8173
    )
    assert (
        game_timing(Game(BY_FOLDER["sony_psx"], Path("Game (Europe).chd"), "Game")).refresh
        == 49.7468
    )
    assert (
        game_timing(Game(BY_FOLDER["snk_ngcd"], Path("Game (World).chd"), "Game")).refresh
        == 59.5999
    )

    # Joint (Europe, Brazil) releases use 50 Hz; Brazil-only and USA+Brazil stay 60 Hz.
    assert is_european("Game (Europe, Brazil)")
    assert not is_european("Game (Brazil)")
    assert not is_european("Game (USA, Brazil)")
    assert not is_european("Game (USA, Europe, Brazil)")

    # Recorded 2-decimal PAL logs keep the exact 4-decimal pal_rate.
    pal_snes = Game(BY_FOLDER["nintendo_snes"], Path("Game (Europe).sfc"), "Game")
    assert game_timing(pal_snes, GameTiming(50.01, 224)) == GameTiming(50.007, 224)
    pal_saturn = Game(BY_FOLDER["sega_st"], Path("Game (Europe).chd"), "Game")
    assert game_timing(pal_saturn, GameTiming(49.92, 240)) == GameTiming(49.9201, 240)
    pal_sms = Game(BY_FOLDER["sega_sms"], Path("Game (Europe, Brazil).sms"), "Game")
    assert game_timing(pal_sms, GameTiming(49.70, 192)) == GameTiming(49.7015, 192)
    ntsc_dc = Game(BY_FOLDER["sega_dc"], Path("Game (USA).chd"), "Game")
    assert game_timing(ntsc_dc, GameTiming(59.95, 480)) == GameTiming(59.9453, 480)


def test_retroarch_pipewire_buffering_and_quantum(tmp_path: Path) -> None:
    from tubeplay.base.timing import GameTiming, make_mode
    from tubeplay.crt.picture import Area, Picture
    from tubeplay.play import retroarch

    mode = make_mode(GameTiming(60.0, 240))
    launch = retroarch.Launch(
        core=tmp_path / "core.so",
        content=None,
        mode=mode,
        area=Area(0, 0, mode.width, mode.lines),
        picture=Picture(),
        monitor=0,
        saves=tmp_path / "saves",
        states=tmp_path / "states",
        bios=tmp_path / "bios",
    )
    cfg = retroarch.settings_for(launch, tmp_path)
    assert cfg["audio_driver"] == "pipewire"
    assert cfg["audio_latency"] == "96"
    assert retroarch._ENVIRONMENT["PIPEWIRE_LATENCY"] == "256/48000"


def test_recomp_refresh_rates_and_goldeneye_cap() -> None:
    from tubeplay.games import recomps

    # 60 Hz-paced recomps run on a 60 Hz CRT mode; pure VSync recomps stay on 59.94 Hz.
    for key in (
        "banjo-kazooie",
        "diddy-kong-racing",
        "the-world-is-not-enough",
        "super-mario-64",
        "goldeneye-007",
        "kid-icarus-uprising",
        "am2r",
    ):
        assert recomps.BY_KEY[key].refresh == 60.0
    for key in ("twilight-princess", "perfect-dark"):
        assert recomps.BY_KEY[key].refresh == 59.94
    assert recomps.BY_KEY["goldeneye-007"].files[0].always["Video"]["FpsCap"] == 0


def test_every_console_system_explicitly_defines_or_waives_pal_rate() -> None:
    """Any new home console must set pal_rate or be explicitly listed as region-uniform."""
    from tubeplay.games.systems import SYSTEMS

    # Home consoles with a single 60 Hz-class timing across all regions in their core.
    region_uniform_consoles = {"nec_pce", "nec_pcecd", "snk_ngcd"}
    for system in SYSTEMS:
        if system.arcade or system.screen is not None or system.folder in region_uniform_consoles:
            assert system.pal_rate is None, system.folder
        else:
            assert system.pal_rate is not None and 49.0 <= system.pal_rate <= 51.0, (
                f"{system.folder} must set pal_rate or be added to region_uniform_consoles"
            )


def test_option_region_rates_match_systems() -> None:
    """Region override rates in option_lists.py must stay aligned with systems.py."""
    from tubeplay.games.systems import SYSTEMS

    # Super Game Boy runs at a distinct hardware crystal rate (61.1679 Hz).
    special_rates = {("mgba_gb_model", "Super Game Boy"): 61.1679}
    for system in SYSTEMS:
        for option in system.offered:
            for value, rate in option.rates.items():
                if (option.key, value) in special_rates:
                    assert rate == special_rates[(option.key, value)]
                elif rate < 55.0:
                    assert system.pal_rate == rate, f"{system.folder} {option.key}={value}"
                else:
                    assert system.timing.refresh == rate, f"{system.folder} {option.key}={value}"


def test_pace_check_report_gate_catches_regressions() -> None:
    from tools.pace_check import PaceReport, Percentiles

    def make(**overrides: object) -> PaceReport:
        base: dict[str, object] = {
            "game_key": "nintendo_n64/Banjo-Kazooie.zip",
            "label": "launch1",
            "where": "real-tv-direct",
            "rate_source": "default",
            "requested_hz": 60.0,
            "core_fps_boot": 60.0,
            "core_fps": 60.0,
            "tv_mode_hz": 60.0002,
            "tv_hfreq_khz": 15.72,
            "measured_tv_fps": 60.0,
            "measured_core_fps": 60.0,
            "tv_frames": 900,
            "late_frames": 0,
            "late_pct": 0.0,
            "repeated_refreshes": 0,
            "late_over_budget": 0,
            "late_margin_miss": 0,
            "late_clock_fault": 0,
            "core_dupe_frames": 0,
            "core_skipped_frames": 0,
            "x11_repeated_frames": 0,
            "dropped_frames": 0,
            "core_ms": Percentiles(1.5, 4.0, 5.0, 6.0),
            "work_ms": Percentiles(2.0, 5.0, 6.0, 7.0),
            "gpu_wait_ms": Percentiles(0.1, 0.3, 0.5, 1.0),
            "audio_wait_ms": Percentiles(0.01, 0.04, 0.06, 0.1),
            "stage_draw_ms": None,
            "steady_clock": True,
            "lead_ms": 2.0,
            "faults": 0,
            "extra_ms": 0.0,
            "moved": 0,
            "all_late_frames": 0,
            "all_max_core_ms": 6.0,
            "all_max_work_ms": 7.0,
            "recorded_timing": [60.0, 240],
            "worst_frames": [],
        }
        base.update(overrides)
        return PaceReport(**base)  # type: ignore[arg-type]

    assert check_report(make()) == []
    # Active-desktop clock faults alone do not fail the real-TV gate.
    assert check_report(make(late_frames=5, late_pct=0.5, late_clock_fault=5)) == []
    # Rate drift, PipeWire audio stalls, over-budget frames, and dry-clock late% fail.
    assert any("rate drift" in p for p in check_report(make(core_fps=50.0)))
    assert any(
        "audio_wait" in p
        for p in check_report(make(audio_wait_ms=Percentiles(0.1, 10.5, 15.0, 22.0)))
    )
    assert any("over-budget" in p for p in check_report(make(late_over_budget=2)))
    assert any("dry-clock" in p for p in check_report(make(where="dry-clock", late_pct=2.5)))
    # Cold shader pass does not fail on compile spikes.
    assert check_report(make(label="cold", late_over_budget=3)) == []


def _run_of(label: str, pace_frames: list[PaceFrame]) -> PaceReport:
    return summarize_run(
        game_key="recomps/perfect-dark",
        label=label,
        where="dry-clock",
        rate_source="default",
        requested_hz=59.94,
        mode=None,
        pace_frames=pace_frames,
        av_infos=[],
        core_frames=[],
        stage_frames=[],
        settle_s=0.0,
        recorded_timing=None,
    )


def test_a_game_that_was_not_measured_fails_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "pace.log"
    log.write_text(
        "".join(
            f"{n} 0 1000000 0 {n * 16683350} {n * 16683350} {n * 16683350} 16683350 "
            "1 1 0 8000000 0 0 0\n"
            for n in range(1, 60)
        )
    )
    _, frames = parse_pace_log(log)
    argv = ["--dry", "--check", "--two-pass", "recomps/perfect-dark"]
    for reports, failed in (
        ([_run_of("cold", frames), _run_of("warm", frames)], []),
        ([_run_of("cold", frames), _run_of("warm", [])], ["warm"]),
        ([_run_of("cold", frames)], ["warm"]),
        ([], ["cold", "warm"]),
    ):
        monkeypatch.setattr(pace_check, "run_benchmark", lambda _, found=reports: found)
        assert pace_check.main(argv) == (1 if failed else 0)
        said = capsys.readouterr().err
        assert said.count("was not measured") == len(failed)
        assert all(f"[{label}]" in said for label in failed)


def test_live_log_root_prefers_tmpfs_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    chosen = _live_log_root(work)
    try:
        assert chosen.parent == runtime
    finally:
        shutil.rmtree(chosen, ignore_errors=True)

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "missing"))
    assert _live_log_root(work) == work / "logs"
    assert (work / "logs").is_dir()


def test_setup_isolated_env_isolates_paths_before_import(tmp_path: Path) -> None:
    """`paths.py` must resolve against `work`, not the real home, after `_setup_isolated_env`."""
    work = tmp_path / "work"
    source = tmp_path / "home"
    work.mkdir()
    source.mkdir()
    code = (
        "from pathlib import Path\n"
        "from tools.pace_check import _setup_isolated_env\n"
        f"work = Path({str(work)!r})\n"
        f"_setup_isolated_env(work, Path({str(source)!r}), cold_cache=False, "
        "first_launch_keys=set(), use_defaults=True, direct=True, real_refresh=True, "
        "audio_mode=None, state_slot=None, game_keys=())\n"
        "from tubeplay.base import paths\n"
        "for p in (paths.CONFIG, paths.SHARE, paths.STATE, paths.TV_LOCK, paths.RECOMPS):\n"
        "    assert p.is_relative_to(work), p\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)
