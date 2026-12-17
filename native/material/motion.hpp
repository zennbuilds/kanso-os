#pragma once
#include <algorithm>
#include <cmath>
#include <optional>

namespace material {
struct MotionBox { double x, y, width, height; };
struct MotionPoint { double x, y; };
inline std::optional<MotionPoint> motionAffineLocal(MotionPoint point, MotionBox visible, MotionBox client) {
    if (!std::isfinite(point.x) || !std::isfinite(point.y) || !std::isfinite(visible.x) || !std::isfinite(visible.y) ||
        !std::isfinite(visible.width) || !std::isfinite(visible.height) || visible.width <= 0 || visible.height <= 0 ||
        !std::isfinite(client.width) || !std::isfinite(client.height) ||
        client.width <= 0 || client.height <= 0) return std::nullopt;
    return MotionPoint{(point.x - visible.x) * client.width / visible.width,
                       (point.y - visible.y) * client.height / visible.height};
}
inline std::optional<MotionPoint> motionLocal(MotionPoint point, MotionBox visible, MotionBox client, double radius = 0) {
    const auto local = motionAffineLocal(point, visible, client);
    if (!local || !std::isfinite(radius)) return std::nullopt;
    const double x = point.x - visible.x, y = point.y - visible.y;
    if (x < 0 || y < 0 || x >= visible.width || y >= visible.height) return std::nullopt;
    radius = std::clamp(radius, 0.0, std::min(visible.width, visible.height) / 2);
    const double dx = std::max(std::abs(x - visible.width / 2) - (visible.width / 2 - radius), 0.0);
    const double dy = std::max(std::abs(y - visible.height / 2) - (visible.height / 2 - radius), 0.0);
    if (dx * dx + dy * dy > radius * radius) return std::nullopt;
    return local;
}
}
