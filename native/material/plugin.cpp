#include <hyprland/src/plugins/PluginAPI.hpp>
#include <hyprland/src/Compositor.hpp>
#include <hyprland/src/render/Renderer.hpp>
#include <hyprland/src/render/pass/SurfacePassElement.hpp>
#include <hyprland/src/render/pass/BorderPassElement.hpp>
#include <hyprland/src/render/pass/TexPassElement.hpp>
#include <hyprland/src/render/pass/RectPassElement.hpp>
#include <hyprland/src/render/Framebuffer.hpp>
#include <hyprland/src/desktop/state/WindowState.hpp>
#include <hyprland/src/desktop/view/window/WindowEffectsController.hpp>
#include <hyprland/src/desktop/view/window/WindowPresentation.hpp>
#include <hyprland/src/desktop/state/FadingOutState.hpp>
#include <hyprland/src/desktop/state/ViewHitTester.hpp>
#include <hyprland/src/desktop/view/LayerSurface.hpp>
#include <hyprland/src/protocols/LayerShell.hpp>
#include <hyprland/src/animation/AnimationManager.hpp>
#include <hyprland/src/config/shared/animation/AnimationTree.hpp>
#include <hyprland/src/managers/input/InputManager.hpp>
#include <hyprland/src/managers/SeatManager.hpp>
#include <hyprland/src/pointer/PointerManager.hpp>
#include <hyprland/src/event/EventBus.hpp>
#include <hyprland/src/managers/eventLoop/EventLoopManager.hpp>
#include <hyprland/src/protocols/core/Compositor.hpp>
#include <hyprland/src/desktop/view/WLSurface.hpp>
#include <hyprland/src/output/Monitor.hpp>
#include <wayland-server-core.h>
#include <GLES3/gl32.h>
#include <GLES2/gl2ext.h>
#include <algorithm>
#include <array>
#include <chrono>
#include <cstring>
#include <memory>
#include <stdexcept>
#include <vector>
#include <unordered_set>
#include "descriptor.hpp"
#include "glass.hpp"
#include "contrast.hpp"
#include "damage.hpp"
#include "motion.hpp"
#include "compatibility.hpp"
#include "server.h"

using namespace Render;
namespace {
HANDLE handle;
CFunctionHook* passHook = nullptr;
CFunctionHook* commitHook = nullptr;
CFunctionHook* renderHook = nullptr;
CFunctionHook* damageBoxHook = nullptr;
CFunctionHook* damageRegionHook = nullptr;
unsigned contrastDamageDepth = 0;
struct ContrastDamageGuard {
    ContrastDamageGuard() { ++contrastDamageDepth; }
    ~ContrastDamageGuard() { --contrastDamageDepth; }
};
CHyprSignalListener pointerListener;
Vector2D lastPointer;
uint64_t lightDamageEvents = 0, lightDamageRegions = 0;
struct Surface;
void restoreSurfaceMotion(Surface*, bool);
struct OpticalReach { CBox box; double pixels; Surface* owner; };
std::unordered_map<CRenderPass*, std::vector<OpticalReach>> opticalRegions;
std::unordered_map<CRenderPass*, std::unordered_set<Desktop::View::CWindow*>> windowFrames;
bool framesEnabled = true;
bool retiring = false;
uint64_t frameDraws = 0, borderReplacements = 0;
uint64_t renderPasses = 0;
wl_global* global = nullptr;
std::vector<wl_resource*> managers;
SP<IPC::Socket1::SCommand> statusCommand;
SP<IPC::Socket1::SCommand> retirementCommand;
GLuint program = 0, vao = 0;
enum ShaderUniform { UScene, UFramebuffer, UDrawBox, USourceBox, UCopySize,
                     UOffset, UGlass, ULensBox, UOptics, UTreatment, UBrightness, UCount };
std::array<GLint, UCount> uniforms;
struct Snapshot { GLuint texture = 0; int width = 0, height = 0; } snapshots[2];
uint64_t draws = 0, copiedPixels = 0, commits = 0;
double cpuUs = 0;
double setupUs = 0;
struct GPUQuery { GLuint id = 0; bool pending = false; };
std::array<GPUQuery, 8> queries;
PFNGLGETQUERYOBJECTUI64VEXTPROC queryResult = nullptr;
bool gpuAvailable = false;
uint64_t gpuSamples = 0, gpuDisjoints = 0;
double gpuTotalUs = 0;
std::vector<double> gpuRecentUs;
struct ContrastRead {
    GLuint buffer = 0;
    GLsync fence = nullptr;
    Surface* owner = nullptr;
    uint32_t serial = 0;
    uint32_t preferenceEpoch = 0;
    std::chrono::steady_clock::time_point submitted;
};
std::array<ContrastRead, 8> contrastReads;
GLuint contrastProgram = 0, contrastFB = 0, contrastTexture = 0;
std::array<GLint, 7> contrastUniforms;
SP<CEventLoopTimer> contrastTimer;
uint64_t contrastProbes = 0, contrastReplies = 0, contrastFailures = 0;

void pollGPU() {
    if (!gpuAvailable) return;
    GLint disjoint = 0; glGetIntegerv(GL_GPU_DISJOINT_EXT, &disjoint);
    if (disjoint) {
        ++gpuDisjoints; gpuSamples = 0; gpuTotalUs = 0; gpuRecentUs.clear();
        for (auto& q : queries) q.pending = false;
        return;
    }
    for (auto& q : queries) {
        if (!q.pending) continue;
        GLuint ready = 0; glGetQueryObjectuiv(q.id, GL_QUERY_RESULT_AVAILABLE, &ready);
        if (!ready) continue; // never block waiting for a GPU result
        GLuint64 ns = 0; queryResult(q.id, GL_QUERY_RESULT, &ns); q.pending = false;
        double us = ns / 1000.0; ++gpuSamples; gpuTotalUs += us;
        if (gpuRecentUs.size() == 512) gpuRecentUs.erase(gpuRecentUs.begin());
        gpuRecentUs.push_back(us);
    }
}

struct Surface {
    wl_resource* resource = nullptr;
    WP<CWLSurfaceResource> surface;
    material::Descriptor pending, current;
    bool dirty = false, active = false;
    bool contrastPending = false;
    bool contrastDirty = false, contrastForced = false;
    bool foregroundEnabled = false;
    uint32_t motionMode = 0;
    int darkInk = -1;
    uint32_t foregroundSerial = 0;
    uint32_t foregroundEpoch = 0;
    std::chrono::steady_clock::time_point lastContrastProbe;
    uint32_t reportedSerial = 0;
    uint64_t clientCommits = 0;
    std::string reason = "awaiting commit";
    struct Queued { WP<SSurfaceState> state; material::Descriptor descriptor; };
    std::vector<Queued> queued;
    CHyprSignalListener queueListener, destroyListener;
    void state(bool enabled, const std::string& why) {
        if (active == enabled && reason == why && reportedSerial == current.serial)
            return;
        active = enabled;
        if (!enabled && why != "awaiting commit") restoreSurfaceMotion(this, true);
        if (!enabled) darkInk = -1;
        reason = why;
        reportedSerial = current.serial;
        native_material_surface_v1_send_state(resource, current.serial, active, reason.c_str());
    }
    void damage() {
        if (auto s = surface.lock()) {
            auto view = Desktop::View::CWLSurface::fromResource(s);
            if (view) {
                auto box = view->getSurfaceBoxGlobal();
                // Include the maximum optical shadow when clearing/removing a
                // descriptor, even after current has become a disabled state.
                if (box) {
                    const double scale = s->m_current.size.x > 0 ? box->width / s->m_current.size.x : 1.0;
                    g_pHyprRenderer->damageBox(box->copy().expand(20 * scale));
                }
            }
        }
    }
};
std::vector<std::unique_ptr<Surface>> surfaces;

// GTK may release its material object before the null-buffer unmap. Retain
// only the descriptor for the last matching foreground texture. A new buffer
// or explicit clear invalidates it; these caches never own a client or animation.
struct ForegroundMaterial {
    WP<CWLSurfaceResource> source;
    WP<ITexture> foreground;
    material::Descriptor descriptor;
    uint32_t motionMode = 0;
};
struct ClosingLens {
    CBox sourceBox;
    double scale, opacity, rounding, rim, brightness;
    material::Descriptor descriptor;
    bool window, frame;
};
struct ClosingMaterial {
    WP<ITexture> texture;
    PHLMONITORREF monitor;
    std::vector<ClosingLens> lenses;
    bool replacesBlur = false;
};
std::vector<ForegroundMaterial> foregroundMaterials;
std::vector<ClosingMaterial> closingMaterials;
uint64_t closingPasses = 0, closingSnapshots = 0, closingWindowPasses = 0, closingBlurReplacements = 0;

void pruneClosingMaterials() {
    std::erase_if(foregroundMaterials, [](auto& item) { return !item.source || !item.foreground; });
    std::erase_if(closingMaterials, [](auto& item) { return !item.texture || !item.monitor; });
}

Surface* lookup(SP<CWLSurfaceResource> surface) {
    for (auto& s : surfaces)
        if (s->surface.lock() == surface) return s.get();
    return nullptr;
}
bool layerAliveAndVisible(const PHLLS& layer) {
    return layer && layer->mapped() && !(layer->m_flags & Desktop::View::LAYER_FLAG_DEAD);
}
#include "layer-motion.hpp"
void destroyRequest(wl_client*, wl_resource* resource) { wl_resource_destroy(resource); }
void regionRequest(wl_client*, wl_resource* resource, uint32_t serial, int32_t x, int32_t y, int32_t w, int32_t h, uint32_t offset) {
    auto* s = static_cast<Surface*>(wl_resource_get_user_data(resource));
    material::Descriptor d{serial, x, y, w, h, offset, true};
    if (!material::valid(d, s->pending.serial)) {
        wl_resource_post_error(resource, 0, "invalid region, offset or serial");
        return;
    }
    s->pending = d;
    s->dirty = true;
}
void clearRequest(wl_client*, wl_resource* resource, uint32_t serial) {
    auto* s = static_cast<Surface*>(wl_resource_get_user_data(resource));
    material::Descriptor d; d.serial = serial;
    if (!material::valid(d, s->pending.serial)) {
        wl_resource_post_error(resource, 0, "invalid serial"); return;
    }
    s->pending = d; s->dirty = true;
}
void glassRequest(wl_client*, wl_resource* resource, uint32_t serial, int32_t x, int32_t y,
                  int32_t w, int32_t h, uint32_t radius, uint32_t lensing, uint32_t diffusion, uint32_t highlights) {
    auto* s = static_cast<Surface*>(wl_resource_get_user_data(resource));
    material::Descriptor d{serial, x, y, w, h, 0, true, true, radius, lensing, diffusion, highlights};
    if (!material::valid(d, s->pending.serial)) {
        wl_resource_post_error(resource, 0, "invalid glass geometry, controls or serial"); return;
    }
    s->pending = d; s->dirty = true;
}
void foregroundRequest(wl_client*, wl_resource* resource, uint32_t enabled) {
    auto* s = static_cast<Surface*>(wl_resource_get_user_data(resource));
    if (enabled > 1) { wl_resource_post_error(resource, 0, "invalid foreground preference"); return; }
    if (s->foregroundEnabled == bool(enabled)) return;
    s->foregroundEnabled = enabled; ++s->foregroundEpoch; s->darkInk = -1; s->foregroundSerial = 0;
    s->contrastDirty = s->contrastForced = false;
    if (enabled) s->damage();
}
void motionRequest(wl_client*, wl_resource* resource, uint32_t mode) {
    auto* s = static_cast<Surface*>(wl_resource_get_user_data(resource));
    if (mode > 2) { wl_resource_post_error(resource, 0, "invalid motion preference"); return; }
    if (s->motionMode == mode) return;
    s->motionMode = mode;
    for (auto& cached : foregroundMaterials) if (cached.source == s->surface) cached.motionMode = mode;
    if (!mode) {
        restoreSurfaceMotion(s, true);
        if (motionLayer(s)) { g_pInputManager->simulateMouseMovement(); g_pSeatManager->sendPointerFrame(); }
    }
    else if (const auto layer = motionLayer(s); layer) applyLayerMotion(layer, false);
}
const struct native_material_surface_v1_interface surfaceImpl = {destroyRequest, regionRequest, clearRequest, glassRequest, foregroundRequest, motionRequest};
void surfaceDestroyed(wl_resource* resource) {
    auto* s = static_cast<Surface*>(wl_resource_get_user_data(resource));
    restoreSurfaceMotion(s, false);
    // Readback completion may outlive a closed GTK surface. Keep the bounded
    // GPU slot until completion, but never retain or dereference its owner.
    for (auto& read : contrastReads) if (read.owner == s) read.owner = nullptr;
    s->damage();
    std::erase_if(surfaces, [s](auto& item) { return item.get() == s; });
}
void getSurface(wl_client* client, wl_resource* manager, uint32_t id, wl_resource* surfaceResource) {
    auto source = CWLSurfaceResource::fromResource(surfaceResource);
    const auto clientCount = std::count_if(surfaces.begin(), surfaces.end(), [client](auto& s) {
        return wl_resource_get_client(s->resource) == client;
    });
    if (!source || source->client() != client || lookup(source) || surfaces.size() >= 128 || clientCount >= 16) {
        wl_resource_post_error(manager, 0, "invalid, duplicate or excessive material surface"); return;
    }
    auto entry = std::make_unique<Surface>();
    auto* s = entry.get();
    s->surface = source;
    s->resource = wl_resource_create(client, &native_material_surface_v1_interface, wl_resource_get_version(manager), id);
    if (!s->resource) { wl_client_post_no_memory(client); return; }
    wl_resource_set_implementation(s->resource, &surfaceImpl, s, surfaceDestroyed);
    s->queueListener = source->m_events.stateCommit.listen([s](WP<SSurfaceState> state) {
        std::erase_if(s->queued, [](auto& q) { return !q.state; });
        if (s->queued.size() >= 256) {
            wl_resource_post_error(s->resource, 0, "excessive pending commits"); return;
        }
        s->queued.push_back({state, s->pending});
        // A descriptor-only commit must not be skipped by the FIFO fast path.
        if (s->dirty && state) state->updated.bits.damage = true;
        s->dirty = false;
    });
    s->destroyListener = source->m_events.destroy.listen([s] {
        restoreSurfaceMotion(s, false);
        s->surface.reset(); s->state(false, "surface destroyed");
    });
    surfaces.emplace_back(std::move(entry));
    if (retiring) s->state(false, "renderer retiring");
}
using CommitState = void (*)(CWLSurfaceResource*, SSurfaceState&);
void applyCommit(CWLSurfaceResource* source, SSurfaceState& state) {
    Surface* s = nullptr;
    for (auto& entry : surfaces) if (entry->surface.get() == source) { s = entry.get(); break; }
    bool changed = false;
    if (s) {
        auto q = std::find_if(s->queued.begin(), s->queued.end(), [&state](auto& item) { return item.state.get() == &state; });
        if (q != s->queued.end()) {
            changed = s->current.serial != q->descriptor.serial;
            s->current = q->descriptor;
            s->queued.erase(q);
        } else if (&state == &source->m_pending) {
            // Hyprland applies an explicit null-buffer commit without queueing.
            changed = s->current.serial != s->pending.serial;
            s->current = s->pending; s->dirty = false;
        }
    }
    // A new buffer cannot inherit the previous foreground's material. Preserve
    // it for a null-buffer commit: Hyprland snapshots the old foreground while
    // applying that commit, before starting the native closing animation.
    if ((state.updated.bits.buffer && state.buffer) || (s && !s->current.enabled))
        std::erase_if(foregroundMaterials, [source](auto& item) { return item.source.get() == source; });
    if (s && !s->current.enabled) restoreSurfaceMotion(s, true);
    reinterpret_cast<CommitState>(commitHook->m_original)(source, state);
    if (s) ++s->clientCommits;
    if (!s || !changed) return;
    ++commits; s->damage();
    if (retiring) { s->state(false, "renderer retiring"); return; }
    auto view = Desktop::View::CWLSurface::fromResource(s->surface.lock());
    if (!view || (view->m_hasBackgroundEffect && !view->m_blurRegion.empty()) || !material::fits(s->current, source->m_current.size.x, source->m_current.size.y))
        s->state(false, "disabled, incompatible backend or out of bounds");
    s->state(s->active, s->reason);
}
const struct native_material_manager_v1_interface managerImpl = {destroyRequest, getSurface};
void bindManager(wl_client* client, void*, uint32_t version, uint32_t id) {
    if (managers.size() >= 128) { wl_client_post_no_memory(client); return; }
    auto* resource = wl_resource_create(client, &native_material_manager_v1_interface, std::min(version, 4u), id);
    if (!resource) { wl_client_post_no_memory(client); return; }
    managers.push_back(resource);
    wl_resource_set_implementation(resource, &managerImpl, nullptr, [](wl_resource* r) { std::erase(managers, r); });
    native_material_manager_v1_send_capabilities(resource, !retiring, material::MAX_OFFSET);
    if (wl_resource_get_version(resource) >= 2)
        native_material_manager_v1_send_glass_capabilities(resource, !retiring, 32, 12, 100);
    if (wl_resource_get_version(resource) >= 4) native_material_manager_v1_send_motion_capabilities(resource, !retiring);
}

GLuint compile(GLenum type, const char* source) {
    GLuint shader = glCreateShader(type);
    glShaderSource(shader, 1, &source, nullptr); glCompileShader(shader);
    GLint ok; glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (!ok) { glDeleteShader(shader); throw std::runtime_error("material shader compilation failed"); }
    return shader;
}
void initGL() {
    if (program) return;
    const char* vertex = R"(#version 300 es
        uniform vec4 box; uniform vec2 fb;
        void main() {
            vec2 q = vec2((gl_VertexID >> 1) & 1, gl_VertexID & 1);
            vec2 p = box.xy + q * box.zw;
            gl_Position = vec4(p / fb * 2.0 - 1.0, 0.0, 1.0);
        })";
    GLuint v = compile(GL_VERTEX_SHADER, vertex), f = 0;
    try { f = compile(GL_FRAGMENT_SHADER, material::fragment); }
    catch (...) { glDeleteShader(v); throw; }
    program = glCreateProgram(); glAttachShader(program, v); glAttachShader(program, f); glLinkProgram(program);
    glDeleteShader(v); glDeleteShader(f);
    GLint ok; glGetProgramiv(program, GL_LINK_STATUS, &ok);
    if (!ok) { glDeleteProgram(program); program = 0; throw std::runtime_error("material shader link failed"); }
    constexpr std::array<const char*, UCount> names = {"scene", "fb", "box", "sourceBox", "copySize",
        "offset", "glass", "lensBox", "optics", "treatment", "brightness"};
    for (size_t i = 0; i < names.size(); ++i) uniforms[i] = glGetUniformLocation(program, names[i]);
    glGenVertexArrays(1, &vao);
    for (auto& snapshot : snapshots) glGenTextures(1, &snapshot.texture);
    v = compile(GL_VERTEX_SHADER, vertex);
    try { f = compile(GL_FRAGMENT_SHADER, material::contrastFragment); }
    catch (...) { glDeleteShader(v); throw; }
    contrastProgram = glCreateProgram();
    glAttachShader(contrastProgram, v); glAttachShader(contrastProgram, f); glLinkProgram(contrastProgram);
    glDeleteShader(v); glDeleteShader(f);
    glGetProgramiv(contrastProgram, GL_LINK_STATUS, &ok);
    if (!ok) throw std::runtime_error("material contrast shader link failed");
    constexpr std::array<const char*, 7> contrastNames = {"scene", "fb", "box", "sourceBox", "copySize", "lensBox", "maxMip"};
    for (size_t i = 0; i < contrastNames.size(); ++i) contrastUniforms[i] = glGetUniformLocation(contrastProgram, contrastNames[i]);
    GLint oldDraw, oldRead, oldTexture, oldActive, oldPack;
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &oldDraw); glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &oldRead);
    glGetIntegerv(GL_ACTIVE_TEXTURE, &oldActive); glActiveTexture(GL_TEXTURE0);
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &oldTexture); glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &oldPack);
    glGenTextures(1, &contrastTexture); glBindTexture(GL_TEXTURE_2D, contrastTexture);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, 1, 1, 0, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
    glGenFramebuffers(1, &contrastFB); glBindFramebuffer(GL_FRAMEBUFFER, contrastFB);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, contrastTexture, 0);
    const bool complete = glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE;
    for (auto& read : contrastReads) {
        glGenBuffers(1, &read.buffer); glBindBuffer(GL_PIXEL_PACK_BUFFER, read.buffer);
        glBufferData(GL_PIXEL_PACK_BUFFER, 4, nullptr, GL_STREAM_READ);
    }
    glBindBuffer(GL_PIXEL_PACK_BUFFER, oldPack);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, oldDraw); glBindFramebuffer(GL_READ_FRAMEBUFFER, oldRead);
    glBindTexture(GL_TEXTURE_2D, oldTexture); glActiveTexture(oldActive);
    if (!complete) throw std::runtime_error("material contrast framebuffer unavailable");
    const char* extensions = reinterpret_cast<const char*>(glGetString(GL_EXTENSIONS));
    gpuAvailable = extensions && std::string_view(extensions).contains("GL_EXT_disjoint_timer_query");
    queryResult = reinterpret_cast<PFNGLGETQUERYOBJECTUI64VEXTPROC>(eglGetProcAddress("glGetQueryObjectui64vEXT"));
    gpuAvailable = gpuAvailable && queryResult;
    if (gpuAvailable) for (auto& q : queries) glGenQueries(1, &q.id);
}

void releaseGL() {
    if (contrastTimer) { g_pEventLoopManager->removeTimer(contrastTimer); contrastTimer.reset(); }
    auto backend = g_pHyprRenderer->glBackend();
    EGLDisplay previousDisplay = eglGetCurrentDisplay();
    EGLContext previousContext = eglGetCurrentContext();
    EGLSurface previousDraw = eglGetCurrentSurface(EGL_DRAW), previousRead = eglGetCurrentSurface(EGL_READ);
    if (backend && eglMakeCurrent(backend->m_eglDisplay, EGL_NO_SURFACE, EGL_NO_SURFACE, backend->m_eglContext)) {
        for (auto& snapshot : snapshots) glDeleteTextures(1, &snapshot.texture);
        glDeleteVertexArrays(1, &vao); if (program) glDeleteProgram(program);
        for (auto& q : queries) if (q.id) glDeleteQueries(1, &q.id);
        for (auto& read : contrastReads) {
            if (read.fence) glDeleteSync(read.fence);
            if (read.buffer) glDeleteBuffers(1, &read.buffer);
        }
        glDeleteFramebuffers(1, &contrastFB); glDeleteTextures(1, &contrastTexture);
        if (contrastProgram) glDeleteProgram(contrastProgram);
        eglMakeCurrent(previousDisplay == EGL_NO_DISPLAY ? backend->m_eglDisplay : previousDisplay, previousDraw, previousRead, previousContext);
    }
    program = vao = 0;
    uniforms.fill(-1);
    for (auto& snapshot : snapshots) snapshot = {};
    queries = {}; gpuAvailable = false;
    contrastReads = {}; contrastProgram = contrastFB = contrastTexture = 0;
}

void wakeContrastAfter(Time::steady_dur delay) {
    if (!contrastTimer) return;
    delay = std::max(delay, Time::steady_dur{std::chrono::milliseconds(1)});
    if (!contrastTimer->armed() || contrastTimer->leftUs() > std::chrono::duration<double, std::micro>(delay).count())
        contrastTimer->updateTimeout(delay);
}

// Complete outstanding reductions and one trailing sample after real damage
// overtakes a pending/throttled probe. This drains; it is not an animation loop.
void pollContrast(SP<CEventLoopTimer> timer, void*) {
    auto backend = g_pHyprRenderer->glBackend();
    EGLDisplay previousDisplay = eglGetCurrentDisplay();
    EGLContext previousContext = eglGetCurrentContext();
    EGLSurface previousDraw = eglGetCurrentSurface(EGL_DRAW), previousRead = eglGetCurrentSurface(EGL_READ);
    if (!backend || !eglMakeCurrent(backend->m_eglDisplay, EGL_NO_SURFACE, EGL_NO_SURFACE, backend->m_eglContext)) {
        ++contrastFailures; timer->updateTimeout(std::nullopt); return;
    }
    GLint oldPack; glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &oldPack);
    bool pending = false, delivered = false;
    const auto now = std::chrono::steady_clock::now();
    for (auto& read : contrastReads) {
        if (!read.fence) continue;
        GLenum result = glClientWaitSync(read.fence, 0, 0); // zero wait, never stall rendering
        if (result == GL_TIMEOUT_EXPIRED && now - read.submitted < std::chrono::seconds(1)) { pending = true; continue; }
        auto* owner = read.owner;
        if (owner) owner->contrastPending = false;
        if ((result == GL_ALREADY_SIGNALED || result == GL_CONDITION_SATISFIED) && owner &&
            owner->active && owner->foregroundEnabled && owner->current.glass && owner->current.serial == read.serial && owner->foregroundEpoch == read.preferenceEpoch) {
            glBindBuffer(GL_PIXEL_PACK_BUFFER, read.buffer);
            auto* value = static_cast<const unsigned char*>(glMapBufferRange(GL_PIXEL_PACK_BUFFER, 0, 4, GL_MAP_READ_BIT));
            if (value) {
                const int ink = material::foregroundInk(owner->darkInk, value[0] / 255.0);
                glUnmapBuffer(GL_PIXEL_PACK_BUFFER);
                if (ink != owner->darkInk || owner->foregroundSerial != read.serial) {
                    owner->darkInk = ink; owner->foregroundSerial = read.serial; ++contrastReplies; delivered = true;
                    native_material_surface_v1_send_foreground(owner->resource, read.serial, ink);
                }
            } else ++contrastFailures;
        } else if (owner && owner->active && owner->foregroundEnabled && owner->current.glass &&
                   (owner->current.serial != read.serial || owner->foregroundEpoch != read.preferenceEpoch)) {
            // A queued resize can overtake its first contrast reply. Request
            // one current-geometry sample instead of retaining stale ink until
            // unrelated future activity happens to repaint the whole pane.
            owner->contrastDirty = false; owner->contrastForced = true;
            ContrastDamageGuard guard; owner->damage();
        } else if (result == GL_WAIT_FAILED || result == GL_TIMEOUT_EXPIRED) ++contrastFailures;
        glDeleteSync(read.fence); read.fence = nullptr; read.owner = nullptr;
    }
    glBindBuffer(GL_PIXEL_PACK_BUFFER, oldPack);
    eglMakeCurrent(previousDisplay == EGL_NO_DISPLAY ? backend->m_eglDisplay : previousDisplay, previousDraw, previousRead, previousContext);
    if (delivered) wl_display_flush_clients(g_pCompositor->m_wlDisplay);
    std::optional<Time::steady_dur> next = pending ? std::optional<Time::steady_dur>{std::chrono::milliseconds(16)} : std::nullopt;
    for (auto& owner : surfaces) {
        if (!owner->active || !owner->current.glass || !owner->foregroundEnabled) {
            owner->contrastDirty = owner->contrastForced = false; continue;
        }
        if (!owner->contrastDirty) continue;
        auto delay = owner->lastContrastProbe + std::chrono::milliseconds(100) - now;
        if (delay <= Time::steady_dur::zero() && !owner->contrastPending) {
            owner->contrastDirty = false; owner->contrastForced = true;
            ContrastDamageGuard guard; owner->damage();
        } else {
            delay = std::max(delay, Time::steady_dur{std::chrono::milliseconds(16)});
            if (!next || delay < *next) next = delay;
        }
    }
    timer->updateTimeout(next);
}

bool contrastDue(Surface* owner) {
    if (!owner || !owner->foregroundEnabled || !owner->current.glass || owner->contrastPending || !contrastTimer ||
        wl_resource_get_version(owner->resource) < 3) return false;
    const auto now = std::chrono::steady_clock::now();
    return owner->foregroundSerial != owner->current.serial || now - owner->lastContrastProbe >= std::chrono::milliseconds(100);
}

void queueContrast(Surface* owner, const CBox& lens, int x, int y, int width, int height, const Snapshot& snapshot) {
    if (!contrastDue(owner)) return;
    const auto now = std::chrono::steady_clock::now();
    auto slot = std::find_if(contrastReads.begin(), contrastReads.end(), [](auto& read) { return !read.fence; });
    if (slot == contrastReads.end()) {
        owner->contrastDirty = true; wakeContrastAfter(std::chrono::milliseconds(16)); return;
    }
    // Partial shoulder/input damage is not a fresh sample of the whole pane.
    // Sampling a clipped copy would incorrectly turn the entire foreground.
    if (!lens.inside(CBox{double(x), double(y), double(width), double(height)})) return;
    GLint oldDraw, oldRead, viewport[4], oldPack, packing[4];
    GLboolean mask[4];
    glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &oldDraw); glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &oldRead);
    glGetIntegerv(GL_VIEWPORT, viewport); glGetIntegerv(GL_PIXEL_PACK_BUFFER_BINDING, &oldPack);
    glGetIntegerv(GL_PACK_ALIGNMENT, &packing[0]); glGetIntegerv(GL_PACK_ROW_LENGTH, &packing[1]);
    glGetIntegerv(GL_PACK_SKIP_PIXELS, &packing[2]); glGetIntegerv(GL_PACK_SKIP_ROWS, &packing[3]);
    glGetBooleanv(GL_COLOR_WRITEMASK, mask);
    glBindFramebuffer(GL_FRAMEBUFFER, contrastFB); glViewport(0, 0, 1, 1); glColorMask(true, true, true, true);
    glDisable(GL_BLEND); glDisable(GL_SCISSOR_TEST);
    glUseProgram(contrastProgram);
    glUniform1i(contrastUniforms[0], 0); glUniform2f(contrastUniforms[1], 1, 1);
    glUniform4f(contrastUniforms[2], 0, 0, 1, 1);
    glUniform4f(contrastUniforms[3], x, y, snapshot.width, snapshot.height);
    glUniform2f(contrastUniforms[4], width, height);
    glUniform4f(contrastUniforms[5], lens.x, lens.y, lens.width, lens.height);
    glUniform1f(contrastUniforms[6], owner->current.diffusion ? 4.0 : 0.0);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, slot->buffer);
    glPixelStorei(GL_PACK_ALIGNMENT, 1); glPixelStorei(GL_PACK_ROW_LENGTH, 0);
    glPixelStorei(GL_PACK_SKIP_PIXELS, 0); glPixelStorei(GL_PACK_SKIP_ROWS, 0);
    glReadPixels(0, 0, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, nullptr);
    slot->fence = glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
    if (slot->fence) {
        slot->owner = owner; slot->serial = owner->current.serial; slot->submitted = now;
        slot->preferenceEpoch = owner->foregroundEpoch;
        owner->lastContrastProbe = now; owner->contrastPending = true; owner->contrastDirty = false; ++contrastProbes;
        wakeContrastAfter(std::chrono::milliseconds(16));
        glFlush();
    } else ++contrastFailures;
    glPixelStorei(GL_PACK_ALIGNMENT, packing[0]); glPixelStorei(GL_PACK_ROW_LENGTH, packing[1]);
    glPixelStorei(GL_PACK_SKIP_PIXELS, packing[2]); glPixelStorei(GL_PACK_SKIP_ROWS, packing[3]);
    glBindBuffer(GL_PIXEL_PACK_BUFFER, oldPack);
    glBindFramebuffer(GL_DRAW_FRAMEBUFFER, oldDraw); glBindFramebuffer(GL_READ_FRAMEBUFFER, oldRead);
    glViewport(viewport[0], viewport[1], viewport[2], viewport[3]); glColorMask(mask[0], mask[1], mask[2], mask[3]);
}

// Observe fresh monitor damage before it is accumulated with older swapchain
// damage. Render-pass damage can contain our own prior refreshes, so using it
// to detect scene changes creates a persistent feedback loop under VFR.
void contrastDamage(Monitor::CMonitor* monitor, const CRegion& region) {
    if (contrastDamageDepth || !contrastTimer || region.empty()) return;
    for (auto& owner : surfaces) {
        if (!owner->active || !owner->foregroundEnabled || !owner->current.glass) continue;
        auto source = owner->surface.lock();
        auto view = source ? Desktop::View::CWLSurface::fromResource(source) : nullptr;
        auto box = view ? view->getSurfaceBoxGlobal() : std::nullopt;
        if (!box || source->m_current.size.x <= 0 || source->m_current.size.y <= 0) continue;
        const double sx = box->width / source->m_current.size.x, sy = box->height / source->m_current.size.y;
        const auto& d = owner->current;
        CBox lens{box->x + d.x * sx - monitor->m_position.x, box->y + d.y * sy - monitor->m_position.y,
                  d.width * sx, d.height * sy};
        lens.scale(monitor->m_scale).expand(material::reach(d) * std::min(sx, sy) * monitor->m_scale);
        if (region.copy().intersect(lens).empty()) continue;
        owner->contrastDirty = true;
        wakeContrastAfter(owner->lastContrastProbe + std::chrono::milliseconds(100) - std::chrono::steady_clock::now());
    }
}
using DamageBox = void (*)(Monitor::CMonitor*, const CBox&);
void damageBox(Monitor::CMonitor* monitor, const CBox& box) {
    contrastDamage(monitor, CRegion{box});
    reinterpret_cast<DamageBox>(damageBoxHook->m_original)(monitor, box);
}
using DamageRegion = void (*)(Monitor::CMonitor*, const pixman_region32_t*);
void damageRegion(Monitor::CMonitor* monitor, const pixman_region32_t* region) {
    contrastDamage(monitor, CRegion{const_cast<pixman_region32_t*>(region)});
    reinterpret_cast<DamageRegion>(damageRegionHook->m_original)(monitor, region);
}

Vector2D lightDirection(const CBox& lens, const Vector2D& cursor) {
    return {-0.48 + std::clamp((cursor.x - lens.x - lens.width / 2) / std::max(lens.width, 1.0), -1.0, 1.0) * 0.22,
            -0.64 + std::clamp((cursor.y - lens.y - lens.height / 2) / std::max(lens.height, 1.0), -1.0, 1.0) * 0.22};
}

class MaterialPass : public IPassElement {
    CBox box;
    double offset;
    material::Descriptor descriptor;
    double clientScale;
    Surface* owner;
    double opacity, radius, frameWidth, brightness;
    bool windowMaterial;
  public:
    static inline unsigned consecutiveFailures = 0;
    static inline uint64_t renderFailures = 0;
    static inline std::string lastFailure;
    static inline bool failed = false;
    MaterialPass(CBox b, double scale, material::Descriptor d, Surface* s = nullptr,
                 double alpha = 1, double rounding = -1, double rim = 0, bool window = false, double lightness = 1)
        : box(b), offset(d.offset * scale), descriptor(d), clientScale(scale), owner(s),
          opacity(alpha), radius(rounding < 0 ? d.radius * scale : rounding), frameWidth(rim), brightness(lightness), windowMaterial(window) {}
    bool needsLiveBlur(Render::CRenderContext&) override { return true; }
    bool needsPrecomputeBlur(Render::CRenderContext&) override { return false; }
    const char* passName() override { return "NativeMaterialDiagnostic"; }
    ePassElementType type() override { return EK_CUSTOM; }
    std::optional<CBox> boundingBox(Render::CRenderContext&) override { return box.copy().expand(material::reach(descriptor) * clientScale); }
    CRegion opaqueRegion(Render::CRenderContext&) override { return {}; }
    std::vector<UP<IPassElement>> draw(Render::CRenderContext& ctx) override {
        if (retiring) return {};
        auto& data = ctx.m_data;
        if (std::any_of(data.renderModif.modifs.begin(), data.renderModif.modifs.end(), [](const auto& mod) {
            return mod.first == SRenderModifData::RMOD_TYPE_ROTATE || mod.first == SRenderModifData::RMOD_TYPE_ROTATECENTER;
        })) {
            if (owner) owner->state(false, "unsupported render rotation");
            return {};
        }
        auto begin = std::chrono::steady_clock::now();
        const double transformScale = data.renderModif.enabled ? data.renderModif.combinedScale() : 1;
        const double scale = clientScale * data.pMonitor->m_scale * transformScale;
        auto lens = box.copy().scale(data.pMonitor->m_scale).round();
        if (data.renderModif.enabled) data.renderModif.applyToBox(lens);
        auto rect = lens.copy();
        if (descriptor.glass) rect.expand(20 * scale);
        rect = rect.intersection(CBox{0, 0, data.fbSize.x, data.fbSize.y});
        auto damage = data.damage.copy().intersect(rect);
        if (damage.empty() || rect.empty()) return {};
        const int reach = std::ceil(material::reach(descriptor) * scale);
        // Pointer-driven rim damage can intersect a lens that is already
        // outside the monitor while a layer is being retargeted. Avoid
        // issuing zero-sized or negative framebuffer copies; one such GL
        // error used to revoke every glass surface for the whole session.
        auto copyBox = descriptor.glass ? lens.copy().expand(reach) : damage.getExtents().intersection(rect).round();
        copyBox = copyBox.intersection(CBox{0, 0, data.fbSize.x, data.fbSize.y}).round();
        if (copyBox.empty() || copyBox.width <= 0 || copyBox.height <= 0) return {};
        // Preserve all modified GL state, including Hyprland's cached program.
        GLint oldProgram, oldVAO, oldTexture, oldActive, oldReadFB, drawFB, oldScissor[4];
        GLint srcRGB, dstRGB, srcAlpha, dstAlpha, equationRGB, equationAlpha;
        glGetIntegerv(GL_CURRENT_PROGRAM, &oldProgram); glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &oldVAO);
        glGetIntegerv(GL_ACTIVE_TEXTURE, &oldActive); glActiveTexture(GL_TEXTURE0);
        glGetIntegerv(GL_TEXTURE_BINDING_2D, &oldTexture); glGetIntegerv(GL_SCISSOR_BOX, oldScissor);
        glGetIntegerv(GL_READ_FRAMEBUFFER_BINDING, &oldReadFB); glGetIntegerv(GL_DRAW_FRAMEBUFFER_BINDING, &drawFB);
        glGetIntegerv(GL_BLEND_SRC_RGB, &srcRGB); glGetIntegerv(GL_BLEND_DST_RGB, &dstRGB);
        glGetIntegerv(GL_BLEND_SRC_ALPHA, &srcAlpha); glGetIntegerv(GL_BLEND_DST_ALPHA, &dstAlpha);
        glGetIntegerv(GL_BLEND_EQUATION_RGB, &equationRGB); glGetIntegerv(GL_BLEND_EQUATION_ALPHA, &equationAlpha);
        bool blend = glIsEnabled(GL_BLEND), stencil = glIsEnabled(GL_STENCIL_TEST), scissor = glIsEnabled(GL_SCISSOR_TEST);
        GPUQuery* measuring = nullptr;
        try {
            initGL();
            pollGPU();
            if (gpuAvailable) {
                GLint existing = 0; glGetQueryiv(GL_TIME_ELAPSED_EXT, GL_CURRENT_QUERY, &existing);
                auto free = std::find_if(queries.begin(), queries.end(), [](auto& q) { return !q.pending; });
                if (!existing && free != queries.end()) { measuring = &*free; glBeginQuery(GL_TIME_ELAPSED_EXT, measuring->id); }
            }
            int shift = std::round(offset * data.pMonitor->m_scale);
            // The same bounded backdrop is rebuilt by renderPass. A bounding
            // rectangle around sparse damage can otherwise contain foreground
            // or earlier glass from untouched pixels in the swapchain buffer.
            // Hyprland's intermediate framebuffer uses logical top as GL y=0;
            // the final output transform performs the presentation flip.
            int x = copyBox.x, y = copyBox.y;
            int w = std::min<int>(copyBox.width + (descriptor.glass ? 0 : shift + 1), data.fbSize.x - x), h = copyBox.height;
            // Small shell regions must not regenerate a window-sized mip pyramid.
            // Two reusable allocations keep the same optical samples and quality.
            auto& snapshot = snapshots[static_cast<uint64_t>(w) * h <= 512 * 1024 ? 0 : 1];
            glBindTexture(GL_TEXTURE_2D, snapshot.texture);
            if (w > snapshot.width || h > snapshot.height) {
                snapshot.width = std::max(snapshot.width, ((w + 127) / 128) * 128);
                snapshot.height = std::max(snapshot.height, ((h + 127) / 128) * 128);
                glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA16F, snapshot.width, snapshot.height, 0, GL_RGBA, GL_HALF_FLOAT, nullptr);
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAX_LEVEL, 4);
            }
            // Hyprland binds DRAW only. Sampling READ without this would reuse
            // an unrelated prior framebuffer, including its foreground pixels.
            glBindFramebuffer(GL_READ_FRAMEBUFFER, drawFB);
            glCopyTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, x, y, w, h);
            if (descriptor.glass && descriptor.diffusion) {
                glGenerateMipmap(GL_TEXTURE_2D);
                glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR_MIPMAP_LINEAR);
            } else glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
            glUseProgram(program); glBindVertexArray(vao);
            glUniform1i(uniforms[UScene], 0);
            glUniform2f(uniforms[UFramebuffer], data.fbSize.x, data.fbSize.y);
            glUniform4f(uniforms[UDrawBox], rect.x, rect.y, rect.width, rect.height);
            glUniform4f(uniforms[USourceBox], x, y, snapshot.width, snapshot.height);
            glUniform2f(uniforms[UCopySize], w, h);
            glUniform1f(uniforms[UOffset], shift);
            glUniform1i(uniforms[UGlass], descriptor.glass);
            glUniform4f(uniforms[ULensBox], lens.x, lens.y, lens.width, lens.height);
            const double actualRadius = std::min(radius * data.pMonitor->m_scale * transformScale, std::min(lens.width, lens.height) / 2);
            const double visible = std::clamp(opacity, 0.0, 1.0);
            const double arrival = visible * visible * (3 - 2 * visible);
            glUniform4f(uniforms[UOptics], actualRadius,
                descriptor.lensing * scale * arrival, descriptor.diffusion * scale, descriptor.highlights / 100.0 * arrival);
            const auto cursor = (Pointer::mgr()->position() - data.pMonitor->m_position) * data.pMonitor->m_scale;
            const auto light = lightDirection(lens, cursor);
            glUniform4f(uniforms[UTreatment], opacity,
                frameWidth * data.pMonitor->m_scale * transformScale, light.x, light.y);
            glUniform1f(uniforms[UBrightness], brightness);
            if (descriptor.glass) {
                glEnable(GL_BLEND); glBlendEquationSeparate(GL_FUNC_ADD, GL_FUNC_ADD);
                glBlendFuncSeparate(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
            } else glDisable(GL_BLEND);
            glDisable(GL_STENCIL_TEST); glEnable(GL_SCISSOR_TEST);
            damage.forEachRect([&](const auto& r) {
                if (r.x2 <= r.x1 || r.y2 <= r.y1) return;
                glScissor(r.x1, r.y1, r.x2 - r.x1, r.y2 - r.y1);
                glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
            });
            if (descriptor.glass && frameWidth == 0) queueContrast(owner, lens, x, y, w, h, snapshot);
            if (measuring) { glEndQuery(GL_TIME_ELAPSED_EXT); measuring->pending = true; measuring = nullptr; }
            if (glGetError() != GL_NO_ERROR) throw std::runtime_error("material GL operation failed");
            consecutiveFailures = 0;
            ++draws; copiedPixels += w * h;
            if (windowMaterial) ++frameDraws;
            if (owner) owner->state(true, descriptor.glass ? "live glass" : "diagnostic live scene");
        } catch (const std::exception& error) {
            // A transient damage/driver error must not make every other glass
            // surface disappear. Keep the live CSS/material state and retry
            // the affected pass; revoking the global renderer here used to
            // leave every shell surface in its plain fallback permanently.
            ++renderFailures;
            ++consecutiveFailures;
            lastFailure = error.what();
            if (measuring) { glEndQuery(GL_TIME_ELAPSED_EXT); measuring->pending = true; }
            if (owner && consecutiveFailures <= 8) owner->damage();
            if (consecutiveFailures >= 8) consecutiveFailures = 0;
        }
        glUseProgram(oldProgram); glBindVertexArray(oldVAO); glBindTexture(GL_TEXTURE_2D, oldTexture); glActiveTexture(oldActive);
        glBindFramebuffer(GL_READ_FRAMEBUFFER, oldReadFB);
        glBlendFuncSeparate(srcRGB, dstRGB, srcAlpha, dstAlpha); glBlendEquationSeparate(equationRGB, equationAlpha);
        glScissor(oldScissor[0], oldScissor[1], oldScissor[2], oldScissor[3]);
        (blend ? glEnable : glDisable)(GL_BLEND); (stencil ? glEnable : glDisable)(GL_STENCIL_TEST); (scissor ? glEnable : glDisable)(GL_SCISSOR_TEST);
        cpuUs += std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - begin).count();
        return {};
    }
};
// Each pass follows the compositor's animated texture box. No client IPC,
// theme preference mutation or secondary geometry animation controls its frame.
bool closingCapacity() {
    pruneClosingMaterials();
    const auto fb = g_pHyprRenderer->context().m_data.outFB;
    return fb && fb->getTexture() && (closingMaterials.size() < 128 ||
        std::any_of(closingMaterials.begin(), closingMaterials.end(), [&](auto& item) { return item.texture.lock() == fb->getTexture(); }));
}
bool frameEligible(PHLWINDOW window, PHLMONITOR monitor) {
    if (!window || !monitor || retiring || !framesEnabled || MaterialPass::failed ||
        monitor->m_transform != WL_OUTPUT_TRANSFORM_NORMAL || window->effects().hasActiveTransformers() ||
        (g_pHyprRenderer->context().m_renderingSnapshot && !closingCapacity())) return false;
    auto wlSurface = window->wlSurface();
    auto source = wlSurface ? wlSurface->resource() : nullptr;
    auto owned = source ? lookup(source) : nullptr;
    // A client's explicit clear/high-contrast request also restores its usual
    // compositor frame. Diagnostics retain their original comparison geometry.
    if (owned && (!owned->current.enabled || !owned->current.glass)) return false;
    return source && (!wlSurface->m_hasBackgroundEffect || wlSurface->m_blurRegion.empty());
}
void damageWindows() {
    for (const auto& window : Desktop::windowState()->windows())
        if (window->mapped()) g_pHyprRenderer->damageBox(window->getFullWindowBoundingBox().expand(100));
}
bool windowAliveAndVisible(const PHLWINDOW& window) {
    auto monitor = window ? window->m_monitor.lock() : nullptr;
    return window && window->mapped() && !window->isHidden() && monitor && window->presentation().visibleOnMonitor(monitor);
}
bool viewAliveAndVisible(const SP<Desktop::View::IView>& view) {
    if (!view || !view->mapped()) return false;
    if (auto window = Desktop::View::CWindow::fromView(view)) return windowAliveAndVisible(window);
    if (auto layer = Desktop::View::CLayerSurface::fromView(view)) return layerAliveAndVisible(layer);
    return true;
}
void pointerMoved(Vector2D position, Event::SCallbackInfo&) {
    const auto previous = lastPointer;
    lastPointer = position;
    if (position == previous || MaterialPass::failed) return;
    ContrastDamageGuard contrastGuard;
    bool changed = false;
    auto damageRim = [&](const CBox& lens, double rounding) {
        if (lens.empty() || lightDirection(lens, previous) == lightDirection(lens, position)) return;
        // Only the dielectric shoulder/reflection depends on pointer light.
        // Hardware cursor motion does not otherwise damage these pixels. Keep
        // the flat pane and shadow out of the input-triggered redraw region.
        CRegion region(lens.copy().expand(1));
        auto interior = lens.copy().expand(-std::max(rounding, 40.0));
        if (!interior.empty()) region.subtract(interior);
        g_pHyprRenderer->damageRegion(region);
        ++lightDamageRegions;
        changed = true;
    };
    std::unordered_set<CWLSurfaceResource*> framed;
    for (const auto& window : Desktop::windowState()->windows()) {
        if (!windowAliveAndVisible(window) || !frameEligible(window, window->m_monitor.lock()) || window->presentation().borderSize() <= 0) continue;
        auto source = window->wlSurface()->resource();
        auto owned = lookup(source);
        const bool whole = owned && material::wholeSurface(owned->current, source->m_current.size.x, source->m_current.size.y);
        if (!whole || owned->current.highlights) {
            const double border = window->presentation().borderSize();
            damageRim(window->getWindowMainSurfaceBox().expand(border), (whole ? owned->current.radius : 36) + border);
        }
        if (whole) framed.insert(source.get());
    }
    for (const auto& owned : surfaces) {
        auto source = owned->surface.lock();
        if (!source || framed.contains(source.get()) || !owned->active || !owned->current.glass || !owned->current.highlights) continue;
        auto view = Desktop::View::CWLSurface::fromResource(source);
        if (!view || !viewAliveAndVisible(view->view())) continue;
        auto box = view->getSurfaceBoxGlobal();
        if (!box || source->m_current.size.x <= 0 || source->m_current.size.y <= 0) continue;
        const double sx = box->width / source->m_current.size.x, sy = box->height / source->m_current.size.y;
        const auto& d = owned->current;
        damageRim({box->x + d.x * sx, box->y + d.y * sy, d.width * sx, d.height * sy}, d.radius * std::min(sx, sy));
    }
    if (changed) ++lightDamageEvents;
}
using AddPass = void (*)(CRenderPass*, UP<IPassElement>&&);
void queuePass(CRenderPass* pass, UP<IPassElement>&& element) {
    auto original = reinterpret_cast<AddPass>(passHook->m_original);
    auto& ctx = g_pHyprRenderer->context();
    if (!retiring && !MaterialPass::failed && !ctx.m_renderingSnapshot &&
        (element->type() == EK_TEXTURE || element->type() == EK_RECT)) {
        pruneClosingMaterials();
        const auto monitor = ctx.m_data.pMonitor.lock();
        if (monitor && monitor->m_transform == WL_OUTPUT_TRANSFORM_NORMAL) {
            if (element->type() == EK_RECT) {
                auto* rect = static_cast<CRectPassElement*>(element.get());
                // A window fadeout queues its native blur immediately before
                // its foreground. Remove only a matching registered fadeout's
                // transparent blur rectangle; dim-around and other panes stay.
                if (rect->m_data.blur && rect->m_data.color.a == 0) {
                    for (const auto& fadeout : Desktop::fadingOutState()->fadeouts()) {
                        if (!fadeout || fadeout->monitor() != monitor || !fadeout->framebuffer()) continue;
                        const auto texture = fadeout->framebuffer()->getTexture();
                        const auto found = std::find_if(closingMaterials.begin(), closingMaterials.end(), [&](auto& item) {
                            return item.texture.lock() == texture && item.replacesBlur &&
                                std::any_of(item.lenses.begin(), item.lenses.end(), [](auto& lens) { return !lens.frame || framesEnabled; });
                        });
                        if (found == closingMaterials.end()) continue;
                        const auto effect = fadeout->effects().preBlur;
                        if (effect && effect->box == rect->m_data.box && effect->alpha == rect->m_data.blurA &&
                            effect->round == rect->m_data.round && effect->roundingPower == rect->m_data.roundingPower &&
                            effect->xray == rect->m_data.xray) { ++closingBlurReplacements; return; }
                    }
                }
            } else {
                auto* e = static_cast<CTexPassElement*>(element.get());
                const auto found = std::find_if(closingMaterials.begin(), closingMaterials.end(), [&e](auto& item) {
                    return item.texture.lock() == e->m_data.tex;
                });
                if (found != closingMaterials.end() && found->monitor == monitor &&
                    e->m_data.tex->m_size.x > 0 && e->m_data.tex->m_size.y > 0) {
                    const double sx = e->m_data.box.width / e->m_data.tex->m_size.x;
                    const double sy = e->m_data.box.height / e->m_data.tex->m_size.y;
                    bool injected = false;
                    for (const auto& lens : found->lenses) {
                        if (lens.frame && !framesEnabled) continue;
                        const double transform = std::min(sx, sy);
                        const double scale = lens.scale * transform;
                        const auto& b = lens.sourceBox;
                        CBox region{(e->m_data.box.x + b.x * sx) / monitor->m_scale,
                                    (e->m_data.box.y + b.y * sy) / monitor->m_scale,
                                    b.width * sx / monitor->m_scale, b.height * sy / monitor->m_scale};
                        const double alpha = std::clamp<double>(e->m_data.a * e->m_data.overallA * lens.opacity, 0, 1);
                        opticalRegions[pass].push_back({region.copy().scale(monitor->m_scale),
                            material::reach(lens.descriptor) * scale * monitor->m_scale, nullptr});
                        original(pass, makeUnique<MaterialPass>(region, scale, lens.descriptor, nullptr, alpha,
                            lens.rounding < 0 ? -1 : lens.rounding * transform,
                            alpha < 1 ? 0 : lens.rim * transform, lens.window, lens.brightness));
                        ++closingPasses;
                        if (lens.window) ++closingWindowPasses;
                        injected = true;
                    }
                    if (injected) e->m_data.blur = false;
                }
            }
        }
    }
    if (element->type() == EK_BORDER) {
        auto* border = static_cast<CBorderPassElement*>(element.get());
        auto window = border->m_data.window.lock();
        if (window && windowFrames[pass].contains(window.get())) {
            ++borderReplacements;
            return; // the lens already supplies the single optical silhouette
        }
    }
    if (element->type() == EK_SHADOW) {
        auto window = ctx.m_data.currentWindow.lock();
        auto monitor = ctx.m_data.pMonitor.lock();
        if (frameEligible(window, monitor) && window->presentation().borderSize() > 0) return;
    }
    if (element->type() == EK_SURFACE) {
        auto* e = static_cast<CSurfacePassElement*>(element.get());
        auto* owned = lookup(e->m_data.surface);
        const bool main = e->m_data.mainSurface && !e->m_data.popup;
        auto source = e->m_data.surface;
        auto view = Desktop::View::CWLSurface::fromResource(source);
        auto monitor = e->m_data.pMonitor.lock();
        const bool snapshot = ctx.m_renderingSnapshot;
        const bool allowed = (!snapshot || closingCapacity()) && !retiring && main && source && view && monitor && !MaterialPass::failed &&
            monitor->m_transform == WL_OUTPUT_TRANSFORM_NORMAL && (!view->m_hasBackgroundEffect || view->m_blurRegion.empty()) &&
            (!e->m_data.pWindow || !e->m_data.pWindow->effects().hasActiveTransformers());
        const material::Descriptor* descriptor = owned && owned->current.enabled ? &owned->current : nullptr;
        if (main && allowed) {
            pruneClosingMaterials();
            auto cached = std::find_if(foregroundMaterials.begin(), foregroundMaterials.end(), [&source](auto& item) {
                return item.source.lock() == source;
            });
            if (!snapshot) {
                if (descriptor && descriptor->glass && material::fits(*descriptor, source->m_current.size.x, source->m_current.size.y)) {
                    ForegroundMaterial value{source, e->m_data.texture, *descriptor, owned->motionMode};
                    if (cached != foregroundMaterials.end()) *cached = value;
                    else if (foregroundMaterials.size() < 128) foregroundMaterials.push_back(value);
                } else if (cached != foregroundMaterials.end()) foregroundMaterials.erase(cached);
            } else if (!owned && cached != foregroundMaterials.end() && cached->foreground.lock() == e->m_data.texture)
                descriptor = &cached->descriptor;
        }
        const bool described = descriptor;
        const bool describedAllowed = described && allowed &&
            material::fits(*descriptor, source->m_current.size.x, source->m_current.size.y);
        if (owned && described && main && !describedAllowed) owned->state(false, "unsupported render state");
        const auto app = e->m_data.pWindow;
        // Native window fadeouts carry these three channels. Preserve active
        // opacity and workspace effects in the snapshot; divide only channels
        // carried by the closing texture, including a close during opening.
        const double sourceFade = snapshot && app ? app->presentation().alphaValue(Desktop::View::WINDOW_ALPHA_FADE) *
            app->presentation().alphaValue(Desktop::View::WINDOW_ALPHA_FULLSCREEN) * app->presentation().alphaValue(Desktop::View::WINDOW_ALPHA_LAYOUT) : 1;
        const bool frame = main && e->m_data.decorate && !e->m_data.dontRound &&
            frameEligible(e->m_data.pWindow, monitor) && e->m_data.pWindow->presentation().borderSize() > 0 &&
            (!described || describedAllowed);
        auto addMaterial = [&](CBox region, double scale, material::Descriptor descriptor, Surface* owner,
                               double opacity, double rounding, double rim, bool window, bool frameLens = false) {
            const double tint = app ? (app->presentation().notRespondingTint() > 0 ?
                app->presentation().notRespondingTint() : app->presentation().dimPercent()) : 0;
            if (snapshot && descriptor.glass) {
                const auto fb = ctx.m_data.outFB;
                if (!fb || !fb->getTexture()) return;
                auto found = std::find_if(closingMaterials.begin(), closingMaterials.end(), [&](auto& item) {
                    return item.texture.lock() == fb->getTexture();
                });
                if (found == closingMaterials.end()) {
                    if (closingMaterials.size() >= 128) return;
                    closingMaterials.push_back({fb->getTexture(), monitor, {}, false});
                    found = std::prev(closingMaterials.end());
                    ++closingSnapshots;
                }
                // At most the outer window lens plus one explicitly owned pane.
                if (found->lenses.size() < 2) found->lenses.push_back({region.copy().scale(monitor->m_scale),
                    scale, app && sourceFade > 0 ? opacity / sourceFade : app ? 0 : 1,
                    rounding, rim, 1 - tint, descriptor, window, frameLens});
                found->replacesBlur = true;
                e->m_data.blur = false;
                return;
            }
            opticalRegions[pass].push_back({region.copy().scale(monitor->m_scale), material::reach(descriptor) * scale * monitor->m_scale, owner});
            original(pass, makeUnique<MaterialPass>(region, scale, descriptor, owner, opacity, rounding, rim, window, 1 - tint));
        };
        if (describedAllowed || (frame && allowed)) {
            auto b = e->getTexBox();
            const double sx = b.width / source->m_current.size.x, sy = b.height / source->m_current.size.y;
            const bool whole = describedAllowed && material::wholeSurface(*descriptor, source->m_current.size.x, source->m_current.size.y);
            const double alpha = e->m_data.alpha * e->m_data.fadeAlpha;
            if (frame) {
                const double border = e->m_data.pWindow->presentation().borderSize();
                auto frameDescriptor = whole ? *descriptor : material::Descriptor{1, 0, 0, 1, 1, 0, true, true};
                // Native surface rendering subtracts one physical pixel from
                // its radius. Ordinary subsurfaces keep that native rounding,
                // so the outer lens must follow it rather than impose 24px on
                // only the main surface and let the children cover its corners.
                const double rounding = whole ? frameDescriptor.radius * std::min(sx, sy) :
                    std::max<double>(0.0, e->m_data.rounding - 1) / monitor->m_scale;
                // The glass frame and rounded native foreground are concentric.
                e->m_data.dontRound = false;
                if (whole) {
                    e->m_data.rounding = rounding * monitor->m_scale + 1;
                    e->m_data.roundingPower = 2;
                }
                frameDescriptor.highlights = std::round(frameDescriptor.highlights * (0.4 + 0.6 * e->m_data.alpha));
                const bool translucent = whole || alpha < 1 || !e->m_data.texture || !e->m_data.texture->m_opaque;
                addMaterial(b.copy().expand(border), whole ? std::min(sx, sy) : 1, frameDescriptor,
                            whole ? owned : nullptr, alpha, rounding + border, translucent ? 0 : border + 1, true, true);
                // Transparent ordinary clients use this same live material;
                // avoid stacking the compositor's normal blur underneath it.
                if (translucent) e->m_data.blur = false;
                windowFrames[pass].insert(e->m_data.pWindow.get());
            }
            if (describedAllowed && (!whole || !frame)) {
                CBox region{b.x + descriptor->x * sx, b.y + descriptor->y * sy,
                            descriptor->width * sx, descriptor->height * sy};
                addMaterial(region, std::min(sx, sy), *descriptor, owned, alpha, -1, 0, bool(e->m_data.pWindow));
            }
            if (describedAllowed) e->m_data.blur = false;
        }
    }
    if (ctx.m_renderingSnapshot && element->type() == EK_SURFACE) {
        auto* surface = static_cast<CSurfacePassElement*>(element.get());
        const auto app = surface->m_data.pWindow;
        const auto fb = ctx.m_data.outFB;
        if (fb && std::any_of(closingMaterials.begin(), closingMaterials.end(), [&](auto& item) {
            return item.texture.lock() == fb->getTexture();
        })) {
            const double fade = app ? app->presentation().alphaValue(Desktop::View::WINDOW_ALPHA_FADE) * app->presentation().alphaValue(Desktop::View::WINDOW_ALPHA_FULLSCREEN) *
                app->presentation().alphaValue(Desktop::View::WINDOW_ALPHA_LAYOUT) : 1;
            surface->m_data.fadeAlpha = app ? (fade > 0 ? surface->m_data.fadeAlpha / fade : 0) : 1;
        }
    }
    original(pass, std::move(element));
}
using RenderPass = CRegion (*)(CRenderPass*, CRenderContext&, const CRegion&);
CRegion renderPass(CRenderPass* pass, CRenderContext& ctx, const CRegion& incoming) {
    ++renderPasses;
    CRegion expanded = incoming.copy();
    windowFrames.erase(pass);
    // Each copy must contain fresh backdrop pixels across its entire sampling
    // rectangle, including holes between sparse damage rectangles. Rebuild
    // intersecting lenses transitively: a later lens can extend damage back
    // into an earlier one. This stays regional and drains with native damage.
    auto regions = opticalRegions.extract(pass);
    if (!regions.empty()) {
        auto& reach = regions.mapped();
        std::vector<CBox> snapshots;
        for (const auto& r : reach) snapshots.push_back(r.box.copy().expand(r.pixels));
        expanded = material::rebuildBackdropDamage(expanded, snapshots);
        for (const auto& r : reach)
            if (r.owner && !expanded.copy().intersect(r.box).empty()) r.owner->contrastForced = false;
    }
    return reinterpret_cast<RenderPass>(renderHook->m_original)(pass, ctx, expanded);
}
}

APICALL EXPORT std::string PLUGIN_API_VERSION() { return HYPRLAND_API_VERSION; }
APICALL EXPORT PLUGIN_DESCRIPTION_INFO PLUGIN_INIT(HANDLE h) {
    handle = h;
    // All checks precede render hooks and protocol registration.
    if (std::strcmp(GIT_DIRTY, "clean") || !material::compilerMatches("/proc/self/exe", __VERSION__) ||
        std::strcmp(__hyprland_api_get_hash(), __hyprland_api_get_client_hash()) ||
        HyprlandAPI::getHyprlandVersion(h).hash != "11cbc6c577b84ffb1edf4df3fc5b6128c3ae6947" ||
        g_pHyprRenderer->type() != IHyprRenderer::RT_GL)
        throw std::runtime_error("native material: unsupported compiler, compositor ABI or renderer");
    // This pinned API pairs separately sorted nm lists. Match the verified raw
    // symbol; its demangled field can refer to a different function.
    constexpr const char* symbol = "_ZN6Render11CRenderPass3addEON9Hyprutils6Memory14CUniquePointerI12IPassElementEE";
    auto functions = HyprlandAPI::findFunctionsByName(h, symbol);
    auto match = std::find_if(functions.begin(), functions.end(), [](auto& f) { return f.signature == symbol; });
    if (match == functions.end()) throw std::runtime_error("native material: render entry point unavailable");
    constexpr const char* commitSymbol = "_ZN18CWLSurfaceResource11commitStateER13SSurfaceState";
    auto commitFunctions = HyprlandAPI::findFunctionsByName(h, commitSymbol);
    auto commitMatch = std::find_if(commitFunctions.begin(), commitFunctions.end(), [](auto& f) { return f.signature == commitSymbol; });
    if (commitMatch == commitFunctions.end()) throw std::runtime_error("native material: commit entry point unavailable");
    constexpr const char* renderSymbol = "_ZN6Render11CRenderPass6renderERNS_14CRenderContextERKN9Hyprutils4Math7CRegionE";
    auto renderFunctions = HyprlandAPI::findFunctionsByName(h, renderSymbol);
    auto renderMatch = std::find_if(renderFunctions.begin(), renderFunctions.end(), [](auto& f) { return f.signature == renderSymbol; });
    if (renderMatch == renderFunctions.end()) throw std::runtime_error("native material: damage entry point unavailable");
    constexpr const char* damageBoxSymbol = "_ZN7Monitor8CMonitor9addDamageERKN9Hyprutils4Math4CBoxE";
    auto damageBoxFunctions = HyprlandAPI::findFunctionsByName(h, damageBoxSymbol);
    auto damageBoxMatch = std::find_if(damageBoxFunctions.begin(), damageBoxFunctions.end(), [](auto& f) { return f.signature == damageBoxSymbol; });
    constexpr const char* damageRegionSymbol = "_ZN7Monitor8CMonitor9addDamageEPK15pixman_region32";
    auto damageRegionFunctions = HyprlandAPI::findFunctionsByName(h, damageRegionSymbol);
    auto damageRegionMatch = std::find_if(damageRegionFunctions.begin(), damageRegionFunctions.end(), [](auto& f) { return f.signature == damageRegionSymbol; });
    if (damageBoxMatch == damageBoxFunctions.end() || damageRegionMatch == damageRegionFunctions.end())
        throw std::runtime_error("native material: scene damage entry points unavailable");
    // Compile once during opt-in load, before any frame can use the pass.
    auto backend = g_pHyprRenderer->glBackend();
    EGLDisplay previousDisplay = eglGetCurrentDisplay();
    EGLContext previousContext = eglGetCurrentContext();
    EGLSurface previousDraw = eglGetCurrentSurface(EGL_DRAW), previousRead = eglGetCurrentSurface(EGL_READ);
    if (!backend || !eglMakeCurrent(backend->m_eglDisplay, EGL_NO_SURFACE, EGL_NO_SURFACE, backend->m_eglContext))
        throw std::runtime_error("native material: GL context unavailable");
    auto setupBegin = std::chrono::steady_clock::now();
    try { initGL(); } catch (...) {
        releaseGL();
        eglMakeCurrent(previousDisplay == EGL_NO_DISPLAY ? backend->m_eglDisplay : previousDisplay, previousDraw, previousRead, previousContext);
        throw;
    }
    setupUs = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - setupBegin).count();
    eglMakeCurrent(previousDisplay == EGL_NO_DISPLAY ? backend->m_eglDisplay : previousDisplay, previousDraw, previousRead, previousContext);
    passHook = HyprlandAPI::createFunctionHook(h, match->address, reinterpret_cast<void*>(&queuePass));
    commitHook = HyprlandAPI::createFunctionHook(h, commitMatch->address, reinterpret_cast<void*>(&applyCommit));
    renderHook = HyprlandAPI::createFunctionHook(h, renderMatch->address, reinterpret_cast<void*>(&renderPass));
    damageBoxHook = HyprlandAPI::createFunctionHook(h, damageBoxMatch->address, reinterpret_cast<void*>(&damageBox));
    damageRegionHook = HyprlandAPI::createFunctionHook(h, damageRegionMatch->address, reinterpret_cast<void*>(&damageRegion));
    if (!passHook || !commitHook || !renderHook || !damageBoxHook || !damageRegionHook ||
        !passHook->hook() || !commitHook->hook() || !renderHook->hook() || !damageBoxHook->hook() || !damageRegionHook->hook()) {
        if (passHook) passHook->unhook();
        if (commitHook) commitHook->unhook();
        if (renderHook) renderHook->unhook();
        if (damageBoxHook) damageBoxHook->unhook();
        if (damageRegionHook) damageRegionHook->unhook();
        releaseGL();
        throw std::runtime_error("native material: hooks rejected");
    }
    try { installMotionHooks(h); } catch (...) {
        damageBoxHook->unhook(); damageRegionHook->unhook();
        renderHook->unhook(); commitHook->unhook(); passHook->unhook(); releaseGL(); throw;
    }
    global = wl_global_create(g_pCompositor->m_wlDisplay, &native_material_manager_v1_interface, 4, nullptr, bindManager);
    if (!global) {
        releaseMotionHooks();
        damageBoxHook->unhook(); damageRegionHook->unhook();
        renderHook->unhook(); commitHook->unhook(); passHook->unhook(); releaseGL();
        throw std::runtime_error("native material: protocol registration failed");
    }
    motionOpenedListener = Event::bus()->m_events.layer.opened.listen([](PHLLS layer) { applyLayerMotion(layer, true); });
    motionReloadListener = Event::bus()->m_events.config.reloaded.listen([] { restoreAllMotion(true); });
    motionRenderListener = Event::bus()->m_events.render.pre.listen([](PHLMONITOR monitor) { refreshMotionPointer(monitor); });
    contrastTimer = makeShared<CEventLoopTimer>(std::nullopt, pollContrast, nullptr);
    g_pEventLoopManager->addTimer(contrastTimer);
    lastPointer = Pointer::mgr()->position();
    pointerListener = Event::bus()->m_events.input.mouse.move.listen(pointerMoved);
    statusCommand = HyprlandAPI::registerHyprCtlCommand(h, IPC::Socket1::SCommand{
        .name = "materialstatus", .match = IPC::Socket1::COMMAND_MATCH_EXACT,
        .handler = [](const IPC::Socket1::SRequest&) -> IPC::Socket1::SResponse {
            pruneClosingMaterials(); pruneMotion();
            std::string regions;
            for (auto& s : surfaces) {
                auto source = s->surface.lock();
                if (!source) continue;
                if (!regions.empty()) regions += ",";
                regions += std::format("{{\"serial\":{},\"width\":{},\"height\":{},\"surface_width\":{},\"surface_height\":{},\"active\":{},\"reason\":\"{}\",\"dark_ink\":{},\"contrast_pending\":{},\"client_commits\":{},\"motion_mode\":{},\"motion\":{}}}",
                    s->current.serial, s->current.width, s->current.height, source->m_current.size.x, source->m_current.size.y, s->active, s->reason, s->darkInk, s->contrastPending, s->clientCommits, s->motionMode, motionStatus(s.get()));
            }
            auto recent = gpuRecentUs; std::sort(recent.begin(), recent.end());
            double p95 = recent.empty() ? 0 : recent[static_cast<size_t>(std::ceil(recent.size() * .95)) - 1];
            return std::format("{{\"protocol\":4,\"retire_command\":true,\"diagnostic_only\":false,\"render_passes\":{},\"window_frames\":{},\"frame_draws\":{},\"border_replacements\":{},\"closing_snapshots\":{},\"closing_passes\":{},\"closing_cache\":{},\"closing_window_passes\":{},\"closing_blur_replacements\":{},\"light_damage_events\":{},\"light_damage_regions\":{},\"surfaces\":{},\"managers\":{},\"retiring\":{},\"motion_opens\":{},\"motion_hits\":{},\"motion_leases\":{},\"motion_resizes\":{},\"motion_closes\":{},\"motion_pointer_updates\":{},\"motion_grab_updates\":{},\"commits\":{},\"draws\":{},\"copied_pixels\":{},\"cpu_submit_us\":{},\"setup_us\":{},\"gpu_time_available\":{},\"gpu_samples\":{},\"gpu_us_mean\":{},\"gpu_us_recent_p95\":{},\"gpu_disjoints\":{},\"contrast_probes\":{},\"contrast_replies\":{},\"contrast_failures\":{},\"render_failures\":{},\"renderer_failed\":{},\"last_failure\":\"{}\",\"regions\":[{}]}}",
                renderPasses, framesEnabled, frameDraws, borderReplacements, closingSnapshots, closingPasses, closingMaterials.size(), closingWindowPasses, closingBlurReplacements, lightDamageEvents, lightDamageRegions, surfaces.size(), managers.size(), retiring, motionOpens, motionHits, motionEntries.size(), motionResizes, motionCloses, motionPointerUpdates, motionGrabUpdates, commits, draws, copiedPixels, cpuUs, setupUs, gpuAvailable, gpuSamples, gpuSamples ? gpuTotalUs / gpuSamples : 0, p95, gpuDisjoints, contrastProbes, contrastReplies, contrastFailures, MaterialPass::renderFailures, MaterialPass::failed, MaterialPass::lastFailure, regions);
        }});
    HyprlandAPI::addDispatcherV2(h, "glassframes", [](std::string value) -> SDispatchResult {
        if (value != "on" && value != "off") return {.success = false, .error = "Use glassframes on or off"};
        framesEnabled = value == "on"; damageWindows(); return {};
    });
    auto retire = [](std::string) -> SDispatchResult {
        if (retiring) return {};
        retiring = true;
        restoreAllMotion(true);
        pointerListener.reset();
        for (auto& s : surfaces) {
            s->contrastDirty = s->contrastForced = false;
            s->state(false, "renderer retiring"); s->damage();
        }
        for (auto* manager : managers) {
            native_material_manager_v1_send_capabilities(manager, 0, material::MAX_OFFSET);
            if (wl_resource_get_version(manager) >= 2)
                native_material_manager_v1_send_glass_capabilities(manager, 0, 32, 12, 100);
            if (wl_resource_get_version(manager) >= 4) native_material_manager_v1_send_motion_capabilities(manager, 0);
        }
        // Withdraw advertisement but keep the global and resource handlers
        // alive while queued requests and client destruction are processed.
        if (global) wl_global_remove(global);
        foregroundMaterials.clear(); closingMaterials.clear();
        damageWindows();
        wl_display_flush_clients(g_pCompositor->m_wlDisplay);
        return {};
    };
    HyprlandAPI::addDispatcherV2(h, "glassretire", retire);
    retirementCommand = HyprlandAPI::registerHyprCtlCommand(h, IPC::Socket1::SCommand{
        .name = "materialretire", .match = IPC::Socket1::COMMAND_MATCH_EXACT,
        .handler = [retire](const IPC::Socket1::SRequest&) -> IPC::Socket1::SResponse {
            const auto result = retire("");
            return result.success ? std::string("ok") : result.error;
        }});
    damageWindows();
    return {"native-material", "Native glass windows and shell material", "Desktop project", "0.5.1"};
}
APICALL EXPORT void PLUGIN_EXIT() {
    releaseMotionHooks();
    pointerListener.reset();
    // Revoke first; clients retain their native GTK content and switch to fallback.
    if (global) { wl_global_destroy(global); global = nullptr; }
    auto& ctx = g_pHyprRenderer->context();
    IHyprRenderer::currentPass(ctx).removeAllOfType("NativeMaterialDiagnostic");
    ctx.m_pass.removeAllOfType("NativeMaterialDiagnostic");
    for (auto& s : surfaces) { s->state(false, "renderer removed"); s->damage(); }
    wl_display_flush_clients(g_pCompositor->m_wlDisplay);
    while (!surfaces.empty()) wl_resource_destroy(surfaces.back()->resource);
    while (!managers.empty()) wl_resource_destroy(managers.back());
    if (passHook) { HyprlandAPI::removeFunctionHook(handle, passHook); passHook = nullptr; }
    if (commitHook) { HyprlandAPI::removeFunctionHook(handle, commitHook); commitHook = nullptr; }
    if (renderHook) { HyprlandAPI::removeFunctionHook(handle, renderHook); renderHook = nullptr; }
    if (damageBoxHook) { HyprlandAPI::removeFunctionHook(handle, damageBoxHook); damageBoxHook = nullptr; }
    if (damageRegionHook) { HyprlandAPI::removeFunctionHook(handle, damageRegionHook); damageRegionHook = nullptr; }
    opticalRegions.clear();
    windowFrames.clear();
    foregroundMaterials.clear();
    closingMaterials.clear();
    damageWindows();
    if (retirementCommand) { HyprlandAPI::unregisterHyprCtlCommand(handle, retirementCommand); retirementCommand.reset(); }
    if (statusCommand) { HyprlandAPI::unregisterHyprCtlCommand(handle, statusCommand); statusCommand.reset(); }
    releaseGL();
}
