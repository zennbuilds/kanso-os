#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <errno.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <wayland-client.h>
#include "client.h"
#include "commit-client.h"

static struct wl_compositor *compositor;
static struct native_material_manager_v1 *manager;
static struct wp_commit_timing_manager_v1 *timing;
static unsigned events, last_serial;
static void capabilities(void *d, struct native_material_manager_v1 *m, uint32_t supported, uint32_t max) {
    (void)d; (void)m; assert(supported == 1 && max == 32);
}
static unsigned protocol_version = 1;
static void glass_capabilities(void *d, struct native_material_manager_v1 *m, uint32_t supported,
                               uint32_t lensing, uint32_t diffusion, uint32_t highlights) {
    (void)d; (void)m; assert(supported && lensing == 32 && diffusion == 12 && highlights == 100);
}
static void motion_capabilities(void *d, struct native_material_manager_v1 *m, uint32_t supported) {
    (void)d; (void)m; assert(protocol_version == 4 && supported);
}
static const struct native_material_manager_v1_listener caps = {capabilities, glass_capabilities, motion_capabilities};
static void added(void *d, struct wl_registry *r, uint32_t name, const char *interface, uint32_t version) {
    (void)d; (void)version;
    if (!strcmp(interface, "wl_compositor")) compositor = wl_registry_bind(r, name, &wl_compositor_interface, 1);
    if (!strcmp(interface, "native_material_manager_v1")) {
        assert(version >= protocol_version);
        manager = wl_registry_bind(r, name, &native_material_manager_v1_interface, protocol_version);
        native_material_manager_v1_add_listener(manager, &caps, NULL);
    }
    if (!strcmp(interface, "wp_commit_timing_manager_v1")) timing = wl_registry_bind(r, name, &wp_commit_timing_manager_v1_interface, 1);
}
static void removed(void *d, struct wl_registry *r, uint32_t name) { (void)d; (void)r; (void)name; }
static const struct wl_registry_listener globals = {added, removed};
static void state(void *d, struct native_material_surface_v1 *s, uint32_t serial, uint32_t active, const char *reason) {
    (void)d; (void)s; (void)reason;
    assert(!active); // Unmapped test surface must never get live optics.
    assert(serial == last_serial + 1);
    last_serial = serial; ++events;
}
static void foreground(void *d, struct native_material_surface_v1 *s, uint32_t serial, uint32_t dark_ink) {
    (void)d; (void)s; (void)serial; (void)dark_ink;
    assert(0 && "Unmapped surfaces must not receive foreground appearance");
}
static const struct native_material_surface_v1_listener states = {state, foreground};
int main(int argc, char **argv) {
    if (argc > 1 && (!strcmp(argv[1], "glass") || !strcmp(argv[1], "invalid-glass"))) protocol_version = 2;
    if (argc > 1 && !strcmp(argv[1], "contrast")) protocol_version = 3;
    if (argc > 1 && !strcmp(argv[1], "invalid-contrast")) protocol_version = 3;
    if (argc > 1 && (!strcmp(argv[1], "motion") || !strcmp(argv[1], "invalid-motion"))) protocol_version = 4;
    struct wl_display *display = wl_display_connect(NULL); assert(display);
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &globals, NULL);
    assert(wl_display_roundtrip(display) >= 0); assert(wl_display_roundtrip(display) >= 0);
    assert(manager && compositor && timing);
    struct wl_surface *surface = wl_compositor_create_surface(compositor);
    struct native_material_surface_v1 *material = native_material_manager_v1_get_surface(manager, surface);
    native_material_surface_v1_add_listener(material, &states, NULL);
    if (argc > 1 && strcmp(argv[1], "glass") && strcmp(argv[1], "contrast") && strcmp(argv[1], "motion")) {
        if (!strcmp(argv[1], "duplicate")) native_material_manager_v1_get_surface(manager, surface);
        else if (!strcmp(argv[1], "invalid")) native_material_surface_v1_set_region(material, 1, 0, 0, 64, 64, 33);
        else if (!strcmp(argv[1], "invalid-glass")) native_material_surface_v1_set_glass(material, 1, 0, 0, 64, 64, 32, 33, 5, 65);
        else if (!strcmp(argv[1], "invalid-contrast")) native_material_surface_v1_set_foreground_enabled(material, 2);
        else if (!strcmp(argv[1], "invalid-motion")) native_material_surface_v1_set_motion_mode(material, 3);
        else return 2;
        assert(wl_display_roundtrip(display) < 0 && wl_display_get_error(display) == EPROTO);
        puts("PASS: malformed client rejected"); wl_display_disconnect(display); return 0;
    }
    if (protocol_version >= 2) native_material_surface_v1_set_glass(material, 1, 0, 0, 64, 64, 32, 18, 5, 65);
    else native_material_surface_v1_set_region(material, 1, 0, 0, 64, 64, 24);
    if (protocol_version >= 3) native_material_surface_v1_set_foreground_enabled(material, 1);
    if (protocol_version >= 4) native_material_surface_v1_set_motion_mode(material, 1);
    assert(wl_display_roundtrip(display) >= 0 && events == 0);
    struct wp_commit_timer_v1 *timer = wp_commit_timing_manager_v1_get_timer(timing, surface);
    struct timespec target; clock_gettime(CLOCK_MONOTONIC, &target);
    target.tv_nsec += 300000000; target.tv_sec += target.tv_nsec / 1000000000; target.tv_nsec %= 1000000000;
    wp_commit_timer_v1_set_timestamp(timer, (uint64_t)target.tv_sec >> 32, target.tv_sec, target.tv_nsec);
    wl_surface_commit(surface);
    native_material_surface_v1_clear(material, 2); wl_surface_commit(surface);
    assert(wl_display_roundtrip(display) >= 0 && events == 0);
    // Both descriptors are queued. Their events must retain the two serials
    // through the compositor's delayed-commit queue, in the same order.
    for (unsigned attempt = 0; attempt < 30 && events < 2; ++attempt) {
        assert(wl_display_dispatch_pending(display) >= 0);
        if (events == 2) break;
        struct pollfd fd = {wl_display_get_fd(display), POLLIN, 0};
        if (poll(&fd, 1, 100) > 0) assert(wl_display_dispatch(display) >= 0);
    }
    assert(events == 2 && last_serial == 2);
    wp_commit_timer_v1_destroy(timer); native_material_surface_v1_destroy(material);
    wl_surface_destroy(surface); native_material_manager_v1_destroy(manager);
    wp_commit_timing_manager_v1_destroy(timing); wl_registry_destroy(registry);
    assert(wl_display_roundtrip(display) >= 0); wl_display_disconnect(display);
    puts("PASS: commit latching, delayed ordering and descriptor removal"); return 0;
}
