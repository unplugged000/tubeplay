#version 450

// Softens each line of a game's picture as an analog cable does, before
// crt.slang places it. docs/adr/0006 says why it exists.
//
// It works on the values as they are. Linear light would thin dark outlines and
// leave grey streaks beside bright objects. It draws as many columns as the
// picture has dots on the TV. tools/filter_model.py is the same
// in Python, and tools/shader_check.py compares the two.

layout(push_constant) uniform Push
{
   vec4 OutputSize;
   vec4 SourceSize;
   float TP_FILTER;
} params;

// The numbers of `Filter` in settings.py.
#pragma parameter TP_FILTER "Analog filter" 1.0 1.0 4.0 1.0
const int SNES_COMPOSITE = 1;
const int GENESIS_NOTCH_LOW = 3;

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

vec3 game_pixel(int column)
{
   float x = clamp(float(column), 0.0, params.SourceSize.x - 1.0);
   float y = floor(vTexCoord.y * params.SourceSize.y);
   return textureLod(Source, (vec2(x, y) + 0.5) * params.SourceSize.zw, 0.0).rgb;
}

// --- Filters that count in game pixels ---------------------------------------

// Weights of a pixel and of the three on each side of it.
const float SHARP[4] = float[4](0.6875, 0.234375, -0.09375, 0.015625);
const float SNES[4] = float[4](0.90625, 0.0703125, -0.028125, 0.0046875);
const float COLOUR[4] = float[4](0.3125, 0.234375, 0.09375, 0.015625);
const vec3 LUMA = vec3(0.299, 0.587, 0.114);

// Above this width, a pixel of the game is taken to be two columns wide.
const float WIDE = 448.0;

// One pixel. Its brightness stays within the range of its neighbours: no overshoot.
vec3 filtered(bool snes, int column, int step_size)
{
   vec3 colour = vec3(0.0);
   float sum = 0.0, low = 1.0, high = 0.0;
   for (int i = -3; i <= 3; i++)
   {
      vec3 pixel = game_pixel(column + i * step_size);
      float luma = dot(pixel, LUMA);
      colour += COLOUR[abs(i)] * (pixel - luma);
      sum += (snes ? SNES[abs(i)] : SHARP[abs(i)]) * luma;
      if (abs(i) <= 1)
      {
         low = min(low, luma);
         high = max(high, luma);
      }
   }
   return clamp(sum, low, high) + colour;
}

vec3 by_pixels(bool snes, float column)
{
   float width = params.SourceSize.x;
   float at = column * width / params.OutputSize.x - 0.5;
   if (width > WIDE && snes)
   {
      // A SNES game mixes two pictures by alternating the columns of a 512-column
      // frame. Averages of two neighbours blend them, and lie halfway between them.
      at -= 0.5;
      int first = int(floor(at));
      float part = fract(at), left = 1.0 - part;
      float weight = (first & 1) == 0 ? 0.5 * part * part * (3.0 - part)
                                      : 1.0 - 0.5 * left * left * (3.0 - left);
      vec3 middle = filtered(snes, first + 1, 2);
      return 0.5 * (middle + mix(filtered(snes, first, 2), filtered(snes, first + 2, 2), weight));
   }
   int first = int(floor(at)), step_size = width > WIDE ? 2 : 1;
   float part = fract(at);
   return mix(filtered(snes, first, step_size), filtered(snes, first + 1, step_size),
              part * part * (3.0 - 2.0 * part));
}

// --- Filters that count in time: a notch and a low-pass, as in a circuit --------
// Like a real SNES over composite, edges overshoot a little.

// Every console draws its line in the same time, here 640 samples.
const float LINE = 640.0;
// How the circuit answers an edge, sample by sample: Genesis, then NTSC.
const int LAST = 14;
const float EDGE[30] = float[30](
   0.0000000000, 0.1529402182, 0.5444573891, 0.8006337613, 1.0509551021,
   1.1008754556, 0.9971377659, 0.9660459881, 0.9985973914, 1.0094637727,
   1.0009031060, 0.9940289305, 0.9929457675, 0.9974292335, 1.0000000000,
   0.0000000000, 0.1541773366, 0.5640036706, 0.8534218370, 1.0856273862,
   1.0820093465, 0.9732147246, 0.9709741787, 1.0097169006, 1.0090327969,
   0.9971516219, 0.9978849008, 1.0011773040, 1.0008500849, 1.0000000000);
// The circuit's delay in samples, taken back so that the picture stays in place.
const float DELAY[2] = float[2](1.8935861181, 1.8007579106);

float edge(int circuit, float time)
{
   float at = clamp(time, 0.0, float(LAST));
   int i = min(int(at), LAST - 1);
   return mix(EDGE[circuit * 15 + i], EDGE[circuit * 15 + i + 1], at - float(i));
}

vec3 by_time(int circuit, float column)
{
   float pixel_time = LINE / params.SourceSize.x;
   float time = column * LINE / params.OutputSize.x + DELAY[circuit];
   int newest = int(floor(time / pixel_time));
   int count = int(ceil(float(LAST) / pixel_time)) + 1;
   vec3 sum = vec3(0.0);
   float before = 0.0;
   for (int i = 0; i < count; i++)
   {
      float now = i < count - 1 ? edge(circuit, time - float(newest - i) * pixel_time) : 1.0;
      sum += (now - before) * game_pixel(newest - i);
      before = now;
   }
   return sum;
}

void main()
{
   int filter_number = int(params.TP_FILTER + 0.5);
   float column = floor(vTexCoord.x * params.OutputSize.x) + 0.5;
   vec3 colour = filter_number >= GENESIS_NOTCH_LOW
      ? by_time(filter_number - GENESIS_NOTCH_LOW, column)
      : by_pixels(filter_number == SNES_COMPOSITE, column);
   FragColor = vec4(clamp(colour, 0.0, 1.0), 1.0);
}
