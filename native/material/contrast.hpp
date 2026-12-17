#pragma once

namespace material {
// A dead band prevents a textured or slowly moving backdrop from repeatedly
// changing text polarity. Unknown appearance selects its first result directly.
inline int foregroundInk(int previous, double luminance) {
    if (previous < 0) return luminance >= 0.48;
    if (previous == 0 && luminance > 0.54) return 1;
    if (previous == 1 && luminance < 0.42) return 0;
    return previous;
}

// Reduce the live backdrop on the GPU. The client receives only an ink polarity
// bit, never this texture or the reduced colour. No foreground is sampled.
inline constexpr const char* contrastFragment = R"GLSL(#version 300 es
precision highp float;
uniform sampler2D scene;
uniform vec4 sourceBox;
uniform vec2 copySize;
uniform vec4 lensBox;
uniform float maxMip;
out vec4 color;
void main() {
    float level = clamp(log2(max(min(lensBox.z, lensBox.w) / 8.0, 1.0)), 0.0, maxMip);
    float footprint = exp2(ceil(level));
    vec2 validSize = floor(copySize / footprint) * footprint;
    vec3 average = vec3(0.0);
    for (int x = 0; x < 8; ++x) for (int y = 0; y < 4; ++y) {
        vec2 p = lensBox.xy + lensBox.zw * vec2((float(x) + 0.5) / 8.0, (float(y) + 0.5) / 4.0) - sourceBox.xy;
        p = clamp(p, vec2(footprint * 0.5), validSize - vec2(footprint * 0.5));
        average += textureLod(scene, p / sourceBox.zw, level).rgb;
    }
    float luminance = dot(average / 32.0 * 0.88 + vec3(0.065), vec3(0.2126, 0.7152, 0.0722));
    color = vec4(luminance, luminance, luminance, 1.0);
}
)GLSL";
}
