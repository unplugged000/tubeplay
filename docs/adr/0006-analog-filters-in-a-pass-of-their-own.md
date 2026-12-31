# Analog filters run in a shader pass of their own

**Accepted and built on 22 December 2026:** `tubeplay/data/filter.slang`, chosen on
the PC app's Picture page, and on the TV with Analog Filters in Settings
and with Settings in the in-game menu.

Some players want the softness of a composite cable, or need it: Mega Drive
games draw dither that only turns into transparency when it blurs. The TV gets
its picture through an HDMI-to-VGA converter, so the cable no longer does
this. tubeplay has horizontal filters of its own. They run in a RetroArch
shader pass of their own, before `crt.slang` places and scales the picture. We
chose them over a general Blargg filter because they are measured against a
real SNES on this kind of converter, blend dither without false colour, and
work for every system.

## The filters

| Filter | One-pixel dither | Colour | Meant for |
| --- | --- | --- | --- |
| Off (default) | stays | sharp | everything |
| SNES Composite | 70% stays | bleeds | a SNES over composite |
| Genesis Composite | blended | bleeds | a Mega Drive over composite |
| Genesis Notch + Low | blended at 320 pixels, 39% stays at 256 | sharp | Mega Drive dither, as an analog circuit does it |
| NTSC Notch + Low | 14% stays at 320 pixels, 51% at 256 | sharp | the brightness detail of real NTSC composite |

The last two model an analog circuit: a notch, at 3.36 MHz or at NTSC's own
3.58 MHz, and then a 4.2 MHz low-pass. NTSC Notch + Low comes close to a real
SNES over composite in stripes, edges and overshoot, without rainbows or dot
crawl. Its percentages, and those of Genesis Notch + Low, come from the models
of that circuit in `tools/filter_model.py`.

The percentages of these two count the dither's main frequency. Counted that way,
54% stays with SNES Composite. Its 70% is the difference between the lightest
and the darkest dots.

`tools/filter_model.py` has the filters in Python, worked out from their
definitions. `tools/shader_check.py` compares it with `filter.slang` in
RetroArch. The largest difference was 0.7 of 255 levels.

## Rules

- **Filter before scaling, on encoded RGB.** Linear light thins dark outlines
  and leaves grey streaks beside bright objects, whereas `crt.slang` averages
  lines in linear light, so the two steps stay separate.
- **Game-pixel vs time-domain filters:** the composite filters count in game
  pixels (256–384 px; 512 px frames use `wide` in `tools/filter_model.py`) and
  clamp within neighbour range. The two Notch + Low filters treat every line as
  640 time samples regardless of picture size or position, and keep their edge
  overshoot (~8.6% NTSC, ~10.1% Genesis). `tools/shader_check.py` checks these
  against `filter.slang`.
- **Mutual exclusion and eligibility:** filters are chosen per system, disabled
  on native higher-resolution cores, vertical games, active core cable filters
  (which win live and show as "Off: the core's own filter is on"), and active
  Edge-adaptive (FSR) scaling (`tests/test_filters.py`,
  `tests/test_properties.py`).

## Considered options

- **The cores' own Blargg filters.** Offered as core options where a core has
  one. They widen the frame, exist only in some cores, and add false colour.
  On the Mega Drive, Composite draws stripes into a checkerboard dither, such as
  the light beams in Streets of Rage 2: one line orange, the next one grey. That
  is the filter itself, and the core draws the same in RetroArch without tubeplay.
  It counts two pixels to a colour cycle, so a one-pixel pattern reads as colour,
  and the pattern swaps on every line. Genesis Composite and Genesis Notch + Low
  blend the same beams without that.
- **A general Blargg filter.** RetroArch has one as a software filter and as
  shaders, under the LGPL. The software filter cannot treat games that the GPU
  draws, such as Nintendo 64 ones.
- **The average of each pixel and the one before.** It blends dither, but
  moves the picture half a pixel.
- **Filtering inside `crt.slang`.** One pass less, but it mixes two colour
  rules and makes the line scaling harder to check. The PC's GPU has time
  for a second pass.

## Consequences

- A second pass costs time, and `native/display/tvlease.c` adapts to it. With Off, the pass
  is not there at all.
- The first pass draws as many columns as the picture has dots on the TV, so
  `crt.slang` only copies them. It keeps more than 8 bits per color in between.
- `native/libretro/coreoptions.c` tells tubeplay which value the core's own cable filter has.
  Only the core knows, because some options wait for the next start.
- `tools/shader_check.py` compares columns as well as lines.
