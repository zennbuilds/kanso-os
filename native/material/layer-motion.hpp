// Included inside the plugin's private namespace. These hooks are deliberately
// tied to the verified Hyprland ABI; they do not change the user's animation tree.
using MotionVariable = Hyprutils::Animation::CBaseAnimatedVariable;
using MotionConfig = Hyprutils::Animation::SAnimationPropertyConfig;
using MotionSpring = Hyprutils::Animation::SSpringCurve;
struct MotionEntry {
    WP<MotionVariable> variable;
    WP<CWLSurfaceResource> source;
    SP<MotionConfig> original, owned;
    bool closing = false;
};
struct MotionPose { PHLLSREF layer; CBox box; };
std::vector<MotionEntry> motionEntries;
std::vector<MotionPose> motionPoses;
SP<MotionSpring> motionSpring;
std::string motionSpringName;
CHyprSignalListener motionOpenedListener, motionReloadListener, motionRenderListener;
CFunctionHook* motionCommitHook = nullptr;
CFunctionHook* motionUnmapHook = nullptr;
CFunctionHook* motionHitHook = nullptr;
CFunctionHook* motionOutHook = nullptr;
CFunctionHook* motionGrabHook = nullptr;
const Desktop::View::CLayerSurfaceAnimationController* motionClosingController = nullptr;
CBox motionClosingBox;
uint64_t motionOpens = 0, motionHits = 0, motionResizes = 0, motionCloses = 0, motionPointerUpdates = 0;
uint64_t motionGrabUpdates = 0;

void pruneMotion() {
    std::erase_if(motionEntries, [](auto& item) {
        return item.variable.expired() || item.variable->getConfig() != item.owned;
    });
    std::erase_if(motionPoses, [](auto& item) { return !layerAliveAndVisible(item.layer.lock()); });
}
void restoreMotionEntry(MotionEntry& item, bool warp) {
    // Native animation variables are unique-owned. Borrow their checked weak
    // handle on the compositor thread; lock() would assert rather than share.
    if (!item.variable.expired() && item.variable->getConfig() == item.owned) {
        item.variable->setConfig(item.original);
        if (warp && !item.variable.expired()) item.variable->warp();
    }
}
void restoreSurfaceMotion(Surface* surface, bool warp) {
    if (!surface) return;
    for (auto& item : motionEntries)
        if (item.source == surface->surface && (warp || !item.closing)) restoreMotionEntry(item, warp);
    pruneMotion();
}
void restoreAllMotion(bool warp) {
    for (auto& item : motionEntries) restoreMotionEntry(item, warp);
    motionEntries.clear(); motionPoses.clear();
    // Hyprutils 0.14.5 exposes only removeAllSprings. Its map belongs to a
    // non-const manager: erase our exact entry without touching user curves.
    auto& springs = const_cast<std::unordered_map<std::string, SP<MotionSpring>>&>(Animation::mgr()->getAllSprings());
    auto entry = springs.find(motionSpringName);
    if (entry != springs.end() && entry->second == motionSpring) springs.erase(entry);
    motionSpring.reset(); motionSpringName.clear();
}
bool ensureMotionSpring() {
    if (motionSpring && Animation::mgr()->getSpring(motionSpringName) == motionSpring) return true;
    motionSpring.reset();
    for (unsigned suffix = 0; suffix < 16; ++suffix) {
        auto name = std::format("native-material-owned-{}", suffix);
        if (Animation::mgr()->springExists(name)) continue;
        Animation::mgr()->addSpringWithName(name, MotionSpring{520.F, 32.F, 1.F, .001F, .001F});
        motionSpringName = name; motionSpring = Animation::mgr()->getSpring(name);
        return bool(motionSpring);
    }
    return false;
}
bool leaseMotion(WP<MotionVariable> variable, WP<CWLSurfaceResource> source, bool closing = false) {
    pruneMotion();
    for (const auto& item : motionEntries) if (item.variable == variable) return true;
    if (variable.expired() || !variable->enabled() || motionEntries.size() >= 1024 || !ensureMotionSpring()) return false;
    auto original = variable->getConfig().lock();
    if (!original || !original->pValues) return false;
    auto owned = makeShared<MotionConfig>(*original->pValues);
    owned->pValues = owned; owned->pParentAnimation.reset(); owned->overridden = true;
    owned->internalBezier = "spring:" + motionSpringName;
    variable->setConfig(owned);
    motionEntries.push_back({variable, source, original, owned, closing});
    return true;
}
PHLLS motionLayer(Surface* surface) {
    if (!surface || retiring || (!surface->active && surface->reason != "awaiting commit")) return nullptr;
    auto source = surface->surface.lock();
    auto view = source ? Desktop::View::CWLSurface::fromResource(source) : nullptr;
    if (!view || (view->m_hasBackgroundEffect && !view->m_blurRegion.empty()) || !material::wholeSurface(surface->current, source->m_current.size.x, source->m_current.size.y)) return nullptr;
    auto layer = Desktop::View::CLayerSurface::fromView(view->view());
    if (!layerAliveAndVisible(layer) || !layer->m_monitor || layer->m_monitor->m_transform != WL_OUTPUT_TRANSFORM_NORMAL) return nullptr;
    return layer;
}
Surface* motionSurface(PHLLS layer) {
    if (!layer || !layer->resource()) return nullptr;
    auto* surface = lookup(layer->resource());
    return surface && surface->motionMode && motionLayer(surface) == layer ? surface : nullptr;
}
void rememberMotionPose(PHLLS layer) {
    for (auto& pose : motionPoses) if (pose.layer == layer) { pose.box = layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT); return; }
    if (motionPoses.size() < 128) motionPoses.push_back({layer, layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT)});
}
void applyLayerMotion(PHLLS layer, bool opening) {
    auto* surface = motionSurface(layer);
    if (!surface) return;
    auto& pos = layer->positionAnimation(); auto& size = layer->sizeAnimation();
    if (surface->motionMode == 2 || layer->m_ruleApplicator->noanim().valueOrDefault()) {
        const bool changed = opening || pos->isBeingAnimated() || size->isBeingAnimated() || layer->alpha()[Desktop::View::LS_ALPHA_FADE]->isBeingAnimated();
        restoreSurfaceMotion(surface, true);
        pos->warp(); size->warp(); layer->alpha()[Desktop::View::LS_ALPHA_FADE]->warp();
        if (changed) { g_pInputManager->simulateMouseMovement(); g_pSeatManager->sendPointerFrame(); }
        return;
    }
    if (!leaseMotion(pos, surface->surface) || !leaseMotion(size, surface->surface)) {
        restoreSurfaceMotion(surface, true); return;
    }
    if (opening) {
        const auto goalSize = size->goal(), goalPos = pos->goal();
        const auto startSize = goalSize * .88;
        pos->setValueAndWarp(goalPos + (goalSize - startSize) / 2.0);
        size->setValueAndWarp(startSize);
        *pos = goalPos; *size = goalSize;
        ++motionOpens;
        g_pInputManager->simulateMouseMovement();
        g_pSeatManager->sendPointerFrame();
    }
    rememberMotionPose(layer);
}
using MotionCommit = void (*)(Desktop::View::CLayerSurface*);
using MotionOut = Animation::SViewAnimationContext (*)(const Desktop::View::CLayerSurfaceAnimationController*);
Animation::SViewAnimationContext outLayerMotion(const Desktop::View::CLayerSurfaceAnimationController* controller) {
    auto ctx = reinterpret_cast<MotionOut>(motionOutHook->m_original)(controller);
    if (controller != motionClosingController) return ctx;
    const auto targetSize = motionClosingBox.size() * .92;
    ctx.pos = {motionClosingBox.pos(), motionClosingBox.pos() + (motionClosingBox.size() - targetSize) / 2.0};
    ctx.size = {motionClosingBox.size(), targetSize};
    return ctx;
}
void commitLayerMotion(Desktop::View::CLayerSurface* raw) {
    auto layer = raw->m_self.lock();
    auto* surface = motionSurface(layer);
    const bool animate = surface && surface->motionMode == 1 && !raw->m_ruleApplicator->noanim().valueOrDefault();
    const auto before = raw->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
    const auto goal = raw->geometricBox(Desktop::View::IGeometric::GEOMETRIC_GOAL);
    const bool moving = raw->positionAnimation()->isBeingAnimated(), resizing = raw->sizeAnimation()->isBeingAnimated();
    reinterpret_cast<MotionCommit>(motionCommitHook->m_original)(raw);
    surface = motionSurface(layer);
    if (!surface) return;
    if (surface->motionMode == 2) {
        const bool changed = before != raw->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
        applyLayerMotion(layer, false);
        if (changed) { g_pInputManager->simulateMouseMovement(); g_pSeatManager->sendPointerFrame(); }
        return;
    }
    if (!animate || goal == raw->geometricBox(Desktop::View::IGeometric::GEOMETRIC_GOAL)) return;
    // Native settled layer commits warp. Start the new geometry from the pose
    // displayed before that commit. Already-running native springs retarget.
    applyLayerMotion(layer, false);
    const auto nextPos = raw->positionAnimation()->goal(), nextSize = raw->sizeAnimation()->goal();
    if (!moving && goal.pos() != nextPos) {
        raw->positionAnimation()->setValueAndWarp(before.pos()); *raw->positionAnimation() = nextPos;
    }
    if (!resizing && goal.size() != nextSize) {
        raw->sizeAnimation()->setValueAndWarp(before.size()); *raw->sizeAnimation() = nextSize;
    }
    ++motionResizes; rememberMotionPose(layer);
}
void unmapLayerMotion(Desktop::View::CLayerSurface* raw) {
    auto layer = raw->m_self.lock();
    auto source = layer ? layer->resource() : nullptr;
    auto* surface = motionSurface(layer);
    uint32_t mode = surface ? surface->motionMode : 0;
    if (!mode && !retiring && layer && layer->m_monitor && layer->m_monitor->m_transform == WL_OUTPUT_TRANSFORM_NORMAL)
        for (const auto& cached : foregroundMaterials)
            if (cached.source == source && material::wholeSurface(cached.descriptor, cached.descriptor.width, cached.descriptor.height)) {
                mode = cached.motionMode; break;
            }
    if (!mode || raw->m_ruleApplicator->noanim().valueOrDefault()) {
        reinterpret_cast<MotionCommit>(motionUnmapHook->m_original)(raw); return;
    }
    const auto geometry = raw->m_geometry;
    const auto visible = raw->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
    const auto previous = Animation::mgr()->m_vActiveAnimatedVariables;
    // The native snapshot and fadeout must use the same current pose. Otherwise
    // early dismissal first warps to the opening destination and visibly jumps.
    raw->positionAnimation()->setValueAndWarp(visible.pos());
    raw->sizeAnimation()->setValueAndWarp(visible.size());
    raw->m_geometry = visible;
    if (mode == 1) { motionClosingController = &raw->m_animationController; motionClosingBox = visible; }
    reinterpret_cast<MotionCommit>(motionUnmapHook->m_original)(raw);
    motionClosingController = nullptr;
    raw->m_geometry = geometry;
    const auto created = Animation::mgr()->m_vActiveAnimatedVariables;
    for (const auto& variable : created) {
        if (!variable || std::ranges::find(previous, variable) != previous.end()) continue;
        auto config = variable->getConfig().lock();
        if (config != Config::animationTree()->getAnimationPropertyConfig("layersOut") &&
            config != Config::animationTree()->getAnimationPropertyConfig("fadeLayersOut")) continue;
        if (mode == 2) { variable->warp(); continue; }
        if (variable->m_Type != AVARTYPE_VECTOR) continue;
        if (!leaseMotion(variable, source, true)) continue;
        variable->onAnimationBegin();
    }
    ++motionCloses; pruneMotion();
}
using MotionHit = SP<CWLSurfaceResource> (*)(const Desktop::CViewHitTester*, const Vector2D&, std::vector<PHLLSREF>*, Vector2D*, PHLLS*, bool);
SP<CWLSurfaceResource> hitLayerMotion(const Desktop::CViewHitTester* self, const Vector2D& point,
                                    std::vector<PHLLSREF>* layers, Vector2D* coords, PHLLS* found, bool aboveLock) {
    if (!layers) return nullptr;
    if (retiring || std::ranges::none_of(*layers, [](const auto& layer) { return bool(motionSurface(layer.lock())); }))
        return reinterpret_cast<MotionHit>(motionHitHook->m_original)(self, point, layers, coords, found, aboveLock);
    for (const auto& weak : *layers | std::views::reverse) {
        auto layer = weak.lock();
        auto* surface = motionSurface(layer);
        if (!surface) {
            std::vector<PHLLSREF> single{weak};
            auto hit = reinterpret_cast<MotionHit>(motionHitHook->m_original)(self, point, &single, coords, found, aboveLock);
            if (hit) return hit;
            continue;
        }
        if (aboveLock && layer->m_ruleApplicator->aboveLock().valueOrDefault() != 2) continue;
        const auto visible = layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
        const auto root = layer->resource();
        const double scale = std::min(visible.width / root->m_current.size.x, visible.height / root->m_current.size.y);
        const auto local = material::motionLocal({point.x, point.y}, {visible.x, visible.y, visible.width, visible.height},
            {0, 0, root->m_current.size.x, root->m_current.size.y}, surface->current.radius * scale);
        if (!local) continue;
        auto [hit, childLocal] = root->at({local->x, local->y}, true);
        if (!hit || (!hit->m_current.inputIsInfinite && hit->m_current.input.empty())) continue;
        *found = layer; *coords = childLocal; ++motionHits; return hit;
    }
    return nullptr;
}
using MotionGrab = void (*)(CSeatManager*, uint32_t, const Vector2D&);
void grabLayerMotion(CSeatManager* seat, uint32_t time, const Vector2D& local) {
    // Native implicit pointer grabs bypass layerSurfaceAt and subtract only
    // the surface origin. Preserve that grab while correcting its local scale,
    // including coordinates outside the pane so GTK can cancel/drag normally.
    if (!retiring && g_pInputManager->hasHeldButtons()) {
        auto* surface = lookup(seat->m_state.pointerFocus.lock());
        const auto layer = surface && surface->motionMode ? motionLayer(surface) : nullptr;
        if (layer) {
            const auto box = layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
            const auto point = Pointer::mgr()->position(), size = layer->resource()->m_current.size;
            const auto mapped = material::motionAffineLocal({point.x, point.y}, {box.x, box.y, box.width, box.height}, {0, 0, size.x, size.y});
            if (mapped) {
                ++motionGrabUpdates;
                reinterpret_cast<MotionGrab>(motionGrabHook->m_original)(seat, time, {mapped->x, mapped->y}); return;
            }
        }
    }
    reinterpret_cast<MotionGrab>(motionGrabHook->m_original)(seat, time, local);
}
void refreshMotionPointer(PHLMONITOR monitor) {
    pruneMotion(); bool changed = false;
    for (auto& pose : motionPoses) {
        if (pose.layer->m_monitor != monitor || !motionSurface(pose.layer.lock())) continue;
        const auto box = pose.layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
        if (box == pose.box) continue;
        pose.box = box; changed = true;
    }
    if (changed) {
        ++motionPointerUpdates;
        g_pInputManager->simulateMouseMovement();
        // Real input completes a wl_pointer frame after mouseMoveUnified.
        // Renderer-driven stationary-pointer updates need that boundary too.
        g_pSeatManager->sendPointerFrame();
    }
}
std::string motionStatus(Surface* surface) {
    const auto layer = motionLayer(surface);
    if (!layer || !surface->motionMode) return "null";
    const auto box = layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_CURRENT);
    const auto goal = layer->geometricBox(Desktop::View::IGeometric::GEOMETRIC_GOAL);
    return std::format("{{\"box\":[{},{},{},{}],\"goal\":[{},{},{},{}],\"animating\":{},\"alpha\":{}}}",
        box.x, box.y, box.width, box.height, goal.x, goal.y, goal.width, goal.height,
        layer->positionAnimation()->isBeingAnimated() || layer->sizeAnimation()->isBeingAnimated(), layer->alpha()[Desktop::View::LS_ALPHA_FADE]->value());
}
void releaseMotionHooks() {
    motionOpenedListener.reset(); motionReloadListener.reset(); motionRenderListener.reset();
    restoreAllMotion(true);
    for (auto** hook : {&motionCommitHook, &motionUnmapHook, &motionHitHook, &motionOutHook, &motionGrabHook}) {
        if (*hook) { HyprlandAPI::removeFunctionHook(handle, *hook); *hook = nullptr; }
    }
}
void installMotionHooks(HANDLE owner) {
    struct Entry { const char* symbol; void* replacement; CFunctionHook** hook; };
    const Entry entries[] = {
        {"_ZN7Desktop4View13CLayerSurface8onCommitEv", reinterpret_cast<void*>(&commitLayerMotion), &motionCommitHook},
        {"_ZN7Desktop4View13CLayerSurface7onUnmapEv", reinterpret_cast<void*>(&unmapLayerMotion), &motionUnmapHook},
        {"_ZNK7Desktop4View32CLayerSurfaceAnimationController10animateOutEv", reinterpret_cast<void*>(&outLayerMotion), &motionOutHook},
        {"_ZN12CSeatManager17sendPointerMotionEjRKN9Hyprutils4Math8Vector2DE", reinterpret_cast<void*>(&grabLayerMotion), &motionGrabHook},
        {"_ZNK7Desktop14CViewHitTester14layerSurfaceAtERKN9Hyprutils4Math8Vector2DEPSt6vectorINS1_6Memory12CWeakPointerINS_4View13CLayerSurfaceEEESaISB_EEPS3_PNS7_14CSharedPointerISA_EEb", reinterpret_cast<void*>(&hitLayerMotion), &motionHitHook},
    };
    try {
        for (const auto& entry : entries) {
            auto matches = HyprlandAPI::findFunctionsByName(owner, entry.symbol);
            auto match = std::ranges::find_if(matches, [&](const auto& fn) { return fn.signature == entry.symbol; });
            if (match == matches.end()) throw std::runtime_error("native material: motion entry point unavailable");
            *entry.hook = HyprlandAPI::createFunctionHook(owner, match->address, entry.replacement);
            if (!*entry.hook || !(*entry.hook)->hook()) throw std::runtime_error("native material: motion hooks rejected");
        }
    } catch (...) { releaseMotionHooks(); throw; }
}
