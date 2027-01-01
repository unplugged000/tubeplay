# Analog filters run in a shader pass of their own

Some players want the softness of a composite cable, or need it: Mega Drive games draw
dither that only turns into transparency when it blurs. The TV gets its picture through an
HDMI-to-VGA converter, so the cable no longer does this. tubeplay has horizontal filters
of its own (`tubeplay/data/filter.slang`), which run before `crt.slang` places and scales
the picture. We chose them over a general Blargg filter because they are measured against
a real SNES on this kind of converter, blend dither without false colour, and work for
every system.

## Considered options

- **The cores' own Blargg filters.** Offered as core options where a core has one. They
  widen the frame, exist only in some cores, and add false colour. On the Mega Drive,
  Composite draws stripes into a checkerboard dither, such as the light beams in Streets
  of Rage 2. That is the filter itself: it counts two pixels to a colour cycle, so a
  pattern of single pixels reads as colour.
- **RetroArch's general Blargg filter** (LGPL). As a software filter it cannot treat games
  that the graphics card draws, such as Nintendo 64 ones.
- **The average of each pixel and the one before.** It blends dither, but moves the picture
  half a pixel.
- **Filtering inside `crt.slang`.** One pass less, but it mixes two colour rules, because
  that one works in linear light. The PC's graphics card has time for a second pass.
