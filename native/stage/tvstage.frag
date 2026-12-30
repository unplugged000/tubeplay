#version 450

// Scales a recomp's picture to the lines and dots of the TV.
//
// A recomp draws 1920 rows or so, and the TV has 240 lines. Each dot of a TV line is
// the average of the part of the picture that it covers, weighted by how much of
// each pixel that is, in linear light. tubeplay/data/crt.slang does the same for
// RetroArch. All the rows count here, because none of them is a line of the
// original game.

layout(push_constant) uniform Push
{
   vec2 at;     // The left and top edge of the picture on the TV.
   vec2 size;   // Its dots and lines.
   vec2 source; // The size of the game's picture.
} place;

layout(set = 0, binding = 0) uniform sampler2D picture;
layout(location = 0) out vec4 colour;

vec3 to_linear(vec3 c) { return pow(c, vec3(2.2)); }
vec3 to_signal(vec3 c) { return pow(c, vec3(1.0 / 2.2)); }

// Rounding errors stay below this part of a pixel.
const float NEAR = 0.002;

void main()
{
   vec2 inside = floor(gl_FragCoord.xy) - place.at;
   colour = vec4(0.0, 0.0, 0.0, 1.0);
   if (any(lessThan(inside, vec2(0.0))) || any(greaterThanEqual(inside, place.size)))
      return;
   vec2 from = inside * place.source / place.size;
   vec2 to = (inside + 1.0) * place.source / place.size;
   vec2 first = floor(from + NEAR);
   vec2 last = place.source - 1.0;
   vec3 sum = vec3(0.0);
   float weights = 0.0;
   for (float row = first.y; row < to.y - NEAR; row += 1.0)
   {
      float height = min(to.y, row + 1.0) - max(from.y, row);
      for (float column = first.x; column < to.x - NEAR; column += 1.0)
      {
         float weight = height * (min(to.x, column + 1.0) - max(from.x, column));
         ivec2 pixel = ivec2(clamp(vec2(column, row), vec2(0.0), last));
         sum += weight * to_linear(texelFetch(picture, pixel, 0).rgb);
         weights += weight;
      }
   }
   colour.rgb = to_signal(sum / weights);
}
