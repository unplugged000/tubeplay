#version 450

// Robust contrast adaptive sharpening (RCAS) for full-screen handheld pictures.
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

// AMD reference upper bound on negative lobe weight and crispness (0.2 stops).
const float RCAS_LIMIT = 0.1875;
const float SHARPNESS = 0.87055; // exp2(-0.2)

vec3 src(vec2 p)
{
   vec2 at = clamp(p, vec2(0.0), params.SourceSize.xy - 1.0);
   return textureLod(Source, (at + 0.5) * params.SourceSize.zw, 0.0).rgb;
}

float luma(vec3 c)
{
   return c.b * 0.5 + (c.r * 0.5 + c.g);
}

void main()
{
   vec2 p = floor(vTexCoord * params.OutputSize.xy);
   vec3 b = src(p + vec2( 0.0, -1.0));
   vec3 d = src(p + vec2(-1.0,  0.0));
   vec3 e = src(p);
   vec3 f = src(p + vec2( 1.0,  0.0));
   vec3 h = src(p + vec2( 0.0,  1.0));

   float bL = luma(b), dL = luma(d), eL = luma(e), fL = luma(f), hL = luma(h);

   // Noise suppression from AMD RCAS.
   float nz = 0.25 * (bL + dL + fL + hL) - eL;
   float rangeL = max(max(max(bL, dL), max(fL, hL)), eL)
      - min(min(min(bL, dL), min(fL, hL)), eL);
   nz = clamp(abs(nz) / max(rangeL, 1e-5), 0.0, 1.0);
   nz = -0.5 * nz + 1.0;

   vec3 mn4 = min(min(b, d), min(f, h));
   vec3 mx4 = max(max(b, d), max(f, h));

   vec3 hitMin = min(mn4, e) / max(4.0 * mx4, vec3(1e-5));
   vec3 hitMax = (1.0 - max(mx4, e)) / min(4.0 * mn4 - 4.0, vec3(-1e-5));
   vec3 lobeRGB = max(-hitMin, hitMax);
   float maxLobe = max(lobeRGB.r, max(lobeRGB.g, lobeRGB.b));
   float lobe = max(-RCAS_LIMIT, min(maxLobe, 0.0)) * SHARPNESS * nz;

   vec3 outC = (lobe * (b + d + f + h) + e) / (4.0 * lobe + 1.0);
   FragColor = vec4(clamp(outC, 0.0, 1.0), 1.0);
}
