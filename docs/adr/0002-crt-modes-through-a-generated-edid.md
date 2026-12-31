# CRT modes come from a generated EDID, loaded only during a session

tubeplay generates an EDID that lists one CRT mode per game timing found in
the Library. An administrator helper gives it to the kernel as the EDID of
the TV output at Start and removes it at Stop, and the TV guard keeps that
output off outside sessions. We chose this because it is the only way the
target PC's drivers accept a 15 kHz mode, and because loading it per
session leaves the HDMI port usable for ordinary monitors.

## Driver limits behind the decision

Checked on NVIDIA open kernel modules (branches 615 and 620) under GNOME on
Wayland, with the HDMI port wired to the NVIDIA GPU. The driver enforces the
EDID-only rule below and rejects every interlaced mode.

- From Wayland, the NVIDIA driver accepts a mode only if it matches a timing
  in the display's EDID (`nvkms-modepool.c`: "Only EDID-provided modes are
  allowed"). Compositor custom modes are rejected.
- Modes listed in the EDID skip the driver's horizontal-sync range check.
- Secure Boot is on, so the kernel is locked down and refuses writes to
  debugfs, including `edid_override`. The kernel's other route still works:
  the `drm.edid_firmware` setting, which can change at run time and names a
  file under `/lib/firmware`. `nvidia-drm` asks the kernel for both through
  the same function.
- `nvidia-drm` accepts a replaced EDID of up to 2048 bytes (16 blocks),
  which fits 91 detailed timings beside the audio and HDMI blocks.
- The NVIDIA driver rejects every interlaced mode from branch 595 on. Intel's
  driver allows interlace only on display generations older than Tiger Lake.
  Neither a current NVIDIA driver nor Intel graphics from Tiger Lake on can
  send 480i.
- RetroArch's own CRT SwitchRes creates modes through X11 or needs exclusive
  control of the GPU. Neither is available in a GNOME Wayland session on this
  GPU.

## Consequences

- No 480i. 480-line games are blended to 240 lines by a shader.
- At most 91 CRT modes at once. When a Library needs more, the closest
  timings share a mode.
- Loading the EDID needs administrator rights via the standalone, root-owned,
  passwordless, stdlib-only helper (`tubeplay/crt/helper.py`, `python3 -I`),
  which enforces the 15 kHz line-rate window for the configured output
  (`tests/test_layers.py`, `tests/test_helper.py`, `tests/test_properties.py`).
- Confirmed on the real TV on 22 December 2026: the driver accepts the modes,
  and the EDID can be loaded and removed without a restart.
