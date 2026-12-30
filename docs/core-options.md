# Core options

Which core options tubeplay offers in the in-game menu, which ones it fixes,
and why. The lists are in
`tubeplay/games/option_lists.py`, and [design.md](design.md#core-options) explains how
they reach RetroArch and the cores.

The names and values are the cores' own: `tools/options_check.py` asks each
core that tubeplay downloads for its options.

## How to read the tables

- **Label** and **Values** are what the menu shows. They are the core's own names,
  shorter only where they do not fit. Two exceptions: VI filters sets four
  options at once, and Controller is not a core option. Off comes before On and
  small before large. `tubeplay/games/option_lists.py` states the defaults.
- **When** says when a change works. **Now**: in the running game.
  **Relaunch**: when the game starts the next time. The menu then adds
  "(Relaunch)" to the label, after its entry that starts the game again. Label and value have room for 42 characters.
- A row can set more than one core option.

Four rules for the code:

1. Write the fixed options last, so that a saved choice can never replace one.
2. Ignore a saved value that the core no longer has.
3. Region and Game Boy Model can decide the refresh rate. The lists state it, so
   that tubeplay picks the right CRT mode before the start, and never records
   such a rate as the game's own.
4. Never apply a **Relaunch** option to a running game. Two of them do harm:
   - Turning on Master System FM during Phantasy Star crashed the
     core, in all five runs.
   - The NTSC filters of the NES and Mega Drive cores announce a larger
     maximum picture. RetroArch then rebuilds its video driver. On a borrowed
     TV that can lose the TV, see
     [ADR 0005](adr/0005-games-borrow-the-tv-from-gnome.md).

## Offered

### Nintendo

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Color Palette | Default, FBX's NES Classic (fixed), FBX's Smooth, FBX's PVM Style D93, Nintendo RGB PPU | `fceumm_palette`: `default`, `nes-classic-fbx-fs`, `smooth-fbx`, `pvm-style-d93-fbx`, `rgb` | The console had no fixed colors. Each TV made its own. | Now |
| No Sprite Limit | Off, On | `fceumm_nospritelimit`: `disabled`, `enabled` | On reduces flicker. Some games use the limit for effects. | Now |
| Overclock | Off, 2x-Postrender, 2x-VBlank | `fceumm_overclocking`: `disabled`, `2x-Postrender`, `2x-VBlank` | For games that slow down when the screen is full. | Now |
| Turbo Enable | None, Player 1, Both | `fceumm_turbo_enable`: `None`, `Player 1`, `Both` | Rapid fire without tiring the thumb. | Now |
| Sound Quality | Low, High, Very High | `fceumm_sndquality`: `Low`, `High`, `Very High` | Cleaner sound. The PC has the power. | Now |
| NTSC Filter | Off, Composite, S-Video, RGB, Monochrome | `fceumm_ntsc_filter`: `disabled`, `composite`, `svideo`, `rgb`, `monochrome` | The softness of the original cable. | Relaunch |

### Super Nintendo

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Reduce Slowdown (Hack, Unsafe) | Off, Light, Compatible, Max | `snes9x_overclock_cycles`: `disabled`, `light`, `compatible`, `max` | For Gradius III, Super R-Type and similar. The core calls it unsafe: some games can crash. | Now |
| SuperFX Overclocking | 100%, 150%, 200%, 300% | `snes9x_overclock_superfx`: `100%`, `150%`, `200%`, `300%` | Smoother Star Fox and Yoshi's Island. Other games ignore it. | Now |
| Reduce Flickering (Hack, Unsafe) | Off, On | `snes9x_reduce_sprite_flicker`: `disabled`, `enabled` | Draws more sprites per line. | Now |
| Hi-Res Blending | Off, Merge, Blur | `snes9x_hires_blend`: `disabled`, `merge`, `blur` | Some games draw a see-through object as thin stripes in the 512-pixel mode, and rely on the TV to join them. A sharp RGB picture shows the stripes. Merge averages each pair of pixels, and is the default. It also softens text that a game draws in that mode: choose Off for that. | Now |
| Audio Interpolation | Gaussian, Sinc, None | `snes9x_audio_interpolation`: `gaussian`, `sinc`, `none` | Original is a little dull, as on the console. | Now |
| Console Region | Auto, NTSC | `snes9x_region`: `auto`, `ntsc` | Runs European games at 60 Hz, see [below](#options-that-change-the-size-or-the-rate). A few refuse to start. | Relaunch |
| Blargg NTSC Filter | Off, Composite, S-Video, RGB, RF, Monochrome | `snes9x_blargg`: `disabled`, `composite`, `s-video`, `rgb`, `rf`, `monochrome` | As above. | Now |

### Mega Drive, Sega CD

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Mega Drive/Genesis FM | MAME (YM2612), Nuked (YM2612), Nuked (YM3438) | `genesis_plus_gx_ym2612`: `mame (ym2612)`, `nuked (ym2612)`, `nuked (ym3438)` | The two exact chips sound different. They take 2 ms per frame here instead of 0.8 ms. | Now |
| Audio Filter | Off, Low-Pass | `genesis_plus_gx_audio_filter`: `disabled`, `low-pass` | The softer sound of the first console. | Now |
| CPU Speed | 100%, 125%, 150%, 200% | `genesis_plus_gx_overclock`: `100`, `125`, `150`, `200` | A faster processor. Can cause glitches. | Now |
| Remove Per-Line Sprite Limit | Off, On | `genesis_plus_gx_no_sprite_limit`: `disabled`, `enabled` | On reduces flicker, but breaks some pictures: Sonic's title screen draws him over the ribbon. | Now |
| System Region | Auto, NTSC-U, NTSC-J | `genesis_plus_gx_region_detect`: `auto`, `ntsc-u`, `ntsc-j` | Many cartridges change title or language with the console. Also runs European games at 60 Hz. | Relaunch |
| Controller | Automatic, 3 buttons, 6 buttons | Not a core option: RetroArch's device type 1, 257 or 513 for each player | A few older games misread a 6-button controller. | Relaunch |
| Blargg NTSC Filter | Off, Composite, S-Video, RGB, Monochrome | `genesis_plus_gx_blargg_ntsc_filter`: `disabled`, `composite`, `svideo`, `rgb`, `monochrome` | As above. | Relaunch |

Sega CD needs a BIOS of the chosen region.

### Sega Saturn

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Mesh Transparencies | Off, On | `beetle_saturn_mesh_transparency`: `disabled`, `enabled` | Blends checkerboard shadows and smoke that relied on composite blur. | Now |
| Horizontal Blend | Off, On | `beetle_saturn_horizontal_blend`: `disabled`, `enabled` | Blends striped dithering in hi-res modes (640/704). | Now |
| System Region | Auto, NTSC-U, NTSC-J, Europe | `beetle_saturn_region`: `Auto Detect`, `North America`, `Japan`, `Europe` | Runs European games at 60 Hz, or forces a region. | Relaunch |
| Cartridge | Auto, None, Backup RAM, 1MB RAM, 4MB RAM | `beetle_saturn_cart`: `Auto Detect`, `None`, `Backup Memory`, `Extended RAM (1MB)`, `Extended RAM (4MB)` | External RAM or save cartridge in the slot. | Relaunch |
| Controller | Control Pad, 3D Control Pad | Not a core option: RetroArch's device type 1 or 261 for each player | 3D Control Pad adds the analog stick for games such as NiGHTS. | Relaunch |
| 6Player Adaptor | Off, On | `beetle_saturn_multitap_port1`: `disabled`, `enabled` | More than two players (for example Saturn Bomberman). | Relaunch |
| Analog Deadzone | 0% to 25% | `beetle_saturn_analog_stick_deadzone` | For a 3D stick that drifts. | Now |

### Dreamcast

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Internal Resolution | 1x, 2x, 4x, 8x | `reicast_internal_resolution`: `640x480`, `1280x960`, `2560x1920`, `5120x3840` | 4x matches the 2560-dot super resolution, as on Nintendo 64. | Relaunch |
| Alpha Sorting | Per-Strip, Per-Triangle, Per-Pixel | `reicast_alpha_sorting`: `per-strip (fast, least accurate)`, `per-triangle (normal)`, `per-pixel (accurate)` | Per-Pixel fixes transparency sorting glitches. | Relaunch |
| Cable Type | TV (Composite), TV (RGB), VGA | `reicast_cable_type`: `TV (Composite)`, `TV (RGB)`, `VGA` | TV (Composite) works with every game; some games refuse VGA. | Relaunch |
| Region | Auto, USA, Japan, Europe | `reicast_region`: `Default`, `USA`, `Japan`, `Europe` | Auto matches each game's region. | Relaunch |
| Broadcast Standard | Auto, NTSC, PAL | `reicast_broadcast`: `Default`, `NTSC`, `PAL` | NTSC runs European games at 60 Hz. | Relaunch |
| Anisotropic Filtering | Off, 2x, 4x, 8x, 16x | `reicast_anisotropic_filtering`: `off`, `2`, `4`, `8`, `16` | Sharper textures at steep angles. | Relaunch |
| Analog Deadzone | 0% to 25% | `reicast_analog_stick_deadzone` | For a stick that drifts. | Relaunch |

### Master System

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Master System FM | Auto, Off, On | `genesis_plus_gx_ym2413`: `auto`, `disabled`, `enabled` | The Japanese console's second sound chip. Automatic leaves it off in Phantasy Star. | Relaunch |
| Remove Per-Line Sprite Limit | Off, On | `genesis_plus_gx_no_sprite_limit` | As on Mega Drive. | Now |
| System Region | Auto, NTSC-U, NTSC-J | `genesis_plus_gx_region_detect` | As on Mega Drive. | Relaunch |
| Blargg NTSC Filter | Off, Composite, S-Video, RGB, Monochrome | `genesis_plus_gx_blargg_ntsc_filter` | As above. | Relaunch |

### PC Engine, PC Engine CD

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Color Palette | RGB, Composite | `pce_palette`: `RGB`, `Composite` | The colors the console sent to a TV. A color table only: it does not soften the picture. | Now |
| No Sprite Limit | Off, On | `pce_nospritelimit`: `disabled`, `enabled` | On reduces flicker. Can cause glitches. | Now |
| CPU Overclock Multiplier | 1, 2, 4 | `pce_ocmultiplier`: `1`, `2`, `4` | A faster processor. Can cause glitches. | Now |
| Default Joypad Type | 2 Buttons, 6 Buttons | `pce_default_joypad_type_p1` and `_p2`: `2 Buttons`, `6 Buttons` | 6 for Street Fighter II. Other games can misbehave with 6. | Relaunch |
| CD Speed | 1, 2, 4 | `pce_cdspeed`: `1`, `2`, `4` | PC Engine CD only. Shorter loading. A few games have problems. | Now |
| CDDA Volume % | 100, 120, 150 | `pce_cddavolume`: `100`, `120`, `150` | PC Engine CD only. For music that is quiet next to the effects. | Now |

### Game Boy

| Label | Values | Core options | Why | When |
| --- | --- | --- | --- | --- |
| Game Boy Model | Game Boy, Super Game Boy, Game Boy Color | `mgba_gb_model`: `Game Boy`, `Super Game Boy`, `Game Boy Color`, with `mgba_sgb_borders`: `OFF`, `ON`, `OFF` | Super Game Boy adds its frame and colors and fills a 4:3 screen. | Relaunch |
| Game Boy Palette | Grayscale, DMG Green, GB Pocket, GB Light | `mgba_gb_colors`: `Grayscale`, `DMG Green`, `GB Pocket`, `GB Light` | The color of the original screen. Works only with the type Game Boy. | Relaunch |
| Interframe Blending | Off, Smart, Simple | `mgba_interframe_blending`: `OFF`, `mix_smart`, `mix` | Some games flicker objects to make them see-through, and rely on the slow screen. | Now |
| Skip BIOS Intro | Off, On | `mgba_skip_bios`: `OFF`, `ON` | Matters only with the Game Boy BIOS files. | Relaunch |

### Game Boy Color, Game Boy Advance

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Color Correction | Off, then Game Boy Color or Game Boy Advance | `mgba_color_correction`: `OFF`, then `GBC` or `GBA` | Games were drawn for a dull screen and look too strong on a TV. | Now |
| Interframe Blending | Off, Smart, Simple | As on Game Boy | As on Game Boy. | Now |
| Skip BIOS Intro | Off, On | As on Game Boy | As on Game Boy. | Relaunch |
| Game Boy Player Rumble (GBA only) | Off, On | `mgba_force_gbp`: `OFF`, `ON` | For the few games made for the Game Boy Player. Can cause flicker or lag in them. | Relaunch |

### Nintendo 64

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Upscaling factor | 1x, 2x, 4x, 8x | `mupen64plus-parallel-rdp-upscaling`: `1x`, `2x`, `4x`, `8x` | 4x matches the 2560-dot super resolution, and is the default. See [Higher resolution](design.md#higher-resolution). | Relaunch |
| Synchronous RDP | Off, On | `mupen64plus-parallel-rdp-synchronous`: `False`, `True` | Off runs the graphics in parallel. In single 20-second runs, Perfect Dark's slowest frame took 15 ms instead of 111, and Battle for Naboo's 18 instead of 93. Games that read the picture back, for photos or effects, can go wrong. On by default. | Relaunch |
| Player 1 Pak | Memory, Rumble, None | `mupen64plus-pak1`: `memory`, `rumble`, `none` | Some games save only on the memory pak. Others rumble. | Relaunch |
| VI filters | Off, On | `mupen64plus-parallel-rdp-vi-aa`, `-vi-bilinear`, `-dither-filter` and `-divot-filter`: all `True`, or all `False` | The console softens its picture. Off is sharper and shows jagged edges and dots. | Relaunch |
| Crop overscan | Off, 4, 8, 12, 14, 16 | `mupen64plus-parallel-rdp-overscan`: `0`, `4`, `8`, `12`, `14`, `16` | Some games draw a smaller picture with black around it, which a TV shows at the sides. Banjo-Kazooie's covers 89% of the width and 213 lines, and Super Mario 64's 98% and 226 lines. The crop takes this many lines off the top and the bottom, and a third more of the console's pixels off the left and the right. The rest is stretched to the full width. The lines stay where they are, so everything looks wider: by 13% with 14. In Banjo-Kazooie, 14 also cuts about 4 of the game's own pixels at the right, because its black sides are 20 and 15 pixels wide. Meant for single games. | Relaunch |
| Analog Deadzone | 5%, 10%, 15%, 20%, 25% | `mupen64plus-astick-deadzone` | For a stick that drifts, or one that reacts late. | Relaunch |

In gopher64, the second emulator, four of these are offered: Upscaling factor, Player 1 Pak
(Memory or Rumble), Crop overscan and Analog Deadzone. They have the same values and defaults,
and are kept apart from the core's. Two work in another way:

- **Player 1 Pak**: gopher64 always starts with the Memory Pak. For Rumble, tubeplay presses
  its key for the next pak 10 seconds after the start, when games read the controller. In dry
  runs of six games on 29 December 2026 that worked in all of them. Loading a save state
  before that leaves the pak that the state was saved with.
- **Crop overscan** makes the picture wider by the same share, and leaves the lines at the top
  and the bottom.

### Arcade, Neo-Geo

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| CPU clock | 100%, 125%, 150%, 200% | `fbneo-cpu-speed-adjust`: `100%`, `125%`, `150%`, `200%` | For Metal Slug 2 and similar. | Now |
| Neo-Geo mode (Neo-Geo only) | MVS Europe, AES Europe, UniBIOS | `fbneo-neogeo-mode`: `MVS_EUR`, `AES_EUR`, `UNIBIOS` | AES (home console) gives the game's own option menu instead of coins. UniBIOS has cheats and settings, and needs its file inside `neogeo.zip`. | Relaunch |
| Difficulty, Lives, Bonus Life, Extend, Free Play, Allow Continue, Demo Sound, Autofire, Language | From the core | `fbneo-dipswitch-<game>-<name>` | The switches inside the machine. A game shows those that it has. | Relaunch |

The switches differ per game, and the core names them only while it loads one.
`native/libretro/coreoptions.c` picks them by name at that moment. Arcade and
Neo-Geo games have many kinds of switches; some start a test menu, freeze the
game or turn the picture, so only the common harmless ones are offered.

### Arcade (MAME)

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| CPU Overclock | 100%, 125%, 150%, 200% | `mame_cpu_overclock`: `default`, `125`, `150`, `200` | Reduces slowdown in heavy arcade boards. Can cause glitches. | Relaunch |
| Joystick 4-way | Off, 4-Way, Strict, Q*bert | `mame_mame_4way_enable`: `disabled`, `4way`, `strict`, `qbert` | Locks diagonals on an 8-way stick for 4-way games such as Pac-Man and Q*bert. | Relaunch |

### Neo-Geo CD

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Console Region | USA, Europe, Japan | `neocd_region`: `USA`, `Europe`, `Japan` | Sets the language. The core's own default is Japan. | Relaunch |
| Skip CD Loading | Off, On | `neocd_loadskip`: `Off`, `On` | Loading on this console is long. | Relaunch |
| CPU Overclock | 100%, 125%, 150% | `neocd_cpu_overclock`: `100%`, `125%`, `150%` | As on Neo-Geo. | Relaunch |

### PlayStation

Runs on SwanStation (Vulkan). Memory card 1 uses the standard 128 KB libretro `.srm` format.

| Label | Values | Core option | Why | When |
| --- | --- | --- | --- | --- |
| Internal Resolution | 1x, 2x, 4x, 8x | `swanstation_GPU_ResolutionScale`: `1`, `2`, `4`, `8` | 4x fills the 2560-dot super resolution and smooths 3D edges into 240 lines. | Relaunch |
| PGXP Geometry | Off, On | `swanstation_GPU_PGXPEnable` (with `-PGXPCulling`, `-PGXPTextureCorrection` and `-PGXPPreserveProjFP`): `false`, `true` | Fixes wobbling polygons, warping textures, and distant projection jitter. On by default. | Relaunch |
| PGXP Vertex Cache | Off, On | `swanstation_GPU_PGXPVertexCache`: `false`, `true` | Keeps sub-pixel vertices across RAM copies. Can glitch some games. | Relaunch |
| PGXP CPU Mode | Off, On | `swanstation_GPU_PGXPCPU`: `false`, `true` | Tracks sub-pixel precision on the CPU for stubborn wobble. Can break some games. | Relaunch |
| PGXP Depth Buffer | Off, On | `swanstation_GPU_PGXPDepthBuffer`: `false`, `true` | Hardware Z-buffer to fix overlapping polygons. Can break overlays in some games. | Relaunch |
| True Color (24-bit) | Off, On | `swanstation_GPU_TrueColor`: `false`, `true` | 24-bit 3D rendering without 15-bit color banding or dithering. On by default. | Relaunch |
| Antialiasing | Off, 2x MSAA, 4x MSAA, 8x MSAA, 4x SSAA | `swanstation_GPU_MSAA`: `1`, `2`, `4`, `8`, `4-ssaa` | Smooths 3D polygon edges. 4x MSAA by default. | Relaunch |
| Downsampling | Off, Box, Adaptive | `swanstation_GPU_DownsampleMode`: `Disabled`, `Box`, `Adaptive` | Adaptive keeps 2D sprites sharp while downsampling 3D to 1x. | Relaunch |
| Texture Filtering | Nearest, Bilinear, JINC2, xBR | `swanstation_GPU_TextureFilter`: `Nearest`, `Bilinear`, `JINC2`, `xBR` | Nearest keeps crisp original textures. | Relaunch |
| FMV Chroma Smoothing | Off, On | `swanstation_GPU_ChromaSmoothing24Bit`: `false`, `true` | Reduces color blockiness in 24-bit MDEC cutscenes. On by default. | Relaunch |
| Crop Overscan | None, Borders, Overscan | `swanstation_Display_CropMode`: `None`, `Borders`, `Overscan` | Removes black borders. Borders by default. | Relaunch |
| CPU Overclock | 100%, 125%, 150%, 200% | `swanstation_CPU_Overclock`: `100`, `125`, `150`, `200` | Reduces slowdown in heavy games. Can cause glitches. | Relaunch |
| Skip BIOS Intro | Off, On | `swanstation_BIOS_PatchFastBoot`: `false`, `true` | Skips the Sony / PlayStation boot logo. On by default. | Relaunch |
| Console Region | Auto, NTSC-U, NTSC-J, PAL | `swanstation_Console_Region`: `Auto`, `NTSC-U`, `NTSC-J`, `PAL` | Auto matches each game's region; NTSC-U/J runs PAL games at 60 Hz. | Relaunch |
| Controller | Digital, DualShock | Not a core option: RetroArch's device type 1 or 261 for each player | Sticks and rumble. Some early games accept only Digital. | Relaunch |
| Multitap Mode | Off, Port 1, Port 2, Both | `swanstation_ControllerPorts_MultitapMode`: `Disabled`, `Port1Only`, `Port2Only`, `BothPorts` | More than two players. | Relaunch |

## Fixed

tubeplay sets these for every game, in `tubeplay/games/option_lists.py`.

| System | Option and value | Why |
| --- | --- | --- |
| Nintendo | The four `fceumm_overscan_*` = `0` | All 240 lines. Each step removes 4 lines or columns. |
| Nintendo | `fceumm_region` = `Auto` | PAL and Dendy change the rate to 50 Hz. |
| Super Nintendo | `snes9x_overscan` = `auto` | Shows 224 or 239 lines, as the game asks. The core's default cuts 239-line games, such as Tetris & Dr. Mario, to 224 lines. |
| Super Nintendo | `snes9x_mode7_hires` = `disabled` | An upscaler. The `_hv` values also double the lines. |
| Mega Drive, Sega CD, Master System | `genesis_plus_gx_overscan` = `disabled`, `genesis_plus_gx_left_border` = `disabled` | Borders give 240 lines and up to 348 pixels, so the game gets smaller. Cutting a border stretches the rest. |
| Mega Drive, Sega CD | `genesis_plus_gx_render` = `double field` | Steady 448-line games, which the line blend handles. With `single field`, the core sends a different half of the lines each frame, as in Sonic 2's two-player mode, and the picture shakes. The core's own description says the opposite. |
| Mega Drive, Sega CD, Master System | `genesis_plus_gx_vdp_mode` = `auto`, `genesis_plus_gx_frameskip` = `disabled` | 50 Hz, and lost frames. |
| Sega CD | `genesis_plus_gx_system_bram` = `per bios`, `genesis_plus_gx_cart_bram` = `per cart`, `genesis_plus_gx_cd_latency` = `enabled` | The core's default save files. Some games crash without the delay. |
| Sega Saturn | `beetle_saturn_initial_scanline` = `0`, `beetle_saturn_last_scanline` = `239`, `beetle_saturn_initial_scanline_pal` = `16`, `beetle_saturn_last_scanline_pal` = `271`, `beetle_saturn_horizontal_overscan` = `0` | All 240 NTSC lines, 256 PAL lines without overscan edges, and full width. |
| Sega Saturn | `beetle_saturn_deinterlacer` = `weave`, `beetle_saturn_autortc` = `enabled`, `beetle_saturn_save_method` = `libretro` | Whole 480-line pictures for the line blend, automatic clock, and `.srm` saves. |
| Dreamcast | `reicast_vblank_pacing` = `enabled`, `reicast_detect_vsync_swap_interval` = `disabled`, `reicast_auto_skip_frame` = `disabled`, `reicast_frame_skipping` = `disabled` | Steady 60 Hz pacing on the borrowed TV without double-speed 30 fps games or dropped frames. |
| Dreamcast | `reicast_widescreen_hack` = `disabled`, `reicast_widescreen_cheats` = `disabled`, `reicast_screen_rotation` = `horizontal` | 4:3 picture on the CRT. |
| Dreamcast | `reicast_per_content_vmus` = `VMU A1`, `reicast_enable_dsp` = `enabled`, `reicast_threaded_rendering` = `disabled`, `reicast_hle_bios` = `disabled`, `reicast_oit_abuffer_size` = `1GB` | Per-game VMU in `saves/sega_dc`, accurate DSP, synchronous rendering for clean vblank pacing and accurate frame timing in `tvlease.c`, real BIOS when present, and room for per-pixel alpha sorting at 4x. |
| PC Engine, PC Engine CD | `pce_h_overscan` = `disabled`, `pce_scaling` = `auto`, `pce_initial_scanline` = `3`, `pce_last_scanline` = `242` | The same shape in every game, and always 240 lines. Otherwise the core crops each game differently: 320, 328, 336 or 352 pixels for the same dot size. |
| PC Engine, PC Engine CD | `pce_disable_softreset` = `enabled` | Select+Start opens tubeplay's menu. Without this, the game resets when Start goes down first. |
| PC Engine CD | `pce_cdbios` = `System Card 3`, `pce_arcadecard` = `enabled` | Runs the most games. |
| Game Boy, Color, Advance | `mgba_frameskip` = `disabled` | Lost frames. |
| Game Boy Color, Advance | `mgba_sgb_borders` = `OFF`, `mgba_gb_model` = `Autodetect` | A Super Game Boy frame does not belong there. |
| Nintendo 64 | `mupen64plus-rdp-plugin` = `parallel`, `mupen64plus-rsp-plugin` = `parallel`, `mupen64plus-parallel-rdp-deinterlace-method` = `Weave` | The accurate renderer, and both fields for the line blend. |
| Nintendo 64 | `mupen64plus-Framerate` = `Original` | Changes the pace of frames. |
| Nintendo 64 | `mupen64plus-FrameDuping` = `True` | A game that draws 30 pictures a second shows each one for two refreshes. With `False`, only the sound sets the pace: in dry runs of two Banjo-Kazooie demo scenes on 24 December 2026, 16% to 23% of the pictures stayed for one refresh too few or too many, and 1% with `True`. |
| Arcade, Neo-Geo | `fbneo-vertical-mode`, `fbneo-force-60hz`, `fbneo-frameskip-type` = `disabled`, `fbneo-fixed-frameskip` = `0` | Rotation changes the size, 60 Hz changes the speed of Neo-Geo (59.18 Hz), and frameskip loses frames. |
| Arcade, Neo-Geo | `fbneo-diagnostic-input` = `Hold Start + A + B` | No test menu by accident. By the core's default, holding Start opens the operator's test menu. |
| Arcade (MAME) | `mame_throttle`, `mame_alternate_renderer`, `mame_autoloadfastforward`, `mame_boot_to_bios`, `mame_boot_to_osd`, `mame_read_config`, `mame_write_config`, `mame_mame_paths_enable`, `mame_auto_save`, `mame_softlists_enable`, `mame_softlists_auto_media`, `mame_cheats_enable` = `disabled`; `mame_rotation_mode` = `libretro`; `mame_saves` = `game`; `mame_thread_mode` = `enabled` | Native arcade resolution, RetroArch vertical rotation, TV-paced frames without internal throttling or fast-forward bursts, per-game saves, and MAME worker threads so 3D boards stay inside the 16.7 ms budget. |
| Neo-Geo CD | `neocd_per_content_saves` = `Off`, `neocd_overscan_h` = `8` | One save file for all games. 304 pixels wide, as Neo-Geo games are in FBNeo. |
| Neo-Geo CD | `neocd_cdspeedhack` = `Off` | The core's own default. It names another one in the oldest way of announcing options, which `native/libretro/coreoptions.c` asks for. The defaults of the other cores are the same in both. |
| PlayStation | `swanstation_GPU_Renderer` = `Vulkan`, `swanstation_GPU_ShaderPrecompile` = `Enabled`, `swanstation_GPU_DisableInterlacing` = `true`, `swanstation_GPU_WidescreenHack` = `false`, `swanstation_Display_AspectRatio` = `4:3`, `swanstation_Display_ShowOSDMessages` = `false` | Vulkan renderer with boot-time shader precompilation, progressive 480-line frames for the line blend, 4:3 picture, and no core messages on the TV. |
| PlayStation | `swanstation_MemoryCards_Card1Type` = `Libretro`, `swanstation_MemoryCards_UsePlaylistTitle` = `true`, `swanstation_Main_ApplyGameSettings` = `true`, `swanstation_Main_RunaheadFrameCount` = `0`, `swanstation_Controller_EnableRumble` = `true` | Standard `.srm` saves shared across M3U discs, built-in per-game fixes, tubeplay-managed latency, and rumble. |

tubeplay ignores the aspect ratio options of every core. It sets the shape
itself.

## Left out

- **Volume of single sound channels, equalizers and sample rates.** Mixing
  tools.
- **Hiding picture layers, debug switches, memory filling, lock-up emulation.**
  Tools for developers.
- **Speed hacks and threads.** Made for slow devices. Some break games.
- **Light guns.** They need a gun that works on this TV. The options are the
  crosshair, the trigger and the aim offset, and every one also needs another
  device type on a port.
- **Opposite directions at once, mouse speed, solar sensor.** Too rare.
- **GLideN64 and Angrylion options on Nintendo 64.** tubeplay uses
  ParaLLEl-RDP, which ignores them. That is 50 of the core's 85 options.

## Options that change the size or the rate

tubeplay picks the CRT mode before the game starts. The scaling shader reads
the frame size on every frame, so a new width or line count needs no new mode
as long as it is at most 240 lines, or 480 with the line blend.

| Option | Frame size | Rate | What tubeplay must do |
| --- | --- | --- | --- |
| NTSC filter, Nintendo | 256x240 becomes 602x240 | Same | Nothing |
| NTSC filter, Super Nintendo | 602 wide in every mode, with 224, 239 or 448 lines | Same | Nothing. The core still reports 256. |
| NTSC filter, Mega Drive | 320 becomes 640, 256 becomes 602. Lines stay 224 or 448. | Same | Nothing |
| NTSC filter, Master System | 256x192 becomes 602x192 | Same | Nothing |
| Hi-Res Blending, Super Nintendo | Merge: always 256 wide. Off and Blur: 512 wide while the game uses its 512-pixel mode. | Same | Nothing |
| Region, Super Nintendo | Same | European games: 50.007 becomes 60.099 Hz | Use the stated rate |
| Region, Mega Drive and Master System | Same | European games: 49.701 becomes 59.923 Hz | Use the stated rate |
| System Region, Sega Saturn | Same | NTSC-U/J: 59.8265 Hz, Europe: 49.9201 Hz | Use the stated rate |
| Broadcast Standard, Dreamcast | Same | NTSC: 59.9453 Hz, PAL: 50.0 Hz | Use the stated rate |
| Internal Resolution, Dreamcast | 640x480 to 5120x3840 (1x to 8x) | Same | `crt.slang` scales down to 240 TV lines |
| Upscaling factor, Nintendo 64 | 640x240/480 to 5120x1920/3840 (1x to 8x) | Same | `crt.slang` scales down to 240 TV lines |
| Super Game Boy | 160x144 becomes 256x224 | 59.728 becomes 61.168 Hz | Use the stated rate, and see below |
| Internal Resolution, PlayStation | 256/320/512/640 wide scaled by 1x to 8x; height scaled by 1x to 8x (240 to 1920+) | Same | `progressive_lines` and `crt.slang` scale down to 240 TV lines |
| Console Region, PlayStation | Same | NTSC-U/J: 59.8173 Hz, PAL: 49.7468 Hz | Use the stated rate |

- **European games** run at 50 Hz. The TV limits stop at 55 Hz by default, so
  such a game gets a 55 Hz mode, which does not match it. With a lowest refresh
  rate of 49 in the PC app, it gets a 50 Hz mode.
- **Super Game Boy.** The core draws 256x224 for every game, with or without a
  frame of its own. tubeplay places it like a TV system's picture. Its rate
  does not fit the line rate, so the closest CRT mode is 60.58 Hz and the game
  runs 1% slower than on a Super Game Boy.
- **Not `Autodetect`.** With it, a game that supports the Super Game Boy runs at
  61.168 Hz, without the frame, and ignores the palette. The type Game Boy
  gives 59.728 Hz and the palette.

## Options that imitate a video cable

tubeplay's own analog filters are off while one of these is on. `cable` marks them
in `tubeplay/games/option_lists.py`.

| Core | Option | Values that count as on |
| --- | --- | --- |
| fceumm | `fceumm_ntsc_filter` | `composite`, `svideo`, `rgb`, `monochrome` |
| snes9x | `snes9x_blargg` | `composite`, `s-video`, `rgb`, `rf`, `monochrome` |
| genesis_plus_gx | `genesis_plus_gx_blargg_ntsc_filter` | `composite`, `svideo`, `rgb`, `monochrome` |

The value for S-Video is `s-video` in snes9x and `svideo` in the other two.

No other core has one: not mednafen_pce, mgba, mupen64plus_next, fbneo, mame,
swanstation, mednafen_saturn, flycast or neocd. Three options sound like one and are not:

- `pce_palette` = `Composite` changes colors only. Every color became exactly
  one other color in the test.
- `fceumm_palette` has values such as `composite-direct-fbx` and
  `ntsc-hardware-fbx`. They are color tables too.
- `fceumm_sndlowpass`, "Audio RF Filter", changes only the sound.

### Options that blend or soften in another way

Not cable filters: tubeplay's analog filters stay on with them.

| Core | Option | What it does |
| --- | --- | --- |
| snes9x | `snes9x_hires_blend` = `merge` | In 512-pixel modes, replaces each pair of pixels by its average. The frame becomes 256 wide. Offered above as Hi-Res Blending, and the default. |
| snes9x | `snes9x_hires_blend` = `blur` | In 512-pixel modes, averages each pixel with the one on its left. The frame stays 512 wide. |
| snes9x | `snes9x_mode7_hires_bilinear` | Smooths enlarged Mode 7 backgrounds. Works only with the Mode 7 upscaler, which is fixed off. |
| genesis_plus_gx | `genesis_plus_gx_lcd_filter` | Mixes in earlier frames, like the Game Gear's screen. |
| mgba | `mgba_interframe_blending` | Mixes each frame with earlier ones, like a handheld's screen. Offered above as Interframe Blending. |
| mednafen_pce | `pce_hires_blend` | Blends neighboring pixels in the 512-pixel mode, in 8 strengths. |
| mupen64plus_next | `mupen64plus-parallel-rdp-vi-aa`, `-vi-bilinear`, `-dither-filter`, `-divot-filter` | The console's own output filters, on by default. Offered above as VI filters. |
| mupen64plus_next | `mupen64plus-parallel-rdp-downscaling` | Shrinks a higher internal resolution, which smooths edges. Left at the core's default. |

## Decisions

1. **Defaults: the cores' own**, except where `tubeplay/games/option_lists.py` states
   another.
2. **A Game Boy starts as a plain Game Boy.** That keeps the exact rate. Super
   Game Boy is an option.
3. **European games do not switch to 60 Hz by themselves.** A TV that shows a
   real 50 Hz signal gets one, with a lowest refresh rate of 49 in the PC
   app. Region offers 60 Hz.
4. **Choices are saved per system, and per game on request**: Core Options,
   Change for This Game.
5. **Names: the cores' own**, so that advice on the web fits the menu.
6. **Super Nintendo Hi-Res Blending starts as Merge**, which is not the core's
   default. Its row above says why.
