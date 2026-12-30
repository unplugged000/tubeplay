#version 450

// Edge-adaptive spatial upsampling (EASU) for full-screen handheld pictures.
// Based on AMD FidelityFX Super Resolution 1.0 (ffx_fsr1.h).
//
// Copyright (c) 2021 Advanced Micro Devices, Inc. All rights reserved.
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

layout(push_constant) uniform Push
{
   vec4 OutputSize;
   vec4 SourceSize;
} params;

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

vec3 src(vec2 p)
{
   vec2 at = clamp(p, vec2(0.0), params.SourceSize.xy - 1.0);
   return textureLod(Source, (at + 0.5) * params.SourceSize.zw, 0.0).rgb;
}

float luma(vec3 c)
{
   return c.b * 0.5 + (c.r * 0.5 + c.g);
}

void easu_set(
   inout vec2 dir,
   inout float len,
   float w,
   float lA,
   float lB,
   float lC,
   float lD,
   float lE
)
{
   float lenX = max(abs(lD - lC), abs(lC - lB));
   float dirX = lD - lB;
   dir.x += dirX * w;
   lenX = clamp(abs(dirX) / max(lenX, 1e-5), 0.0, 1.0);
   lenX *= lenX;
   len += lenX * w;

   float lenY = max(abs(lE - lC), abs(lC - lA));
   float dirY = lE - lA;
   dir.y += dirY * w;
   lenY = clamp(abs(dirY) / max(lenY, 1e-5), 0.0, 1.0);
   lenY *= lenY;
   len += lenY * w;
}

void easu_tap(
   inout vec3 aC,
   inout float aW,
   vec2 off,
   vec2 dir,
   vec2 len2,
   float lob,
   float clp,
   vec3 c
)
{
   vec2 v = vec2(dot(off, dir), dot(off, vec2(-dir.y, dir.x)));
   v *= len2;
   float d2 = min(dot(v, v), clp);
   float wB = 0.4 * d2 - 1.0;
   float wA = lob * d2 - 1.0;
   wB *= wB;
   wA *= wA;
   wB = 1.5625 * wB - 0.5625;
   float w = wB * wA;
   aC += c * w;
   aW += w;
}

void main()
{
   vec2 ip = floor(vTexCoord * params.OutputSize.xy);
   vec2 pp = (ip + 0.5) * params.SourceSize.xy * params.OutputSize.zw - 0.5;
   vec2 fp = floor(pp);
   vec2 f = pp - fp;

   // 12-tap rounded cross centered on quad (f, g, j, k):
   //     b c
   //   e f g h
   //   i j k l
   //     n o
   vec3 b = src(fp + vec2( 0.0, -1.0));
   vec3 c = src(fp + vec2( 1.0, -1.0));
   vec3 e = src(fp + vec2(-1.0,  0.0));
   vec3 fc = src(fp + vec2( 0.0,  0.0));
   vec3 g = src(fp + vec2( 1.0,  0.0));
   vec3 h = src(fp + vec2( 2.0,  0.0));
   vec3 i = src(fp + vec2(-1.0,  1.0));
   vec3 j = src(fp + vec2( 0.0,  1.0));
   vec3 k = src(fp + vec2( 1.0,  1.0));
   vec3 l = src(fp + vec2( 2.0,  1.0));
   vec3 n = src(fp + vec2( 0.0,  2.0));
   vec3 o = src(fp + vec2( 1.0,  2.0));

   float lb = luma(b), lc = luma(c);
   float le = luma(e), lf = luma(fc), lg = luma(g), lh = luma(h);
   float li = luma(i), lj = luma(j), lk = luma(k), ll = luma(l);
   float ln = luma(n), lo = luma(o);

   vec2 dir = vec2(0.0);
   float len = 0.0;
   easu_set(dir, len, (1.0 - f.x) * (1.0 - f.y), lb, le, lf, lg, lj);
   easu_set(dir, len, f.x * (1.0 - f.y), lc, lf, lg, lh, lk);
   easu_set(dir, len, (1.0 - f.x) * f.y, lf, li, lj, lk, ln);
   easu_set(dir, len, f.x * f.y, lg, lj, lk, ll, lo);

   float dirR = dot(dir, dir);
   bool zro = dirR < (1.0 / 32768.0);
   dir = zro ? vec2(1.0, 0.0) : dir * inversesqrt(dirR);

   len = len * 0.5;
   len *= len;
   float stretch = dot(dir, dir) / max(abs(dir.x), abs(dir.y));
   vec2 len2 = vec2(1.0 + (stretch - 1.0) * len, 1.0 - 0.5 * len);
   float lob = 0.5 - 0.29 * len;
   float clp = 1.0 / lob;

   vec3 aC = vec3(0.0);
   float aW = 0.0;
   easu_tap(aC, aW, vec2( 0.0, -1.0) - f, dir, len2, lob, clp, b);
   easu_tap(aC, aW, vec2( 1.0, -1.0) - f, dir, len2, lob, clp, c);
   easu_tap(aC, aW, vec2(-1.0,  0.0) - f, dir, len2, lob, clp, e);
   easu_tap(aC, aW, vec2( 0.0,  0.0) - f, dir, len2, lob, clp, fc);
   easu_tap(aC, aW, vec2( 1.0,  0.0) - f, dir, len2, lob, clp, g);
   easu_tap(aC, aW, vec2( 2.0,  0.0) - f, dir, len2, lob, clp, h);
   easu_tap(aC, aW, vec2(-1.0,  1.0) - f, dir, len2, lob, clp, i);
   easu_tap(aC, aW, vec2( 0.0,  1.0) - f, dir, len2, lob, clp, j);
   easu_tap(aC, aW, vec2( 1.0,  1.0) - f, dir, len2, lob, clp, k);
   easu_tap(aC, aW, vec2( 2.0,  1.0) - f, dir, len2, lob, clp, l);
   easu_tap(aC, aW, vec2( 0.0,  2.0) - f, dir, len2, lob, clp, n);
   easu_tap(aC, aW, vec2( 1.0,  2.0) - f, dir, len2, lob, clp, o);

   vec3 min4 = min(min(fc, g), min(j, k));
   vec3 max4 = max(max(fc, g), max(j, k));
   FragColor = vec4(clamp(aC / max(aW, 1e-5), min4, max4), 1.0);
}
