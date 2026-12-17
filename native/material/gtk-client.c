#include <gtk/gtk.h>
#include <gdk/wayland/gdkwayland.h>
#include <wayland-client.h>
#include <string.h>
#include "client.h"

typedef struct {
    GtkWindow *window;
    GdkSurface *gdk_surface;
    GdkFrameClock *clock;
    gulong paint_handler, layout_handler;
    struct wl_registry *registry;
    struct native_material_manager_v1 *manager;
    struct native_material_surface_v1 *material;
    uint32_t manager_name, serial;
    int width, height;
    unsigned radius, lensing, diffusion, highlights;
    gboolean capable;
    gboolean counted;
    gboolean foreground_enabled;
    gboolean prepare_enabled;
    gboolean motion_enabled, motion_capable, motion_connected;
    uint32_t motion_sent;
    guint prepare_timeout;
} GlassClient;
static unsigned attached_windows;

static void stop_preparing(GlassClient *c) {
    if (c->prepare_timeout) { g_source_remove(c->prepare_timeout); c->prepare_timeout = 0; }
}
static void fallback(GlassClient *c) {
    gboolean changed = gtk_widget_has_css_class(GTK_WIDGET(c->window), "native-glass-live") ||
                       gtk_widget_has_css_class(GTK_WIDGET(c->window), "native-glass-pending");
    stop_preparing(c);
    gtk_widget_remove_css_class(GTK_WIDGET(c->window), "native-glass-pending");
    gtk_widget_remove_css_class(GTK_WIDGET(c->window), "native-glass-live");
    gtk_widget_remove_css_class(GTK_WIDGET(c->window), "native-glass-dark-ink");
    gtk_widget_remove_css_class(GTK_WIDGET(c->window), "native-glass-light-ink");
    if (changed) gtk_widget_queue_draw(GTK_WIDGET(c->window));
}
static void prepare(GlassClient *c) {
    gint contrast = 0;
    g_object_get(gtk_widget_get_settings(GTK_WIDGET(c->window)), "gtk-interface-contrast", &contrast, NULL);
    if (c->prepare_enabled && c->capable && contrast != GTK_INTERFACE_CONTRAST_MORE &&
        !gtk_widget_has_css_class(GTK_WIDGET(c->window), "native-glass-live"))
        gtk_widget_add_css_class(GTK_WIDGET(c->window), "native-glass-pending");
}
static gboolean prepare_expired(gpointer data) {
    GlassClient *c = data;
    c->prepare_timeout = 0;
    fallback(c);
    return G_SOURCE_REMOVE;
}
static void state(void *data, struct native_material_surface_v1 *object, uint32_t serial,
                  uint32_t active, const char *reason) {
    (void)object;
    GlassClient *c = data;
    if (!strcmp(reason, "renderer retiring")) {
        c->capable = c->motion_capable = FALSE; fallback(c);
        if (c->material) { native_material_surface_v1_destroy(c->material); c->material = NULL; }
        return;
    }
    if (serial < c->serial) return;
    if (active) {
        gtk_widget_add_css_class(GTK_WIDGET(c->window), "native-glass-live");
        gtk_widget_remove_css_class(GTK_WIDGET(c->window), "native-glass-pending");
        stop_preparing(c);
    }
    // The initial committed descriptor can be acknowledged before its first
    // render. This is preparation, not rejection; retain the explicitly opted
    // in pending style until the active reply or its existing deadline.
    else if (!(c->prepare_enabled && !strcmp(reason, "awaiting commit") &&
               gtk_widget_has_css_class(GTK_WIDGET(c->window), "native-glass-pending"))) fallback(c);
    if (!strcmp(reason, "renderer removed") || !strcmp(reason, "surface destroyed")) {
        wl_proxy_destroy((struct wl_proxy*)c->material); c->material = NULL;
    }
}
static void foreground(void *data, struct native_material_surface_v1 *object, uint32_t serial, uint32_t dark_ink) {
    (void)object;
    GlassClient *c = data;
    if (!c->foreground_enabled || serial != c->serial || !gtk_widget_has_css_class(GTK_WIDGET(c->window), "native-glass-live")) return;
    GtkWidget *window = GTK_WIDGET(c->window);
    gtk_widget_remove_css_class(window, dark_ink ? "native-glass-light-ink" : "native-glass-dark-ink");
    gtk_widget_add_css_class(window, dark_ink ? "native-glass-dark-ink" : "native-glass-light-ink");
}
static const struct native_material_surface_v1_listener states = {state, foreground};
static void describe(GdkFrameClock *clock, gpointer data) {
    (void)clock;
    GlassClient *c = data;
    if (!c->capable || !c->manager) return;
    GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(c->window));
    if (!surface || !GDK_IS_WAYLAND_SURFACE(surface)) return;
    int w = gdk_surface_get_width(surface), h = gdk_surface_get_height(surface);
    if (w <= 0 || h <= 0) return;
    // Register even an initially opaque fallback. Without an owned disabled
    // descriptor, compositor-wide window frames mistake it for an ordinary
    // client and add glass despite the explicit contrast opt-out.
    if (!c->material) {
        c->material = native_material_manager_v1_get_surface(c->manager, gdk_wayland_surface_get_wl_surface(surface));
        native_material_surface_v1_add_listener(c->material, &states, c);
        if (c->foreground_enabled && wl_proxy_get_version((struct wl_proxy*)c->material) >= 3)
            native_material_surface_v1_set_foreground_enabled(c->material, 1);
        c->width = c->height = 0;
        c->motion_sent = 3;
    }
    gint contrast = 0;
    g_object_get(gtk_widget_get_settings(GTK_WIDGET(c->window)), "gtk-interface-contrast", &contrast, NULL);
    if (c->motion_capable && wl_proxy_get_version((struct wl_proxy*)c->material) >= 4) {
        gboolean animations = TRUE;
        g_object_get(gtk_widget_get_settings(GTK_WIDGET(c->window)), "gtk-enable-animations", &animations, NULL);
        uint32_t mode = !c->motion_enabled || contrast == GTK_INTERFACE_CONTRAST_MORE ? 0 : animations ? 1 : 2;
        if (c->motion_sent != mode) {
            native_material_surface_v1_set_motion_mode(c->material, mode); c->motion_sent = mode;
        }
    }
    if (contrast == GTK_INTERFACE_CONTRAST_MORE || w > 8192 || h > 8192) {
        fallback(c);
        if (c->width) {
            native_material_surface_v1_clear(c->material, ++c->serial); c->width = c->height = 0;
            gdk_wayland_surface_force_next_commit(surface);
        }
        return;
    }
    if (w == c->width && h == c->height) return;
    native_material_surface_v1_set_glass(c->material, ++c->serial, 0, 0, w, h,
        MIN(c->radius, (unsigned)(MIN(w, h) / 2)), c->lensing, c->diffusion, c->highlights);
    c->width = w; c->height = h;
    // Start the deadline with the first descriptor submitted for commit, not
    // window construction. An unmapped owned window can live for hours.
    if (gtk_widget_has_css_class(GTK_WIDGET(c->window), "native-glass-pending") && !c->prepare_timeout)
        c->prepare_timeout = g_timeout_add(500, prepare_expired, c);
    gdk_wayland_surface_force_next_commit(surface);
}
static void layout(GdkSurface *surface, gint width, gint height, gpointer data) {
    (void)surface; (void)width; (void)height;
    // GTK can resize the initial 1x1 surface during frame layout, after
    // before-paint. Replace that provisional descriptor before the same
    // foreground buffer is committed, rather than drawing a one-pixel lens.
    describe(NULL, data);
}
static void capability(void *data, struct native_material_manager_v1 *manager, uint32_t supported, uint32_t maximum) {
    (void)data; (void)manager; (void)supported; (void)maximum;
}
static void glass_capability(void *data, struct native_material_manager_v1 *manager, uint32_t supported,
                             uint32_t lensing, uint32_t diffusion, uint32_t highlights) {
    (void)manager;
    GlassClient *c = data;
    c->capable = supported && lensing >= c->lensing && diffusion >= c->diffusion && highlights >= c->highlights;
    if (!supported) {
        fallback(c);
        if (c->material) { native_material_surface_v1_destroy(c->material); c->material = NULL; }
        if (c->manager) { native_material_manager_v1_destroy(c->manager); c->manager = NULL; }
        c->width = c->height = 0;
        return;
    }
    if (c->capable) prepare(c);
    else fallback(c);
    gtk_widget_queue_draw(GTK_WIDGET(c->window));
}
static void motion_capability(void *data, struct native_material_manager_v1 *manager, uint32_t supported) {
    (void)manager;
    GlassClient *c = data;
    c->motion_capable = supported;
    gtk_widget_queue_draw(GTK_WIDGET(c->window));
}
static const struct native_material_manager_v1_listener capabilities = {capability, glass_capability, motion_capability};
static void added(void *data, struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version) {
    GlassClient *c = data;
    if (strcmp(interface, "native_material_manager_v1") || version < 2 || c->manager) return;
    c->manager_name = name;
    c->manager = wl_registry_bind(registry, name, &native_material_manager_v1_interface, MIN(version, 4u));
    native_material_manager_v1_add_listener(c->manager, &capabilities, c);
}
static void removed(void *data, struct wl_registry *registry, uint32_t name) {
    (void)registry;
    GlassClient *c = data;
    if (name != c->manager_name) return;
    c->capable = c->motion_capable = FALSE; fallback(c);
    if (c->material) { wl_proxy_destroy((struct wl_proxy*)c->material); c->material = NULL; }
    if (c->manager) { wl_proxy_destroy((struct wl_proxy*)c->manager); c->manager = NULL; }
}
static const struct wl_registry_listener globals = {added, removed};
static void realized(GtkWidget *widget, gpointer data) {
    GlassClient *c = data;
    prepare(c);
    GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(widget));
    c->gdk_surface = g_object_ref(surface);
    c->layout_handler = g_signal_connect_after(surface, "layout", G_CALLBACK(layout), c);
    c->clock = g_object_ref(gdk_surface_get_frame_clock(surface));
    c->paint_handler = g_signal_connect(c->clock, "before-paint", G_CALLBACK(describe), c);
}
static void unrealized(GtkWidget *widget, gpointer data) {
    GlassClient *c = data;
    stop_preparing(c);
    // During final data disposal the GtkWindow is no longer safe to style.
    // A real unrealize signal still owns it and must clear the mapped classes.
    if (widget) fallback(c);
    if (c->clock) { g_signal_handler_disconnect(c->clock, c->paint_handler); g_clear_object(&c->clock); }
    if (c->gdk_surface) { g_signal_handler_disconnect(c->gdk_surface, c->layout_handler); g_clear_object(&c->gdk_surface); }
    if (c->material) { native_material_surface_v1_destroy(c->material); c->material = NULL; }
    c->width = c->height = 0;
}
static void mapped(GtkWidget *widget, gpointer data) {
    (void)widget;
    prepare(data);
}
static void unmapped(GtkWidget *widget, gpointer data) {
    (void)widget;
    GlassClient *c = data;
    fallback(c);
    // Hiding can keep GTK's native surface/clock realized. Release only the
    // descriptor so remapping gets a fresh activation reply and deadline.
    if (c->material) { native_material_surface_v1_destroy(c->material); c->material = NULL; }
    c->width = c->height = 0;
}
static void release(gpointer data) {
    GlassClient *c = data;
    unrealized(NULL, c);
    if (c->manager) native_material_manager_v1_destroy(c->manager);
    if (c->registry) wl_registry_destroy(c->registry);
    if (c->counted) --attached_windows;
    g_free(c);
}

// Explicit opt-in for owned GTK windows. GTK's display connection and surface
// commits remain authoritative; no extra connection or frame readback.
int native_glass_attach(GtkWindow *window, unsigned radius, unsigned lensing, unsigned diffusion, unsigned highlights) {
    if (!GTK_IS_WINDOW(window) || radius > 512 || lensing > 32 || diffusion > 12 || highlights > 100) return 0;
    if (g_object_get_data(G_OBJECT(window), "native-glass-client")) return 1;
    // The protocol deliberately bounds descriptors to 16 per client. Extra
    // owned windows must keep their ordinary style instead of disconnecting
    // the entire GTK application when several monitors/popups are in use.
    if (attached_windows >= 16) return 0;
    GdkDisplay *display = gtk_widget_get_display(GTK_WIDGET(window));
    if (!GDK_IS_WAYLAND_DISPLAY(display)) return 0;
    GlassClient *c = g_new0(GlassClient, 1);
    c->counted = TRUE; ++attached_windows;
    c->window = window; c->radius = radius; c->lensing = lensing; c->diffusion = diffusion; c->highlights = highlights;
    c->registry = wl_display_get_registry(gdk_wayland_display_get_wl_display(display));
    wl_registry_add_listener(c->registry, &globals, c);
    struct wl_display *wl = gdk_wayland_display_get_wl_display(display);
    if (wl_display_roundtrip(wl) < 0 || wl_display_roundtrip(wl) < 0) { release(c); return 0; }
    g_object_set_data_full(G_OBJECT(window), "native-glass-client", c, release);
    g_signal_connect(window, "realize", G_CALLBACK(realized), c);
    g_signal_connect(window, "unrealize", G_CALLBACK(unrealized), c);
    g_signal_connect(window, "map", G_CALLBACK(mapped), c);
    g_signal_connect(window, "unmap", G_CALLBACK(unmapped), c);
    if (gtk_widget_get_realized(GTK_WIDGET(window))) realized(GTK_WIDGET(window), c);
    return 1;
}

// Foreground adaptation is a separate opt-in for clients which style the ink
// classes. Existing attach callers do not pay for unused backdrop reductions.
int native_glass_foreground(GtkWindow *window, int enabled) {
    if (!GTK_IS_WINDOW(window) || (enabled != 0 && enabled != 1)) return 0;
    GlassClient *c = g_object_get_data(G_OBJECT(window), "native-glass-client");
    if (!c) return 0;
    c->foreground_enabled = enabled;
    if (c->material && wl_proxy_get_version((struct wl_proxy*)c->material) >= 3)
        native_material_surface_v1_set_foreground_enabled(c->material, enabled);
    if (!enabled) {
        gtk_widget_remove_css_class(GTK_WIDGET(window), "native-glass-dark-ink");
        gtk_widget_remove_css_class(GTK_WIDGET(window), "native-glass-light-ink");
    }
    gtk_widget_queue_draw(GTK_WIDGET(window));
    return c->manager && wl_proxy_get_version((struct wl_proxy*)c->manager) >= 3;
}

// Owned clients which supply transparent pending styles can prepare before
// mapping, avoiding an opaque first buffer followed by glass. A successful
// render confirms live state; rejection, removal or a bounded deadline clears
// pending styling. Ordinary attachment retains its existing opaque handshake.
int native_glass_prepare(GtkWindow *window, int enabled) {
    if (!GTK_IS_WINDOW(window) || (enabled != 0 && enabled != 1)) return 0;
    GlassClient *c = g_object_get_data(G_OBJECT(window), "native-glass-client");
    if (!c) return 0;
    c->prepare_enabled = enabled;
    if (enabled) {
        prepare(c);
        if (c->material && c->width && gtk_widget_has_css_class(GTK_WIDGET(window), "native-glass-pending") && !c->prepare_timeout)
            c->prepare_timeout = g_timeout_add(500, prepare_expired, c);
    }
    else {
        stop_preparing(c);
        gtk_widget_remove_css_class(GTK_WIDGET(window), "native-glass-pending");
    }
    return c->capable;
}

static void motion_settings_changed(GtkWindow *window, GParamSpec *property, GtkSettings *settings) {
    (void)property; (void)settings;
    GlassClient *c = g_object_get_data(G_OBJECT(window), "native-glass-client");
    if (!c) return;
    describe(NULL, c);
    gtk_widget_queue_draw(GTK_WIDGET(window));
}

// Geometry/input motion is a separate opt-in for whole owned layer-shell panes.
// Ordinary windows and older servers keep their native animation policy.
int native_glass_motion(GtkWindow *window, int enabled) {
    if (!GTK_IS_WINDOW(window) || (enabled != 0 && enabled != 1)) return 0;
    GlassClient *c = g_object_get_data(G_OBJECT(window), "native-glass-client");
    if (!c) return 0;
    c->motion_enabled = enabled;
    if (!c->motion_connected) {
        c->motion_connected = TRUE;
        g_signal_connect_object(gtk_widget_get_settings(GTK_WIDGET(window)), "notify::gtk-enable-animations",
            G_CALLBACK(motion_settings_changed), window, G_CONNECT_SWAPPED);
    }
    describe(NULL, c);
    gtk_widget_queue_draw(GTK_WIDGET(window));
    return c->motion_capable;
}
