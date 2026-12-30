#version 450

// Places a game's picture inside the CRT mode, one TV line at a time.
//
// The viewport covers the whole CRT mode. A TV line that covers exactly one
// game line shows it unchanged. A TV line that covers more, or parts of two,
// shows their average, weighted by coverage, in linear light. The game's size
// is read on every frame, so a game can change it at any time. The same holds
// for the dots of a line, when the picture is wider than the area.
//
// A core that renders in a higher resolution delivers several rows and columns
// for each pixel of the game. TP_NATIVE_W tells how many: it is the width that
// the core delivers without that.
//
// With TP_SHARP, a picture with fewer lines than the game keeps most game lines
// exact. Here and there one TV line shows two whole game lines, averaged.
//
// With TP_SCALE = 1, a picture with more lines than the game (a handheld shown
// full screen) uses 4-tap vertical Lanczos-2 with anti-ringing clamping and 1D
// vertical contrast adaptive sharpening instead of box averaging.
//
// A vertical arcade game arrives lying on its side. RetroArch stands it upright
// after this pass: it turns what this pass draws by a quarter, a half or three
// quarters, anticlockwise, and gives this pass a screen that lies on its side
// too, 240 dots wide and 2560 lines tall. So this pass works out where each of
// its dots ends up on the TV, and which part of the game belongs there.

layout(push_constant) uniform Push
{
   vec4 OutputSize;
   vec4 SourceSize;
   uint Rotation;
   float TP_AREA_X;
   float TP_AREA_Y;
   float TP_AREA_W;
   float TP_AREA_H;
   float TP_WIDTH;
   float TP_LINES;
   float TP_SHARP;
   float TP_NATIVE_W;
   float TP_SCALE;
} params;

#pragma parameter TP_AREA_X "Picture area left (dots)" 0.0 -4096.0 4096.0 1.0
#pragma parameter TP_AREA_Y "Picture area top (lines)" 0.0 -288.0 288.0 1.0
#pragma parameter TP_AREA_W "Picture area width (dots)" 2560.0 64.0 4096.0 1.0
#pragma parameter TP_AREA_H "Picture area height (lines)" 240.0 64.0 288.0 1.0
#pragma parameter TP_WIDTH "Picture width (share of the area)" 1.0 0.1 1.0 0.0001
#pragma parameter TP_LINES "Picture height (lines, 0 = the game's)" 0.0 0.0 288.0 1.0
#pragma parameter TP_SHARP "Merge whole lines when there are too many" 0.0 0.0 1.0 1.0
#pragma parameter TP_NATIVE_W "Core's width at 1x (0 = it has no other)" 0.0 0.0 1024.0 1.0
#pragma parameter TP_SCALE "Sharp vertical upscaling (0=Box, 1=Lanczos+CAS)" 0.0 0.0 1.0 1.0

layout(std140, set = 0, binding = 0) uniform UBO
{
   mat4 MVP;
} global;

#pragma stage vertex
layout(location = 0) in vec4 Position;
layout(location = 1) in vec2 TexCoord;
layout(location = 0) out vec2 vTexCoord;

void main()
{
   gl_Position = global.MVP * Position;
   vTexCoord = TexCoord;
}

#pragma stage fragment
layout(location = 0) in vec2 vTexCoord;
layout(location = 0) out vec4 FragColor;
layout(set = 0, binding = 2) uniform sampler2D Source;

// Lines above this count come from a 480-line signal and are blended in pairs.
const float TALL = 300.0;

vec3 game_pixel(float x, float y)
{
   vec2 at = clamp(vec2(x, y), vec2(0.0), params.SourceSize.xy - 1.0);
   return textureLod(Source, (at + 0.5) * params.SourceSize.zw, 0.0).rgb;
}

vec3 to_linear(vec3 c) { return pow(c, vec3(2.2)); }
vec3 to_signal(vec3 c) { return pow(c, vec3(1.0 / 2.2)); }

// Rounding errors stay below this part of a pixel, also in a source 5120 wide.
const float NEAR = 0.002;
const float PI = 3.14159265359;

// Exact horizontal coverage on one source row, in linear light.
vec3 row_linear(float left, float right, float row)
{
   float first = floor(left + NEAR);
   if (right < first + 1.0 + NEAR)
      return to_linear(game_pixel(first, row));
   vec3 sum = vec3(0.0);
   float weights = 0.0;
   for (float column = first; column < right - NEAR; column += 1.0)
   {
      float weight = min(right, column + 1.0) - max(left, column);
      sum += weight * to_linear(game_pixel(column, row));
      weights += weight;
   }
   return sum / max(weights, 1e-6);
}

// The average of a box of the source, in pixels, weighted by coverage.
vec3 covered(float left, float right, float top, float bottom)
{
   vec2 first = floor(vec2(left, top) + NEAR);
   if (right < first.x + 1.0 + NEAR && bottom < first.y + 1.0 + NEAR)
      return game_pixel(first.x, first.y);
   vec3 sum = vec3(0.0);
   float weights = 0.0;
   for (float row = first.y; row < bottom - NEAR; row += 1.0)
   {
      float height = min(bottom, row + 1.0) - max(top, row);
      sum += height * row_linear(left, right, row);
      weights += height;
   }
   return to_signal(sum / max(weights, 1e-6));
}

float lanczos2(float d)
{
   float x = abs(d);
   if (x < 1e-5)
      return 1.0;
   if (x >= 2.0)
      return 0.0;
   float px = PI * x;
   return (sin(px) / px) * (sin(0.5 * px) / (0.5 * px));
}

// 4-tap vertical Lanczos-2 in linear light with anti-ringing clamp.
vec3 vertical_lanczos_ar(float left, float right, float y, float shown_y, float lines)
{
   float cy = clamp(y, 0.0, lines - 1.0);
   float sy = (cy + 0.5) * shown_y / lines - 0.5;
   float base = floor(sy);
   float f = sy - base;
   vec3 c0 = row_linear(left, right, base - 1.0);
   vec3 c1 = row_linear(left, right, base);
   vec3 c2 = row_linear(left, right, base + 1.0);
   vec3 c3 = row_linear(left, right, base + 2.0);
   float w0 = lanczos2(-1.0 - f);
   float w1 = lanczos2(-f);
   float w2 = lanczos2(1.0 - f);
   float w3 = lanczos2(2.0 - f);
   vec3 value = (w0 * c0 + w1 * c1 + w2 * c2 + w3 * c3) / (w0 + w1 + w2 + w3);
   return clamp(value, min(c1, c2), max(c1, c2));
}

// 1D vertical Contrast Adaptive Sharpening in linear light.
// Adapted from AMD FidelityFX CAS (MIT License):
//
// Copyright (c) 2019-2021 Advanced Micro Devices, Inc. All rights reserved.
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.  IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
// THE SOFTWARE.
vec3 cas_vertical(vec3 up, vec3 mid, vec3 dn, float peak)
{
   vec3 mn = min(min(up, mid), dn);
   vec3 mx = max(max(up, mid), dn);
   vec3 amp = sqrt(clamp(min(mn + 0.06, 1.06 - mx) / max(mx, vec3(0.06)), 0.0, 1.0));
   vec3 w = amp * (-peak);
   return clamp((mid + w * (up + dn)) / (1.0 + 2.0 * w), vec3(0.0), vec3(1.0));
}

void main()
{
   FragColor = vec4(0.0, 0.0, 0.0, 1.0);
   vec2 source = params.SourceSize.xy;
   vec2 drawn = floor(vTexCoord * params.OutputSize.xy);
   vec2 last = params.OutputSize.xy - 1.0;

   // Quarter turns, anticlockwise, that RetroArch gives this pass's picture.
   uint turns = params.Rotation % 4u;
   bool upright = turns == 1u || turns == 3u;
   // The dot and the line of the TV where this one ends up.
   vec2 dot_at = drawn;
   if (turns == 1u)
      dot_at = vec2(drawn.y, last.x - drawn.x);
   else if (turns == 2u)
      dot_at = last - drawn;
   else if (turns == 3u)
      dot_at = vec2(last.y - drawn.y, drawn.x);
   // The source's columns and rows as they stand on the TV.
   vec2 shown = upright ? source.yx : source.xy;

   // How many rows of the source make one line of the game.
   float rows = 1.0;
   if (params.TP_NATIVE_W > 0.5)
      rows = max(1.0, floor(exp2(floor(log2(source.x / params.TP_NATIVE_W) + 0.5)) + 0.5));
   float game_lines = shown.y / rows;

   float lines = params.TP_LINES;
   if (lines < 1.0)
      // A game that stands upright is tall because its screen was, not
      // because its signal had 480 lines.
      lines = game_lines > TALL && !upright ? ceil(game_lines * 0.5) : game_lines;
   lines = min(lines, params.TP_AREA_H);
   float width = floor(params.TP_AREA_W * params.TP_WIDTH + 0.5);
   if (upright)
      // TP_WIDTH is for a picture as tall as the area. A shorter one keeps its shape.
      width = floor(width * lines / params.TP_AREA_H + 0.5);

   float x = dot_at.x - params.TP_AREA_X - floor((params.TP_AREA_W - width) * 0.5);
   float y = dot_at.y - params.TP_AREA_Y - floor((params.TP_AREA_H - lines) * 0.5);
   if (x < 0.0 || y < 0.0 || x >= width || y >= lines)
      return;

   float left = x * shown.x / width;
   float right = (x + 1.0) * shown.x / width;
   if (turns == 0u && params.TP_SCALE > 0.5 && lines > game_lines + 0.5)
   {
      vec3 up = vertical_lanczos_ar(left, right, y - 1.0, shown.y, lines);
      vec3 mid = vertical_lanczos_ar(left, right, y, shown.y, lines);
      vec3 dn = vertical_lanczos_ar(left, right, y + 1.0, shown.y, lines);
      FragColor.rgb = to_signal(cas_vertical(up, mid, dn, 0.24));
      return;
   }

   float top = y * shown.y / lines;
   float bottom = (y + 1.0) * shown.y / lines;
   if (params.TP_SHARP > 0.5 && lines < game_lines - 0.5)
   {
      top = rows * floor(top / rows + 0.5005);
      bottom = rows * floor(bottom / rows + 0.5005);
   }
   // Back from the TV's directions to the source's own.
   vec2 from = vec2(left, top);
   vec2 to = vec2(right, bottom);
   if (turns == 1u)
   {
      from = vec2(source.x - bottom, left);
      to = vec2(source.x - top, right);
   }
   else if (turns == 2u)
   {
      from = source - vec2(right, bottom);
      to = source - vec2(left, top);
   }
   else if (turns == 3u)
   {
      from = vec2(top, source.y - right);
      to = vec2(bottom, source.y - left);
   }
   FragColor.rgb = covered(from.x, to.x, from.y, to.y);
}
