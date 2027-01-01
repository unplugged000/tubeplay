"""Which core options tubeplay fixes, and which ones the player can change.

The names are the cores' own, so that advice on the web fits the menu.
`tools/options_check.py` lists what a core has, and compares these lists with the
installed cores. `tools/core_check.py` tries every value in a game.

Left out: single sound channels, tools for developers, speed hacks and threads (they
break some games), light guns, aspect ratios (tubeplay sets the shape), and the
Nintendo 64 options that ParaLLEl-RDP ignores.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Option:
    """A core option that the player can change in the in-game menu."""

    # With a * at the end: every option of the core whose key starts like this and
    # whose name starts with the label. For options that differ from game to game.
    key: str
    # The core's own name, and shorter only if it does not fit: the TV shows 40
    # characters, and the value needs some of them.
    label: str
    default: str
    # The core's values and what the menu calls them, in the menu's order: Off
    # before On, and small before large. Empty: all, as they are.
    values: Mapping[str, str] = field(default_factory=dict)
    info: str = ""
    # The core gets a new choice only when a game starts, and the menu says so.
    # Needed for an option that the core reads only then, and for one that does
    # harm in a running game or makes RetroArch rebuild its video driver.
    restart: bool = False
    # Other core options that follow from a value: value -> key -> value.
    also: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    # The refresh rate of every game under a value, in Hz. A value whose rate
    # depends on the game, such as Automatic, is left out.
    rates: Mapping[str, float] = field(default_factory=dict)
    # Values with which a handheld's game fills a TV's screen, frame included.
    for_tv: tuple[str, ...] = ()
    # Not an option of the core. The values are the libretro numbers of the
    # controller types, and the key is a name of our own.
    controller: bool = False
    # Imitates a video cable. The default has to be the value for "off". With any
    # other value, tubeplay's own analog filter is off. `pce_palette`, the "composite"
    # and "ntsc" values of `fceumm_palette`, and `fceumm_sndlowpass` only sound like it.
    cable: bool = False


# --- Fixed: core options that stay as they are, because the picture, the timing,
# the saves or tubeplay's own menu depend on them. ------------------------------

NES = {
    # The TV hides its own edges, as it does on the console.
    "fceumm_overscan_v_top": "0",
    "fceumm_overscan_v_bottom": "0",
    "fceumm_overscan_h_left": "0",
    "fceumm_overscan_h_right": "0",
    "fceumm_region": "Auto",  # The others change the rate to 50 Hz.
}
SNES = {
    # 224 or 239 lines, as the game asks. The default cuts the second to 224.
    "snes9x_overscan": "auto",
    "snes9x_mode7_hires": "disabled",  # An upscaler. Some values double the lines.
}
_SEGA = {
    # Borders make the game smaller. Without the left one, the rest is stretched.
    "genesis_plus_gx_overscan": "disabled",
    "genesis_plus_gx_left_border": "disabled",
    "genesis_plus_gx_vdp_mode": "auto",
    "genesis_plus_gx_frameskip": "disabled",
}
MASTER_SYSTEM = _SEGA
# Both fields of a 448-line picture in every frame, for the line blend. With "single
# field" the picture shakes, although the core's own description says the opposite.
MEGA_DRIVE = _SEGA | {"genesis_plus_gx_render": "double field"}
SEGA_CD = MEGA_DRIVE | {
    # The core's default save files.
    "genesis_plus_gx_system_bram": "per bios",
    "genesis_plus_gx_cart_bram": "per cart",
    # Some games crash without the drive's delay.
    "genesis_plus_gx_cd_latency": "enabled",
}
SATURN = {
    # All 240 NTSC lines, and 256 PAL lines without the black overscan edges.
    "beetle_saturn_initial_scanline": "0",
    "beetle_saturn_last_scanline": "239",
    "beetle_saturn_initial_scanline_pal": "16",
    "beetle_saturn_last_scanline_pal": "271",
    "beetle_saturn_horizontal_overscan": "0",
    # Both fields of a 480-line picture in every frame, for the line blend.
    "beetle_saturn_deinterlacer": "weave",
    "beetle_saturn_autortc": "enabled",
    # Standard libretro .srm saves.
    "beetle_saturn_save_method": "libretro",
}
DREAMCAST = {
    # One vblank per frame of the TV: prevents 30 fps games from running at
    # double speed and loading screens from bursting audio under TV pacing.
    "reicast_vblank_pacing": "enabled",
    "reicast_detect_vsync_swap_interval": "disabled",
    "reicast_auto_skip_frame": "disabled",
    "reicast_frame_skipping": "disabled",
    # Keep a 4:3 picture on the CRT.
    "reicast_widescreen_hack": "disabled",
    "reicast_widescreen_cheats": "disabled",
    "reicast_screen_rotation": "horizontal",
    # Give each game its own VMU in saves/sega_dc instead of sharing one in bios/.
    "reicast_per_content_vmus": "VMU A1",
    "reicast_enable_dsp": "enabled",
    # Run synchronously inside retro_run so frames pace 1:1 with the TV vblank
    # and tvlease.c sees real frame work instead of sub-millisecond thread handoffs.
    "reicast_threaded_rendering": "disabled",
    "reicast_hle_bios": "disabled",
    # Plenty of room for per-pixel alpha sorting at 4x; allocated only then.
    "reicast_oit_abuffer_size": "1GB",
}
PC_ENGINE = {
    # Each game would be cropped to a width of its own, and then stretched.
    "pce_h_overscan": "disabled",
    "pce_scaling": "auto",
    "pce_initial_scanline": "3",
    "pce_last_scanline": "242",
    # Select+Start opens tubeplay's menu.
    "pce_disable_softreset": "enabled",
}
PC_ENGINE_CD = PC_ENGINE | {"pce_cdbios": "System Card 3", "pce_arcadecard": "enabled"}
GAME_BOY = {"mgba_frameskip": "disabled"}
# Color and Advance. A Super Game Boy frame does not belong there.
GAME_BOY_LATER = GAME_BOY | {"mgba_sgb_borders": "OFF", "mgba_gb_model": "Autodetect"}
N64 = {
    "mupen64plus-rdp-plugin": "parallel",
    "mupen64plus-rsp-plugin": "parallel",
    # Both fields of a 480-line picture, for the line blend. The core advises
    # against this above 1x, but its other way ("Bob") moves the picture up and
    # down by a quarter of a TV line between fields.
    "mupen64plus-parallel-rdp-deinterlace-method": "Weave",
    # Many games draw 30 pictures a second. With "False" the core shows nothing in
    # the frames between, and RetroArch waits for the TV only when it gets a
    # picture. The sound alone then sets the pace, and pictures stay on the TV for
    # one to three refreshes instead of two: 16% to 23% of Banjo-Kazooie's, and not 1%.
    "mupen64plus-FrameDuping": "True",
    "mupen64plus-Framerate": "Original",
}
ARCADE = {
    # The original screen orientation and speed. Neo-Geo runs at 59.18 Hz.
    "fbneo-vertical-mode": "disabled",
    "fbneo-force-60hz": "disabled",
    "fbneo-frameskip-type": "disabled",
    "fbneo-fixed-frameskip": "0",
    # Otherwise holding Start opens the operator's test menu.
    "fbneo-diagnostic-input": "Hold Start + A + B",
}
MAME = {
    # Native arcade resolution, rotation, and speed: tvlease.c sets the pace.
    "mame_throttle": "disabled",
    "mame_rotation_mode": "libretro",
    "mame_alternate_renderer": "disabled",
    "mame_autoloadfastforward": "disabled",
    # Boot straight into the game with tubeplay-managed saves and no cheats.
    "mame_boot_to_bios": "disabled",
    "mame_boot_to_osd": "disabled",
    "mame_read_config": "disabled",
    "mame_write_config": "disabled",
    "mame_mame_paths_enable": "disabled",
    "mame_saves": "game",
    "mame_auto_save": "disabled",
    "mame_softlists_enable": "disabled",
    "mame_softlists_auto_media": "disabled",
    "mame_cheats_enable": "disabled",
    # MAME's internal worker threads keep 3D boards (e.g. System 22) inside a
    # 16.7 ms budget while retro_run stays synchronous.
    "mame_thread_mode": "enabled",
}
NEO_GEO_CD = {
    # One save file for all games.
    "neocd_per_content_saves": "Off",
    "neocd_overscan_h": "8",  # 304 pixels, as Neo-Geo games have in FBNeo.
    # The core's own default. In the form that native/libretro/coreoptions.c asks for, this
    # core alone names another one first.
    "neocd_cdspeedhack": "Off",
}
PLAYSTATION = {
    "swanstation_GPU_Renderer": "Vulkan",
    "swanstation_GPU_ShaderPrecompile": "Enabled",
    # Progressive 480-line frames for the line blend, and 4:3 on the CRT.
    "swanstation_GPU_DisableInterlacing": "true",
    "swanstation_GPU_WidescreenHack": "false",
    "swanstation_Display_AspectRatio": "4:3",
    "swanstation_Display_ShowOSDMessages": "false",
    # Standard libretro .srm file of 128 KB in saves/sony_psx, shared across discs of an M3U.
    "swanstation_MemoryCards_Card1Type": "Libretro",
    "swanstation_MemoryCards_UsePlaylistTitle": "true",
    "swanstation_Main_ApplyGameSettings": "true",
    "swanstation_Main_RunaheadFrameCount": "0",
    "swanstation_Controller_EnableRumble": "true",
}

# --- Offered in the in-game menu -----------------------------------------------

_GLITCHES = "Less slowdown. Can cause glitches."


def _ntsc_filter(
    key: str, label: str, *, s_video: str = "svideo", rf: bool = False, restart: bool = True
) -> Option:
    values = {"disabled": "Off", "composite": "Composite", s_video: "S-Video", "rgb": "RGB"}
    values |= {"rf": "RF"} if rf else {}
    values |= {"monochrome": "Monochrome"}
    info = "The softness and colors of the original cable."
    # `restart`: not for the Super Nintendo core, which announces no larger picture.
    return Option(key, label, "disabled", values, info, restart=restart, cable=True)


def _no_sprite_limit(key: str, label: str = "No Sprite Limit") -> Option:
    values = {"disabled": "Off", "enabled": "On"}
    return Option(key, label, "disabled", values, "Less flicker. Breaks some effects.")


NES_OFFERED = (
    Option(
        "fceumm_palette",
        "Color Palette",
        "default",
        {
            "default": "Default",
            "nes-classic-fbx-fs": "FBX's NES Classic (fixed)",
            "smooth-fbx": "FBX's Smooth",
            "pvm-style-d93-fbx": "FBX's PVM Style D93",
            "rgb": "Nintendo RGB PPU",
        },
    ),
    _no_sprite_limit("fceumm_nospritelimit"),
    Option(
        "fceumm_overclocking",
        "Overclock",
        "disabled",
        {"disabled": "Off", "2x-Postrender": "2x-Postrender", "2x-VBlank": "2x-VBlank"},
        _GLITCHES,
    ),
    Option(
        "fceumm_turbo_enable",
        "Turbo Enable",
        "None",
        {"None": "None", "Player 1": "Player 1", "Both": "Both"},
        "Rapid fire on X and Y.",
    ),
    Option(
        "fceumm_sndquality",
        "Sound Quality",
        "Low",
        {"Low": "Low", "High": "High", "Very High": "Very High"},
    ),
    _ntsc_filter("fceumm_ntsc_filter", "NTSC Filter"),
)
SNES_OFFERED = (
    Option(
        "snes9x_overclock_cycles",
        "Reduce Slowdown (Hack, Unsafe)",
        "disabled",
        {"disabled": "Off", "light": "Light", "compatible": "Compatible", "max": "Max"},
        "Can crash some games.",
    ),
    Option(
        "snes9x_overclock_superfx",
        "SuperFX Overclocking",
        "100%",
        {"100%": "100%", "150%": "150%", "200%": "200%", "300%": "300%"},
        "Faster SuperFX chip. May change game speed.",
    ),
    Option(
        "snes9x_reduce_sprite_flicker",
        "Reduce Flickering (Hack, Unsafe)",
        "disabled",
        {"disabled": "Off", "enabled": "On"},
        "Draws more sprites per line.",
    ),
    Option(
        "snes9x_hires_blend",
        "Hi-Res Blending",
        # Not the core's default. A TV's own softness joins the thin stripes that
        # some games draw for a see-through effect, and a sharp RGB picture
        # does not. It also softens text in the 512-pixel mode.
        "merge",
        {"disabled": "Off", "merge": "Merge", "blur": "Blur"},
        "Blends striped transparency.",
    ),
    Option(
        "snes9x_audio_interpolation",
        "Audio Interpolation",
        "gaussian",
        {"gaussian": "Gaussian", "sinc": "Sinc", "none": "None"},
        "Gaussian: original sound. Sinc: clearer.",
    ),
    Option(
        "snes9x_region",
        "Console Region",
        "auto",
        {"auto": "Auto", "ntsc": "NTSC"},
        "Runs PAL games at 60 Hz. Some won't start.",
        restart=True,
        rates={"ntsc": 60.0988},
    ),
    _ntsc_filter("snes9x_blargg", "Blargg NTSC Filter", s_video="s-video", rf=True, restart=False),
)
_SEGA_SPRITES = _no_sprite_limit("genesis_plus_gx_no_sprite_limit", "Remove Per-Line Sprite Limit")
_SEGA_REGION = Option(
    "genesis_plus_gx_region_detect",
    "System Region",
    "auto",
    {"auto": "Auto", "ntsc-u": "NTSC-U", "ntsc-j": "NTSC-J"},
    "Can change a game's title or language.",
    restart=True,
    rates={"ntsc-u": 59.9227, "ntsc-j": 59.9227},
)
_SEGA_NTSC = _ntsc_filter("genesis_plus_gx_blargg_ntsc_filter", "Blargg NTSC Filter")
MASTER_SYSTEM_OFFERED = (
    Option(
        "genesis_plus_gx_ym2413",
        "Master System FM",
        "auto",
        {"auto": "Auto", "disabled": "Off", "enabled": "On"},
        "Extra sound chip of the Japanese model.",
        restart=True,  # Changing it crashes a running game.
    ),
    _SEGA_SPRITES,
    _SEGA_REGION,
    _SEGA_NTSC,
)
MEGA_DRIVE_OFFERED = (
    Option(
        "genesis_plus_gx_ym2612",
        "Mega Drive/Genesis FM",
        "mame (ym2612)",
        {
            "mame (ym2612)": "MAME (YM2612)",
            "nuked (ym2612)": "Nuked (YM2612)",
            "nuked (ym3438)": "Nuked (YM3438)",
        },
        # The nuked ones are exact, and take 2 ms a frame instead of 0.8.
        "YM2612: Model 1. YM3438: Model 2.",
    ),
    Option(
        "genesis_plus_gx_audio_filter",
        "Audio Filter",
        "disabled",
        {"disabled": "Off", "low-pass": "Low-Pass"},
        "Softer, like a Model 1.",
    ),
    Option(
        "genesis_plus_gx_overclock",
        "CPU Speed",
        "100",
        {"100": "100%", "125": "125%", "150": "150%", "200": "200%"},
        _GLITCHES,
    ),
    _SEGA_SPRITES,
    _SEGA_REGION,
    Option(
        "tubeplay_controller",
        "Controller",
        "1",
        {"1": "Automatic", "257": "3 buttons", "513": "6 buttons"},
        "Some old games need 3 buttons.",
        restart=True,
        controller=True,
    ),
    _SEGA_NTSC,
)
PC_ENGINE_OFFERED = (
    Option(
        "pce_palette",
        "Color Palette",
        "RGB",
        {"RGB": "RGB", "Composite": "Composite"},
        "Composite: the colors the console sent to a TV.",
    ),
    _no_sprite_limit("pce_nospritelimit"),
    Option(
        "pce_ocmultiplier",
        "CPU Overclock Multiplier",
        "1",
        {"1": "1", "2": "2", "4": "4"},
        _GLITCHES,
    ),
    Option(
        "pce_default_joypad_type_p1",
        "Default Joypad Type",
        "2 Buttons",
        {"2 Buttons": "2 Buttons", "6 Buttons": "6 Buttons"},
        "6 for Street Fighter II. Breaks some games.",
        restart=True,
        also={
            "2 Buttons": {"pce_default_joypad_type_p2": "2 Buttons"},
            "6 Buttons": {"pce_default_joypad_type_p2": "6 Buttons"},
        },
    ),
)
PC_ENGINE_CD_OFFERED = (
    *PC_ENGINE_OFFERED,
    Option(
        "pce_cdspeed",
        "CD Speed",
        "1",
        {"1": "1", "2": "2", "4": "4"},
        "Faster loading. Breaks a few games.",
    ),
    Option(
        "pce_cddavolume",
        "CDDA Volume %",
        "100",
        {"100": "100", "120": "120", "150": "150"},
    ),
)
_GHOSTING = Option(
    "mgba_interframe_blending",
    "Interframe Blending",
    "OFF",
    {"OFF": "Off", "mix_smart": "Smart", "mix": "Simple"},
    "For flickering transparency.",
)
_BOOT_LOGO = Option(
    "mgba_skip_bios",
    "Skip BIOS Intro",
    "ON",
    {"OFF": "Off", "ON": "On"},
    "Needs a BIOS file.",
    restart=True,
)
GAME_BOY_OFFERED = (
    Option(
        "mgba_gb_model",
        "Game Boy Model",
        # With "Autodetect", some games take the Super Game Boy's rate without its frame.
        "Game Boy",
        {
            "Game Boy": "Game Boy",
            "Super Game Boy": "Super Game Boy",
            "Game Boy Color": "Game Boy Color",
        },
        "Super Game Boy: with a frame, fills the TV.",
        restart=True,
        also={
            "Game Boy": {"mgba_sgb_borders": "OFF"},
            "Super Game Boy": {"mgba_sgb_borders": "ON"},
            "Game Boy Color": {"mgba_sgb_borders": "OFF"},
        },
        # No mode fits 61.17 Hz: the closest has 60.58, and the game runs 1% slower.
        rates={"Game Boy": 59.7275, "Super Game Boy": 61.1679, "Game Boy Color": 59.7275},
        for_tv=("Super Game Boy",),
    ),
    Option(
        "mgba_gb_colors",
        "Game Boy Palette",
        "Grayscale",
        {
            "Grayscale": "Grayscale",
            "DMG Green": "DMG Green",
            "GB Pocket": "GB Pocket",
            "GB Light": "GB Light",
        },
        "Only for the Game Boy model.",
        restart=True,
    ),
    _GHOSTING,
    _BOOT_LOGO,
)


def _color_correction(console: str, name: str) -> Option:
    values = {"OFF": "Off", console: name}
    info = "Duller colors, like the handheld's screen."
    return Option("mgba_color_correction", "Color Correction", "OFF", values, info)


GAME_BOY_COLOR_OFFERED = (_color_correction("GBC", "Game Boy Color"), _GHOSTING, _BOOT_LOGO)
GAME_BOY_ADVANCE_OFFERED = (
    _color_correction("GBA", "Game Boy Advance"),
    _GHOSTING,
    _BOOT_LOGO,
    Option(
        "mgba_force_gbp",
        "Game Boy Player Rumble",
        "OFF",
        {"OFF": "Off", "ON": "On"},
        "Few games support it.",
        restart=True,
    ),
)
_RDP = "mupen64plus-parallel-rdp-"
N64_OFFERED = (
    Option(
        # 4x gives one column per dot of the TV, and costs hardly more time than 1x. 8x
        # looks almost the same, takes three times the memory of the graphics card, and
        # missed 31 of 777 refreshes in Vigilante 8. Slower frames also cost input lag.
        f"{_RDP}upscaling",
        "Upscaling factor",
        "4x",
        {"1x": "1x", "2x": "2x", "4x": "4x", "8x": "8x"},
        "4x matches the 2560-dot super resolution.",
        restart=True,
    ),
    Option(
        # Off: the emulator does not wait for the graphics card. Some games read the
        # finished picture back, and then get an old one. Perfect Dark's slowest frame
        # took 15 ms instead of 111.
        f"{_RDP}synchronous",
        "Synchronous RDP",
        "True",
        {"False": "Off", "True": "On"},
        "Off: smoother, but can break effects.",
        restart=True,
    ),
    Option(
        f"{_RDP}vi-aa",
        "VI filters",
        "True",
        {"False": "Off", "True": "On"},
        "The console's own smoothing. Subtle at 4x.",
        restart=True,
        also={
            value: {
                f"{_RDP}{name}": value for name in ("vi-bilinear", "dither-filter", "divot-filter")
            }
            for value in ("True", "False")
        },
    ),
    Option(
        # Lines off the top and the bottom, and a third more pixels off the left and
        # the right. The rest is stretched to the full width, and keeps its lines. For
        # single games: Banjo-Kazooie draws only 89% of the width.
        f"{_RDP}overscan",
        "Crop overscan",
        "0",
        {"0": "Off", "4": "4", "8": "8", "12": "12", "14": "14", "16": "16"},
        "Crops black borders.",
        restart=True,
    ),
    Option(
        "mupen64plus-pak1",
        "Player 1 Pak",
        "memory",
        {"memory": "Memory", "rumble": "Rumble", "none": "None"},
        "Some games only save to the Memory Pak.",
        restart=True,
    ),
    Option(
        "mupen64plus-astick-deadzone",
        "Analog Deadzone",
        "15",
        {"5": "5%", "10": "10%", "15": "15%", "20": "20%", "25": "25%"},
        "Raise it if the stick drifts.",
        restart=True,
    ),
)
_N64 = {option.key: option for option in N64_OFFERED}
# The same for gopher64, as far as it can. It has no switch for the console's own
# smoothing, always waits for the graphics card, and cannot leave out the pak.
GOPHER64_OFFERED = (
    replace(_N64[f"{_RDP}upscaling"], key="gopher64-upscaling"),
    replace(
        _N64[f"{_RDP}overscan"],
        key="gopher64-overscan",
        info="Crops black borders at the sides.",
    ),
    replace(
        _N64["mupen64plus-pak1"],
        key="gopher64-pak1",
        values={"memory": "Memory", "rumble": "Rumble"},
        info="Rumble goes in after 10 seconds.",
    ),
    replace(_N64["mupen64plus-astick-deadzone"], key="gopher64-astick-deadzone"),
)
# The switches inside an arcade machine. There are over a hundred kinds, and some
# would start a test menu, freeze the game or turn the picture. These are the common
# harmless ones. The core names a game's switches only while it loads that game.
_SWITCHES = tuple(
    Option("fbneo-dipswitch-*", name, "", restart=True)
    for name in (
        "Difficulty",
        "Lives",
        "Bonus Life",
        "Extend",
        "Free Play",
        "Allow Continue",
        "Demo Sound",
        "Autofire",
        "Language",
    )
)
_ARCADE_SPEED = Option(
    "fbneo-cpu-speed-adjust",
    "CPU clock",
    "100%",
    {"100%": "100%", "125%": "125%", "150%": "150%", "200%": "200%"},
    _GLITCHES,
)
ARCADE_OFFERED = (_ARCADE_SPEED, *_SWITCHES)
MAME_OFFERED = (
    Option(
        "mame_cpu_overclock",
        "CPU Overclock",
        "default",
        {"default": "100%", "125": "125%", "150": "150%", "200": "200%"},
        _GLITCHES,
        restart=True,
    ),
    Option(
        "mame_mame_4way_enable",
        "Joystick 4-way",
        "disabled",
        {"disabled": "Off", "4way": "4-Way", "strict": "Strict", "qbert": "Q*bert"},
        "Locks diagonals for 4-way games.",
        restart=True,
    ),
)
NEO_GEO_OFFERED = (
    _ARCADE_SPEED,
    Option(
        "fbneo-neogeo-mode",
        "Neo-Geo mode",
        "MVS_EUR",
        {"MVS_EUR": "MVS Europe", "AES_EUR": "AES Europe", "UNIBIOS": "UniBIOS"},
        "MVS: arcade. AES: home console.",
        restart=True,
    ),
    *_SWITCHES,
)
NEO_GEO_CD_OFFERED = (
    Option(
        "neocd_region",
        "Console Region",
        "USA",
        {"USA": "USA", "Europe": "Europe", "Japan": "Japan"},
        "Sets the language.",
        restart=True,
    ),
    Option(
        "neocd_loadskip",
        "Skip CD Loading",
        "On",
        {"Off": "Off", "On": "On"},
        "Shorter loading times.",
        restart=True,
    ),
    Option(
        "neocd_cpu_overclock",
        "CPU Overclock",
        "100%",
        {"100%": "100%", "125%": "125%", "150%": "150%"},
        _GLITCHES,
        restart=True,
    ),
)
PLAYSTATION_OFFERED = (
    Option(
        "swanstation_GPU_ResolutionScale",
        "Internal Resolution",
        "4",
        {"1": "1x", "2": "2x", "4": "4x", "8": "8x"},
        "Higher detail in 3D games.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_PGXPEnable",
        "PGXP Geometry",
        "true",
        {"false": "Off", "true": "On"},
        "Fixes wobbly polygons and textures.",
        restart=True,
        also={
            "true": {
                "swanstation_GPU_PGXPCulling": "true",
                "swanstation_GPU_PGXPTextureCorrection": "true",
                "swanstation_GPU_PGXPPreserveProjFP": "true",
            },
            "false": {
                "swanstation_GPU_PGXPCulling": "false",
                "swanstation_GPU_PGXPTextureCorrection": "false",
                "swanstation_GPU_PGXPPreserveProjFP": "false",
            },
        },
    ),
    Option(
        "swanstation_GPU_PGXPVertexCache",
        "PGXP Vertex Cache",
        "false",
        {"false": "Off", "true": "On"},
        "More stable geometry. Can glitch some games.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_PGXPCPU",
        "PGXP CPU Mode",
        "false",
        {"false": "Off", "true": "On"},
        "Fixes stubborn wobble. Can break some games.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_PGXPDepthBuffer",
        "PGXP Depth Buffer",
        "false",
        {"false": "Off", "true": "On"},
        "Fixes overlapping polygons. Breaks some UI.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_TrueColor",
        "True Color (24-bit)",
        "true",
        {"false": "Off", "true": "On"},
        "24-bit color without banding or dithering.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_MSAA",
        "Antialiasing",
        "4",
        {"1": "Off", "2": "2x MSAA", "4": "4x MSAA", "8": "8x MSAA", "4-ssaa": "4x SSAA"},
        "Smooths 3D edges.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_DownsampleMode",
        "Downsampling",
        "Disabled",
        {"Disabled": "Off", "Box": "Box", "Adaptive": "Adaptive"},
        "Adaptive keeps 2D sharp while smoothing 3D.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_TextureFilter",
        "Texture Filtering",
        "Nearest",
        {"Nearest": "Nearest", "Bilinear": "Bilinear", "JINC2": "JINC2", "xBR": "xBR"},
        "Nearest keeps original crisp pixels.",
        restart=True,
    ),
    Option(
        "swanstation_GPU_ChromaSmoothing24Bit",
        "FMV Chroma Smoothing",
        "true",
        {"false": "Off", "true": "On"},
        "Smooths color blocks in cutscenes.",
        restart=True,
    ),
    Option(
        "swanstation_Display_CropMode",
        "Crop Overscan",
        "Borders",
        {"None": "None", "Borders": "Borders", "Overscan": "Overscan"},
        "Removes black borders.",
        restart=True,
    ),
    Option(
        "swanstation_CPU_Overclock",
        "CPU Overclock",
        "100",
        {"100": "100%", "125": "125%", "150": "150%", "200": "200%"},
        _GLITCHES,
        restart=True,
    ),
    Option(
        "swanstation_BIOS_PatchFastBoot",
        "Skip BIOS Intro",
        "true",
        {"false": "Off", "true": "On"},
        "Skips the PlayStation boot logo.",
        restart=True,
    ),
    Option(
        "swanstation_Console_Region",
        "Console Region",
        "Auto",
        {"Auto": "Auto", "NTSC-U": "NTSC-U", "NTSC-J": "NTSC-J", "PAL": "PAL"},
        "Auto matches each game's region.",
        restart=True,
        rates={"NTSC-U": 59.8173, "NTSC-J": 59.8173, "PAL": 49.7468},
    ),
    Option(
        "tubeplay_controller",
        "Controller",
        "1",
        {"1": "Digital", "261": "DualShock"},
        "Some early games need Digital.",
        restart=True,
        controller=True,
    ),
    Option(
        "swanstation_ControllerPorts_MultitapMode",
        "Multitap Mode",
        "Disabled",
        {"Disabled": "Off", "Port1Only": "Port 1", "Port2Only": "Port 2", "BothPorts": "Both"},
        "For more than two players.",
        restart=True,
    ),
)
SATURN_OFFERED = (
    Option(
        "beetle_saturn_mesh_transparency",
        "Mesh Transparencies",
        "disabled",
        {"disabled": "Off", "enabled": "On"},
        "Blends checkerboard shadows and smoke.",
    ),
    Option(
        "beetle_saturn_horizontal_blend",
        "Horizontal Blend",
        "disabled",
        {"disabled": "Off", "enabled": "On"},
        "Blends striped dithering in hi-res.",
    ),
    Option(
        "beetle_saturn_region",
        "System Region",
        "Auto Detect",
        {
            "Auto Detect": "Auto",
            "North America": "NTSC-U",
            "Japan": "NTSC-J",
            "Europe": "Europe",
        },
        "Runs PAL games at 60 Hz.",
        restart=True,
        rates={"North America": 59.8265, "Japan": 59.8265, "Europe": 49.9201},
    ),
    Option(
        "beetle_saturn_cart",
        "Cartridge",
        "Auto Detect",
        {
            "Auto Detect": "Auto",
            "None": "None",
            "Backup Memory": "Backup RAM",
            "Extended RAM (1MB)": "1MB RAM",
            "Extended RAM (4MB)": "4MB RAM",
        },
        "RAM or save cartridge in the slot.",
        restart=True,
    ),
    Option(
        "tubeplay_controller",
        "Controller",
        "1",
        {"1": "Control Pad", "261": "3D Control Pad"},
        "3D Control Pad adds the analog stick.",
        restart=True,
        controller=True,
    ),
    Option(
        "beetle_saturn_multitap_port1",
        "6Player Adaptor",
        "disabled",
        {"disabled": "Off", "enabled": "On"},
        "For more than two players.",
        restart=True,
    ),
    Option(
        "beetle_saturn_analog_stick_deadzone",
        "Analog Deadzone",
        "0%",
        {"0%": "0%", "5%": "5%", "10%": "10%", "15%": "15%", "20%": "20%", "25%": "25%"},
        "Raise it if the 3D stick drifts.",
    ),
)
DREAMCAST_OFFERED = (
    Option(
        "reicast_internal_resolution",
        "Internal Resolution",
        "2560x1920",
        {"640x480": "1x", "1280x960": "2x", "2560x1920": "4x", "5120x3840": "8x"},
        "4x matches the 2560-dot super resolution.",
        restart=True,
    ),
    Option(
        "reicast_alpha_sorting",
        "Alpha Sorting",
        "per-triangle (normal)",
        {
            "per-strip (fast, least accurate)": "Per-Strip",
            "per-triangle (normal)": "Per-Triangle",
            "per-pixel (accurate)": "Per-Pixel",
        },
        "Per-Pixel fixes transparency glitches.",
        restart=True,
    ),
    Option(
        "reicast_cable_type",
        "Cable Type",
        "TV (Composite)",
        {"TV (Composite)": "TV (Composite)", "TV (RGB)": "TV (RGB)", "VGA": "VGA"},
        "Some games do not support VGA.",
        restart=True,
    ),
    Option(
        "reicast_region",
        "Region",
        "Default",
        {"Default": "Auto", "USA": "USA", "Japan": "Japan", "Europe": "Europe"},
        "Auto matches each game's region.",
        restart=True,
    ),
    Option(
        "reicast_broadcast",
        "Broadcast Standard",
        "Default",
        {"Default": "Auto", "NTSC": "NTSC", "PAL": "PAL"},
        "NTSC runs PAL games at 60 Hz.",
        restart=True,
        rates={"NTSC": 59.9453, "PAL": 50.0},
    ),
    Option(
        "reicast_anisotropic_filtering",
        "Anisotropic Filtering",
        "4",
        {"off": "Off", "2": "2x", "4": "4x", "8": "8x", "16": "16x"},
        "Sharper textures at steep angles.",
        restart=True,
    ),
    Option(
        "reicast_analog_stick_deadzone",
        "Analog Deadzone",
        "15%",
        {"0%": "0%", "5%": "5%", "10%": "10%", "15%": "15%", "20%": "20%", "25%": "25%"},
        "Raise it if the stick drifts.",
        restart=True,
    ),
)
