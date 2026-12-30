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
} params;

#pragma parameter TP_AREA_X "Picture area left (dots)" 0.0 -4096.0 4096.0 1.0
#pragma parameter TP_AREA_Y "Picture area top (lines)" 0.0 -288.0 288.0 1.0
#pragma parameter TP_AREA_W "Picture area width (dots)" 2560.0 64.0 4096.0 1.0
#pragma parameter TP_AREA_H "Picture area height (lines)" 240.0 64.0 288.0 1.0
#pragma parameter TP_WIDTH "Picture width (share of the area)" 1.0 0.1 1.0 0.0001
#pragma parameter TP_LINES "Picture height (lines, 0 = the game's)" 0.0 0.0 288.0 1.0
#pragma parameter TP_SHARP "Merge whole lines when there are too many" 0.0 0.0 1.0 1.0
#pragma parameter TP_NATIVE_W "Core's width at 1x (0 = it has no other)" 0.0 0.0 1024.0 1.0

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
      for (float column = first.x; column < right - NEAR; column += 1.0)
      {
         float weight = height * (min(right, column + 1.0) - max(left, column));
         sum += weight * to_linear(game_pixel(column, row));
         weights += weight;
      }
   }
   return to_signal(sum / weights);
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
