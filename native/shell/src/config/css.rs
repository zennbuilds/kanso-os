//! Scoped GTK4 CSS generation for shell chrome, sea glass, Y2K themes, and feedback OSD.

use std::fmt::Write as _;
use std::path::Path;

use gio::prelude::*;

use crate::config::preferences::ShellPreferences;
use crate::config::theme::{Palette, contrast_ink, parse_hex_rgb_f64, rgba_css};
use crate::config::typography::{bar_font, css_font_props, typography_css};
use crate::ui::motion::TRANSITION_DIRECT_MS;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SurfaceKind {
    Shell,
    Bar,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SeaGlassHue {
    Jade,
    Aqua,
    Clear,
    Amber,
    Cobalt,
}

/// Effective opacity for `'bar'` or `'shell'` surface (`surface_effects.opacity`).
pub fn surface_opacity(prefs: &ShellPreferences, surface: SurfaceKind) -> f64 {
    if !prefs.translucent {
        return 1.0;
    }
    let value = match surface {
        SurfaceKind::Bar => prefs.bar_transparency,
        SurfaceKind::Shell => prefs.transparency,
    };
    1.0 - f64::from(value) / 100.0
}

/// Static base CSS registered at `STYLE_PROVIDER_PRIORITY_APPLICATION` (`glass_shell.py:528-558`).
pub fn static_base_css() -> &'static str {
    concat!(
        include_str!("scroll_edges.css"),
        r#"
window.glass-shell { background: #202735; color: white; border-radius: 26px; box-shadow: none; }
window.glass-shell.bar-surface, window.glass-shell.popup-surface, .glass-shell.popup-surface .popup-morph, .glass-shell.popup-surface .popup-card { background: transparent; border: none; box-shadow: none; border-radius: 0; }
window.glass-shell.native-glass-live, window.glass-shell.native-glass-pending { background: transparent; }
.shell-row { padding: 5px 10px; min-height: 38px; }
.glass-shell label { color: white; text-shadow: 0 1px 3px alpha(#101524,0.85); }
.glass-shell button { color: white; background: transparent; border: none; border-radius: 22px; min-width: 22px; min-height: 26px; padding: 3px 6px; box-shadow: none; }
.glass-shell button:hover { background: alpha(#fff,0.18); box-shadow: inset 0 0 0 1px alpha(#fff,0.20); }
.glass-shell button:active, .glass-shell button.active { background: alpha(#fff,0.30); }
.glass-shell button.workspace { min-width: 20px; padding: 3px; font-weight: 600; }
.glass-shell .muted { opacity: 0.75; font-size: 12px; }
.glass-shell .notification-card { padding: 18px 22px; }
.glass-shell .notification-title { font-weight: 700; font-size: 15px; }
window.glass-shell.native-glass-dark-ink { color: #17202d; }
.glass-shell.native-glass-dark-ink label { color: #17202d; text-shadow: 0 1px 2px alpha(#fff,0.50); }
.glass-shell.native-glass-dark-ink button, .glass-shell.native-glass-dark-ink drawingarea { color: #17202d; }
.glass-shell.native-glass-dark-ink button:hover { background: alpha(#101524,0.09); box-shadow: inset 0 0 0 1px alpha(#101524,0.12); }
.glass-shell.native-glass-dark-ink button:active, .glass-shell.native-glass-dark-ink button.active { background: alpha(#101524,0.17); }
.glass-shell .bar-row { background: alpha(#101524,0.18); border-radius: 26px; box-shadow: inset 0 0 0 1px alpha(#fff,0.18); }
.glass-shell .bar-row label { text-shadow: none; }
.glass-shell.native-glass-dark-ink .bar-row { background: alpha(#fff,0.18); box-shadow: inset 0 0 0 1px alpha(#101524,0.14); }
.glass-shell:not(.native-glass-live) label, .glass-shell:not(.native-glass-live) button { transition: none; }
window.glass-shell.popup-surface.popup-backdrop, window.glass-shell.popup-backdrop, .popup-backdrop { background-color: rgba(0, 0, 0, 0.004); background-image: none; border: none; box-shadow: none; }
"#
    )
}

/// Emit `backdrop-filter: blur(20px)` or `none` on GTK >= 4.24 (`surface_effects.backdrop_css`).
pub fn backdrop_css(surface_opacity: f64, blur_size: u8, surfaces: &str) -> String {
    backdrop_css_for_gtk_version(
        gtk4::major_version(),
        gtk4::minor_version(),
        surface_opacity,
        blur_size,
        surfaces,
    )
}

pub fn backdrop_css_for_gtk_version(
    gtk_major: u32,
    gtk_minor: u32,
    surface_opacity: f64,
    blur_size: u8,
    surfaces: &str,
) -> String {
    if (gtk_major, gtk_minor) < (4, 24) {
        return String::new();
    }
    let effect = if surface_opacity < 1.0 && blur_size > 0 {
        "blur(20px)"
    } else {
        "none"
    };
    format!("\n{surfaces} {{ backdrop-filter: {effect}; }}\n")
}

/// Sea Glass material CSS (`sea_glass.css`).
pub fn sea_glass_css(
    palette: &Palette,
    frost_uri: &str,
    surfaces: &str,
    cards: &str,
    buttons: &str,
    hue: SeaGlassHue,
) -> String {
    let light = palette.is_light();
    let (top, middle, bottom) = match (light, hue) {
        (true, SeaGlassHue::Jade) => ("#e7f0d3", "#b5dfcf", "#92d1cb"),
        (false, SeaGlassHue::Jade) => ("#284847", "#19383c", "#122c34"),
        (true, SeaGlassHue::Aqua) => ("#dff4ee", "#a2dce0", "#74c5cd"),
        (false, SeaGlassHue::Aqua) => ("#234d56", "#173c46", "#122c36"),
        (true, SeaGlassHue::Clear) => ("#f5f3de", "#d4e9d7", "#b5d9cc"),
        (false, SeaGlassHue::Clear) => ("#2d4542", "#1f3533", "#16282a"),
        (true, SeaGlassHue::Amber) => ("#f8edcd", "#ecd59b", "#ddb970"),
        (false, SeaGlassHue::Amber) => ("#5d4e39", "#443b2a", "#2f2d22"),
        (true, SeaGlassHue::Cobalt) => ("#e5ecf7", "#b7cced", "#8daddc"),
        (false, SeaGlassHue::Cobalt) => ("#2e4462", "#233757", "#172740"),
    };
    let rim = if light { 0.62 } else { 0.18 };
    let opacity = palette.surface_opacity;
    let veil_top = if light { 0.54 } else { 0.64 };
    let veil_bottom = if light { 0.44 } else { 0.56 };

    let mut out = format!(
        r#"
{surfaces} {{
    background-color: transparent;
    background-image: linear-gradient(180deg, alpha({top}, {v_top:.3}), alpha({bottom}, {v_bot:.3})),
        url("{frost_uri}"),
        radial-gradient(ellipse at 16% 0%, alpha(#fff, {a_rim:.3}), alpha(#fff, 0) 64%),
        radial-gradient(ellipse at 0% 100%, alpha(#31d4d6, {a_teal:.3}), alpha(#31d4d6, 0) 64%),
        radial-gradient(ellipse at 100% 100%, alpha(#edcf76, {a_gold:.3}), alpha(#edcf76, 0) 58%),
        linear-gradient(145deg, alpha({top}, {opacity:.3}), alpha({middle}, {opacity:.3}) 46%, alpha({bottom}, {opacity:.3}));
    background-size: 100% 100%, 256px 256px, 100% 100%, 100% 100%, 100% 100%, 100% 100%;
    background-repeat: no-repeat, repeat, no-repeat, no-repeat, no-repeat, no-repeat;
    border-radius: 20px;
    border: 1px solid alpha(#fff, {rim});
    box-shadow: inset 0 1px 0 alpha(#fff, {rim}), inset 0 -2px 3px alpha({primary}, .18);
    color: {fg};
}}
"#,
        v_top = veil_top * opacity,
        v_bot = veil_bottom * opacity,
        a_rim = rim * 0.38 * opacity,
        a_teal = 0.10 * opacity,
        a_gold = 0.08 * opacity,
        primary = palette.primary,
        fg = palette.fg,
    );

    if !cards.is_empty() {
        let card_border = if light {
            "alpha(#153c38, .18)"
        } else {
            "alpha(#fff, .16)"
        };
        let card_inset = if light { 0.78 } else { 0.15 };
        let card_shadow = if light {
            "alpha(#153c38, .08)"
        } else {
            "alpha(#041816, .18)"
        };
        let _ = write!(
            out,
            r#"
{cards} {{
    background-color: transparent;
    background-image: linear-gradient(155deg, alpha({bg}, {a_bg:.3}), alpha({surface}, {a_surface:.3}));
    border-radius: 16px; border: 1px solid {card_border};
    box-shadow: inset 0 1px 0 alpha(#fff, {card_inset}), 0 3px 10px {card_shadow};
}}
"#,
            bg = palette.bg,
            surface = palette.surface,
            a_bg = (opacity * 0.84).clamp(0.74, 1.0),
            a_surface = (opacity * 0.78).clamp(0.70, 1.0),
        );
    }

    if !buttons.is_empty() {
        let btn_top = if light { 0.62 } else { 0.10 };
        let btn_rim = if light { 0.58 } else { 0.16 };
        let _ = write!(
            out,
            r#"
{buttons} {{
    background-image: linear-gradient(165deg, alpha(#fff, {btn_top}), alpha({primary}, .12));
    background-color: alpha({surface}, .88);
    color: {fg}; border-radius: 12px;
    border: 1px solid alpha(#fff, {btn_rim});
    box-shadow: inset 0 1px 0 alpha(#fff, {btn_rim}), inset 0 -1px 0 alpha({primary}, .16);
}}
"#,
            primary = palette.primary,
            surface = palette.surface,
            fg = palette.fg,
        );
    }

    out
}

/// Multi-layer Y2K chrome background gradient (`shell_material.chrome_background`).
pub fn chrome_background(palette: &Palette, compact: bool) -> String {
    let value = palette.surface_opacity;
    let light = palette.is_light();
    let gloss = if light { 0.55 } else { 0.12 };
    let mat = palette.material.as_deref();

    if palette.is_cloud() {
        return cloud_chrome_background(palette, compact);
    }

    if matches!(mat, Some("y2k_light" | "y2k_air")) {
        if !light {
            if compact {
                return format!(
                    "linear-gradient(180deg, {w32}, {w06} 22%, {p03} 65%, {w14} 100%), linear-gradient(125deg, {s07}, {b12})",
                    w32 = rgba_css("#ffffff", 0.32),
                    w06 = rgba_css("#ffffff", 0.06),
                    p03 = rgba_css(&palette.primary, 0.03),
                    w14 = rgba_css("#ffffff", 0.14),
                    s07 = rgba_css(&palette.surface, 0.07 * value),
                    b12 = rgba_css(&palette.bg, 0.12 * value),
                );
            }
            return format!(
                "linear-gradient(180deg, {w14}, transparent 60px), linear-gradient(125deg, {s28}, {b38})",
                w14 = rgba_css("#ffffff", 0.14 * value),
                s28 = rgba_css(&palette.surface, 0.28 * value),
                b38 = rgba_css(&palette.bg, 0.38 * value),
            );
        }
        if compact {
            return format!(
                "linear-gradient(180deg, {w65}, {w20} 35%, {p06} 75%, {w30} 100%), linear-gradient(125deg, {b15}, {s10})",
                w65 = rgba_css("#ffffff", 0.65),
                w20 = rgba_css("#ffffff", 0.20),
                p06 = rgba_css(&palette.primary, 0.06),
                w30 = rgba_css("#ffffff", 0.30),
                b15 = rgba_css(&palette.bg, 0.15 * value),
                s10 = rgba_css(&palette.surface, 0.10 * value),
            );
        }
        return format!(
            "linear-gradient(180deg, {w35}, transparent 60px), linear-gradient(125deg, {b30}, {s24})",
            w35 = rgba_css("#ffffff", 0.35 * value),
            b30 = rgba_css(&palette.bg, 0.30 * value),
            s24 = rgba_css(&palette.surface, 0.24 * value),
        );
    }

    if mat == Some("y2k_v2") {
        let spec = value.max(0.85);
        if !light {
            if compact {
                return format!(
                    "linear-gradient(180deg, {c1}, {c2} 18%, {c3} 47%, {c4} 49%, {c5} 74%, {c6} 88%, {c7} 100%), linear-gradient(115deg, {s}, {b})",
                    c1 = rgba_css("#ffffff", 0.48 * spec),
                    c2 = rgba_css("#b8f6ff", 0.26 * spec),
                    c3 = rgba_css("#71e9ff", 0.20 * spec),
                    c4 = rgba_css("#020d1f", 0.52 * spec),
                    c5 = rgba_css("#041833", 0.34 * spec),
                    c6 = rgba_css(&palette.primary, 0.26 * spec),
                    c7 = rgba_css("#c8fbff", 0.46 * spec),
                    s = rgba_css(&palette.surface, 0.62 * value),
                    b = rgba_css(&palette.bg, 0.74 * value),
                );
            }
            return format!(
                "linear-gradient(180deg, {w}, {sky} 16px, transparent 64px), linear-gradient(115deg, {s}, {b})",
                w = rgba_css("#ffffff", 0.14 * value),
                sky = rgba_css("#8edfff", 0.035 * value),
                s = rgba_css(&palette.surface, value),
                b = rgba_css(&palette.bg, value),
            );
        }
        if compact {
            return format!(
                "linear-gradient(180deg, {c1}, {c2} 47%, {c3} 49%, {c4} 74%, {c5} 100%), linear-gradient(115deg, {b}, {s})",
                c1 = rgba_css("#ffffff", 0.90 * spec),
                c2 = rgba_css("#e8fbff", 0.54 * spec),
                c3 = rgba_css("#38b6f0", 0.26 * spec),
                c4 = rgba_css("#dff8ff", 0.14 * spec),
                c5 = rgba_css(&palette.primary, 0.36 * spec),
                b = rgba_css(&palette.bg, 0.58 * value),
                s = rgba_css(&palette.surface, 0.48 * value),
            );
        }
        let beam_a = if light { 0.44 } else { 0.19 };
        let rad_a = if light { 0.9 } else { 0.32 };
        let top_a = if light { 0.75 } else { 0.18 };
        return format!(
            "linear-gradient(122deg, transparent 32%, {w_beam} 49%, {cyan_edge} 57%, transparent 70%), radial-gradient(ellipse at 92% -25%, {rad_1}, {rad_2} 48%, transparent 70%), linear-gradient(180deg, {top_w}, transparent 72px, {bot_b}), linear-gradient(120deg, {s}, {b})",
            w_beam = rgba_css("#ffffff", beam_a * value),
            cyan_edge = rgba_css("#c9f7ff", 0.04 * value),
            rad_1 = rgba_css("#e6ffff", rad_a * value),
            rad_2 = rgba_css("#65cbff", 0.16 * value),
            top_w = rgba_css("#ffffff", top_a * value),
            bot_b = rgba_css("#1b9be6", 0.16 * value),
            s = rgba_css(&palette.surface, value),
            b = rgba_css(&palette.bg, value),
        );
    }

    let sheen = if compact {
        format!(
            "{} 48%, {} 49%",
            rgba_css("#ffffff", 0.025 * value),
            rgba_css(&palette.primary, 0.07 * value)
        )
    } else {
        format!("{} 96px", rgba_css("#ffffff", 0.0))
    };
    format!(
        "linear-gradient(180deg, {w_gloss}, {sheen}, {blue_bot}), linear-gradient(115deg, {s}, {b})",
        w_gloss = rgba_css("#ffffff", gloss * value),
        blue_bot = rgba_css(&palette.blue, 0.09 * value),
        s = rgba_css(&palette.surface, value),
        b = rgba_css(&palette.bg, value),
    )
}

/// Diffused alabaster/ultramarine cloud glass (`cloud_style.chrome_background`).
fn cloud_chrome_background(palette: &Palette, compact: bool) -> String {
    let value = palette.surface_opacity.clamp(0.0, 1.0);
    let light = palette.is_light();
    if light {
        if compact {
            return format!(
                "linear-gradient(180deg, {w56}, {s34} 46%, {e28} 100%), linear-gradient(125deg, {w20}, {b26})",
                w56 = rgba_css("#ffffff", 0.56 * value),
                s34 = rgba_css("#e7f0ff", 0.34 * value),
                e28 = rgba_css("#d6e5ff", 0.28 * value),
                w20 = rgba_css("#ffffff", 0.20 * value),
                b26 = rgba_css(&palette.bg, 0.26 * value),
            );
        }
        return format!(
            "linear-gradient(180deg, {w38}, transparent 64px), linear-gradient(135deg, {s80}, {b72})",
            w38 = rgba_css("#ffffff", 0.38 * value),
            s80 = rgba_css(&palette.surface, (0.80 * value + 0.12).min(1.0)),
            b72 = rgba_css(&palette.bg, (0.72 * value + 0.12).min(1.0)),
        );
    }
    if compact {
        return format!(
            "linear-gradient(180deg, {e46}, {s42} 42%, {b52} 100%), linear-gradient(125deg, {e22}, {night30})",
            e46 = rgba_css("#1d2c4f", 0.46 * value),
            s42 = rgba_css("#131e38", 0.42 * value),
            b52 = rgba_css("#0b1224", 0.52 * value),
            e22 = rgba_css("#1d2c4f", 0.22 * value),
            night30 = rgba_css("#040816", 0.30 * value),
        );
    }
    format!(
        "linear-gradient(180deg, {moon10}, transparent 68px), linear-gradient(135deg, {s80}, {b78})",
        moon10 = rgba_css("#cfe0ff", 0.10 * value),
        s80 = rgba_css(&palette.surface, (0.80 * value + 0.12).min(1.0)),
        b78 = rgba_css(&palette.bg, (0.78 * value + 0.10).min(1.0)),
    )
}

fn cloud_material_css(
    palette: &Palette,
    surfaces: &str,
    cards: &str,
    buttons: &str,
    compact: bool,
) -> String {
    let light = palette.is_light();
    let bg_img = cloud_chrome_background(palette, compact);
    let (border, shadow) = if light {
        (
            "alpha(#2252d6, .18)",
            "inset 0 1px 1px alpha(#ffffff, .90), 0 8px 24px alpha(#163b96, .12)",
        )
    } else {
        (
            "alpha(#7aa8ff, .26)",
            "inset 0 1px 1px alpha(#cfe0ff, .24), 0 8px 24px alpha(#040816, .38)",
        )
    };
    let mut out = format!(
        r#"
{surfaces} {{
    background-color: transparent;
    background-image: {bg_img};
    border-radius: 22px;
    border: 1px solid {border};
    box-shadow: {shadow};
    color: {fg};
}}
"#,
        fg = palette.fg,
    );
    if !cards.is_empty() {
        let card_bg = if light {
            "alpha(#e7f0ff, .82)"
        } else {
            "alpha(#131e38, .74)"
        };
        let card_grad = if light {
            "linear-gradient(180deg, alpha(#ffffff, .42), alpha(#ffffff, .06))"
        } else {
            "linear-gradient(180deg, alpha(#cfe0ff, .09), alpha(#cfe0ff, 0))"
        };
        let _ = write!(
            out,
            r#"
{cards} {{
    background-color: {card_bg};
    background-image: {card_grad};
    border: 1px solid alpha({primary}, {card_border});
    border-radius: 18px;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {rim}), 0 6px 18px alpha(#040816, .12);
}}
"#,
            primary = palette.primary,
            card_border = if light { ".14" } else { ".20" },
            rim = if light { ".74" } else { ".16" },
        );
    }
    if !buttons.is_empty() {
        let btn_bg = cloud_chrome_background(&palette.with_surface_opacity(1.0), true);
        let _ = write!(
            out,
            r#"
{buttons} {{
    background-color: alpha({surface}, .84);
    background-image: {btn_bg};
    color: {fg};
    border: 1px solid alpha({primary}, .28);
    border-radius: 999px;
    box-shadow: inset 0 1px 0 alpha(#ffffff, {lip});
}}
"#,
            surface = palette.surface,
            fg = palette.fg,
            primary = palette.primary,
            lip = if light { ".72" } else { ".18" },
        );
        let hover = join_pseudo(buttons, ":hover");
        let focus = join_pseudo(buttons, ":focus-visible");
        let _ = write!(
            out,
            r#"
{hover} {{ border-color: alpha({primary}, .55); box-shadow: inset 0 1px 0 alpha(#ffffff, .82), 0 0 0 2px alpha({primary}, .10); }}
{focus} {{ outline: 2px solid {primary}; outline-offset: 2px; }}
"#,
            primary = palette.primary,
        );
    }
    out
}

/// Material CSS (`shell_material.css` + `aero_css`).
pub fn material_css(
    palette: &Palette,
    frost_uri: &str,
    surfaces: &str,
    cards: &str,
    buttons: &str,
    hue: SeaGlassHue,
    compact: bool,
) -> String {
    if palette.is_cloud() {
        return cloud_material_css(palette, surfaces, cards, buttons, compact);
    }
    if palette.is_y2k_v2_plus() {
        return aero_css(palette, surfaces, cards, buttons, compact);
    }
    if palette.material.as_deref() != Some("y2k") {
        return sea_glass_css(palette, frost_uri, surfaces, cards, buttons, hue);
    }
    let bg_img = chrome_background(palette, compact);
    let mut out = format!(
        r#"
{surfaces} {{
    background-color: transparent;
    background-image: {bg_img};
    border-radius: 20px;
    border: 1px solid alpha({primary}, .48);
    box-shadow: inset 0 1px 0 alpha(#fff, .42), inset 0 -1px 0 alpha({blue}, .28);
    color: {fg};
}}
"#,
        primary = palette.primary,
        blue = palette.blue,
        fg = palette.fg,
    );
    if !cards.is_empty() {
        let _ = write!(
            out,
            r#"
{cards} {{
    background-color: alpha({surface}, {opacity});
    background-image: linear-gradient(140deg, alpha({blue}, .06), alpha({primary}, .03));
    border: 1px solid alpha({primary}, .24);
    border-radius: 14px;
    box-shadow: inset 0 1px 0 alpha(#fff, .18);
}}
"#,
            surface = palette.surface,
            opacity = palette.surface_opacity,
            blue = palette.blue,
            primary = palette.primary,
        );
    }
    if !buttons.is_empty() {
        let btn_bg = chrome_background(&palette.with_surface_opacity(1.0), true);
        let _ = write!(
            out,
            r#"
{buttons} {{
    background-color: {surface};
    background-image: {btn_bg};
    color: {fg};
    border: 1px solid alpha({primary}, .4);
    border-radius: 12px;
    box-shadow: inset 0 1px 0 alpha(#fff, .35), inset 0 -1px 0 alpha({blue}, .22);
}}
"#,
            surface = palette.surface,
            fg = palette.fg,
            primary = palette.primary,
            blue = palette.blue,
        );
        let hover = join_pseudo(buttons, ":hover");
        let focus = join_pseudo(buttons, ":focus-visible");
        let _ = write!(
            out,
            r#"
{hover} {{ border-color: {primary}; box-shadow: inset 0 1px 0 alpha(#fff, .5), 0 0 0 1px alpha({primary}, .2); }}
{focus} {{ outline: 2px solid {primary}; outline-offset: 2px; }}
"#,
            primary = palette.primary,
        );
    }
    out
}

fn aero_css(
    palette: &Palette,
    surfaces: &str,
    cards: &str,
    buttons: &str,
    compact: bool,
) -> String {
    let light = palette.is_light();
    let is_light_or_air = matches!(palette.material.as_deref(), Some("y2k_light" | "y2k_air"));
    let (border, shadow) = if is_light_or_air {
        if compact {
            let b = if !light {
                "alpha(#ffffff, .32)".to_owned()
            } else {
                "alpha(#ffffff, .70)".to_owned()
            };
            let s = if !light {
                format!(
                    "inset 0 1px 1px alpha(#ffffff, .80), inset 0 -1px 1px alpha({}, .20), 0 3px 8px alpha(#000000, .28), 0 1px 2px alpha(#000000, .18)",
                    palette.primary
                )
            } else {
                format!(
                    "inset 0 1px 1px alpha(#ffffff, .95), inset 0 -1px 1px alpha({}, .15), 0 3px 8px alpha(#002848, .10), 0 1px 2px alpha(#002848, .06)",
                    palette.primary
                )
            };
            (b, s)
        } else {
            let b = if !light {
                "alpha(#ffffff, .22)".to_owned()
            } else {
                format!("alpha({}, .24)", palette.primary)
            };
            let s = if !light {
                "inset 0 1px 1px alpha(#ffffff, .65), 0 4px 16px alpha(#021029, .22)".to_owned()
            } else {
                "inset 0 1px 1px alpha(#ffffff, .85), 0 3px 12px alpha(#002848, .10)".to_owned()
            };
            (b, s)
        }
    } else {
        let b = if light {
            format!("alpha({}, .20)", palette.primary)
        } else {
            format!("alpha({}, .28)", palette.primary)
        };
        let s = if light {
            format!(
                "inset 0 1px 1px alpha(#fff, .94), inset 0 2px 4px alpha(#ffffff, .35), inset 0 -2px 4px alpha({}, .34), 0 3px 12px alpha(#002848, .14)",
                palette.primary
            )
        } else {
            format!(
                "inset 0 1px 1px alpha(#fff, .85), inset 0 2px 4px alpha(#aef6ff, .24), inset 0 -2px 4px alpha({}, .44), 0 4px 16px alpha(#021029, .36)",
                palette.primary
            )
        };
        (b, s)
    };

    let bg_img = chrome_background(palette, compact);
    let mut out = format!(
        r#"
{surfaces} {{
    background-color: transparent;
    background-image: {bg_img};
    border: 1px solid {border};
    border-radius: 26px;
    box-shadow: {shadow};
    color: {fg};
}}
"#,
        fg = palette.fg,
    );

    if !cards.is_empty() {
        let _ = write!(
            out,
            r#"
{cards} {{
    background-color: alpha({surface}, {a});
    background-image: linear-gradient(175deg, alpha(#fff, .12), transparent 55%);
    border: 1px solid alpha({primary}, .16);
    border-radius: 18px;
    box-shadow: inset 0 1px 0 alpha(#fff, .3);
}}
"#,
            surface = palette.surface,
            a = palette.surface_opacity * 0.72,
            primary = palette.primary,
        );
    }

    if !buttons.is_empty() {
        let btn_bg = chrome_background(&palette.with_surface_opacity(1.0), true);
        let _ = write!(
            out,
            r#"
{buttons} {{
    background-color: {surface};
    background-image: {btn_bg};
    color: {fg}; border: 1px solid alpha({primary}, .32);
    border-radius: 999px;
    box-shadow: inset 0 1px 0 alpha(#fff, .7), inset 0 -1px 1px alpha(#137ab2, .22);
    transition: background-color 160ms ease, border-color 160ms ease, box-shadow 160ms ease;
}}
"#,
            surface = palette.surface,
            fg = palette.fg,
            primary = palette.primary,
        );
        let hover = join_pseudo(buttons, ":hover");
        let focus = join_pseudo(buttons, ":focus-visible");
        let _ = write!(
            out,
            r#"
{hover} {{ border-color: {primary}; box-shadow: inset 0 1px 0 #fff, 0 0 0 2px alpha({primary}, .12); }}
{focus} {{ outline: 2px solid {primary}; outline-offset: 2px; }}
"#,
            primary = palette.primary,
        );
    }
    out
}

pub fn workspace_button_padding(prefs: &ShellPreferences, vertical: bool) -> i32 {
    if vertical {
        3
    } else {
        (((f64::from(prefs.pill_padding_h) / 2.0).round() as i32) - 1).max(3)
    }
}

pub(crate) fn bar_corner_radius(palette: &Palette, prefs: &ShellPreferences) -> i32 {
    if prefs.corners == "square" {
        0
    } else if palette.is_dot()
        || (prefs.style == "sea_glass" && !palette.is_y2k_material() && !palette.is_cloud())
    {
        999
    } else {
        (16 + prefs.pill_padding * 2).max(24)
    }
}

fn workspace_button_radius(prefs: &ShellPreferences) -> i32 {
    if prefs.corners == "square" {
        0
    } else {
        (10 + prefs.pill_padding).max(16)
    }
}

fn workspace_pill_base(palette: &Palette, radius: i32) -> String {
    format!(
        "background: linear-gradient(125deg, {primary}, {blue}); border-radius: {radius}px;",
        primary = palette.primary,
        blue = palette.blue,
    )
}

fn workspace_pill_chrome(palette: &Palette) -> String {
    format!(
        "background-image: linear-gradient(180deg, alpha(#fff, .36), alpha(#fff, 0) 48%, alpha({blue}, .22) 49%), linear-gradient(115deg, {primary}, {blue});",
        blue = palette.blue,
        primary = palette.primary,
    )
}

fn y2k_workspace_ink_shadow(palette: &Palette) -> &'static str {
    if palette.is_light() {
        "0 1px 1.5px alpha(#061d36, .20)"
    } else {
        "0 1px 2px alpha(#000000, .60)"
    }
}

fn minimal_ink_shadow(bg: &str) -> String {
    format!("0 1px 2px {bg}, 0 0 4px {bg}")
}

fn y2k_workspace_pill_css(palette: &Palette, surface_selector: &str, ink_selector: &str) -> String {
    let light = palette.is_light();
    if palette.is_y2k_air() {
        if light {
            format!(
                r#"
{surface_selector} {{
    background-image: linear-gradient(135deg, #c3eafb, #9dcfee);
    box-shadow: inset 0 1px 1px alpha(#fff, .80), inset 0 -1px 1px alpha({primary}, .28);
    color: #000000;
}}
{ink_selector} {{ color: #000000; text-shadow: none; font-weight: 600; }}
"#,
                primary = palette.primary,
            )
        } else {
            format!(
                r#"
{surface_selector} {{
    background-image: linear-gradient(135deg, #183e66, #0c2035);
    box-shadow: inset 0 1px 1px alpha(#ffffff, .45), inset 0 -1px 1px alpha({primary}, .25);
    border: 1px solid alpha({primary}, .28);
    color: #ffffff;
}}
{ink_selector} {{ color: #ffffff; text-shadow: 0 1px 2px alpha(#000000, .60); font-weight: 600; }}
"#,
                primary = palette.primary,
            )
        }
    } else if palette.is_y2k_light() {
        if light {
            format!(
                r#"
{surface_selector} {{
    background-image: linear-gradient(180deg, alpha(#fff, .65), alpha(#fff, .22) 50%, alpha({primary}, .35) 100%), linear-gradient(125deg, alpha({primary}, .75), alpha({blue}, .65));
    box-shadow: inset 0 1px 1px alpha(#fff, .90), inset 0 -1px 1px alpha({primary}, .35);
    color: #06192f;
}}
{ink_selector} {{ color: #06192f; font-weight: 600; text-shadow: 0 1px 1.5px alpha(#041b38, .22); }}
"#,
                primary = palette.primary,
                blue = palette.blue,
            )
        } else {
            format!(
                r#"
{surface_selector} {{
    background-image: linear-gradient(180deg, alpha(#ffffff, .32) 0%, alpha(#ffffff, .06) 48%, alpha(#041326, .35) 50%, alpha(#10365c, .25) 100%), linear-gradient(135deg, #183e66, #0c2035);
    box-shadow: inset 0 1px 1px alpha(#ffffff, .55), inset 0 -1px 1px alpha({primary}, .25);
    border: 1px solid alpha({primary}, .28);
    color: #ffffff;
}}
{ink_selector} {{ color: #ffffff; text-shadow: 0 1px 2px alpha(#000000, .60); font-weight: 600; }}
"#,
                primary = palette.primary,
            )
        }
    } else {
        format!(
            r#"
{surface_selector} {{ background-image: linear-gradient(180deg, alpha(#fff, .82), alpha(#dcffff, .34) 47%, alpha(#07527d, .24) 49%, alpha(#b8faff, .42) 100%), linear-gradient(125deg, #a8f8ff, #42b5e6); box-shadow: inset 0 1px 1px alpha(#fff, .92), inset 0 -1px 2px alpha(#044268, .38); border-radius: 999px; }}
{ink_selector} {{ color: #133e50; }}
"#,
        )
    }
}

fn dot_matte_alpha(raw_opacity: f64, compact: bool) -> f64 {
    let clamped = raw_opacity.clamp(0.30, 1.0);
    if clamped >= 0.99 {
        return if compact { 0.98 } else { 0.97 };
    }
    let floor = if compact { 0.72 } else { 0.76 };
    (floor + (clamped - 0.30) * ((0.98 - floor) / 0.70)).min(0.98)
}

fn dot_workspace_pill_css(
    palette: &Palette,
    surface_selector: &str,
    ink_selector: &str,
) -> String {
    let light = palette.is_light();
    let (pill_bg, pill_fg) = if palette.is_dot_mono() {
        (
            palette.fg.as_str(),
            if light { "#ffffff" } else { "#0a0a0c" },
        )
    } else {
        (
            palette.primary.as_str(),
            if light { "#ffffff" } else { "#0b0c10" },
        )
    };
    format!(
        r#"
{surface_selector} {{
    background-color: {pill_bg};
    background-image: none;
    border: none;
    border-radius: 999px;
    box-shadow: none;
    color: {pill_fg};
}}
{ink_selector} {{
    color: {pill_fg};
    text-shadow: none;
    font-weight: 700;
}}
"#
    )
}

/// Dedicated matte tactile shell CSS for `dot_mono` and `dot_spectrum`.
pub fn dot_shell_css(
    palette: &Palette,
    bar_palette: &Palette,
    prefs: &ShellPreferences,
) -> String {
    let light = palette.is_light();
    let mono = palette.is_dot_mono();
    let bar_alpha = dot_matte_alpha(bar_palette.surface_opacity, true);
    let card_alpha = dot_matte_alpha(palette.surface_opacity, false);
    let hairline = if light {
        "alpha(#111216, .12)"
    } else {
        "alpha(#ffffff, .10)"
    };
    let hover_bg = if light {
        "alpha(#111216, .08)"
    } else {
        "alpha(#ffffff, .10)"
    };
    let bar_radius = bar_corner_radius(palette, prefs);
    let (active_bg, active_fg) = if mono {
        (
            palette.fg.as_str(),
            if light { "#ffffff" } else { "#0a0a0c" },
        )
    } else {
        (
            palette.primary.as_str(),
            if light { "#ffffff" } else { "#0b0c10" },
        )
    };

    let highlight_css = dot_workspace_pill_css(
        palette,
        ".glass-shell.bar-surface .workspace-highlight",
        ".glass-shell.bar-surface .bar-row button.workspace.active label",
    );

    let mut result = format!(
        r#"{highlight_css}
.glass-shell.bar-surface .bar-row {{
    background-color: alpha({surface}, {bar_alpha:.3});
    background-image: none;
    border: 1px solid {hairline};
    border-radius: {bar_radius}px;
    box-shadow: none;
}}
.glass-shell.no-contour.bar-surface .bar-row {{
    border-color: transparent;
}}
.glass-shell.bar-surface .bar-row label {{
    color: {fg};
    text-shadow: none;
}}
.glass-shell.bar-surface .bar-row button {{
    color: {fg};
    border-radius: 999px;
    -gtk-icon-shadow: none;
}}
.glass-shell.bar-surface .bar-row image {{
    -gtk-icon-shadow: none;
}}
.glass-shell.bar-surface .bar-row button:hover {{
    background-color: {hover_bg};
}}
.glass-shell.bar-surface .bar-row button.popup-open {{
    background-color: {active_bg};
    color: {active_fg};
    box-shadow: none;
}}
.glass-shell.bar-surface .bar-row button.popup-open label,
.glass-shell.bar-surface .bar-row button.popup-open image {{
    color: {active_fg};
}}
.glass-shell.bar-surface .bar-row button.workspace {{
    color: {fg_muted};
    border-radius: 999px;
}}
.glass-shell.bar-surface .bar-row button.workspace.urgent {{
    background-color: alpha({red}, .18);
}}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{
    color: {red};
    font-weight: 700;
}}
.glass-shell.bar-surface .bar-row button:focus-visible {{
    outline: 2px solid {primary};
    outline-offset: 1px;
}}
.glass-shell.bar-surface .tray-box {{
    background: transparent;
    border: none;
    box-shadow: none;
    padding: 0;
}}
.glass-shell.bar-surface button.tray-item-btn {{
    padding: 2px;
    border-radius: 999px;
    background: transparent;
    border: none;
    box-shadow: none;
}}
.glass-shell.bar-surface button.tray-item-btn:hover {{
    background-color: alpha({fg}, .12);
}}
.glass-shell.bar-surface button.tray-item-btn.tray-attention {{
    box-shadow: inset 0 -2px 0 {primary};
}}
popover.tray-menu-popover contents {{
    background-color: alpha({surface}, {card_alpha:.3});
    color: {fg};
    border: 1px solid {hairline};
    border-radius: 12px;
    padding: 4px;
}}
.tray-menu-box {{
    min-width: 168px;
}}
button.tray-menu-item {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    border-radius: 8px;
    padding: 6px 10px;
    color: {fg};
    font-size: 13px;
}}
button.tray-menu-item:hover {{
    background-color: alpha({fg}, .10);
}}
button.tray-menu-item:disabled {{
    opacity: 0.45;
}}
separator.tray-menu-sep {{
    background-color: {hairline};
    min-height: 1px;
    margin: 3px 6px;
}}
.glass-shell .notification-card {{
    background-color: alpha({surface}, {card_alpha:.3});
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 16px;
    box-shadow: none;
}}
.glass-shell .notification-title {{
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-weight: 900;
    letter-spacing: 0.4px;
}}
.glass-shell .notification-card button {{
    border-radius: 999px;
    background-color: {elevated};
    background-image: none;
    border: 1px solid {hairline};
    box-shadow: none;
}}
.glass-shell .notification-card button:hover {{
    background-color: {active_bg};
    color: {active_fg};
}}
.glass-shell .notification-card button:hover label {{
    color: {active_fg};
}}
.glass-shell progressbar.notification-progress,
.glass-shell progressbar.notification-progress trough,
.glass-shell progressbar.notification-progress progress {{
    border: none;
    outline: none;
    box-shadow: none;
    background-image: none;
    min-height: 4px;
    border-radius: 4px;
}}
.glass-shell progressbar.notification-progress trough {{
    background-color: alpha({fg}, .12);
}}
.glass-shell progressbar.notification-progress progress {{
    background-color: {primary};
}}
.glass-shell .notification-progress-pct {{
    font-family: monospace;
    font-size: 11px;
    font-weight: 600;
    color: {fg_muted};
    font-variant-numeric: tabular-nums;
}}
.glass-shell entry, .glass-shell passwordentry {{
    background-color: {elevated};
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 999px;
    color: {fg};
    box-shadow: none;
}}
.glass-shell scale trough, .glass-shell scale > trough {{
    min-height: 8px;
    padding: 0;
    border-radius: 999px;
    background-color: {elevated};
    background-image: none;
    border: none;
    box-shadow: none;
}}
.glass-shell scale highlight, .glass-shell scale > trough > highlight {{
    min-height: 8px;
    min-width: 0;
    margin: 0;
    border-radius: 999px;
    background-color: {active_bg};
    background-image: none;
    border: none;
    box-shadow: none;
}}
.glass-shell switch {{
    border-radius: 999px;
    background-color: {elevated};
    border: 1px solid {hairline};
}}
.glass-shell switch:checked {{
    background-color: {active_bg};
    border-color: {active_bg};
}}
.glass-shell calendar {{
    background-color: alpha({surface}, {card_alpha:.3});
    background-image: none;
    border: 1px solid {hairline};
    border-radius: 14px;
    color: {fg};
}}
.glass-shell calendar label.day-number:selected {{
    background-color: {active_bg};
    color: {active_fg};
    border-radius: 999px;
}}
.glass-shell .cpu-gauge-pod,
.glass-shell .cpu-section-card {{
    background-color: alpha({elevated}, .65);
    border: 1px solid {hairline};
    border-radius: 16px;
}}
"#,
        surface = palette.surface,
        elevated = palette.elevated,
        fg = palette.fg,
        fg_muted = palette.fg_muted,
        primary = palette.primary,
        red = palette.red,
    );

    if mono {
        let _ = write!(
            result,
            r#"
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row button:not(.workspace),
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{
    color: {fg};
}}
.glass-shell.bar-surface .bar-row .attention-dot {{
    color: {red};
}}
"#,
            fg = palette.fg,
            red = palette.red,
        );
    } else {
        // Dot Spectrum: multi-pastel semantic telemetry signals on the bar.
        let _ = write!(
            result,
            r#"
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row button:not(.workspace),
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{
    color: {fg};
}}
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label {{
    color: {green};
}}
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label {{
    color: {blue};
}}
.glass-shell.bar-surface .bar-row .attention-dot {{
    color: {red};
}}
"#,
            fg = palette.fg,
            green = palette.green,
            blue = palette.blue,
            red = palette.red,
        );
    }

    if prefs.font == "theme" {
        result.push_str(
            r#".glass-shell.bar-surface .bar-row.bar-title label,
.glass-shell.bar-surface .bar-row button.workspace label,
.glass-shell.bar-surface .bar-row .cpu-readout label,
.glass-shell.bar-surface .bar-row .battery-readout label,
.glass-shell.bar-surface .bar-row .clock-label,
.glass-shell.bar-surface .bar-row .clock-label label {
    font-family: "Doto", sans-serif;
    font-size: 20px;
    font-style: normal;
    font-weight: 900;
    font-variant-numeric: tabular-nums;
    letter-spacing: 0.4px;
    line-height: 1.0;
    padding: 0;
}
"#,
        );
    }

    result
}

/// Paint a standalone copy of the active workspace highlight with its label ink.
/// The bar emits the same declarations at the corresponding cascade stages.
fn sea_glass_workspace_pill_css(
    palette: &Palette,
    surface_selector: &str,
    ink_selector: &str,
) -> String {
    let light = palette.is_light();
    let (grad, shadow, border) = if light {
        (
            "linear-gradient(135deg, #176f63, #245b9e)",
            "inset 0 1px 0 alpha(#ffffff, .42)",
            "1px solid alpha(#ffffff, .34)",
        )
    } else {
        (
            "linear-gradient(135deg, #217e6b, #236482)",
            "inset 0 1px 0 alpha(#ffffff, .34)",
            "1px solid alpha(#c8f0e2, .26)",
        )
    };
    format!(
        r#"
{surface_selector} {{
    background-color: transparent;
    background-image: {grad};
    border: {border};
    box-shadow: {shadow};
    color: #ffffff;
}}
{ink_selector} {{
    color: #ffffff;
    text-shadow: none;
    font-weight: 600;
}}
"#
    )
}

fn cloud_workspace_pill_css(
    palette: &Palette,
    surface_selector: &str,
    ink_selector: &str,
) -> String {
    if palette.is_light() {
        format!(
            r#"
{surface_selector} {{
    background-image: linear-gradient(130deg, #2b62eb, #1b49c4);
    border: none;
    box-shadow: none;
    color: #ffffff;
}}
{ink_selector} {{ color: #ffffff; text-shadow: none; font-weight: 600; }}
"#
        )
    } else {
        format!(
            r#"
{surface_selector} {{
    background-image: linear-gradient(135deg, #3c69c9, #25438a);
    box-shadow: inset 0 1px 1px alpha(#cfe0ff, .38), inset 0 -1px 1px alpha(#102a55, .46);
    border: 1px solid alpha(#9cc0ff, .45);
    color: #ffffff;
}}
{ink_selector} {{ color: #ffffff; text-shadow: 0 1px 2px alpha(#040816, .46); font-weight: 600; }}
"#
        )
    }
}

/// Cloud bar refinements: diffused cloud glass,
/// readable ultramarine/moonlit ink along every bar edge, and soft cards.
fn cloud_shell_css(
    palette: &Palette,
    bar_palette: &Palette,
    prefs: &ShellPreferences,
) -> String {
    let light = palette.is_light();
    let ink = if light { "#0d1f47" } else { "#f3f7ff" };
    let ink_shadow = if light {
        "none"
    } else {
        "0 1px 1px alpha(#040816, .32)"
    };
    let radius = bar_corner_radius(palette, prefs);
    let button_radius = workspace_button_radius(prefs);
    let highlight = cloud_workspace_pill_css(
        palette,
        ".glass-shell.bar-surface .workspace-highlight",
        ".glass-shell.bar-surface .bar-row button.workspace.active label",
    );
    // Fit the glow inside the bar's existing 4px top, 6px side, and 12px
    // bottom margins so the layer and scrolling rails can paint the whole fade.
    let (rim, inset_shadow, outer_shadow) = if light {
        (
            "#ffffff",
            "inset 0 0 0 1px alpha(#ffffff, .48), inset 0 2px 4px alpha(#ffffff, .80)",
            ", 0 0 3px alpha(#f1f7ff, .58), 0 2px 6px alpha(#8eb7ff, .38), 0 4px 6px alpha(#173783, .20)",
        )
    } else {
        (
            "#9cc0ff",
            "inset 0 0 0 1px alpha(#a8c6ff, .20), inset 0 2px 4px alpha(#d4e4ff, .26)",
            ", 0 0 3px alpha(#9abdff, .38), 0 2px 6px alpha(#6896fc, .28), 0 4px 6px alpha(#040816, .36)",
        )
    };
    let bar_border = if prefs.contour {
        let strength = f64::from(prefs.outline_strength) / 100.0;
        let opacity = if light {
            0.42 + 0.58 * strength
        } else {
            0.12 + 0.38 * strength
        };
        rgba_css(rim, opacity)
    } else {
        "transparent".to_owned()
    };
    let bar_shadow = if prefs.shadow {
        format!("{inset_shadow}{outer_shadow}")
    } else {
        inset_shadow.to_owned()
    };
    // Keep fixed palette ink legible even over an opposing wallpaper edge.
    let bar_opacity = bar_palette.surface_opacity;
    let bar_fill = rgba_css(&bar_palette.surface, 0.80 + 0.20 * bar_opacity);
    let horizontal_bar = cloud_chrome_background(bar_palette, true);
    let bloom = rgba_css(
        if light { "#ffffff" } else { "#cfe0ff" },
        if light {
            0.38 * bar_opacity
        } else {
            0.10 * bar_opacity
        },
    );
    let vertical_bar = format!("linear-gradient(90deg, transparent, {bloom} 50%, transparent)");
    let notification_bg = if light {
        "linear-gradient(160deg, alpha(#ffffff, .58), alpha(#e7f0ff, .40))"
    } else {
        "linear-gradient(160deg, alpha(#1d2c4f, .58), alpha(#0b1224, .52))"
    };
    let mut out = format!(
        r#"{highlight}
.glass-shell.bar-surface .bar-row {{
    background-color: {bar_fill};
    background-image: {horizontal_bar};
    border-radius: {radius}px;
    border: {outline_width}px solid {bar_border};
    box-shadow: {bar_shadow};
}}
.glass-shell.bar-surface.bar-vertical .bar-row {{
    background-image: {vertical_bar};
}}
.glass-shell.bar-surface button.workspace {{ border-radius: {button_radius}px; transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell.bar-surface .bar-row button:hover {{ background-color: alpha({primary}, {hover}); }}
.glass-shell.bar-surface .bar-row label {{ color: {ink}; text-shadow: {ink_shadow}; }}
.glass-shell.bar-surface .bar-row button {{ color: {ink}; -gtk-icon-shadow: {ink_shadow}; }}
.glass-shell.bar-surface .bar-row image {{ color: {ink}; -gtk-icon-shadow: {ink_shadow}; }}
.glass-shell.bar-surface .bar-row drawingarea,
.glass-shell.bar-surface .bar-row .battery-readout,
.glass-shell.bar-surface .bar-row .battery-readout drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row button:not(.workspace),
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{ color: {ink}; }}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{ color: {primary}; }}
.glass-shell.bar-surface .bar-row button:focus-visible {{ outline: 2px solid {primary}; outline-offset: 1px; }}
.glass-shell:not(.popup-surface) .notification-card {{
    border-radius: 20px;
    background-color: alpha({surface}, {notification_alpha});
    background-image: {notification_bg};
    border: 1px solid alpha({primary}, {notification_border});
    box-shadow: inset 0 1px 0 alpha(#ffffff, {notification_lip}), 0 10px 30px alpha(#040816, {notification_shadow});
}}
.glass-shell .notification-card button {{
    background-color: alpha({surface}, .72);
    background-image: {compact_bg};
    border: 1px solid alpha({primary}, .24);
    border-radius: 12px;
    color: {fg};
}}
.glass-shell entry {{ border: 1px solid alpha({primary}, .24); background-color: alpha({bg}, {entry_alpha}); border-radius: 12px; box-shadow: inset 0 1px 2px alpha(#040816, .12); }}
"#,
        outline_width = prefs.outline_width,
        primary = palette.primary,
        surface = palette.surface,
        bg = palette.bg,
        fg = palette.fg,
        hover = if light { ".09" } else { ".13" },
        notification_alpha = if light { ".82" } else { ".70" },
        notification_border = if light { ".16" } else { ".24" },
        notification_lip = if light { ".66" } else { ".16" },
        notification_shadow = if light { ".10" } else { ".34" },
        compact_bg = cloud_chrome_background(&palette.with_surface_opacity(1.0), true),
        entry_alpha = if light { ".52" } else { ".46" },
    );
    if prefs.font == "theme" {
        out.push_str(
            r#".glass-shell.bar-surface .bar-row.bar-title label { font-family: "Plus Jakarta Sans"; font-size: 10pt; font-style: normal; font-weight: 600; letter-spacing: 0.15px; }
.glass-shell.bar-surface .bar-row .cpu-readout label,
.glass-shell.bar-surface .bar-row .battery-readout label,
.glass-shell.bar-surface .bar-row .clock-label,
.glass-shell.bar-surface .bar-row .clock-label label { font-family: "Plus Jakarta Sans", sans-serif; font-size: 10.5pt; font-style: normal; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.3; padding: 2px 0; letter-spacing: 0.15px; }
"#,
        );
    }
    if prefs.style == "minimal" {
        out.push_str("window.glass-shell.shell-minimal.bar-surface .bar-row { background-image: none; background-color: transparent; border-color: transparent; box-shadow: none; }\n");
    }
    out
}

/// V2/Light/Air shell refinements (`y2k_style.shell_css`).
pub fn y2k_shell_css(palette: &Palette, prefs: &ShellPreferences) -> String {
    let is_air = palette.is_y2k_air();
    let is_light_mat = palette.is_y2k_light();
    let light = palette.is_light();

    let highlight_css = y2k_workspace_pill_css(
        palette,
        ".glass-shell.bar-surface .workspace-highlight",
        ".glass-shell.bar-surface .bar-row button.workspace.active label",
    );
    let mut result = if is_air {
        let ink = if light { "#000000" } else { "#ffffff" };
        format!(
            r#"{highlight_css}
.glass-shell.bar-surface button.workspace {{ transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell.bar-surface .bar-row button:hover {{ background-color: alpha(#ffffff, .12); }}
.glass-shell .notification-card {{ border-radius: 18px; }}
.glass-shell entry {{ border: 1px solid alpha({primary}, .26); background-color: alpha({bg}, .35); box-shadow: inset 0 1px 2px alpha(#03295c, .12); }}
.glass-shell.bar-surface .bar-row label {{ color: {ink}; text-shadow: none; }}
.glass-shell.bar-surface .bar-row button {{ color: {ink}; -gtk-icon-shadow: none; }}
.glass-shell.bar-surface .bar-row image {{ color: {ink}; -gtk-icon-shadow: none; }}
.glass-shell.bar-surface .bar-row drawingarea,
.glass-shell.bar-surface .bar-row .battery-readout,
.glass-shell.bar-surface .bar-row .battery-readout drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row button:not(.workspace),
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row drawingarea,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{ color: {ink}; }}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{ color: {urgent}; }}
.glass-shell.bar-surface .bar-row button:focus-visible {{ outline: 2px solid {primary}; outline-offset: 1px; }}
"#,
            primary = palette.primary,
            bg = palette.bg,
            urgent = if light { ink } else { palette.primary.as_str() },
        )
    } else if is_light_mat {
        format!(
            r#"{highlight_css}
.glass-shell.bar-surface button.workspace {{ transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell.bar-surface .bar-row button:hover {{ background-color: alpha(#ffffff, .12); }}
.glass-shell .notification-card {{ border-radius: 18px; }}
.glass-shell entry {{ border: 1px solid alpha({primary}, .26); background-color: alpha({bg}, .35); box-shadow: inset 0 1px 2px alpha(#03295c, .12); }}
"#,
            primary = palette.primary,
            bg = palette.bg,
        )
    } else {
        format!(
            r#"{highlight_css}.glass-shell.bar-surface button.workspace {{ transition: background-color 160ms ease, box-shadow 160ms ease; }}
.glass-shell .notification-card {{ border-radius: 18px; }}
.glass-shell entry {{ border: 1px solid alpha({primary}, .26); background-color: alpha({bg}, .6); box-shadow: inset 0 1px 2px alpha(#03295c, .12); }}
"#,
            primary = palette.primary,
            bg = palette.bg,
        )
    };

    if !is_air && prefs.style != "minimal" {
        let shadow = y2k_workspace_ink_shadow(palette);
        let (ink, focus) = if is_light_mat {
            (
                if light { "#0f2742" } else { "#f4faff" },
                if light {
                    palette.primary.as_str()
                } else {
                    "#62d6f5"
                },
            )
        } else {
            (
                if light { "#10394e" } else { "#dbfff5" },
                if light {
                    palette.primary.as_str()
                } else {
                    "#c5fff3"
                },
            )
        };
        let _ = write!(
            result,
            r#"
.glass-shell.bar-surface .bar-row label {{ color: {ink}; text-shadow: {shadow}; }}
.glass-shell.bar-surface:not(.native-glass-live) .bar-row drawingarea {{ color: {focus}; }}
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .cpu-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .battery-readout label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label,
.glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row .clock-label label {{ color: {focus}; }}
.glass-shell.bar-surface .bar-row button.workspace.urgent label {{ color: {focus}; }}
.glass-shell.bar-surface .bar-row button:focus-visible {{ outline: 2px solid {focus}; outline-offset: 1px; }}
.glass-shell.bar-surface .bar-row button {{ -gtk-icon-shadow: {shadow}; }}
.glass-shell.bar-surface .bar-row image {{ -gtk-icon-shadow: {shadow}; }}
"#
        );
    }

    if prefs.font == "theme" {
        if is_air || is_light_mat {
            result.push_str(
                r#".glass-shell.bar-surface .bar-row.bar-title label { font-family: "Adwaita Sans"; font-size: 10pt; font-style: normal; font-weight: 600; letter-spacing: 0.2px; }.glass-shell.bar-surface .bar-row .cpu-readout label, .glass-shell.bar-surface .bar-row .battery-readout label, .glass-shell.bar-surface .bar-row .clock-label, .glass-shell.bar-surface .bar-row .clock-label label { font-family: "Adwaita Sans", sans-serif; font-size: 10.5pt; font-style: normal; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.3; padding: 2px 0; letter-spacing: 0.2px; }"#,
            );
        } else {
            result.push_str(
                r#".glass-shell.bar-surface .bar-row.bar-title label { font-family: "Audiowide"; font-size: 10pt; font-style: italic; font-weight: 400; letter-spacing: 0.4px; }.glass-shell.bar-surface .bar-row .clock-label, .glass-shell.bar-surface .bar-row .clock-label label { font-family: "Audiowide"; font-size: 10.5pt; font-style: italic; font-weight: 400; letter-spacing: 0.5px; line-height: 1.3; padding: 2px 0; }.glass-shell.bar-surface .bar-row .cpu-readout label, .glass-shell.bar-surface .bar-row .battery-readout label { font-family: "Exo 2", sans-serif; font-size: 11pt; font-style: normal; font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1.3; padding: 2px 0; }"#,
            );
        }
    }

    result
}

/// Complete dynamic shell CSS (`shell_style.css`) with exact selector and concatenation order.
pub fn shell_css(
    palette: &Palette,
    prefs: &ShellPreferences,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> String {
    let font = bar_font(palette, prefs, themes_dir, state_themes_dir);
    let font_props = css_font_props(&font);
    let pad_v = prefs.pill_padding;
    let pad_h = prefs.pill_padding_h;
    let min_height = 26 + pad_v * 2;
    let btn_height = (18 + pad_v).max(24);
    let btn_width = (16 + pad_v).max(20);
    let btn_pad_h = (((f64::from(pad_h) / 2.0).round() as i32) - 1).max(5);
    let ws_pad_h = workspace_button_padding(prefs, false);
    let ws_pad_v = workspace_button_padding(prefs, true);
    let radius = bar_corner_radius(palette, prefs);
    let button_radius = workspace_button_radius(prefs);
    let popup_radius = if prefs.corners == "square" {
        0
    } else {
        (14 + pad_v).clamp(16, 24)
    };

    let catppuccin_shadow = match (palette.is_light(), palette.theme.as_str()) {
        (true, "catppuccin_mocha" | "catppuccin_macchiato" | "catppuccin_frappe") =>
            "0 2.55px 5.1px alpha(#4c4f69, .15)",
        (false, "catppuccin_mocha") => "5.1px 6.8px 0 alpha(#000000, .75)",
        (false, "catppuccin_macchiato") => "5.1px 6.8px 0 alpha(#181926, .75)",
        (false, "catppuccin_frappe") => "5.1px 6.8px 0 alpha(#232634, .75)",
        _ => "",
    };
    let bar_shadow_css = if prefs.shadow && !catppuccin_shadow.is_empty() {
        format!(".glass-shell.shell-solid.bar-surface .bar-row {{ box-shadow: {catppuccin_shadow}; }}")
    } else {
        String::new()
    };

    let mut shadow = if prefs.shadow {
        "0 3px 6px alpha(#000, .32)".to_owned()
    } else {
        "none".to_owned()
    };
    if prefs.style == "glass" {
        let specular = format!(
            "inset 0 1px 0 alpha(#fff, .24), inset 0 -1px 0 alpha({}, .08)",
            palette.fg
        );
        shadow = if shadow == "none" {
            specular
        } else {
            format!("{shadow}, {specular}")
        };
    }

    let surf_opacity = surface_opacity(prefs, SurfaceKind::Shell);
    let bar_op = surface_opacity(prefs, SurfaceKind::Bar);
    let blur_size = prefs.blur_size.clamp(0, 20) as u8;
    let bar_palette = palette.with_surface_opacity(bar_op).with_blur_size(blur_size);
    let p = palette
        .with_surface_opacity(surf_opacity)
        .with_blur_size(blur_size);

    let contour = if prefs.contour {
        format!(
            "{}px solid alpha({}, {})",
            prefs.outline_width,
            p.primary,
            f64::from(prefs.outline_strength) / 100.0
        )
    } else {
        format!("{}px solid transparent", prefs.outline_width)
    };
    let direct_ms = TRANSITION_DIRECT_MS;
    let minimal_shadow = minimal_ink_shadow(&p.bg);

    let mut result = format!(
        r#"
        window.glass-shell:not(.native-glass-live):not(.native-glass-pending):not(.bar-surface):not(.popup-surface) {{ background: alpha({bg}, {surf_opacity}); color: {fg}; }}
        window.glass-shell.bar-surface, window.glass-shell.popup-surface {{ color: {fg}; }}
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) label,
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) button {{ color: {fg}; text-shadow: none; }}
        .glass-shell .bar-row {{ padding: {pad_v}px {pad_h}px; min-height: {min_height}px; border-radius: {radius}px; }}
        .glass-shell .bar-row.bar-title:not(.companion-enabled) {{ padding-left: 0; padding-right: 0; }}
        .glass-shell .bar-row button {{ min-height: {btn_height}px; min-width: {btn_width}px; padding: 3px {btn_pad_h}px; }}
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) .bar-row button:not(.workspace),
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) .bar-row drawingarea,
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) .bar-row .cpu-readout label,
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) .bar-row .battery-readout label,
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) .bar-row .clock-label,
        .glass-shell:not(.native-glass-live):not(.native-glass-pending) .bar-row .clock-label label {{ color: {primary}; }}
        window.bar-drag-preview {{ background: transparent; border: none; box-shadow: none; }}
        .glass-shell.bar-surface.bar-vertical .bar-row {{
            padding: {pad_h}px {pad_v}px;
            min-height: 0;
            min-width: 0;
        }}
        .glass-shell.bar-surface.bar-vertical .bar-row.bar-title:not(.companion-enabled) {{
            padding: {pad_h}px {pad_v}px;
        }}
        .glass-shell.bar-surface.bar-vertical .bar-row button {{
            min-width: {btn_height}px;
            min-height: {btn_height}px;
            padding: 3px;
        }}
        .glass-shell.bar-vertical .clock-label {{ font-variant-numeric: tabular-nums; }}
        .glass-shell .bar-row button.workspace {{ color: {fg_muted}; border-radius: {button_radius}px; }}
        .glass-shell .bar-row button.workspace.active {{ background: transparent; color: {bg}; }}
        .glass-shell .bar-row button.workspace.active label {{ color: {bg}; }}
        .glass-shell .bar-row button:hover {{ background: alpha({primary}, .16); }}
        .glass-shell .bar-row button.popup-open {{ background: alpha({primary}, .22); box-shadow: inset 0 0 0 1px alpha({primary}, .38); }}
        .glass-shell .bar-row .awake {{ background: alpha({primary}, .18); }}
        window.glass-shell.shell-solid.bar-surface {{ background: transparent; border: none; box-shadow: none; border-radius: 0; }}
        .glass-shell.shell-solid .bar-row {{ background: {surface}; box-shadow: none; border: 1px solid alpha({primary}, .35); }}
        window.glass-shell.shell-glass.bar-surface:not(.native-glass-live):not(.native-glass-pending) {{ background: transparent; border: none; box-shadow: none; border-radius: 0; }}
        .glass-shell.shell-glass .bar-row {{
            background: linear-gradient(165deg, alpha({surface}, {bar_op}), alpha({bg}, {bar_op}));
            border: 1px solid alpha({fg}, .26);
            box-shadow: inset 0 1px 0 alpha(#fff, .24), inset 0 -1px 0 alpha({fg}, .08);
        }}
        .glass-shell.shell-glass.native-glass-live .bar-row,
        .glass-shell.shell-glass.native-glass-pending .bar-row {{ background: alpha({bg}, .16); }}
        window.glass-shell.shell-minimal.bar-surface {{ background: transparent; border-radius: 0; }}
        .glass-shell.shell-minimal.bar-surface .bar-row {{ background: transparent; }}
        .glass-shell.shell-minimal.bar-surface label {{ text-shadow: {minimal_shadow}; }}
        .glass-shell.shell-minimal.bar-surface button {{ -gtk-icon-shadow: {minimal_shadow}; }}
        .glass-shell.no-contour .bar-row {{ border-color: transparent; }}
        .glass-shell.bar-surface .bar-row {{ border-radius: {radius}px; border: {contour}; box-shadow: {shadow}; }}
        {bar_shadow_css}
        .glass-shell.bar-surface button {{ border-radius: {button_radius}px; }}
        .glass-shell.bar-surface .bar-row label, .glass-shell.bar-surface .bar-row button {{
            {font_props}
        }}
        .glass-shell.bar-surface .bar-row .cpu-readout label,
        .glass-shell.bar-surface .bar-row .battery-readout label,
        .glass-shell.bar-surface .bar-row .clock-label,
        .glass-shell.bar-surface .bar-row .clock-label label {{
            font-variant-numeric: tabular-nums;
            line-height: 1.3;
            padding: 2px 0;
        }}
        .glass-shell .notification-card {{ padding: 16px 18px; }}
        .glass-shell .notification-card button {{ border-radius: 12px; background: alpha({surface}, .9); min-height: 30px; }}
        .glass-shell .notification-card button, .glass-shell .notification-card button label {{ color: {fg}; text-shadow: none; }}
        .glass-shell .notification-card button:hover {{ background: {elevated}; }}
        .glass-shell entry, .glass-shell passwordentry {{ background: {surface}; color: {fg}; border-radius: 10px; }}
        .glass-shell scale value {{ color: {fg}; }}
        .glass-shell scale trough, .glass-shell scale > trough {{
            min-height: 6px;
            padding: 0;
            border-radius: 999px;
            background-color: alpha({fg}, .18);
            background-image: none;
            border: none;
            box-shadow: none;
        }}
        .glass-shell switch {{ transition: background-color 180ms ease, box-shadow 180ms ease; }}
        .glass-shell switch > slider, .glass-shell switch slider {{ transition: all 180ms cubic-bezier(0.25, 0.46, 0.45, 0.94); }}
        .glass-shell scale highlight, .glass-shell scale > trough > highlight {{
            min-height: 6px;
            min-width: 0;
            margin: 0;
            border-radius: 999px;
            background-color: {primary};
            background-image: none;
            border: none;
            box-shadow: none;
        }}
        .glass-shell scale slider, .glass-shell scale > trough > slider {{
            min-width: 16px;
            min-height: 16px;
            margin: -5px 0;
            padding: 0;
            border-radius: 999px;
            background-color: #ffffff;
            background-image: none;
            border: 1px solid alpha({fg}, .22);
            box-shadow: 0 1px 3px alpha(#000, .28);
        }}
        .glass-shell switch:checked {{ background: {primary}; }}
        .glass-shell .dim-label {{ color: {fg_muted}; opacity: 0.92; }}
        .glass-shell .panel-feedback {{ color: {fg}; font-weight: 600; }}
        .glass-shell .cpu-dashboard {{ margin-top: 2px; }}
        .glass-shell .cpu-gauges-row {{ margin-bottom: 2px; }}
        .glass-shell .cpu-gauge-pod {{
            background: alpha({surface}, .42);
            border: 1px solid alpha({primary}, .18);
            border-radius: 16px;
            padding: 8px 6px;
        }}
        .glass-shell .cpu-gauge-value {{ font-size: 14px; font-weight: 700; line-height: 1.3; padding: 1px 0; color: {fg}; }}
        .glass-shell .cpu-gauge-title {{ font-size: 10.5px; font-weight: 600; line-height: 1.3; padding: 1px 0; color: {fg_muted}; }}
        .glass-shell .cpu-gauge-sub {{ font-size: 11px; line-height: 1.3; padding: 1px 0; color: {fg_muted}; }}
        .glass-shell .cpu-section-card {{
            background: alpha({surface}, .42);
            border: 1px solid alpha({primary}, .18);
            border-radius: 16px;
            padding: 10px 12px;
        }}
        .glass-shell .cpu-section-title {{ font-size: 12px; font-weight: 700; line-height: 1.3; padding: 1px 0; color: {fg}; }}
        .glass-shell .cpu-load-badge {{
            background: alpha({primary}, .14);
            border: 1px solid alpha({primary}, .26);
            border-radius: 999px;
            padding: 2px 8px;
            font-size: 11px;
            font-weight: 600;
            color: {fg};
        }}
        .glass-shell .cpu-process-row {{ padding: 3px 0; }}
        .glass-shell .cpu-process-name {{ font-size: 12px; font-weight: 600; line-height: 1.3; padding: 1px 0; color: {fg}; }}
        .glass-shell .cpu-process-meta {{ font-size: 11px; line-height: 1.3; padding: 1px 0; color: {fg_muted}; }}
        .glass-shell.native-glass-dark-ink .cpu-gauge-pod,
        .glass-shell.native-glass-dark-ink .cpu-section-card {{
            background: alpha(#ffffff, .34);
            border-color: alpha(#101524, .14);
        }}
        .glass-shell.native-glass-dark-ink .cpu-gauge-title,
        .glass-shell.native-glass-dark-ink .cpu-gauge-sub,
        .glass-shell.native-glass-dark-ink .cpu-process-meta {{
            color: alpha(#17202d, .72);
        }}
        .glass-shell.native-glass-dark-ink .cpu-load-badge {{
            background: alpha(#101524, .09);
            border-color: alpha(#101524, .16);
        }}
        tooltip {{ background: {surface}; color: {fg}; border: 1px solid {elevated}; border-radius: 10px; box-shadow: none; }}
        tooltip label {{ color: {fg}; text-shadow: none; padding: 5px 8px; }}
    "#,
        bg = p.bg,
        fg = p.fg,
        fg_muted = p.fg_muted,
        primary = p.primary,
        surface = p.surface,
        elevated = p.elevated,
    );

    let _ = write!(
        result,
        r#"
window.glass-shell:not(.bar-surface):not(.popup-surface) {{ background-color: alpha({bg}, {surf_opacity}); }}
window.glass-shell.bar-surface, window.glass-shell.popup-surface {{ background: transparent; background-image: none; border: none; box-shadow: none; border-radius: 0; }}
.glass-shell.popup-surface .popup-morph {{ background: transparent; background-image: none; border: none; box-shadow: none; border-radius: 0; }}
.glass-shell.popup-surface .popup-card {{ background: transparent; background-image: none; border-radius: {popup_radius}px; border: none; box-shadow: none; }}
.glass-shell.shell-solid .bar-row {{ background-color: alpha({surface}, {bar_op}); }}
.glass-shell .connected-device {{ background-color: alpha({primary}, .12); background-image: none; border: 1px solid alpha({primary}, .38); border-radius: 12px; padding: 7px; }}
"#,
        bg = p.bg,
        surface = p.surface,
        primary = p.primary,
    );

    if prefs.style == "glass" && !prefs.translucent {
        let _ = write!(
            result,
            ".glass-shell.shell-glass .bar-row {{ background-image: none; background-color: {}; }}",
            p.surface
        );
    }

    if p.theme == "flex" {
        // Use the bar's normal opacity and compositor blur with a quiet frost tint.
        let _ = write!(
            result,
            ".glass-shell.shell-solid.bar-surface .bar-row {{ background-color: alpha(mix({}, {}, .12), {bar_op}); }}",
            p.surface, p.bg,
        );
    }

    let frost_uri = gio::File::for_path(themes_dir.join("sea_glass/frost.png")).uri();

    if prefs.style == "sea_glass" && !p.is_y2k_material() && !p.is_dot() && !p.is_cloud() {
        result.push_str(&sea_glass_css(
            &bar_palette,
            &frost_uri,
            ".glass-shell.shell-sea_glass .bar-row",
            "",
            "",
            SeaGlassHue::Jade,
        ));
        result.push_str(&sea_glass_css(
            &p,
            &frost_uri,
            "window.glass-shell.shell-sea_glass:not(.bar-surface):not(.popup-surface)",
            ".glass-shell.shell-sea_glass:not(.popup-surface) .notification-card",
            ".glass-shell.shell-sea_glass .notification-card button",
            SeaGlassHue::Jade,
        ));
        if prefs.layout == "pills" {
            result.push_str(&sea_glass_css(
                &bar_palette,
                &frost_uri,
                ".glass-shell.shell-sea_glass .bar-row.bar-status",
                "",
                "",
                SeaGlassHue::Aqua,
            ));
            result.push_str(&sea_glass_css(
                &bar_palette,
                &frost_uri,
                ".glass-shell.shell-sea_glass .bar-row.bar-title",
                "",
                "",
                SeaGlassHue::Clear,
            ));
        }
        result.push_str(&sea_glass_css(
            &p,
            &frost_uri,
            ".glass-shell.shell-sea_glass.glass-battery:not(.popup-surface)",
            "",
            "",
            SeaGlassHue::Amber,
        ));
        result.push_str(&sea_glass_css(
            &p,
            &frost_uri,
            ".glass-shell.shell-sea_glass.glass-bluetooth:not(.popup-surface)",
            "",
            "",
            SeaGlassHue::Cobalt,
        ));
        let sea_light = p.is_light();
        let sea_top_rim = if sea_light { ".56" } else { ".16" };
        let sea_bar_rim = if !prefs.contour {
            "transparent"
        } else if sea_light {
            "alpha(#ffffff, .68)"
        } else {
            "alpha(#c8f0e2, .28)"
        };
        let sea_ink = if sea_light { "#123833" } else { "#eef9f3" };
        let sea_hover = if sea_light {
            "alpha(#123833, .08)"
        } else {
            "alpha(#ffffff, .12)"
        };
        let sea_active_btn = if sea_light {
            "alpha(#123833, .13)"
        } else {
            "alpha(#ffffff, .16)"
        };
        let shadow_extra = if prefs.shadow {
            if sea_light {
                ", 0 2px 8px alpha(#164c44, .16)"
            } else {
                ", 0 2px 8px alpha(#041412, .30)"
            }
        } else {
            ""
        };
        let _ = write!(
            result,
            r#"
window.glass-shell.shell-sea_glass.bar-surface, window.glass-shell.shell-sea_glass.popup-surface {{ background: transparent; background-image: none; border: none; box-shadow: none; border-radius: 0; }}
.glass-shell.shell-sea_glass.bar-surface .bar-row {{
    border-radius: {radius}px;
    border: 1px solid {sea_bar_rim};
    background-clip: padding-box;
    box-shadow: inset 0 1px 0 alpha(#fff, {sea_top_rim}){shadow_extra};
}}
.glass-shell.shell-sea_glass.bar-surface button {{ border-radius: {button_radius}px; }}
.glass-shell.shell-sea_glass.bar-surface .bar-row label,
.glass-shell.shell-sea_glass.bar-surface .bar-row button:not(.workspace),
.glass-shell.shell-sea_glass.bar-surface .bar-row image,
.glass-shell.shell-sea_glass.bar-surface .bar-row drawingarea,
.glass-shell.shell-sea_glass.bar-surface .bar-row .cpu-readout label,
.glass-shell.shell-sea_glass.bar-surface .bar-row .battery-readout label,
.glass-shell.shell-sea_glass.bar-surface .bar-row .clock-label,
.glass-shell.shell-sea_glass.bar-surface .bar-row .clock-label label {{
    color: {sea_ink};
    text-shadow: none;
    -gtk-icon-shadow: none;
}}
.glass-shell.shell-sea_glass.bar-surface .bar-row button.workspace:not(.active) label {{ color: alpha({sea_ink}, .70); }}
.glass-shell.shell-sea_glass.bar-surface .bar-row button:hover {{ background-color: {sea_hover}; }}
.glass-shell.shell-sea_glass.bar-surface .bar-row button.popup-open,
.glass-shell.shell-sea_glass.bar-surface .bar-row .awake {{
    background-color: {sea_active_btn};
    box-shadow: none;
}}
.glass-shell.shell-sea_glass.bar-surface .bar-row button.workspace.urgent label {{ color: {primary}; }}
"#,
            primary = p.primary,
        );
    }

    let _ = write!(
        result,
        ".glass-shell .notification-card .connected-device {{ background: alpha({primary}, .10); border: 1px solid alpha({primary}, .20); border-radius: 12px; }}",
        primary = p.primary,
    );

    result.push_str(&backdrop_css(
        bar_palette.surface_opacity,
        bar_palette.blur_size,
        ".glass-shell:not(.native-glass-live):not(.native-glass-pending).bar-surface .bar-row",
    ));
    result.push_str(&backdrop_css(
        p.surface_opacity,
        p.blur_size,
        "window.glass-shell:not(.native-glass-live):not(.native-glass-pending):not(.bar-surface):not(.popup-surface), .glass-shell:not(.native-glass-live):not(.native-glass-pending).popup-surface .popup-card",
    ));
    result.push_str("\n.glass-shell.popup-surface .popup-morph { backdrop-filter: none; }\n");

    // Workspace numbers keep the shared 1.3 leading without the generic
    // 1px vertical label padding so buttons inside the Fixed strip always
    // allocate at least the label's natural height. Theme blocks appended
    // later (Dot) still win at equal specificity where they set their own leading.
    let _ = write!(
        result,
        r#"
.glass-shell.bar-surface button.workspace {{ transition: color {direct_ms}ms ease, background-color {direct_ms}ms ease, box-shadow {direct_ms}ms ease; padding: {ws_pad_v}px {ws_pad_h}px; min-width: 0; border-radius: {button_radius}px; }}
.glass-shell.bar-surface .bar-row button.workspace label {{ line-height: 1.3; padding-top: 0; padding-bottom: 0; }}
.glass-shell.bar-surface.bar-vertical .bar-row button.workspace {{ min-width: {btn_height}px; min-height: 0; }}
.glass-shell button {{ transition: color {direct_ms}ms ease, background-color {direct_ms}ms ease, box-shadow {direct_ms}ms ease; }}
.glass-shell.reduced-motion button, .glass-shell.reduced-motion label {{ transition: none; animation: none; }}
.glass-shell.reduced-motion.bar-surface button.workspace,
.glass-shell.reduced-motion.bar-surface button.workspace.urgent label {{ transition: none; animation: none; }}
.glass-shell.bar-surface .workspace-highlight {{ {workspace_base} }}
.glass-shell.bar-surface button.workspace.active {{ background: transparent; background-image: none; box-shadow: none; color: {bg}; }}
.glass-shell.bar-surface button.workspace.active label {{ color: {bg}; }}
.glass-shell.bar-surface button.workspace.urgent {{ background: alpha({primary}, .12); }}
.glass-shell.bar-surface button.workspace.urgent label {{ color: {primary}; animation: workspace-attention 1400ms ease-in-out 3; }}
.glass-shell .reduced-motion button.workspace label {{ animation: none; }}
.glass-shell .attention-dot {{ font-size: 9px; }}
.glass-shell .center-media {{ padding: 1px 4px; }}
@keyframes workspace-attention {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: .52; }} }}
"#,
        primary = p.primary,
        workspace_base = workspace_pill_base(&p, button_radius),
        bg = p.bg,
    );

    if prefs.style == "sea_glass" && !p.is_y2k_material() && !p.is_dot() && !p.is_cloud() {
        result.push_str(&sea_glass_workspace_pill_css(
            &p,
            ".glass-shell.shell-sea_glass.bar-surface .workspace-highlight",
            ".glass-shell.shell-sea_glass.bar-surface .bar-row button.workspace.active, .glass-shell.shell-sea_glass.bar-surface .bar-row button.workspace.active label",
        ));
    }

    if p.is_y2k_material() {
        if prefs.style != "minimal" {
            result.push_str(&material_css(
                &bar_palette,
                &frost_uri,
                ".glass-shell.bar-surface .bar-row",
                "",
                "",
                SeaGlassHue::Jade,
                true,
            ));
            if !matches!(p.material.as_deref(), Some("y2k_light" | "y2k_air")) {
                let _ = write!(
                    result,
                    ".glass-shell.bar-surface .bar-row {{ border-radius: {radius}px; border: {contour}; }}"
                );
            } else {
                let _ = write!(
                    result,
                    ".glass-shell.bar-surface .bar-row {{ border-radius: {radius}px; }}"
                );
            }
            if !prefs.contour {
                result.push_str(".glass-shell.bar-surface .bar-row { border-color: transparent; }");
            }
            if !prefs.shadow {
                result.push_str(".glass-shell.bar-surface .bar-row { box-shadow: none; }");
            }
        }
        result.push_str(&material_css(
            &p,
            &frost_uri,
            "window.glass-shell:not(.bar-surface):not(.popup-surface)",
            ".glass-shell:not(.popup-surface) .notification-card",
            ".glass-shell .notification-card button",
            SeaGlassHue::Jade,
            false,
        ));
        let _ = write!(
            result,
            r#"
window.glass-shell.bar-surface, window.glass-shell.popup-surface, .glass-shell.popup-surface .popup-morph {{ background: transparent; background-image: none; border: none; box-shadow: none; border-radius: 0; }}
.glass-shell.popup-surface .popup-card {{ background: transparent; background-image: none; border: none; box-shadow: none; border-radius: {popup_radius}px; }}
.glass-shell.bar-surface .workspace-highlight {{ {workspace_chrome} }}
.glass-shell entry:focus-within {{ box-shadow: 0 0 0 1px {primary}; }}
"#,
            workspace_chrome = workspace_pill_chrome(&p),
            primary = p.primary,
        );
    }

    if p.is_dot() {
        result.push_str(&dot_shell_css(&p, &bar_palette, prefs));
    } else if p.is_y2k_v2_plus() {
        result.push_str(&y2k_shell_css(&p, prefs));
    } else if p.is_cloud() {
        result.push_str(&cloud_shell_css(&p, &bar_palette, prefs));
    } else if prefs.font == "theme" {
        result.push_str(
            r#".glass-shell.bar-surface .bar-row .cpu-readout label, .glass-shell.bar-surface .bar-row .battery-readout label, .glass-shell.bar-surface .bar-row .clock-label, .glass-shell.bar-surface .bar-row .clock-label label { font-family: "Adwaita Sans", sans-serif; font-size: 10.5pt; font-style: normal; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.3; padding: 2px 0; }"#,
        );
    }

    result.push_str(&typography_css(&p, themes_dir, state_themes_dir));

    let _ = write!(
        result,
        r#"
.glass-shell.bar-surface button.workspace.active,
.glass-shell.bar-surface button.workspace:hover {{ background: transparent; background-image: none; box-shadow: none; }}
.glass-shell.bar-surface .workspace-highlight {{ min-width: 0; }}
.glass-shell .bar-row.has-open-popup button:not(.popup-open):not(.workspace):hover,
.glass-shell.bar-surface .bar-row.has-open-popup button:not(.popup-open):not(.workspace):hover {{ background: transparent; background-color: transparent; box-shadow: none; }}
.glass-shell.popup-surface .popup-card button {{
    border: 1px solid alpha({fg}, .16); border-radius: 10px; background-image: none;
    background-color: alpha({fg}, .055); box-shadow: 0 1px 2px alpha(#000, .14);
}}
.glass-shell.popup-surface .popup-card button:hover {{
    border-color: alpha({primary}, .45); background-color: alpha({primary}, .14); box-shadow: none;
}}
.glass-shell.popup-surface .popup-card button:active {{
    background-color: alpha({primary}, .24); box-shadow: none;
}}
.glass-shell .notification-card button.notification-open,
.glass-shell.popup-surface .popup-card button.notification-open {{
    min-height: 0; min-width: 0; padding: 0; border: 0;
    background: transparent; background-image: none; box-shadow: none;
}}
.glass-shell .notification-card.notification-with-source,
.glass-shell.popup-surface .popup-card .notification-history-item.notification-with-source {{
    padding-bottom: 25px;
}}
.glass-shell button.notification-bring-up,
.glass-shell.popup-surface .popup-card button.notification-bring-up {{
    min-height: 0; min-width: 0; padding: 1px 7px; border-radius: 8px;
    font-size: 11px; opacity: 0; transition: opacity 140ms ease-out;
}}
.glass-shell button.notification-bring-up.shown,
.glass-shell.popup-surface .popup-card button.notification-bring-up.shown {{ opacity: 1; transition: none; }}
.glass-shell.reduced-motion button.notification-bring-up,
.glass-shell.popup-surface.reduced-motion .popup-card button.notification-bring-up {{ transition: none; }}
.glass-shell.popup-surface .popup-card button:focus-visible,
.glass-shell.popup-surface .popup-card switch:focus-visible {{
    outline: 2px solid {primary}; outline-offset: 1px;
}}
.glass-shell.popup-surface .popup-card button.popup-icon-button {{
    min-width: 22px; min-height: 22px; padding: 4px; border-color: transparent;
    background-color: transparent; box-shadow: none;
}}
.glass-shell.popup-surface .popup-card button.popup-icon-button:hover {{
    background-color: alpha({primary}, .16);
}}
.glass-shell.popup-surface .popup-card .notification-history-item {{
    padding: 10px 12px 12px; border-radius: 13px;
    background-image: none; background-color: alpha({fg}, .055);
    border: 1px solid alpha({fg}, .10); box-shadow: none;
}}
.glass-shell .notification-toolbar {{
    padding: 5px 0 9px; border-bottom: 1px solid alpha({fg}, .15);
}}
.glass-shell .notification-empty {{ padding: 14px 0; }}
.glass-shell .notification-dnd {{
    border: 1px solid alpha({fg}, .24); min-width: 42px; min-height: 22px;
    border-radius: 999px; padding: 2px; background-image: none;
    background-color: alpha({fg}, .12); box-shadow: none;
}}
.glass-shell .notification-dnd > image {{
    color: transparent; opacity: 0; min-width: 0; min-height: 0;
}}
.glass-shell .notification-dnd:checked {{
    border-color: {primary}; background-color: {primary}; background-image: none;
}}
.glass-shell .notification-dnd > slider, .glass-shell .notification-dnd slider {{
    min-width: 18px; min-height: 18px; margin: 0; padding: 0; border: none; border-radius: 999px;
    background-image: none; background-color: #ffffff;
    box-shadow: 0 1px 3px alpha(#000, .28), 0 0 0 1px alpha(#000, .10);
}}
.glass-shell .notification-dnd:checked > slider, .glass-shell .notification-dnd:checked slider {{
    background-color: {dnd_checked_thumb};
}}
.glass-shell.popup-surface calendar.panel-calendar {{
    padding: 0; background: transparent; border: none; box-shadow: none;
}}
.glass-shell.popup-surface calendar.panel-calendar > grid {{ background: transparent; border: none; }}
.glass-shell .calendar-heading {{ padding-bottom: 5px; border-bottom: 1px solid alpha({fg}, .12); }}
.glass-shell .calendar-month {{ font-weight: 650; }}
.glass-shell .panel-calendar label {{ padding: 4px 3px; font-variant-numeric: tabular-nums; }}
.glass-shell .panel-calendar label.day-name {{ font-size: .85em; color: {muted}; }}
.glass-shell .panel-calendar label.other-month {{ color: {muted}; }}
.glass-shell.popup-surface .panel-calendar label.day-number {{
    border: 1px solid transparent; border-radius: 9px;
}}
.glass-shell.popup-surface .panel-calendar label.day-number.today {{
    border-color: alpha({primary}, .58);
}}
.glass-shell.popup-surface .panel-calendar label.day-number:selected {{
    background: alpha({primary}, .26); color: {fg}; border-color: alpha({primary}, .50);
    text-shadow: none; box-shadow: none;
}}
.glass-shell .panel-section-title {{ font-size: .9em; font-weight: 650; }}
.glass-shell .power-estimate {{ font-size: .88em; font-variant-numeric: tabular-nums; }}
.glass-shell .power-summary {{
    background-color: alpha({fg}, .055); border: 1px solid alpha({fg}, .10);
    border-radius: 12px; padding: 9px 10px;
}}
.glass-shell .power-percent {{ font-weight: 700; font-variant-numeric: tabular-nums; }}
.glass-shell.popup-surface .popup-card button.power-profile {{
    padding: 5px 9px; min-height: 22px; border-color: transparent;
    background-color: transparent; box-shadow: none;
}}
.glass-shell.popup-surface .popup-card button.power-profile:hover {{
    background-color: alpha({fg}, .09);
}}
.glass-shell.popup-surface .popup-card button.power-profile.selected {{
    background-color: alpha({primary}, .18); border-color: alpha({primary}, .38);
}}
.glass-shell .charging-divider {{
    min-height: 1px; margin: 1px 0 0; background: alpha({fg}, .18);
}}
.glass-shell .charging-panel {{ padding: 0 2px 6px; }}
.glass-shell.popup-surface .popup-card dropdown.charging-mode-choice > button {{
    min-height: 24px; padding: 1px 6px; border-color: transparent;
    border-radius: 6px; background: transparent; box-shadow: none; font-size: .92em;
}}
.glass-shell.popup-surface .popup-card dropdown.charging-mode-choice > button:hover,
.glass-shell.popup-surface .popup-card dropdown.charging-mode-choice > button:checked {{
    background: alpha({fg}, .08);
}}
.glass-shell .charging-mode-choice arrow {{ opacity: .68; }}
.glass-shell .charge-range {{ color: {primary}; }}
.glass-shell .notification-card button.cpu-task-manager-btn {{ background: alpha({primary}, .16); background-image: none; border: 1px solid alpha({primary}, .34); border-radius: 12px; font-weight: 600; padding: 6px 12px; color: {fg}; }}
.glass-shell .notification-card button.cpu-task-manager-btn:hover {{ background: alpha({primary}, .26); border-color: alpha({primary}, .52); }}
.glass-shell .companion-health {{ font-size: 11px; opacity: 0.78; }}
.glass-shell.glass-companion .notification-card button {{
    background: alpha({fg}, .08);
    background-image: none;
    border: 1px solid alpha({fg}, .14);
    box-shadow: none;
    color: {fg};
    transition: background-color 120ms ease, border-color 120ms ease;
}}
.glass-shell.glass-companion .notification-card button:hover {{
    background: alpha({fg}, .15);
    background-image: none;
    border-color: alpha({fg}, .26);
    box-shadow: none;
}}
.glass-shell.glass-companion .notification-card button:active {{
    background: alpha({fg}, .22);
    background-image: none;
    box-shadow: none;
}}
.glass-shell.glass-companion .notification-card button.companion-header-btn {{ min-width: 30px; min-height: 30px; padding: 5px; border-radius: 9px; }}
.glass-shell.glass-companion .notification-card button.companion-input-btn {{ min-width: 34px; min-height: 34px; padding: 0; border-radius: 999px; }}
.glass-shell.glass-companion .notification-card button.companion-mic-recording {{ background: alpha(#ff5f73, .22); border-color: alpha(#ff5f73, .65); color: #ff8a98; }}
.glass-shell.glass-companion .notification-card button.companion-mic-recording:hover {{ background: alpha(#ff5f73, .32); border-color: alpha(#ff5f73, .85); }}
.glass-shell.glass-companion .notification-card button.companion-action-btn {{
    min-width: 26px;
    min-height: 26px;
    padding: 4px;
    border-radius: 8px;
    background: transparent;
    border-color: transparent;
    opacity: 0.72;
}}
.glass-shell.glass-companion .notification-card button.companion-action-btn:hover {{
    background: alpha({fg}, .10);
    border-color: alpha({fg}, .14);
    opacity: 1.0;
}}
.glass-shell.glass-companion .notification-card button.companion-action-btn.companion-speaking-btn {{
    background: alpha({primary}, .18);
    border-color: alpha({primary}, .45);
    opacity: 1.0;
}}
.glass-shell.glass-companion .notification-card button.companion-scroll-bottom-btn {{
    min-width: 30px;
    min-height: 30px;
    padding: 0;
    border-radius: 999px;
    background: alpha({bg}, .88);
    border: 1px solid alpha({primary}, .42);
    margin-right: 10px;
    margin-bottom: 8px;
}}
.glass-shell.glass-companion .notification-card button.companion-scroll-bottom-btn:hover {{
    background: alpha({surface}, .96);
    border-color: alpha({primary}, .72);
}}
.glass-shell.glass-companion .companion-messages {{ padding-right: 10px; }}
.glass-shell.glass-companion scrolledwindow scrollbar,
.glass-shell.glass-companion scrolledwindow scrollbar:hover,
.glass-shell.glass-companion scrolledwindow scrollbar.overlay-indicator,
.glass-shell.glass-companion scrolledwindow scrollbar.overlay-indicator:hover {{
    background: transparent;
    background-image: none;
    border: none;
    box-shadow: none;
    padding: 2px 1px;
    min-width: 8px;
}}
.glass-shell.glass-companion scrolledwindow scrollbar trough,
.glass-shell.glass-companion scrolledwindow scrollbar:hover trough {{
    background: transparent;
    border: none;
    box-shadow: none;
}}
.glass-shell.glass-companion scrolledwindow scrollbar slider {{
    background: alpha({fg}, .22);
    border-radius: 999px;
    min-width: 4px;
    min-height: 24px;
    margin: 0;
    border: none;
    box-shadow: none;
}}
.glass-shell.glass-companion scrolledwindow scrollbar:hover slider,
.glass-shell.glass-companion scrolledwindow scrollbar slider:hover {{
    background: alpha({fg}, .42);
    min-width: 5px;
}}
.glass-shell.glass-companion scrolledwindow scrollbar slider:active {{
    background: alpha({primary}, .72);
}}
.glass-shell .companion-setup-banner {{ background: alpha({primary}, .12); border: 1px solid alpha({primary}, .30); border-radius: 12px; padding: 10px 12px; }}
.glass-shell.glass-companion label:focus {{ outline: none; box-shadow: none; }}
.glass-shell.glass-companion label link {{ color: {primary}; text-decoration: none; }}
.glass-shell.glass-companion label link:hover {{ text-decoration: underline; }}
.glass-shell .companion-user-row {{ padding: 0; }}
.glass-shell .companion-msg-user {{ background: alpha({primary}, .14); border: 1px solid alpha({primary}, .20); border-radius: 12px; padding: 9px 13px; }}
.glass-shell.glass-companion .notification-card button.companion-user-copy-btn {{
    min-width: 26px;
    min-height: 26px;
    padding: 4px;
    border-radius: 8px;
    background: transparent;
    border-color: transparent;
    opacity: 0;
    transition: opacity 150ms ease, background-color 120ms ease;
}}
.glass-shell.glass-companion .companion-user-row.hovered button.companion-user-copy-btn,
.glass-shell.glass-companion .notification-card button.companion-user-copy-btn:focus {{
    opacity: 0.72;
}}
.glass-shell.glass-companion .companion-user-row.hovered button.companion-user-copy-btn:hover,
.glass-shell.glass-companion .notification-card button.companion-user-copy-btn:hover {{
    background: alpha({fg}, .10);
    border-color: alpha({fg}, .14);
    opacity: 1.0;
}}
.glass-shell .companion-msg-assistant {{ padding: 6px 2px 10px; }}
.glass-shell .companion-prose {{ line-height: 1.48; }}
.glass-shell .companion-thinking-row {{ padding: 4px 0; }}
.glass-shell .companion-thinking-text {{ font-family: "JetBrains Mono", "Fira Code", monospace; color: alpha({fg}, .80); font-size: 12.5px; letter-spacing: 0.25px; font-style: normal; }}
.glass-shell .companion-code-card {{ background: alpha({bg}, .55); border: 1px solid alpha({primary}, .22); border-radius: 10px; margin: 6px 0; }}
.glass-shell .companion-code-header {{ padding: 4px 6px 4px 12px; border-bottom: 1px solid alpha({primary}, .14); }}
.glass-shell .companion-code-lang {{ font-family: "JetBrains Mono", monospace; font-size: 11px; font-weight: 600; color: alpha({fg}, .62); }}
.glass-shell .companion-code-body {{ font-family: "JetBrains Mono", monospace; font-size: 12.5px; line-height: 1.45; padding: 10px 12px; color: {fg}; }}
.glass-shell .companion-approval-card {{ background: alpha({bg}, .62); border: 1px solid alpha({primary}, .36); border-radius: 12px; padding: 10px 12px; margin: 4px 0; }}
.glass-shell .companion-approval-title {{ font-size: 12.5px; font-weight: 600; color: {fg}; }}
.glass-shell .companion-approval-cwd {{ font-family: "JetBrains Mono", monospace; font-size: 11px; color: alpha({fg}, .58); }}
.glass-shell .companion-approval-cmd {{ font-family: "JetBrains Mono", monospace; font-size: 12px; line-height: 1.4; padding: 7px 9px; border-radius: 8px; background: alpha({fg}, .06); border: 1px solid alpha({fg}, .10); color: {fg}; }}
.glass-shell.glass-companion .notification-card button.companion-approval-allow {{
    min-width: 30px; min-height: 30px; padding: 5px; border-radius: 9px;
    background: alpha(#34d399, .18); border-color: alpha(#34d399, .45); color: #6ee7b7;
}}
.glass-shell.glass-companion .notification-card button.companion-approval-allow:hover {{
    background: alpha(#34d399, .30); border-color: alpha(#34d399, .72);
}}
.glass-shell.glass-companion .notification-card button.companion-approval-deny {{
    min-width: 30px; min-height: 30px; padding: 5px; border-radius: 9px;
    background: alpha(#ff5f73, .16); border-color: alpha(#ff5f73, .42); color: #ff8a98;
}}
.glass-shell.glass-companion .notification-card button.companion-approval-deny:hover {{
    background: alpha(#ff5f73, .28); border-color: alpha(#ff5f73, .70);
}}
.glass-shell .companion-approval-result {{ font-family: "JetBrains Mono", monospace; font-size: 11.5px; color: alpha({fg}, .72); }}
.glass-shell .companion-msg-actions {{ margin-top: 6px; }}
.glass-shell .companion-provenance {{ font-size: 10.5px; opacity: 0.62; }}
window.glass-shell.popup-surface.popup-backdrop, window.glass-shell.popup-backdrop, .popup-backdrop {{ background-color: rgba(0, 0, 0, 0.004); background-image: none; border: none; box-shadow: none; }}
"#,
        primary = p.primary,
        fg = p.fg,
        bg = p.bg,
        surface = p.surface,
        muted = p.fg_muted,
        dnd_checked_thumb = contrast_ink(&p.primary, "#ffffff"),
    );

    result
}

/// Feedback OSD CSS registered at `STYLE_PROVIDER_PRIORITY_APPLICATION + 2` (`shell_feedback.py`).
pub fn feedback_css(palette: &Palette) -> String {
    let (background, background_color, border, radius) = if palette.is_cloud() {
        (
            cloud_chrome_background(palette, false),
            format!("alpha({}, .90)", palette.surface),
            format!("alpha({}, .30)", palette.primary),
            "20px",
        )
    } else {
        (
            "none".to_owned(),
            palette.surface.clone(),
            format!("alpha({}, .34)", palette.primary),
            "22px",
        )
    };
    format!(
        r#"
          .feedback-window {{ background: transparent; border: none; box-shadow: none; }}
          .feedback-card {{ background-color: {background_color}; background-image: {background}; color: {fg};
            border: 1px solid {border}; border-radius: {radius};
            padding: 13px 19px; min-width: 258px;
            box-shadow: inset 0 1px 0 alpha(#ffffff, .22), 0 10px 28px alpha(#040816, .28); }}
          .feedback-icon {{ color: {primary}; }}
          .feedback-title {{ color: {fg_muted}; font-size: 11px; }}
          .feedback-value {{ color: {fg}; font-size: 22px; font-weight: 600; }}
          .feedback-muted {{ color: {primary}; font-weight: 600; }}
          .feedback-state {{ color: {fg_muted}; font-size: 11px; }}
          .feedback-track trough {{ min-height: 5px; border-radius: 99px;
            background: alpha({fg}, .14); }}
          .feedback-track progress {{ min-height: 5px; border-radius: 99px;
            background: {primary}; }}
          .feedback-window.reduced-motion * {{ transition: none; animation: none; }}
        "#,
        fg = palette.fg,
        primary = palette.primary,
        fg_muted = palette.fg_muted,
    )
}

/// Helper for Cairo/GSK consumers: extract normalized `(r, g, b)` or fallback.
pub fn hex_rgb_or(hex: &str, fallback: (f64, f64, f64)) -> (f64, f64, f64) {
    parse_hex_rgb_f64(hex).unwrap_or(fallback)
}

fn join_pseudo(selectors: &str, pseudo: &str) -> String {
    selectors
        .split(',')
        .map(|s| format!("{}{}", s.trim(), pseudo))
        .collect::<Vec<_>>()
        .join(", ")
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn shell_css_generates_all_styles_and_y2k_variants() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");

        for style in ["sea_glass", "glass", "solid", "minimal"] {
            let mut prefs = ShellPreferences::default();
            prefs.style = style.to_owned();
            let mut p = Palette::default();
            if style == "sea_glass" {
                p.material = Some("sea_glass".to_owned());
            }
            let generated = shell_css(&p, &prefs, &themes_dir, None);
            assert!(generated.contains(".bar-row"));
            assert!(generated.contains(".workspace-highlight"));
            if style == "sea_glass" {
                assert!(generated.contains("frost.png"));
                assert!(generated.contains(".bar-status"));
                assert!(generated.contains(".bar-title"));
            }
        }

        for mat in ["y2k", "y2k_v2", "y2k_light", "y2k_air"] {
            let mut prefs = ShellPreferences::default();
            prefs.style = "solid".to_owned();
            let mut p = Palette::default();
            p.theme = if mat == "y2k_v2" { "y2k" } else { mat }.to_owned();
            p.material = Some(mat.to_owned());
            let generated = shell_css(&p, &prefs, &themes_dir, None);
            assert!(generated.contains("\"Audiowide\"") || generated.contains("\"Adwaita Sans\""));
            assert!(generated.contains("workspace-highlight"));
        }
    }

    #[test]
    fn light_y2k_air_uses_black_bar_ink() {
        let palette = Palette {
            theme: "y2k_air".to_owned(),
            fg: "#0f2742".to_owned(),
            ..Default::default()
        };
        let css = y2k_shell_css(&palette, &ShellPreferences::default());
        assert!(css.contains(".bar-row label { color: #000000;"));
        assert!(css.contains(".bar-row image { color: #000000;"));
        assert!(css.contains("button.workspace.active label { color: #000000;"));
    }

    #[test]
    fn catppuccin_uses_opaque_bar_and_shell_surfaces() {
        for theme in ["catppuccin_mocha", "catppuccin_macchiato", "catppuccin_frappe"] {
            let prefs = ShellPreferences {
                translucent: true,
                transparency: 70,
                bar_transparency: 70,
                ..Default::default()
            }.with_theme(theme);
            assert_eq!(surface_opacity(&prefs, SurfaceKind::Bar), 1.0);
            assert_eq!(surface_opacity(&prefs, SurfaceKind::Shell), 1.0);
        }
    }

    #[test]
    fn cloud_light_workspace_has_one_painted_edge() {
        let palette = Palette {
            fg: "#0d1f47".to_owned(),
            ..Default::default()
        };
        let css = cloud_workspace_pill_css(&palette, ".pill", ".label");
        assert!(css.contains("background-image: linear-gradient"));
        assert!(css.contains("border: none;"));
        assert!(css.contains("box-shadow: none;"));
    }

    #[test]
    fn cloud_bar_uses_mode_ink_on_both_axes_and_keeps_a_contrast_backing() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");
        let document: serde_json::Value = serde_json::from_str(
            &std::fs::read_to_string(themes_dir.join("cloud/theme.json")).expect("Cloud theme"),
        )
        .expect("valid Cloud JSON");
        let prefs = ShellPreferences {
            bar_transparency: 70,
            ..Default::default()
        };
        for (mode, workspace) in [
            ("light", "linear-gradient(130deg, #2b62eb, #1b49c4)"),
            ("dark", "linear-gradient(135deg, #3c69c9, #25438a)"),
        ] {
            let mut cloud = Palette::from_json_value(&document["palettes"][mode]);
            cloud.theme = "cloud".to_owned();
            cloud.material = Some("cloud".to_owned());
            let generated = shell_css(&cloud, &prefs, &themes_dir, None);
            assert!(generated.contains("Plus Jakarta Sans"));
            assert!(generated.contains(workspace));
            assert!(!generated.contains("weave-"));
            assert!(generated.contains("0 2px 6px alpha("));
            assert!(generated.contains(&format!("color: {};", cloud.fg)));
            assert!(generated.contains(&rgba_css(&cloud.surface, 0.86)));
            assert!(generated.contains("linear-gradient(90deg, transparent,"));
        }
    }

    #[test]
    fn backdrop_css_respects_gtk_version_and_blur_threshold() {
        assert_eq!(backdrop_css_for_gtk_version(4, 22, 0.7, 7, ".bar"), "");
        let blur = backdrop_css_for_gtk_version(4, 24, 0.7, 7, ".bar");
        assert!(blur.contains("backdrop-filter: blur(20px);"));
        let none_opaque = backdrop_css_for_gtk_version(4, 24, 1.0, 7, ".bar");
        assert!(none_opaque.contains("backdrop-filter: none;"));
        let none_zero = backdrop_css_for_gtk_version(4, 24, 0.7, 0, ".bar");
        assert!(none_zero.contains("backdrop-filter: none;"));
    }

    #[test]
    fn gtk_css_and_workspace_geometry_if_display_available() {
        use crate::ui::workspaces::Workspaces;
        use gtk4::prelude::*;

        // Under Wayland/X11 sessions, verify GTK4's CSS parser accepts every generated sheet with zero errors.
        if gtk4::init().is_err() {
            return;
        }
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");

        let provider = gtk4::CssProvider::new();
        provider.load_from_string(static_base_css());

        for (style, mat) in [
            ("sea_glass", Some("sea_glass")),
            ("glass", None),
            ("solid", Some("y2k_v2")),
            ("solid", Some("y2k_light")),
            ("solid", Some("y2k_air")),
            ("solid", Some("cloud")),
            ("minimal", None),
        ] {
            let mut prefs = ShellPreferences::default();
            prefs.style = style.to_owned();
            let mut p = Palette::default();
            p.material = mat.map(str::to_owned);
            p.theme = mat.unwrap_or("").replace("_v2", "");
            let generated = shell_css(&p, &prefs, &themes_dir, None);
            provider.load_from_string(&generated);
            provider.load_from_string(&feedback_css(&p));
        }

        let display = gdk4::Display::default().expect("GTK display");
        let settings = gtk4::Settings::default().expect("GTK settings");
        let animations_enabled = settings.is_gtk_enable_animations();
        settings.set_gtk_enable_animations(false);
        let base = gtk4::CssProvider::new();
        base.load_from_string(static_base_css());
        let priority = gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION;
        gtk4::style_context_add_provider_for_display(&display, &base, priority);
        gtk4::style_context_add_provider_for_display(&display, &provider, priority + 1);
        for (orientation, pad_h) in [
            (gtk4::Orientation::Horizontal, 14),
            (gtk4::Orientation::Horizontal, 32),
            (gtk4::Orientation::Vertical, 14),
        ] {
            let prefs = ShellPreferences {
                pill_padding_h: pad_h,
                ..Default::default()
            };
            provider.load_from_string(&shell_css(&Palette::default(), &prefs, &themes_dir, None));
            let vertical = orientation == gtk4::Orientation::Vertical;
            let window = gtk4::Window::new();
            window.add_css_class("glass-shell");
            window.add_css_class("bar-surface");
            if vertical {
                window.add_css_class("bar-vertical");
            }
            let row = gtk4::Box::new(orientation, 0);
            row.add_css_class("bar-row");
            let strip = Workspaces::with_label_factory(
                vertical,
                workspace_button_padding(&prefs, vertical),
                |_, _| {},
                // Give the extra test tab the same label width as the start of group two.
                |id| gtk4::Label::new(Some(if id == "6" { "2" } else { id })).upcast(),
            );
            row.append(&strip);
            window.set_child(Some(&row));

            let workspaces = [crate::state::status::WorkspaceGroup {
                monitor: "DP-1".into(),
                ids: vec![1, 2, 3, 4, 5],
            }];
            strip.update(&workspaces, Some(1), &[]);
            let extent = row.measure(orientation, -1).1;
            for selection in [2, 4, 5, 1] {
                strip.update(&workspaces, Some(selection), &[]);
                assert_eq!(
                    row.measure(orientation, -1).1,
                    extent,
                    "workspace {selection} with {orientation:?} padding {pad_h}"
                );
            }

            let grouped = [
                crate::state::status::WorkspaceGroup { monitor: "DP-1".into(), ids: vec![1, 3, 5] },
                crate::state::status::WorkspaceGroup { monitor: "DP-2".into(), ids: vec![2, 4] },
            ];
            let with_extra_tab = [crate::state::status::WorkspaceGroup {
                monitor: "DP-1".into(),
                ids: vec![1, 2, 3, 4, 5, 6],
            }];
            strip.update(&with_extra_tab, Some(1), &[]);
            let extent_with_extra_tab = row.measure(orientation, -1).1;
            assert!(extent_with_extra_tab > extent);
            for selection in [1, 2, 5] {
                strip.update(&grouped, Some(selection), &[]);
                assert_eq!(row.measure(orientation, -1).1, extent_with_extra_tab);
            }
            strip.update(&workspaces, Some(1), &[]);
            assert_eq!(row.measure(orientation, -1).1, extent);
            window.close();
        }

        // Workspace number labels keep 1.3 leading without the generic 1px vertical
        // label padding (and without invalid CSS `overflow`) so every button in the
        // Fixed strip allocates at least its label's natural height.
        {
            use crate::ui::inlay::InlayLabel;

            let document: serde_json::Value = serde_json::from_str(
                &std::fs::read_to_string(themes_dir.join("y2k_air/theme.json"))
                    .expect("Y2K Air theme"),
            )
            .expect("valid Y2K Air JSON");
            let mut palette = Palette::from_json_value(&document["palettes"]["dark"]);
            palette.theme = "y2k_air".to_owned();
            palette.material = Some("y2k_air".to_owned());
            let ws_prefs = ShellPreferences {
                style: "solid".to_owned(),
                pill_padding: 2,
                pill_padding_h: 24,
                ..Default::default()
            };
            let generated = shell_css(&palette, &ws_prefs, &themes_dir, None);
            assert!(generated.contains(
                "button.workspace label { line-height: 1.3; padding-top: 0; padding-bottom: 0; }"
            ));
            assert!(!generated.contains("overflow: hidden"));
            provider.load_from_string(&generated);

            let ws_window = gtk4::Window::new();
            ws_window.add_css_class("glass-shell");
            ws_window.add_css_class("bar-surface");
            ws_window.add_css_class("shell-solid");
            ws_window.add_css_class("glass-bar-pills");
            let ws_row = gtk4::Box::new(gtk4::Orientation::Horizontal, 6);
            ws_row.add_css_class("bar-row");
            ws_row.add_css_class("shell-row");
            let ws_strip = Workspaces::with_label_factory(
                false,
                workspace_button_padding(&ws_prefs, false),
                |_, _| {},
                |text| InlayLabel::new(Some(text)).upcast::<gtk4::Widget>(),
            );
            ws_row.append(&ws_strip);
            ws_window.set_child(Some(&ws_row));
            ws_strip.update(
                &[crate::state::status::WorkspaceGroup {
                    monitor: "DP-1".into(),
                    ids: vec![1, 2, 3, 4, 5, 6, 7],
                }],
                Some(3),
                &[],
            );
            ws_window.present();
            let ctx = glib::MainContext::default();
            for _ in 0..150 {
                while ctx.iteration(false) {}
                std::thread::sleep(std::time::Duration::from_millis(10));
            }

            let mut checked = 0;
            let mut child = ws_strip.first_child();
            while let Some(widget) = child {
                if let Some(button) = widget.downcast_ref::<gtk4::Button>() {
                    let content = button.child().expect("button child");
                    let inlay = content
                        .first_child()
                        .expect("inlay")
                        .downcast::<InlayLabel>()
                        .expect("inlay label");
                    let inner = inlay.inner();
                    let natural = inner.measure(gtk4::Orientation::Vertical, -1).1;
                    assert!(
                        inner.height() >= natural,
                        "workspace label {} allocated {}px < natural {}px (active={})",
                        inner.label(),
                        inner.height(),
                        natural,
                        button.has_css_class("active"),
                    );
                    checked += 1;
                }
                child = widget.next_sibling();
            }
            assert_eq!(checked, 7, "expected seven workspace buttons");
            ws_window.close();
        }
        crate::ui::inlay::tests::assert_replace_text_nodes_damage_safe(&display);
        gtk4::style_context_remove_provider_for_display(&display, &provider);
        gtk4::style_context_remove_provider_for_display(&display, &base);
        settings.set_gtk_enable_animations(animations_enabled);
    }

    #[test]
    fn workspace_attention_is_bounded_and_popup_backdrop_has_hittest_alpha() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../themes");
        let base = static_base_css();
        assert!(base.contains(".popup-backdrop"));
        assert!(base.contains("rgba(0, 0, 0, 0.004)"));

        let prefs = ShellPreferences::default();
        let generated = shell_css(&Palette::default(), &prefs, &themes_dir, None);
        assert!(generated.contains("workspace-attention 1400ms ease-in-out 3;"));
        assert!(!generated.contains("workspace-attention 1400ms ease-in-out infinite"));
        assert!(
            generated.contains("window.glass-shell.popup-surface.popup-backdrop")
                && generated.contains("rgba(0, 0, 0, 0.004)")
        );
    }

    #[test]
    fn popup_blur_targets_rounded_card_not_unrounded_morph_and_styles_activity_ui() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../themes");
        let prefs = ShellPreferences {
            translucent: true,
            blur_size: 7,
            ..Default::default()
        };

        let y2k = Palette {
            material: Some("y2k_v2".to_owned()),
            theme: "y2k".to_owned(),
            ..Default::default()
        };

        let generated = shell_css(&y2k, &prefs, &themes_dir, None);
        assert!(generated.contains(".glass-shell.popup-surface .popup-morph { backdrop-filter: none; }"));
        assert!(generated.contains("border-radius: 21px;"));
        assert!(!generated.contains(".glass-shell.popup-surface .popup-card { background: transparent; background-image: none; border: none; box-shadow: none; border-radius: 0; }"));
        assert!(generated.contains(".glass-shell .bar-row button.popup-open"));
        assert!(generated.contains(".bar-row.has-open-popup button:not(.popup-open):not(.workspace):hover"));
        assert!(generated.contains("button.cpu-task-manager-btn"));
        assert!(generated.contains(".glass-shell .cpu-dashboard"));
        // Label headroom: tight leading slices glyph tops in constrained
        // containers (gauges, process grid, buttons). See typography.rs.
        assert!(generated.contains(".cpu-gauge-value { font-size: 14px; font-weight: 700; line-height: 1.3; padding: 1px 0;"));
        assert!(generated.contains(".cpu-process-name { font-size: 12px; font-weight: 600; line-height: 1.3; padding: 1px 0;"));
        assert!(!generated.contains("line-height: 1.05;"));
        assert!(generated.contains("label { line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }"));
        if (gtk4::major_version(), gtk4::minor_version()) >= (4, 24) {
            assert!(generated.contains(".popup-surface .popup-card { backdrop-filter: blur(20px); }"));
            assert!(!generated.contains(".popup-surface .popup-morph { backdrop-filter: blur(20px); }"));
        }
    }

    #[test]
    fn bar_readouts_match_inside_battery_font_and_theme_accent() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../themes");
        let prefs = ShellPreferences::default();
        let mut mocha = Palette::default();
        mocha.theme = "catppuccin_mocha".to_owned();
        mocha.primary = "#cba6f7".to_owned();

        let css = shell_css(&mocha, &prefs, &themes_dir, None);
        assert!(css.contains(".bar-row .cpu-readout label"));
        assert!(css.contains(".bar-row .battery-readout label"));
        assert!(css.contains(".bar-row .clock-label label"));
        assert!(css.contains(r#"font-family: "Adwaita Sans", sans-serif; font-size: 10.5pt; font-style: normal; font-weight: 700;"#));
        assert!(css.contains("padding: 2px 0;"));
        assert!(css.contains("color: #cba6f7;"));
        assert!(css.contains("box-shadow: 5.1px 6.8px 0 alpha(#000000, .75);"));
        let without_shadow = ShellPreferences { shadow: false, ..Default::default() };
        assert!(!shell_css(&mocha, &without_shadow, &themes_dir, None)
            .contains("5.1px 6.8px 0 alpha(#000000, .75)"));

        let mut air = Palette::default();
        air.theme = "y2k_air".to_owned();
        air.material = Some("y2k_air".to_owned());
        let air_css = shell_css(&air, &prefs, &themes_dir, None);
        assert!(air_css.contains(".bar-row .cpu-readout label"));
        assert!(air_css.contains("font-weight: 700;"));
        assert!(air_css.contains("color: #ffffff;"));
    }

    #[test]
    fn dot_mono_and_dot_spectrum_generate_matte_doto_css() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../themes");
        let prefs = ShellPreferences::default();

        let mut mono = Palette::default();
        mono.theme = "dot_mono".to_owned();
        mono.material = Some("dot_mono".to_owned());
        mono.bg = "#0a0a0c".to_owned();
        mono.surface = "#16171b".to_owned();
        mono.fg = "#f4f4f6".to_owned();
        mono.primary = "#e02424".to_owned();
        mono.red = "#e02424".to_owned();

        let mono_css = shell_css(&mono, &prefs, &themes_dir, None);
        assert!(mono_css.contains(r#"font-family: "Doto", sans-serif;"#));
        assert!(mono_css.contains("background-color: #f4f4f6;"));
        assert!(mono_css.contains("box-shadow: none;"));

        let mut spec = Palette::default();
        spec.theme = "dot_spectrum".to_owned();
        spec.material = Some("dot_spectrum".to_owned());
        spec.bg = "#0b0c10".to_owned();
        spec.surface = "#161820".to_owned();
        spec.fg = "#f5f6fa".to_owned();
        spec.primary = "#b89eff".to_owned();
        spec.green = "#8ce5ba".to_owned();
        spec.blue = "#8ec8ff".to_owned();
        spec.red = "#ff9494".to_owned();

        let spec_css = shell_css(&spec, &prefs, &themes_dir, None);
        assert!(spec_css.contains(r#"font-family: "Doto", sans-serif;"#));
        assert!(spec_css.contains("background-color: #b89eff;"));
        assert!(spec_css.contains("color: #8ce5ba;"));
        assert!(spec_css.contains("color: #8ec8ff;"));
    }

    #[test]
    fn popup_scales_dnd_switch_and_dim_labels_use_theme_tokens() {
        let themes_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../themes");
        let prefs = ShellPreferences::default();
        let mut light = Palette::default();
        light.bg = "#f0f2e6".to_owned();
        light.fg = "#173e37".to_owned();
        light.fg_muted = "#3d5f54".to_owned();
        light.primary = "#176f63".to_owned();

        let css = shell_css(&light, &prefs, &themes_dir, None);
        assert!(css.contains(".glass-shell scale highlight, .glass-shell scale > trough > highlight"));
        assert!(css.contains("background-color: #176f63;"));
        assert!(css.contains("border: none;"));
        assert!(css.contains(".glass-shell .dim-label { color: #3d5f54; opacity: 0.92; }"));
        assert!(css.contains(".glass-shell .notification-dnd > image"));
        assert!(css.contains(".glass-shell .notification-dnd > slider"));
    }
}
