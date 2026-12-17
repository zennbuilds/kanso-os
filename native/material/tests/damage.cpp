#include "../damage.hpp"
#include <array>
#include <cassert>
int main() {
    using namespace Hyprutils::Math;
    const std::array<CBox, 4> samples = {
        CBox{0, 0, 100, 100}, CBox{90, 0, 100, 100},
        CBox{180, 0, 100, 100}, CBox{400, 0, 100, 100}};
    // Sparse damage on either side of a pane leaves a hole with old glass/text.
    // The native copy must receive a fully reconstructed rectangle.
    CRegion sparse{CBox{182, 2, 2, 2}};
    sparse.add(CBox{276, 96, 2, 2});
    const auto rebuilt = material::rebuildBackdropDamage(sparse, samples);
    assert(CRegion{samples[2]}.subtract(rebuilt).empty());
    // The third pane extends damage into earlier panes. Queue order must not
    // affect the final result; the distant fourth pane must not be redrawn.
    assert(CRegion{samples[0]}.subtract(rebuilt).empty());
    assert(CRegion{samples[1]}.subtract(rebuilt).empty());
    assert(rebuilt.copy().intersect(samples[3]).empty());
    const std::array<CBox, 4> reverse = {samples[3], samples[2], samples[1], samples[0]};
    const auto reversed = material::rebuildBackdropDamage(sparse, reverse);
    assert(rebuilt.copy().subtract(reversed).empty());
    assert(reversed.copy().subtract(rebuilt).empty());
    assert(material::rebuildBackdropDamage({}, samples).empty());
    CRegion unrelated{CBox{350, 150, 2, 2}};
    const auto unchanged = material::rebuildBackdropDamage(unrelated, samples);
    assert(unchanged.copy().subtract(unrelated).empty());
    assert(unrelated.copy().subtract(unchanged).empty());
}
