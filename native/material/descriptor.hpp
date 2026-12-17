#pragma once
#include <cstdint>
#include <algorithm>

namespace material {
constexpr int MAX_DIMENSION = 8192;
constexpr unsigned MAX_OFFSET = 32;
struct Descriptor {
    uint32_t serial = 0;
    int x = 0, y = 0, width = 0, height = 0;
    unsigned offset = 0;
    bool enabled = false;
    bool glass = false;
    unsigned radius = 32, lensing = 18, diffusion = 5, highlights = 65;
};
inline unsigned reach(const Descriptor& d) {
    return d.glass ? 3 * d.lensing + 2 * d.diffusion + 20 : d.offset + 1;
}
inline bool valid(const Descriptor& d, uint32_t previous) {
    return d.serial > previous && (!d.enabled ||
        (d.x >= 0 && d.y >= 0 && d.width > 0 && d.height > 0 &&
         d.x <= MAX_DIMENSION - d.width && d.y <= MAX_DIMENSION - d.height &&
         d.offset <= MAX_OFFSET && (!d.glass || (d.radius <= 512 &&
         d.radius <= static_cast<unsigned>(std::min(d.width, d.height) / 2) &&
         d.lensing <= 32 && d.diffusion <= 12 && d.highlights <= 100))));
}
inline bool fits(const Descriptor& d, int width, int height) {
    return d.enabled && d.x <= width - d.width && d.y <= height - d.height;
}
inline bool wholeSurface(const Descriptor& d, int width, int height) {
    return d.enabled && d.glass && d.x == 0 && d.y == 0 && d.width == width && d.height == height;
}
}
