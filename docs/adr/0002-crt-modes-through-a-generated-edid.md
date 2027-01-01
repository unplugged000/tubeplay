# CRT modes come from a generated EDID, loaded only during a session

tubeplay generates an EDID that lists one CRT mode per game timing found in the Library.
An administrator helper gives it to the kernel at Start and removes it at Stop, or when the
last program that needs the TV has died (`Held` in `tubeplay/play/session.py`). The TV
guard keeps the TV output off outside sessions. We chose this because it is the only way
in which the target PC's drivers accept a 15 kHz mode, and because the HDMI port stays
usable for ordinary monitors.

## Limits from outside

Checked on NVIDIA's open kernel modules (branches 615 and 620) under GNOME on Wayland, and
on the real TV in December 2026:

- **Only modes from the EDID.** NVIDIA's driver takes no others from Wayland
  (`nvkms-modepool.c`: "Only EDID-provided modes are allowed"). It rejects custom modes of
  the compositor.
- **No 480i.** NVIDIA's driver rejects every interlaced mode from branch 595 on, and
  Intel's from Tiger Lake on. So 480-line games are blended to 240 lines.
- **Secure Boot** blocks `edid_override` in debugfs. The kernel's `drm.edid_firmware`
  setting still works, and can change at run time. `nvidia-drm` asks for both through the
  same function.
- **`nvidia-drm` takes an EDID of up to 16 blocks.** When a Library needs more modes than
  fit, the closest timings share one.

## Considered options

- **RetroArch's CRT SwitchRes.** It makes modes through X11, or needs the graphics card
  for itself. A GNOME session on Wayland offers neither.
