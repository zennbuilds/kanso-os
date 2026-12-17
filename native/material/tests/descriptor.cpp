#include "../descriptor.hpp"
#include "../compatibility.hpp"
#include "../contrast.hpp"
#include "../motion.hpp"
#include <limits>
#include <cassert>
#include <climits>
#include <initializer_list>
int main() {
    using namespace material;
    Descriptor d{1, 0, 0, 400, 200, 24, true};
    assert(valid(d, 0) && fits(d, 400, 200));
    assert(!valid(d, 1) && !fits(d, 399, 200));
    d.x = INT_MAX; assert(!valid(d, 0));
    d.x = 0; d.width = INT_MAX; assert(!valid(d, 0));
    d.width = -1; assert(!valid(d, 0));
    d.width = 400; d.offset = 33; assert(!valid(d, 0));
    d.enabled = false; assert(valid(d, 0) && !fits(d, 400, 200));
    d.serial = 0; assert(!valid(d, 0));
    d = Descriptor{1, 0, 0, 400, 200, 0, true}; d.glass = true;
    assert(wholeSurface(d, 400, 200));
    assert(!wholeSurface(d, 401, 200));
    d.x = 1; assert(!wholeSurface(d, 400, 200)); d.x = 0;
    d.glass = false; assert(!wholeSurface(d, 400, 200)); d.glass = true;
    d.enabled = false; assert(!wholeSurface(d, 400, 200)); d.enabled = true;
    assert(valid(d, 0) && reach(d) >= 3 * d.lensing + 2 * d.diffusion);
    d.radius = 101; assert(!valid(d, 0));
    d.radius = 32; d.lensing = 33; assert(!valid(d, 0));
    d.lensing = 32; d.diffusion = 13; assert(!valid(d, 0));
    d.diffusion = 12; d.highlights = 101; assert(!valid(d, 0));
    d.highlights = 100; assert(valid(d, 0));
    assert(compilerMatches("/proc/self/exe", __VERSION__));
    assert(!compilerMatches("/proc/self/exe", "incompatible compiler"));
    assert(!compilerMatches("/dev/null", __VERSION__));
    assert(foregroundInk(-1, 0.2) == 0 && foregroundInk(-1, 0.8) == 1);
    assert(foregroundInk(0, 0.53) == 0 && foregroundInk(0, 0.55) == 1);
    assert(foregroundInk(1, 0.43) == 1 && foregroundInk(1, 0.41) == 0);
    int ink = 0;
    for (double luma : {0.49, 0.53, 0.47, 0.50}) ink = foregroundInk(ink, luma);
    assert(ink == 0);
    // Inverse visible geometry, including independent horizontal/vertical
    // scaling, must return the logical coordinates of the original control.
    auto local = motionLocal({130, 260}, {100, 200, 60, 120}, {0, 0, 100, 80}, 12);
    assert(local && local->x == 50 && local->y == 40);
    assert(!motionLocal({99, 260}, {100, 200, 60, 120}, {0, 0, 100, 80}));
    assert(!motionLocal({160, 260}, {100, 200, 60, 120}, {0, 0, 100, 80}));
    auto grabbed = motionAffineLocal({94, 332}, {100, 200, 60, 120}, {0, 0, 100, 80});
    assert(grabbed && grabbed->x == -10 && grabbed->y == 88);
    assert(!motionLocal({100, 200}, {100, 200, 60, 120}, {0, 0, 100, 80}, 12));
    assert(motionLocal({112, 201}, {100, 200, 60, 120}, {0, 0, 100, 80}, 12));
    assert(!motionLocal({0, 0}, {0, 0, 0, 10}, {0, 0, 10, 10}));
    const auto nan = std::numeric_limits<double>::quiet_NaN();
    assert(!motionLocal({nan, 0}, {0, 0, 10, 10}, {0, 0, 10, 10}));
    assert(!motionLocal({0, 0}, {0, 0, 10, 10}, {0, 0, nan, 10}));
    assert(!motionLocal({0, 0}, {0, 0, 10, 10}, {0, 0, 10, 10}, nan));
}
