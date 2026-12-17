#pragma once
#include <hyprutils/math/Region.hpp>
#include <span>
#include <vector>

namespace material {
// A sampled rectangle cannot contain holes with old foreground pixels.
// Complete affected snapshots, including overlapping earlier snapshots which
// become affected by a later expansion. Unrelated regions remain untouched.
inline Hyprutils::Math::CRegion rebuildBackdropDamage(Hyprutils::Math::CRegion damage,
        std::span<const Hyprutils::Math::CBox> snapshots) {
    std::vector<bool> rebuilt(snapshots.size());
    bool changed;
    do {
        changed = false;
        for (size_t i = 0; i < snapshots.size(); ++i) {
            if (rebuilt[i] || damage.copy().intersect(snapshots[i]).empty()) continue;
            damage.add(snapshots[i]);
            rebuilt[i] = true;
            changed = true;
        }
    } while (changed);
    return damage;
}
}
