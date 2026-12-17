#pragma once

// Original GLSL. Rounded geometry, refraction and lighting are evaluated from
// physical/analytic primitives, without imported maps, assets or shader code.
namespace material {
inline constexpr const char* fragment = R"GLSL(#version 300 es
precision highp float;
uniform sampler2D scene;
uniform vec4 sourceBox;
uniform vec2 copySize;
uniform float offset;
uniform int glass;
uniform vec4 lensBox;
uniform vec4 optics; // radius, lensing, diffusion (framebuffer px), highlight 0..1
uniform vec4 treatment; // opacity, frame width (0 = full surface), light direction x/y
uniform float brightness; // compositor's animated focus/unresponsive tint
out vec4 color;

vec3 sampleScene(vec2 pixel) {
    vec2 p = clamp(pixel - sourceBox.xy, vec2(0.5), copySize - vec2(0.5));
    return texture(scene, p / sourceBox.zw).rgb;
}
vec3 diffuseScene(vec2 p, float spread) {
    if (spread < 0.01) return sampleScene(p);
    // Prefilter before taking separated samples. Sampling only the original
    // image at wide intervals aliases fine wallpaper/text into repeated ghosts.
    float level = clamp(log2(max(spread * 0.8, 1.0)), 0.0, 4.0);
    float footprint = exp2(ceil(level));
    vec2 validSize = floor(copySize / footprint) * footprint;
    const float weights[3] = float[3](1.0, 2.0, 1.0);
    vec3 result = vec3(0.0);
    for (int x = 0; x < 3; ++x) for (int y = 0; y < 3; ++y) {
        vec2 samplePixel = p + vec2(float(x - 1), float(y - 1)) * spread * 0.75 - sourceBox.xy;
        samplePixel = clamp(samplePixel, vec2(footprint * 0.5), validSize - vec2(footprint * 0.5));
        result += textureLod(scene, samplePixel / sourceBox.zw, level).rgb * weights[x] * weights[y];
    }
    return result / 16.0;
}
void main() {
    vec2 pixel = gl_FragCoord.xy;
    if (glass == 0) {
        color = vec4(sampleScene(pixel + vec2(offset, 0.0)), 1.0);
        return;
    }
    vec2 p = pixel - lensBox.xy - lensBox.zw * 0.5;
    float radius = optics.x;
    vec2 q = abs(p) - (lensBox.zw * 0.5 - radius);
    float sd = length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - radius;
    float coverage = 1.0 - smoothstep(-0.65, 0.65, sd);
    if (treatment.y > 0.0) {
        // The compositor frame is a lens surrounding ordinary application
        // content. Opaque client pixels remain native and retain their input.
        if (sd < -treatment.y - 0.65) discard;
        coverage *= smoothstep(-treatment.y - 0.65, -treatment.y + 0.65, sd);
    }
    if (sd > 0.65) {
        // The shadow is composited over the rebuilt live scene, not sampled
        // back into the lens. It has no foreground/text input.
        float shadow = exp(-sd / 5.0) * 0.22;
        color = vec4(0.015, 0.02, 0.035, (sd < 20.0 ? shadow : 0.0) * treatment.x);
        return;
    }
    vec2 outward;
    if (max(q.x, q.y) > 0.0) outward = normalize(max(q, 0.0) * sign(p));
    else outward = q.x > q.y ? vec2(sign(p.x), 0.0) : vec2(0.0, sign(p.y));
    float edge = max(-sd, 0.0);
    float rimWidth = max(12.0, min(radius, 36.0));
    float shoulder = clamp(1.0 - edge / rimWidth, 0.0, 1.0);
    // A rounded dielectric shoulder. Snell refraction leaves the flat centre
    // stable and concentrates bending at the perimeter.
    float slope = shoulder * 0.94;
    vec3 normal = normalize(vec3(outward * slope, sqrt(max(1.0 - slope * slope, 0.02))));
    vec3 ray = refract(vec3(0.0, 0.0, -1.0), normal, 1.0 / 1.45);
    vec2 bend = ray.xy / max(abs(ray.z), 0.25) * optics.y * 2.3;
    float spread = optics.z * mix(1.0, 0.45, shoulder);
    vec3 transmitted = diffuseScene(pixel + bend, spread);
    float chroma = shoulder * shoulder * min(optics.y * 0.025, 0.7);
    if (chroma > 0.01) {
        // Dispersion must use the same optical footprint as the transmission.
        // Mixing sharp red/blue scene samples into a diffused pane otherwise
        // creates conspicuous coloured ghosts over fine monochrome patterns.
        transmitted.r = mix(transmitted.r, diffuseScene(pixel + bend + outward * chroma, spread).r, shoulder * 0.45);
        transmitted.b = mix(transmitted.b, diffuseScene(pixel + bend - outward * chroma, spread).b, shoulder * 0.45);
    }
    float luminance = dot(transmitted, vec3(0.2126, 0.7152, 0.0722));
    transmitted = mix(vec3(luminance), transmitted, 1.12);
    // A neutral clear coat; hue and spatial variation remain the live scene's.
    transmitted = transmitted * 0.94 + vec3(0.02);
    vec3 light = normalize(vec3(treatment.zw, 0.60));
    float specular = pow(max(dot(reflect(-light, normal), vec3(0.0, 0.0, 1.0)), 0.0), 50.0);
    float directional = 0.20 + 0.80 * pow(abs(dot(outward, normalize(light.xy))), 3.0);
    float rim = exp(-edge / 0.85) * directional;
    float shoulderLight = exp(-edge / 7.0) * max(dot(outward, normalize(light.xy)), 0.0);
    // The reflection changes polarity with its surroundings: a pale scene
    // produces a darker edge, a dark scene a brighter edge, without a threshold.
    transmitted += vec3((0.45 - luminance) * 1.8) * optics.w * rim;
    vec3 specularColor = mix(vec3(0.86, 0.96, 1.0), vec3(1.0), luminance * 0.5);
    transmitted += specularColor * optics.w * (shoulderLight * 0.13 + specular * 0.22);
    color = vec4(clamp(transmitted, 0.0, 1.0) * brightness, coverage * treatment.x);
}
)GLSL";
}
