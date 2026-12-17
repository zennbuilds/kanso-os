#define _POSIX_C_SOURCE 200809L
#include <gtk/gtk.h>
#include <gdk/wayland/gdkwayland.h>
#include <gtk4-layer-shell.h>
#include <glib-unix.h>
#include <wayland-client.h>
#include <math.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include "client.h"

static GtkWidget *window, *status_label, *scene;
static struct wl_registry *registry;
static struct native_material_manager_v1 *manager;
static struct native_material_surface_v1 *material;
static uint32_t manager_name, serial;
static int last_width, last_height;
static double phase;
static gint64 last_motion_time;
static gboolean capable, shell_mode, scene_mode, background_mode;
static guint animation;
static unsigned diagnostic_offset = 24;
static gboolean animate_on_start;
static unsigned measure_seconds;
static gboolean diagnostic_mode, stripes, dirty_controls = TRUE;
static unsigned lensing = 18, diffusion = 5, highlights = 65;
static GtkWidget *scales[3];
static double appearance = 1.0;
static guint reveal_tick;
static gint64 reveal_start;
static gint64 last_presentation;
static GArray *presentation_intervals;
static guint64 missed_refreshes, last_timing_counter;
static guint64 total_intervals;

static void fallback(const char *reason) {
    gboolean changed = gtk_widget_has_css_class(window, "live");
    if (reveal_tick) { gtk_widget_remove_tick_callback(window, reveal_tick); reveal_tick = 0; }
    appearance = 1.0;
    gtk_widget_remove_css_class(window, "live");
    if (status_label) gtk_label_set_text(GTK_LABEL(status_label), reason);
    if (changed) gtk_widget_queue_draw(window);
}
static gboolean reveal(GtkWidget *widget, GdkFrameClock *clock, gpointer data) {
    (void)data;
    gboolean animations = TRUE; gint reduced = 0;
    g_object_get(gtk_widget_get_settings(widget), "gtk-enable-animations", &animations,
        "gtk-interface-reduced-motion", &reduced, NULL);
    double t = (!animations || reduced == GTK_REDUCED_MOTION_REDUCE) ? 1.0 :
        MIN((gdk_frame_clock_get_frame_time(clock) - reveal_start) / 180000.0, 1.0);
    appearance = 1.0 - pow(1.0 - t, 3.0);
    dirty_controls = TRUE; gtk_widget_queue_draw(widget);
    if (t >= 1.0) { reveal_tick = 0; return G_SOURCE_REMOVE; }
    return G_SOURCE_CONTINUE;
}
static void state(void *data, struct native_material_surface_v1 *object, uint32_t applied_serial,
                  uint32_t active, const char *reason) {
    (void)data; (void)object;
    if (!strcmp(reason, "renderer retiring")) {
        capable = FALSE; fallback(reason);
        if (material) { native_material_surface_v1_destroy(material); material = NULL; }
        return;
    }
    if (applied_serial < serial) return;
    g_print("state serial=%u active=%u reason=%s\n", applied_serial, active, reason);
    if (active) {
        gboolean was_live = gtk_widget_has_css_class(window, "live");
        gtk_widget_add_css_class(window, "live");
        gtk_label_set_text(GTK_LABEL(status_label), diagnostic_mode ? "Live desktop scene · diagnostic offset" : "Live glass");
        gboolean animations = TRUE;
        gint reduced = 0;
        g_object_get(gtk_settings_get_default(), "gtk-enable-animations", &animations,
            "gtk-interface-reduced-motion", &reduced, NULL);
        if (!was_live && !diagnostic_mode && animations && reduced != GTK_REDUCED_MOTION_REDUCE) {
            appearance = 0.0; dirty_controls = TRUE;
            reveal_start = gdk_frame_clock_get_frame_time(gtk_widget_get_frame_clock(window));
            reveal_tick = gtk_widget_add_tick_callback(window, reveal, NULL, NULL);
        }
        gtk_widget_queue_draw(window);
    } else fallback(reason);
    if (strcmp(reason, "renderer removed") == 0 || strcmp(reason, "surface destroyed") == 0) {
        wl_proxy_destroy((struct wl_proxy*)material); material = NULL;
    }
}
// This diagnostic deliberately binds version 2 to retain the old-client path.
static const struct native_material_surface_v1_listener surface_listener = {.state = state, .foreground = NULL};
static void capabilities(void *data, struct native_material_manager_v1 *object, uint32_t offset_supported, uint32_t max_offset) {
    (void)data; (void)object;
    if (!offset_supported) {
        capable = FALSE; fallback("Renderer retiring · opaque fallback");
        if (material) { native_material_surface_v1_destroy(material); material = NULL; }
        if (manager) { native_material_manager_v1_destroy(manager); manager = NULL; }
        last_width = last_height = 0;
        return;
    }
    if (diagnostic_mode) capable = offset_supported && diagnostic_offset <= max_offset;
    gtk_widget_queue_draw(window);
}
static void glass_capabilities(void *data, struct native_material_manager_v1 *object,
                               uint32_t supported, uint32_t max_lensing, uint32_t max_diffusion, uint32_t max_highlights) {
    (void)data; (void)object;
    if (!diagnostic_mode) capable = supported && max_lensing >= lensing && max_diffusion >= diffusion && max_highlights >= highlights;
    gtk_widget_queue_draw(window);
}
static const struct native_material_manager_v1_listener manager_listener = {capabilities, glass_capabilities, NULL};
static void global_added(void *data, struct wl_registry *r, uint32_t name, const char *interface, uint32_t version) {
    (void)data;
    if (strcmp(interface, "native_material_manager_v1") == 0 && version >= 1) {
        manager_name = name;
        manager = wl_registry_bind(r, name, &native_material_manager_v1_interface, MIN(version, 2u));
        native_material_manager_v1_add_listener(manager, &manager_listener, NULL);
    }
}
static void global_removed(void *data, struct wl_registry *r, uint32_t name) {
    (void)data; (void)r;
    if (name == manager_name) {
        capable = FALSE;
        fallback("Renderer unavailable · opaque fallback");
        if (manager) { wl_proxy_destroy((struct wl_proxy*)manager); manager = NULL; }
    }
}
static const struct wl_registry_listener registry_listener = {global_added, global_removed};

static void describe(GdkFrameClock *clock, gpointer data) {
    (void)clock; (void)data;
    if (!capable || !manager) return;
    gint contrast = 0;
    g_object_get(gtk_widget_get_settings(window), "gtk-interface-contrast", &contrast, NULL);
    if (!diagnostic_mode && contrast == GTK_INTERFACE_CONTRAST_MORE) {
        fallback("High contrast · opaque material");
        if (material && last_width) {
            native_material_surface_v1_clear(material, ++serial); last_width = last_height = 0;
            gdk_wayland_surface_force_next_commit(gtk_native_get_surface(GTK_NATIVE(window)));
        }
        return;
    }
    GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(window));
    if (!surface || !GDK_IS_WAYLAND_SURFACE(surface)) return;
    int width = gdk_surface_get_width(surface), height = gdk_surface_get_height(surface);
    if (width <= 0 || height <= 0) return;
    if (width > 8192 || height > 8192) {
        fallback("Surface exceeds supported size");
        if (material && last_width) {
            native_material_surface_v1_clear(material, ++serial); last_width = last_height = 0;
            gdk_wayland_surface_force_next_commit(surface);
        }
        return;
    }
    if (!material) {
        material = native_material_manager_v1_get_surface(manager, gdk_wayland_surface_get_wl_surface(surface));
        native_material_surface_v1_add_listener(material, &surface_listener, NULL);
        last_width = last_height = 0;
    }
    if (width == last_width && height == last_height && !dirty_controls) return;
    // Sent before GTK's commit on this same Wayland connection, never via IPC.
    if (diagnostic_mode) native_material_surface_v1_set_region(material, ++serial, 0, 0, width, height, diagnostic_offset);
    else {
        int x = shell_mode ? 16 : 0, y = shell_mode ? 8 : 0;
        int w = MAX(width - x * 2, 1), h = MAX(height - y * 2, 1);
        unsigned radius = MIN(shell_mode ? 40 : 32, MIN(w, h) / 2);
        native_material_surface_v1_set_glass(material, ++serial, x, y, w, h, radius,
            (unsigned)round(lensing * appearance), diffusion, (unsigned)round(highlights * appearance));
    }
    last_width = width; last_height = height;
    dirty_controls = FALSE;
    gdk_wayland_surface_force_next_commit(surface);
}
static void realized(GtkWidget *widget, gpointer data) {
    (void)data;
    GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(widget));
    g_signal_connect(gdk_surface_get_frame_clock(surface), "before-paint", G_CALLBACK(describe), NULL);
}
static void draw_scene(GtkDrawingArea *area, cairo_t *cr, int width, int height, gpointer data) {
    (void)area; (void)data;
    if (!stripes) {
        cairo_pattern_t *gradient = cairo_pattern_create_linear(0, 0, width, height);
        cairo_pattern_add_color_stop_rgb(gradient, 0, .045, .12, .20);
        cairo_pattern_add_color_stop_rgb(gradient, .5, .20, .15, .32);
        cairo_pattern_add_color_stop_rgb(gradient, 1, .50, .22, .23);
        cairo_set_source(cr, gradient); cairo_paint(cr); cairo_pattern_destroy(gradient);
        const double blobs[3][6] = {{.12,.16,.55,.14,.60,.67},{.57,.36,.46,.39,.23,.68},{.87,.78,.52,.95,.46,.24}};
        for (int i = 0; i < 3; ++i) {
            double cx = (blobs[i][0] + sin(phase * .012 + i) * .045) * width;
            double cy = blobs[i][1] * height, radius = blobs[i][2] * width;
            gradient = cairo_pattern_create_radial(cx, cy, 0, cx, cy, radius);
            cairo_pattern_add_color_stop_rgba(gradient, 0, blobs[i][3], blobs[i][4], blobs[i][5], .9);
            cairo_pattern_add_color_stop_rgba(gradient, 1, blobs[i][3], blobs[i][4], blobs[i][5], 0);
            cairo_set_source(cr, gradient); cairo_paint(cr); cairo_pattern_destroy(gradient);
        }
        for (int i = 0; i < 24; ++i) {
            double y = i * height / 22.0 + sin(phase * .01) * 18;
            cairo_set_source_rgba(cr, .96, .83, .79, .07);
            cairo_set_line_width(cr, 1.2); cairo_move_to(cr, 0, y);
            cairo_curve_to(cr, width * .30, y - 140, width * .60, y + 180, width, y - 40);
            cairo_stroke(cr);
        }
        cairo_set_source_rgba(cr, 1, 1, 1, .88);
        cairo_select_font_face(cr, "sans-serif", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
        cairo_set_font_size(cr, 68); cairo_move_to(cr, 54, 120); cairo_show_text(cr, "Space to think.");
        cairo_set_font_size(cr, 18); cairo_move_to(cr, 58, 158); cairo_show_text(cr, "A live native workspace");
        return;
    }
    const double colors[4][3] = {{.08,.35,.65},{.94,.61,.12},{.12,.64,.47},{.67,.19,.35}};
    double offset = fmod(phase * 12.0, 48.0);
    for (int stripe = 0; stripe * 12 - offset < width; ++stripe) {
        int index = stripe % 4;
        cairo_set_source_rgb(cr, colors[index][0], colors[index][1], colors[index][2]);
        cairo_rectangle(cr, stripe * 12 - offset, 0, 12, height); cairo_fill(cr);
    }
    cairo_set_source_rgb(cr, .04, .05, .07);
    for (int y = 60; y < height; y += 80) {
        cairo_rectangle(cr, 0, y, width, 2); cairo_fill(cr);
    }
    cairo_set_source_rgb(cr, 1, 1, 1); cairo_select_font_face(cr, "sans-serif", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
    cairo_set_font_size(cr, 26); cairo_move_to(cr, 40, 46); cairo_show_text(cr, "Independent live scene window");
}
static gboolean advance(gpointer data) {
    (void)data; ++phase; gtk_widget_queue_draw(scene); return G_SOURCE_CONTINUE;
}
static gboolean tick_motion(GtkWidget *widget, GdkFrameClock *clock, gpointer data) {
    (void)widget; (void)data;
    gboolean enabled = TRUE;
    gint reduced = 0;
    g_object_get(gtk_settings_get_default(), "gtk-enable-animations", &enabled,
        "gtk-interface-reduced-motion", &reduced, NULL);
    if (!enabled || reduced == GTK_REDUCED_MOTION_REDUCE) { animation = 0; return G_SOURCE_REMOVE; }
    gint64 current = gdk_frame_clock_get_frame_counter(clock);
    for (gint64 frame = MAX((gint64)last_timing_counter, current - 32); frame < current; ++frame) {
        GdkFrameTimings *timings = gdk_frame_clock_get_timings(clock, frame);
        if (!timings || !gdk_frame_timings_get_complete(timings)) continue;
        gint64 presented = gdk_frame_timings_get_presentation_time(timings);
        if (!presented) continue;
        if (last_presentation && presented > last_presentation) {
            gint64 delta = presented - last_presentation;
            gint64 refresh = gdk_frame_timings_get_refresh_interval(timings);
            if (presentation_intervals->len == 512) g_array_remove_index(presentation_intervals, 0);
            g_array_append_val(presentation_intervals, delta);
            ++total_intervals;
            if (refresh > 0 && delta > refresh * 1.5) missed_refreshes += MAX((delta + refresh / 2) / refresh - 1, 0);
        }
        last_presentation = presented; last_timing_counter = frame + 1;
    }
    gint64 now = gdk_frame_clock_get_frame_time(clock);
    if (last_motion_time && now > last_motion_time)
        phase += (now - last_motion_time) / 1000000.0 * (80.0 / 12.0);
    last_motion_time = now;
    gtk_widget_queue_draw(scene);
    return G_SOURCE_CONTINUE;
}
static int compare_interval(gconstpointer a, gconstpointer b) {
    gint64 x = *(const gint64*)a, y = *(const gint64*)b; return (x > y) - (x < y);
}
static gboolean stop_motion(gpointer data) {
    (void)data;
    if (animation) { gtk_widget_remove_tick_callback(scene, animation); animation = 0; }
    last_motion_time = 0;
    g_array_sort(presentation_intervals, compare_interval);
    guint count = presentation_intervals->len;
    double median = count ? g_array_index(presentation_intervals, gint64, count / 2) / 1000.0 : 0;
    double p95 = count ? g_array_index(presentation_intervals, gint64, (guint)ceil(count * .95) - 1) / 1000.0 : 0;
    g_print("presentation recent_samples=%u total_intervals=%lu median_ms=%.3f p95_ms=%.3f missed_refreshes=%lu\n", count, (unsigned long)total_intervals, median, p95, (unsigned long)missed_refreshes);
    return G_SOURCE_CONTINUE;
}
static gboolean finish_measurement(gpointer data) {
    stop_motion(NULL);
    g_application_quit(G_APPLICATION(data));
    return G_SOURCE_REMOVE;
}
static void toggle_motion(GtkButton *button, gpointer data) {
    (void)button; (void)data;
    if (animation) stop_motion(NULL);
    else {
        last_motion_time = 0;
        g_array_set_size(presentation_intervals, 0); last_presentation = 0; missed_refreshes = 0; total_intervals = 0;
        GdkFrameClock *clock = gtk_widget_get_frame_clock(scene);
        last_timing_counter = clock ? gdk_frame_clock_get_frame_counter(clock) : 0;
        animation = gtk_widget_add_tick_callback(scene, tick_motion, NULL, NULL);
    }
}
static void advance_clicked(GtkButton *button, gpointer data) { (void)button; advance(data); }
static void quit_clicked(GtkButton *button, gpointer data) { (void)button; g_application_quit(G_APPLICATION(data)); }
static void changed(GtkRange *range, gpointer data) {
    unsigned value = (unsigned)round(gtk_range_get_value(range));
    switch (GPOINTER_TO_INT(data)) { case 0: lensing = value; break; case 1: diffusion = value; break; default: highlights = value; }
    dirty_controls = TRUE; gtk_widget_queue_draw(window);
}
static void restore(GtkButton *button, gpointer data) {
    (void)button; (void)data;
    gtk_range_set_value(GTK_RANGE(scales[0]), 18); gtk_range_set_value(GTK_RANGE(scales[1]), 5);
    gtk_range_set_value(GTK_RANGE(scales[2]), 65);
}
static GtkWidget *text(const char *label, const char *style) {
    GtkWidget *widget = gtk_label_new(label); gtk_label_set_xalign(GTK_LABEL(widget), 0);
    gtk_widget_add_css_class(widget, style); return widget;
}
static void glass_content(GtkWidget *box, GtkApplication *app) {
    GtkWidget *card = gtk_box_new(shell_mode ? GTK_ORIENTATION_HORIZONTAL : GTK_ORIENTATION_VERTICAL, shell_mode ? 16 : 18);
    gtk_widget_add_css_class(card, "glass-card");
    gtk_widget_set_margin_top(card, shell_mode ? 8 : 16); gtk_widget_set_margin_bottom(card, shell_mode ? 8 : 16);
    gtk_widget_set_margin_start(card, 16); gtk_widget_set_margin_end(card, 16);
    gtk_widget_set_vexpand(card, TRUE); gtk_box_append(GTK_BOX(box), card);
    status_label = text("Renderer unavailable", "subtle");
    if (shell_mode) {
        gtk_box_append(GTK_BOX(card), gtk_image_new_from_icon_name("view-grid-symbolic"));
        gtk_box_append(GTK_BOX(card), text("Workspace", "shell-title"));
        gtk_widget_set_hexpand(status_label, TRUE); gtk_box_append(GTK_BOX(card), status_label);
        GtkWidget *focus = gtk_toggle_button_new_with_label("Focus"); gtk_box_append(GTK_BOX(card), focus);
        GtkWidget *close = gtk_button_new_with_label("Close");
        g_signal_connect(close, "clicked", G_CALLBACK(quit_clicked), app); gtk_box_append(GTK_BOX(card), close);
    } else {
        GtkWidget *heading = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
        GtkWidget *title = text("Glass", "title"); gtk_widget_set_hexpand(title, TRUE);
        gtk_box_append(GTK_BOX(heading), title);
        GtkWidget *close = gtk_button_new_from_icon_name("window-close-symbolic");
        gtk_widget_set_tooltip_text(close, "Close preview"); g_signal_connect(close, "clicked", G_CALLBACK(quit_clicked), app);
        gtk_box_append(GTK_BOX(heading), close); gtk_box_append(GTK_BOX(card), heading);
        gtk_box_append(GTK_BOX(card), text("Light, shaped by your workspace.", "subtitle"));
        const char *names[3] = {"Lensing", "Diffusion", "Highlights"};
        const double limits[3] = {32, 12, 100}, defaults[3] = {18, 5, 65};
        for (int i = 0; i < 3; ++i) {
            GtkWidget *row = gtk_box_new(GTK_ORIENTATION_VERTICAL, 4);
            gtk_box_append(GTK_BOX(row), text(names[i], "control-label"));
            scales[i] = gtk_scale_new_with_range(GTK_ORIENTATION_HORIZONTAL, 0, limits[i], 1);
            gtk_accessible_update_property(GTK_ACCESSIBLE(scales[i]), GTK_ACCESSIBLE_PROPERTY_LABEL, names[i], -1);
            gtk_scale_set_draw_value(GTK_SCALE(scales[i]), FALSE);
            gtk_range_set_value(GTK_RANGE(scales[i]), defaults[i]);
            g_signal_connect(scales[i], "value-changed", G_CALLBACK(changed), GINT_TO_POINTER(i));
            gtk_box_append(GTK_BOX(row), scales[i]); gtk_box_append(GTK_BOX(card), row);
        }
        GtkWidget *footer = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 8);
        gtk_widget_set_hexpand(status_label, TRUE); gtk_box_append(GTK_BOX(footer), status_label);
        GtkWidget *reset = gtk_button_new_with_label("Restore defaults");
        g_signal_connect(reset, "clicked", G_CALLBACK(restore), NULL); gtk_box_append(GTK_BOX(footer), reset);
        gtk_box_append(GTK_BOX(card), footer);
    }
}
static void activate(GtkApplication *app, gpointer data) {
    (void)data;
    window = gtk_application_window_new(app);
    g_object_add_weak_pointer(G_OBJECT(window), (gpointer*)&window);
    gtk_window_set_title(GTK_WINDOW(window), scene_mode ? "Material scene" : shell_mode ? "Glass shell" : "Glass preview");
    gtk_window_set_decorated(GTK_WINDOW(window), FALSE);
    gtk_window_set_default_size(GTK_WINDOW(window), scene_mode ? 1120 : shell_mode ? 680 : 520, scene_mode ? 700 : shell_mode ? 100 : 470);
    gtk_widget_add_css_class(window, scene_mode ? "scene" : "material");
    if (diagnostic_mode) gtk_widget_add_css_class(window, "diagnostic");
    GtkCssProvider *css = gtk_css_provider_new();
    gtk_css_provider_load_from_string(css,
        "window.material { background: transparent; border: none; outline: none; box-shadow: none; color: white; }"
        "window.material.diagnostic { background: #20252d; }"
        "window.material.diagnostic.live { background: transparent; }"
        "window.material.live { background: transparent; }"
        ".foreground { background: #20252d; color: white; padding: 16px; border-radius: 6px; }"
        ".glass-card { background: #233043; padding: 26px; border-radius: 32px; }"
        "window.live .glass-card { background: transparent; }"
        ".glass-card label { color: #fff; text-shadow: 0 1px 3px alpha(#101524,0.8); }"
        ".title { font-size: 32px; font-weight: 700; letter-spacing: -1px; }"
        ".subtitle { font-size: 14px; } .subtle { font-size: 12px; opacity: 0.78; }"
        ".control-label { font-size: 13px; font-weight: 600; } .shell-title { font-weight: 700; }"
        ".glass-card button { background: alpha(#fff,0.13); color: white; border: 1px solid alpha(#fff,0.18); border-radius: 18px; box-shadow: none; }"
        ".glass-card button:hover { background: alpha(#fff,0.22); } .glass-card button:checked { background: alpha(#fff,0.30); }"
        ".glass-card scale trough { background: alpha(#101524,0.28); border: 1px solid alpha(#fff,0.15); min-height: 6px; border-radius: 8px; }"
        ".glass-card scale highlight { background: alpha(#fff,0.85); border-radius: 8px; }"
        ".glass-card scale slider { background: #fff; border: none; margin: -4px; min-width: 16px; min-height: 16px; box-shadow: 0 1px 4px alpha(#101524,0.3); }"
        "window.scene { background: #20252d; box-shadow: none; }");
    gtk_style_context_add_provider_for_display(gdk_display_get_default(), GTK_STYLE_PROVIDER(css), GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
    g_object_unref(css);
    GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 12);
    gtk_window_set_child(GTK_WINDOW(window), box);
    if (scene_mode) {
        scene = gtk_drawing_area_new(); gtk_widget_set_vexpand(scene, TRUE);
        g_object_add_weak_pointer(G_OBJECT(scene), (gpointer*)&scene);
        presentation_intervals = g_array_new(FALSE, FALSE, sizeof(gint64));
        gtk_drawing_area_set_draw_func(GTK_DRAWING_AREA(scene), draw_scene, NULL, NULL);
        gtk_box_append(GTK_BOX(box), scene);
        if (background_mode) {
            gtk_layer_init_for_window(GTK_WINDOW(window));
            gtk_layer_set_namespace(GTK_WINDOW(window), "glass-live-scene");
            gtk_layer_set_layer(GTK_WINDOW(window), GTK_LAYER_SHELL_LAYER_BACKGROUND);
            for (int edge = 0; edge < GTK_LAYER_SHELL_EDGE_ENTRY_NUMBER; ++edge)
                gtk_layer_set_anchor(GTK_WINDOW(window), edge, TRUE);
            gtk_layer_set_exclusive_zone(GTK_WINDOW(window), -1);
            gtk_layer_set_keyboard_mode(GTK_WINDOW(window), GTK_LAYER_SHELL_KEYBOARD_MODE_NONE);
        } else {
        GtkWidget *buttons = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 12);
        GtkWidget *next = gtk_button_new_with_label("Advance scene");
        GtkWidget *motion = gtk_button_new_with_label("Start / stop scene motion");
        g_signal_connect(next, "clicked", G_CALLBACK(advance_clicked), NULL);
        g_signal_connect(motion, "clicked", G_CALLBACK(toggle_motion), NULL);
        gtk_box_append(GTK_BOX(buttons), next); gtk_box_append(GTK_BOX(buttons), motion);
        gtk_box_append(GTK_BOX(box), buttons);
        }
        g_unix_signal_add(SIGUSR1, advance, NULL); g_unix_signal_add(SIGUSR2, stop_motion, NULL);
    } else {
        if (!diagnostic_mode) glass_content(box, app);
        else {
        GtkWidget *foreground = gtk_box_new(GTK_ORIENTATION_VERTICAL, 8);
        gtk_widget_add_css_class(foreground, "foreground");
        gtk_widget_set_margin_top(foreground, 20); gtk_widget_set_margin_start(foreground, 20);
        gtk_widget_set_margin_end(foreground, 20);
        status_label = gtk_label_new("Renderer unavailable · opaque fallback");
        gtk_box_append(GTK_BOX(foreground), gtk_label_new(shell_mode ? "Owned shell surface · native GTK controls" : "Owned window · native GTK foreground"));
        gtk_box_append(GTK_BOX(foreground), status_label);
        GtkWidget *close = gtk_button_new_with_label("Close probe");
        g_signal_connect(close, "clicked", G_CALLBACK(quit_clicked), app); gtk_box_append(GTK_BOX(foreground), close);
        gtk_box_append(GTK_BOX(box), foreground);
        }
        if (shell_mode) {
            gtk_layer_init_for_window(GTK_WINDOW(window));
            gtk_layer_set_namespace(GTK_WINDOW(window), "native-glass-shell");
            gtk_layer_set_layer(GTK_WINDOW(window), GTK_LAYER_SHELL_LAYER_TOP);
            gtk_layer_set_anchor(GTK_WINDOW(window), GTK_LAYER_SHELL_EDGE_BOTTOM, TRUE);
            gtk_layer_set_margin(GTK_WINDOW(window), GTK_LAYER_SHELL_EDGE_BOTTOM, 70);
            gtk_layer_set_exclusive_zone(GTK_WINDOW(window), 0);
            gtk_layer_set_keyboard_mode(GTK_WINDOW(window), GTK_LAYER_SHELL_KEYBOARD_MODE_ON_DEMAND);
        }
        GdkDisplay *display = gdk_display_get_default();
        if (GDK_IS_WAYLAND_DISPLAY(display)) {
            struct wl_display *wl = gdk_wayland_display_get_wl_display(display);
            registry = wl_display_get_registry(wl); wl_registry_add_listener(registry, &registry_listener, NULL);
            // Two bounded startup round trips; no capture loop or rendering timer.
            wl_display_roundtrip(wl); wl_display_roundtrip(wl);
            g_signal_connect(window, "realize", G_CALLBACK(realized), NULL);
        }
    }
    gtk_window_present(GTK_WINDOW(window));
    if (scene_mode && animate_on_start) {
        toggle_motion(NULL, NULL);
        if (measure_seconds) {
            g_print("presentation measurement started seconds=%u\n", measure_seconds);
            g_timeout_add_seconds(measure_seconds, finish_measurement, app);
        }
    }
}
int main(int argc, char **argv) {
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--scene") == 0) scene_mode = TRUE;
        else if (strcmp(argv[i], "--background") == 0) background_mode = TRUE;
        else if (strcmp(argv[i], "--shell") == 0) shell_mode = TRUE;
        else if (strcmp(argv[i], "--identity") == 0) { diagnostic_mode = TRUE; diagnostic_offset = 0; }
        else if (strcmp(argv[i], "--diagnostic") == 0) diagnostic_mode = TRUE;
        else if (strcmp(argv[i], "--stripes") == 0) stripes = TRUE;
        else if (strcmp(argv[i], "--animate") == 0) animate_on_start = TRUE;
        else if (strcmp(argv[i], "--measure-seconds") == 0 && i + 1 < argc) {
            char *end = NULL; long value = strtol(argv[++i], &end, 10);
            if (!end || *end || value < 1 || value > 60) { g_printerr("Measurement duration must be 1–60 seconds\n"); return 2; }
            measure_seconds = value;
        }
        else { g_printerr("Usage: material-demo [--scene [--background]|--shell] [--diagnostic|--identity] [--stripes] [--animate [--measure-seconds 1..60]]\n"); return 2; }
    }
    if (background_mode && !scene_mode) { g_printerr("--background requires --scene\n"); return 2; }
    if (measure_seconds && (!scene_mode || !animate_on_start)) { g_printerr("--measure-seconds requires --scene --animate\n"); return 2; }
    GtkApplication *app = gtk_application_new(NULL, G_APPLICATION_NON_UNIQUE);
    g_signal_connect(app, "activate", G_CALLBACK(activate), NULL);
    int result = g_application_run(G_APPLICATION(app), 1, argv);
    if (animation && scene) gtk_widget_remove_tick_callback(scene, animation);
    if (reveal_tick && window) gtk_widget_remove_tick_callback(window, reveal_tick);
    if (presentation_intervals) g_array_free(presentation_intervals, TRUE);
    if (material) native_material_surface_v1_destroy(material);
    if (manager) native_material_manager_v1_destroy(manager);
    if (registry) wl_registry_destroy(registry);
    g_object_unref(app); return result;
}
