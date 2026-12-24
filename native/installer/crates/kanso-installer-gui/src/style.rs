//! Dynamic theme-aware GTK4 CSS for `kanso-installer-gui` (`org.kanso_os.Installer`).
//!
//! Derives surfaces, accents, borders, focus halos, semantic tints, and contrast-safe
//! button/bar ink directly from the active Kanso OS `ThemePalette` (`gtk-apps-theme.json`).

use kanso_installer_core::theme::{ThemePalette, parse_hex_rgb_f64, relative_luminance, rgba_css};

pub fn mix_rgb(a: (f64, f64, f64), b: (f64, f64, f64), t: f64) -> (f64, f64, f64) {
    let k = t.clamp(0.0, 1.0);
    (
        a.0 + (b.0 - a.0) * k,
        a.1 + (b.1 - a.1) * k,
        a.2 + (b.2 - a.2) * k,
    )
}

pub fn rgb_to_hex(rgb: (f64, f64, f64)) -> String {
    let r = (rgb.0.clamp(0.0, 1.0) * 255.0).round() as u8;
    let g = (rgb.1.clamp(0.0, 1.0) * 255.0).round() as u8;
    let b = (rgb.2.clamp(0.0, 1.0) * 255.0).round() as u8;
    format!("#{r:02x}{g:02x}{b:02x}")
}

pub fn mix_hex(a: &str, b: &str, t: f64) -> String {
    rgb_to_hex(mix_rgb(parse_hex_rgb_f64(a), parse_hex_rgb_f64(b), t))
}

/// Shared harmonized palette consumed by both GTK4 CSS and bespoke Cairo widgets.
#[derive(Debug, Clone)]
pub struct CraftPalette {
    pub is_light: bool,
    pub bg: String,
    pub surface: String,
    pub elevated: String,
    pub fg: String,
    pub muted: String,
    pub accent: String,
    pub accent_hover: String,
    pub accent_text: String,
    pub on_primary: String,
    pub sage: String,
    pub amber: String,
    pub rose: String,
    pub on_rose: String,
}

impl CraftPalette {
    pub fn from_theme(p: &ThemePalette) -> Self {
        let light = p.is_light;
        let on_primary = if relative_luminance(&p.primary) > 0.34 {
            "#08131d"
        } else {
            "#ffffff"
        }
        .to_string();
        let on_rose = if relative_luminance(&p.red) > 0.34 {
            "#08131d"
        } else {
            "#ffffff"
        }
        .to_string();
        let accent_hover = mix_hex(&p.primary, if light { "#000000" } else { "#ffffff" }, 0.14);
        let accent_text = if !light && relative_luminance(&p.primary) < 0.24 {
            mix_hex(&p.primary, "#ffffff", 0.24)
        } else if light && relative_luminance(&p.primary) > 0.36 {
            mix_hex(&p.primary, "#000000", 0.22)
        } else {
            p.primary.clone()
        };

        Self {
            is_light: light,
            bg: p.bg.clone(),
            surface: p.surface.clone(),
            elevated: p.elevated.clone(),
            fg: p.fg.clone(),
            muted: p.fg_muted.clone(),
            accent: p.primary.clone(),
            accent_hover,
            accent_text,
            on_primary,
            sage: p.green.clone(),
            amber: p.yellow.clone(),
            rose: p.red.clone(),
            on_rose,
        }
    }

    pub fn bg_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.bg)
    }

    pub fn surface_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.surface)
    }

    pub fn elevated_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.elevated)
    }

    pub fn accent_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.accent)
    }

    pub fn accent_mid_rgb(&self) -> (f64, f64, f64) {
        if self.is_light {
            mix_rgb(self.accent_rgb(), (0.0, 0.0, 0.0), 0.14)
        } else {
            mix_rgb(self.accent_rgb(), (1.0, 1.0, 1.0), 0.18)
        }
    }

    pub fn accent_deep_rgb(&self) -> (f64, f64, f64) {
        mix_rgb(self.accent_rgb(), (0.0, 0.0, 0.0), 0.38)
    }

    pub fn sage_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.sage)
    }

    pub fn amber_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.amber)
    }

    pub fn rose_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.rose)
    }

    pub fn fg_rgb(&self) -> (f64, f64, f64) {
        parse_hex_rgb_f64(&self.fg)
    }
}

/// Human-friendly storage size formatter (`512 GB`, `1 TB`, `279 GB`, `512 MB`)
/// without altering `kanso-installer-core`.
pub fn format_size_human(mib: i64) -> String {
    if mib <= 0 {
        return "0 MB".to_string();
    }
    if mib >= 999 * 1024 {
        let tb = mib as f64 / (1024.0 * 1024.0);
        if (tb - tb.round()).abs() < 0.06 || (999 * 1024..=1048 * 1024).contains(&mib) {
            format!("{:.0} TB", (tb.round()).max(1.0))
        } else {
            format!("{tb:.1} TB")
        }
    } else if mib >= 1024 {
        let gb = mib as f64 / 1024.0;
        if (gb - gb.round()).abs() < 0.12 {
            format!("{:.0} GB", gb.round())
        } else {
            format!("{gb:.0} GB")
        }
    } else {
        format!("{mib} MB")
    }
}

pub fn build_css(p: &ThemePalette) -> String {
    let cp = CraftPalette::from_theme(p);
    let light = cp.is_light;

    // Dynamic atmospheric canvas derived from active ThemePalette
    let canvas_bg = cp.bg.clone();
    let grad_top = mix_hex(
        &cp.bg,
        if light { "#ffffff" } else { &cp.surface },
        if light { 0.35 } else { 0.28 },
    );
    let grad_bot = mix_hex(
        &cp.bg,
        if light { &cp.elevated } else { "#04060a" },
        0.28,
    );
    let canvas_grad = format!("linear-gradient(150deg, {grad_top} 0%, {canvas_bg} 54%, {grad_bot} 100%)");
    let canvas_glow_a = if light {
        "radial-gradient(ellipse at 18% 8%, rgba(255, 255, 255, 0.65) 0%, transparent 60%)".to_string()
    } else {
        format!(
            "radial-gradient(ellipse at 20% 10%, {} 0%, transparent 58%)",
            rgba_css(&cp.accent, 0.055)
        )
    };
    let canvas_glow_b = format!(
        "radial-gradient(ellipse at 85% 91%, {} 0%, transparent 58%)",
        rgba_css(&cp.accent, if light { 0.045 } else { 0.075 })
    );

    // Signature unified accent
    let primary = cp.accent.as_str();
    let primary_hover = cp.accent_hover.as_str();
    let primary_text = cp.accent_text.as_str();
    let primary_hi = mix_hex(&cp.accent, "#ffffff", 0.18);
    let on_primary = cp.on_primary.as_str();
    let primary_ring = rgba_css(&cp.accent, if light { 0.52 } else { 0.64 });
    let primary_soft = rgba_css(&cp.accent, if light { 0.095 } else { 0.155 });
    let primary_halo = rgba_css(&cp.accent, if light { 0.16 } else { 0.24 });
    let selection_bg = rgba_css(&cp.accent, if light { 0.18 } else { 0.26 });

    // Semantic mineral/botanical tones derived from active theme
    let sage = cp.sage.as_str();
    let sage_text = if !light && relative_luminance(&cp.sage) < 0.26 {
        mix_hex(&cp.sage, "#ffffff", 0.26)
    } else if light && relative_luminance(&cp.sage) > 0.30 {
        mix_hex(&cp.sage, "#000000", 0.28)
    } else {
        cp.sage.clone()
    };
    let sage_soft = rgba_css(&cp.sage, if light { 0.10 } else { 0.145 });
    let sage_border = rgba_css(&cp.sage, if light { 0.26 } else { 0.32 });

    let amber = cp.amber.as_str();
    let amber_text = if !light && relative_luminance(&cp.amber) < 0.26 {
        mix_hex(&cp.amber, "#ffffff", 0.26)
    } else if light && relative_luminance(&cp.amber) > 0.30 {
        mix_hex(&cp.amber, "#000000", 0.28)
    } else {
        cp.amber.clone()
    };
    let amber_soft = rgba_css(&cp.amber, if light { 0.12 } else { 0.15 });
    let amber_border = rgba_css(&cp.amber, if light { 0.34 } else { 0.38 });

    let rose = cp.rose.as_str();
    let rose_hover = mix_hex(&cp.rose, if light { "#000000" } else { "#ffffff" }, 0.12);
    let rose_text = if !light && relative_luminance(&cp.rose) < 0.26 {
        mix_hex(&cp.rose, "#ffffff", 0.26)
    } else if light && relative_luminance(&cp.rose) > 0.30 {
        mix_hex(&cp.rose, "#000000", 0.24)
    } else {
        cp.rose.clone()
    };
    let on_rose = cp.on_rose.as_str();
    let rose_soft = rgba_css(&cp.rose, if light { 0.10 } else { 0.15 });
    let rose_ring = rgba_css(&cp.rose, if light { 0.56 } else { 0.64 });

    // Ink hierarchy derived from theme fg
    let fg = cp.fg.as_str();
    let muted = cp.muted.as_str();
    let muted_soft = rgba_css(&cp.fg, if light { 0.48 } else { 0.50 });
    let eyebrow = rgba_css(&cp.fg, if light { 0.58 } else { 0.62 });
    let win_btn_fg = rgba_css(&cp.fg, if light { 0.72 } else { 0.74 });

    // Surfaces & hairlines derived from active theme
    let card_bg = if light {
        if relative_luminance(&p.surface) >= relative_luminance(&p.bg) {
            p.surface.clone()
        } else {
            mix_hex("#ffffff", &p.bg, 0.14)
        }
    } else {
        cp.surface.clone()
    };
    let card_hover = if light {
        "#ffffff".to_string()
    } else {
        mix_hex(&cp.surface, &cp.elevated, 0.55)
    };
    let card_selected = mix_hex(&card_bg, &cp.accent, if light { 0.035 } else { 0.07 });
    let card_border = rgba_css(&cp.fg, if light { 0.09 } else { 0.095 });
    let hair_inner = rgba_css(&cp.fg, if light { 0.075 } else { 0.085 });
    let sheen_top = if light {
        "rgba(255, 255, 255, 0.90)"
    } else {
        "rgba(255, 255, 255, 0.055)"
    };
    let card_shadow = if light {
        "0 10px 26px -10px rgba(10, 14, 24, 0.09), 0 2px 6px -2px rgba(10, 14, 24, 0.05)"
    } else {
        "0 14px 36px -14px rgba(0, 0, 0, 0.56), 0 2px 8px -2px rgba(0, 0, 0, 0.34)"
    };
    let footnote_bg = mix_hex(&card_bg, &cp.bg, 0.45);

    // Grounded interactive surfaces
    let subtle_bg = rgba_css(&cp.fg, if light { 0.045 } else { 0.055 });
    let subtle_hover = rgba_css(&cp.fg, if light { 0.082 } else { 0.105 });
    let btn_border = rgba_css(&cp.fg, if light { 0.12 } else { 0.14 });
    let rail_bg = rgba_css(&cp.fg, if light { 0.048 } else { 0.055 });
    let input_bg = if light {
        "#ffffff".to_string()
    } else {
        mix_hex(&cp.bg, &cp.surface, 0.45)
    };
    let input_border = rgba_css(&cp.fg, if light { 0.15 } else { 0.17 });
    let input_border_hover = rgba_css(&cp.fg, if light { 0.25 } else { 0.29 });
    let check_border = rgba_css(&cp.fg, if light { 0.34 } else { 0.46 });
    let surface_solid = card_bg.clone();
    let track_bg = rgba_css(&cp.fg, if light { 0.095 } else { 0.12 });
    let dormant_btn_bg = rgba_css(&cp.fg, if light { 0.085 } else { 0.09 });
    let btn_shadow = if light {
        format!(
            "inset 0 1px 0 rgba(255, 255, 255, 0.24), 0 2px 6px {}, 0 1px 2px rgba(0, 0, 0, 0.08)",
            rgba_css(&cp.accent, 0.22)
        )
    } else {
        "inset 0 1px 0 rgba(255, 255, 255, 0.22), 0 2px 10px rgba(0, 0, 0, 0.40)".to_string()
    };
    let btn_danger_shadow = if light {
        format!(
            "inset 0 1px 0 rgba(255, 255, 255, 0.22), 0 2px 6px {}, 0 1px 2px rgba(0, 0, 0, 0.08)",
            rgba_css(&cp.rose, 0.22)
        )
    } else {
        "inset 0 1px 0 rgba(255, 255, 255, 0.18), 0 2px 10px rgba(0, 0, 0, 0.40)".to_string()
    };
    let btn_grad_top = mix_hex(&cp.accent, "#ffffff", if light { 0.08 } else { 0.10 });
    let btn_grad_bot = cp.accent.clone();
    let btn_danger_top = mix_hex(&cp.rose, "#ffffff", 0.08);

    let switch_track_off = rgba_css(&cp.fg, if light { 0.16 } else { 0.14 });
    let switch_knob_off = if light {
        "#ffffff".to_string()
    } else {
        mix_hex(&cp.muted, &cp.fg, 0.30)
    };
    let switch_knob_border = if light {
        rgba_css(&cp.fg, 0.18)
    } else {
        "transparent".to_string()
    };

    let row_selected_bg = rgba_css(&cp.accent, if light { 0.11 } else { 0.18 });
    let scroll_thumb = rgba_css(&cp.fg, 0.18);
    let scroll_thumb_hover = rgba_css(&cp.fg, 0.32);

    let step_done_fg = mix_hex(&cp.fg, &cp.muted, 0.30);
    let step_future_fg = rgba_css(&cp.fg, 0.42);

    format!(
        r#"
window.kanso-installer {{
    background-color: {canvas_bg};
    background-image:
        {canvas_glow_a},
        {canvas_glow_b},
        {canvas_grad};
    color: {fg};
    font-family: "Inter", "Noto Sans", sans-serif;
}}

/* Suppress Adwaita default steel-blue focus outline in favor of unified accent rings */
*:focus,
entry.kanso-entry:focus,
entry.kanso-entry:focus-within,
entry.kanso-entry > text:focus,
passwordentry.kanso-entry:focus,
passwordentry.kanso-entry:focus-within,
passwordentry.kanso-entry > text:focus,
button:focus,
checkbutton:focus,
switch:focus {{
    outline-style: none;
    outline-width: 0;
}}

/* Transparent atmospheric chrome */
.installer-header {{
    background-color: transparent;
    border: none;
    padding: 12px 24px 6px 24px;
    min-height: 46px;
}}

.installer-footer {{
    background-color: transparent;
    border: none;
    padding: 12px 32px 20px 32px;
    min-height: 54px;
}}

.brand-label {{
    font-size: 13.5px;
    font-weight: 600;
    letter-spacing: -0.01em;
    color: {fg};
}}

.dry-run-badge {{
    background-color: {amber_soft};
    border: 1px solid {amber_border};
    border-radius: 999px;
    padding: 2px 8px;
    min-height: 0;
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.02em;
    color: {amber_text};
}}

/* Floating step rail with quiet completed checkmarks */
.step-rail {{
    background-color: {rail_bg};
    border: 1px solid {card_border};
    border-radius: 999px;
    padding: 3px;
}}

button.step-pill {{
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    border-radius: 999px;
    padding: 0 11px;
    min-height: 24px;
    font-size: 11.5px;
    font-weight: 500;
    color: {step_future_fg};
    transition: background-color 160ms ease, color 160ms ease;
}}
button.step-pill:hover:not(:disabled) {{
    color: {fg};
    background-color: {subtle_hover};
}}
button.step-pill.active,
button.step-pill.active:disabled {{
    background-color: {primary};
    color: {on_primary};
    font-weight: 600;
    opacity: 1.0;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.20);
}}
button.step-pill.done {{
    color: {step_done_fg};
    font-weight: 500;
    opacity: 1.0;
}}
button.step-pill.done:disabled {{
    color: {step_done_fg};
    opacity: 0.92;
}}
button.step-pill:disabled {{
    opacity: 1.0;
}}

.step-complete-pill {{
    background-color: {sage_soft};
    border: 1px solid {sage_border};
    border-radius: 999px;
    padding: 5px 14px;
    color: {sage_text};
    font-size: 12px;
    font-weight: 600;
}}

.page-scroll {{
    background: transparent;
}}

.page-container {{
    padding: 12px 36px 14px 36px;
}}

/* Warm editorial typography hierarchy */
.hero-title {{
    font-size: 34px;
    font-weight: 600;
    letter-spacing: -0.028em;
    color: {fg};
}}

.hero-subtitle {{
    font-size: 14.5px;
    font-weight: 400;
    color: {muted};
}}

.page-title {{
    font-size: 25px;
    font-weight: 600;
    letter-spacing: -0.022em;
    color: {fg};
}}

.page-subtitle {{
    font-size: 13.5px;
    font-weight: 400;
    color: {muted};
}}

.section-heading {{
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 0.06em;
    color: {eyebrow};
}}

.review-heading {{
    font-size: 13px;
    font-weight: 600;
    letter-spacing: -0.005em;
    color: {muted};
}}

.card-title {{
    font-size: 14.5px;
    font-weight: 600;
    letter-spacing: -0.01em;
    color: {fg};
}}

.card-detail {{
    font-size: 12.5px;
    font-weight: 400;
    color: {muted};
}}

.data-primary {{
    font-size: 14px;
    font-weight: 600;
    color: {fg};
}}

.data-secondary {{
    font-size: 12.5px;
    font-weight: 400;
    color: {muted};
}}

/* Tactile warm-ivory / smoked-slate surfaces */
.card {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 14px;
    padding: 16px 18px;
    box-shadow: {card_shadow}, inset 0 1px 0 {sheen_top};
}}

.card-compact {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 14px;
    padding: 12px 18px;
    box-shadow: {card_shadow}, inset 0 1px 0 {sheen_top};
}}

.card-nested {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 14px;
    padding: 0;
    box-shadow: {card_shadow}, inset 0 1px 0 {sheen_top};
}}

.card-body {{
    padding: 16px 18px 14px 18px;
}}

.card-footer-band {{
    padding: 10px 18px 12px 18px;
    background-color: {footnote_bg};
    border-radius: 0 0 13px 13px;
}}

.review-sheet {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 14px;
    padding: 0;
    box-shadow: {card_shadow}, inset 0 1px 0 {sheen_top};
}}

.hairline-h {{
    min-height: 1px;
    background-color: {hair_inner};
}}

.hairline-v {{
    min-width: 1px;
    background-color: {hair_inner};
}}

.review-cell {{
    padding: 14px 18px;
}}

.review-bar-band {{
    padding: 13px 18px 15px 18px;
}}

.hardware-band {{
    padding: 9px 18px;
    background-color: {footnote_bg};
    border-radius: 0 0 13px 13px;
}}

/* Soft-tinted icon medallions */
.icon-medallion {{
    min-width: 32px;
    min-height: 32px;
    border-radius: 9px;
    background-color: {primary_soft};
    color: {primary_text};
}}
.icon-medallion-lg {{
    min-width: 36px;
    min-height: 36px;
    border-radius: 10px;
    background-color: {primary_soft};
    color: {primary_text};
}}
.icon-medallion.sage {{
    background-color: {sage_soft};
    color: {sage_text};
}}
.icon-medallion.amber {{
    background-color: {amber_soft};
    color: {amber_text};
}}
.icon-medallion.rose {{
    background-color: {rose_soft};
    color: {rose_text};
}}
.icon-medallion.neutral {{
    background-color: {subtle_bg};
    color: {muted};
}}

.icon-medallion-lg.sage {{
    background-color: {sage_soft};
    color: {sage_text};
}}
.icon-medallion-lg.rose {{
    background-color: {rose_soft};
    color: {rose_text};
}}
.icon-medallion-lg.neutral {{
    background-color: {subtle_bg};
    color: {muted};
}}

/* Choice cards (drives, install mode, encryption mode) */
button.choice-card {{
    background-image: none;
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 14px;
    padding: 13px 16px;
    box-shadow: inset 0 1px 0 {sheen_top}, 0 2px 6px -2px rgba(0, 0, 0, 0.05);
    color: {fg};
    transition: background-color 150ms ease, border-color 150ms ease;
}}
button.choice-card:hover:not(:disabled) {{
    background-color: {card_hover};
    border-color: {input_border_hover};
}}
button.choice-card.selected {{
    background-color: {card_selected};
    background-image: linear-gradient(180deg, {primary_soft}, {primary_soft});
    border: 1.5px solid {primary_ring};
    box-shadow: 0 4px 14px -6px {primary_halo};
}}
button.choice-card.selected-danger {{
    background-color: {card_selected};
    background-image: linear-gradient(180deg, {rose_soft}, {rose_soft});
    border: 1.5px solid {rose_ring};
    box-shadow: none;
}}
button.choice-card.unavailable {{
    opacity: 0.62;
}}
button.choice-card.unavailable.selected {{
    opacity: 0.90;
}}
button.choice-card:disabled {{
    opacity: 0.50;
}}

/* Clean architectural Storage cards (flat matte, neutral selected surface) */
button.storage-card {{
    background-image: none;
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 10px;
    padding: 12px 14px;
    box-shadow: none;
    color: {fg};
    transition: background-color 140ms ease, border-color 140ms ease;
}}
button.storage-card:hover:not(:disabled) {{
    background-color: {card_hover};
    border-color: {input_border_hover};
}}
button.storage-card.selected {{
    background-image: none;
    background-color: {card_bg};
    border: 1.5px solid {primary};
    box-shadow: none;
}}
button.storage-card.selected-danger {{
    background-image: none;
    background-color: {card_bg};
    border: 1.5px solid {rose};
    box-shadow: none;
}}
button.storage-card.unavailable {{
    opacity: 0.58;
}}
button.storage-card.unavailable.selected {{
    opacity: 0.92;
}}
button.storage-card:disabled {{
    opacity: 0.50;
}}

.storage-sheet {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 10px;
    padding: 0;
    box-shadow: none;
}}
.storage-sheet .card-footer-band {{
    border-radius: 0 0 9px 9px;
}}

.storage-info-note {{
    color: {muted};
    font-size: 11.5px;
    font-weight: 400;
    padding-top: 8px;
    border-top: 1px solid {hair_inner};
}}
.storage-info-note image {{
    color: {muted_soft};
}}

/* Sleek top-right check circle shown ONLY when a choice card is selected */
.choice-check {{
    min-width: 20px;
    min-height: 20px;
    border-radius: 999px;
    border: 1.5px solid transparent;
    background-color: transparent;
    color: transparent;
    font-size: 11px;
    font-weight: 700;
}}
button.choice-card.selected .choice-check {{
    background-color: {primary};
    border-color: {primary};
    color: {on_primary};
}}
button.choice-card.selected-danger .choice-check {{
    background-color: {rose};
    border-color: {rose};
    color: {on_rose};
}}

/* Single-line spec strip (Welcome) */
.spec-strip {{
    font-size: 12.5px;
    font-weight: 500;
    color: {muted};
}}

.ready-strip {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 999px;
    padding: 8px 18px;
    box-shadow: {card_shadow};
}}

.clock-pill {{
    background-color: {primary_soft};
    border: 1px solid {card_border};
    border-radius: 999px;
    padding: 2px 10px;
    font-size: 11.5px;
    font-weight: 600;
    color: {primary_text};
}}

.dot-ok {{
    min-width: 7px;
    min-height: 7px;
    border-radius: 999px;
    background-color: {sage};
}}
.dot-amber {{
    min-width: 7px;
    min-height: 7px;
    border-radius: 999px;
    background-color: {amber};
}}
.dot-danger {{
    min-width: 7px;
    min-height: 7px;
    border-radius: 999px;
    background-color: {rose};
}}

/* Crisp micro-tags */
.tag-neutral {{
    background-color: {subtle_bg};
    color: {muted};
    border: none;
    border-radius: 6px;
    padding: 2px 7px;
    min-height: 0;
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.02em;
}}
.tag-accent {{
    background-color: {primary_soft};
    color: {primary_text};
    border: none;
    border-radius: 6px;
    padding: 2px 7px;
    min-height: 0;
    font-size: 10.5px;
    font-weight: 600;
}}
.tag-ok {{
    background-color: {sage_soft};
    color: {sage_text};
    border: none;
    border-radius: 6px;
    padding: 2px 7px;
    min-height: 0;
    font-size: 10.5px;
    font-weight: 600;
}}
.tag-danger {{
    background-color: {rose_soft};
    color: {rose_text};
    border: none;
    border-radius: 6px;
    padding: 2px 7px;
    min-height: 0;
    font-size: 10.5px;
    font-weight: 600;
}}

/* Warm semantic callout strips */
.strip-warn {{
    background-color: {amber_soft};
    border: 1px solid {amber_border};
    border-left: 3px solid {amber};
    border-radius: 10px;
    padding: 10px 14px;
    color: {fg};
    font-size: 12.5px;
}}
.strip-warn image {{
    color: {amber_text};
}}

.strip-safe {{
    background-color: {sage_soft};
    border: 1px solid {sage_border};
    border-left: 3px solid {sage};
    border-radius: 11px;
    padding: 13px 16px;
    color: {fg};
}}

.strip-danger {{
    background-color: {rose_soft};
    border: 1px solid {rose_ring};
    border-left: 3px solid {rose};
    border-radius: 11px;
    padding: 13px 16px;
    color: {fg};
}}

.field-label {{
    font-size: 12.5px;
    font-weight: 600;
    color: {fg};
}}

.field-hint {{
    font-size: 11.5px;
    font-weight: 400;
    color: {muted};
}}

.field-ok {{
    font-size: 11.5px;
    font-weight: 500;
    color: {sage_text};
}}

.field-err {{
    font-size: 11.5px;
    font-weight: 500;
    color: {rose_text};
}}

/* Crisp tactile inputs (exact 38px rendered height) */
entry.kanso-entry,
passwordentry.kanso-entry {{
    background-color: {input_bg};
    color: {fg};
    border: 1px solid {input_border};
    border-radius: 10px;
    padding: 0 12px;
    min-height: 36px;
    font-size: 13.5px;
    box-shadow: none;
    transition: border-color 150ms ease, box-shadow 150ms ease;
}}
entry.kanso-entry:hover:not(:focus-within),
passwordentry.kanso-entry:hover:not(:focus-within) {{
    border-color: {input_border_hover};
}}
entry.kanso-entry:focus-within,
passwordentry.kanso-entry:focus-within {{
    border-color: {primary_ring};
    box-shadow: 0 0 0 3px {primary_halo};
}}
entry.kanso-entry selection,
passwordentry.kanso-entry selection,
entry.kanso-entry text selection,
passwordentry.kanso-entry text selection {{
    background-color: {selection_bg};
    color: {fg};
}}
entry.kanso-entry.invalid,
passwordentry.kanso-entry.invalid {{
    border-color: {rose_ring};
}}

/* Clean selection lists with rounded highlight pills (zero VS Code edge bars) */
list.kanso-list-bare {{
    background-color: transparent;
    border: none;
    padding: 2px 4px 4px 0;
    color: {fg};
}}
list.kanso-list-bare > row {{
    border-radius: 9px;
    padding: 6px 11px;
    margin: 1px 0;
    color: {fg};
    background-color: transparent;
    border: none;
    transition: background-color 120ms ease;
}}
list.kanso-list-bare > row:hover {{
    background-color: {subtle_bg};
}}
list.kanso-list-bare > row .row-check {{
    opacity: 0.0;
    color: {primary_text};
    font-size: 12px;
    font-weight: 700;
}}
list.kanso-list-bare > row:selected,
list.kanso-list-bare > row:selected:focus,
list.kanso-list-bare > row:selected:hover {{
    background-image: none;
    background-color: {row_selected_bg};
    color: {fg};
    font-weight: 600;
    border: none;
    border-radius: 9px;
    box-shadow: none;
}}
list.kanso-list-bare > row:selected label {{
    color: {fg};
}}
list.kanso-list-bare > row:selected .row-check {{
    opacity: 1.0;
    color: {primary_text};
}}

/* Clean subtle rounded scrollbar */
scrollbar {{
    background-color: transparent;
    border: none;
}}
scrollbar > range > trough {{
    background-color: transparent;
    padding: 2px;
}}
scrollbar > range > trough > slider {{
    background-color: {scroll_thumb};
    border-radius: 999px;
    min-width: 5px;
    min-height: 28px;
}}
scrollbar > range > trough > slider:hover {{
    background-color: {scroll_thumb_hover};
}}

.kb-group-text {{
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.03em;
    color: {muted_soft};
}}

dropdown.kanso-dropdown > button {{
    background-image: none;
    background-color: {input_bg};
    color: {fg};
    border: 1px solid {input_border};
    border-radius: 10px;
    padding: 0 12px;
    min-height: 36px;
    box-shadow: none;
}}
dropdown.kanso-dropdown > button:hover {{
    border-color: {primary_ring};
}}
dropdown.kanso-dropdown > button label {{
    color: {fg};
}}
dropdown.kanso-dropdown popover > contents {{
    background-color: {surface_solid};
    border: 1px solid {btn_border};
    border-radius: 12px;
    padding: 4px;
    color: {fg};
}}
dropdown.kanso-dropdown popover listview > row {{
    border-radius: 8px;
    padding: 6px 10px;
    color: {fg};
}}
dropdown.kanso-dropdown popover listview > row:hover {{
    background-color: {subtle_bg};
}}
dropdown.kanso-dropdown popover listview > row:selected {{
    background-color: {row_selected_bg};
    color: {fg};
}}

/* Unmistakable checkboxes in both Light and Dark mode */
checkbutton {{
    color: {fg};
    font-size: 13px;
    font-weight: 500;
}}
checkbutton > check {{
    min-width: 18px;
    min-height: 18px;
    border-radius: 5px;
    background-image: none;
    background-color: {input_bg};
    border: 1.5px solid {check_border};
    box-shadow: none;
    margin-right: 8px;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
checkbutton > check:hover {{
    border-color: {primary_ring};
}}
checkbutton > check:checked {{
    background-color: {primary};
    border-color: {primary};
    color: {on_primary};
}}

switch {{
    background-image: none;
    background-color: {switch_track_off};
    border: 1px solid {card_border};
    border-radius: 999px;
    min-width: 42px;
    min-height: 24px;
    box-shadow: none;
    transition: background-color 160ms ease, border-color 160ms ease;
}}
switch:checked {{
    background-color: {primary};
    border-color: {primary};
}}
switch > slider {{
    background-image: none;
    background-color: {switch_knob_off};
    border: 1px solid {switch_knob_border};
    border-radius: 999px;
    min-width: 18px;
    min-height: 18px;
    margin: 2px;
    box-shadow: none;
}}
switch:checked > slider {{
    background-color: {on_primary};
    border-color: transparent;
}}

.global-error-bar {{
    background-color: {rose_soft};
    border-bottom: 1px solid {rose_ring};
    padding: 8px 24px;
    color: {fg};
}}

/* Compact 5px 4-segment inline password strength bar */
.strength-seg {{
    min-height: 5px;
    border-radius: 999px;
    background-color: {track_bg};
}}
.strength-seg.s1 {{ background-color: {rose}; }}
.strength-seg.s2 {{ background-color: {amber}; }}
.strength-seg.s3 {{ background-color: {primary}; }}
.strength-seg.s4 {{ background-color: {sage}; }}

/* Sleek poised 36-38px primary & secondary buttons (padding: 0 so min-height is exact) */
button.cta-primary {{
    background-image: linear-gradient(180deg, {btn_grad_top} 0%, {btn_grad_bot} 100%);
    background-color: {primary};
    color: {on_primary};
    border: none;
    border-radius: 10px;
    padding: 0 20px;
    min-height: 36px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: {btn_shadow};
    transition: background-color 150ms ease, opacity 150ms ease;
}}
button.cta-primary:hover:not(:disabled) {{
    background-image: linear-gradient(180deg, {primary_hover} 0%, {primary_hover} 100%);
    background-color: {primary_hover};
}}
button.cta-primary:disabled {{
    background-image: none;
    background-color: {dormant_btn_bg};
    color: {muted};
    box-shadow: none;
    opacity: 0.85;
}}

button.cta-hero {{
    min-height: 38px;
    padding: 0 24px;
    font-size: 13.5px;
    border-radius: 10px;
}}

button.cta-danger {{
    background-image: linear-gradient(180deg, {btn_danger_top} 0%, {rose} 100%);
    background-color: {rose};
    color: {on_rose};
    border: none;
    border-radius: 10px;
    padding: 0 20px;
    min-height: 36px;
    font-size: 13px;
    font-weight: 600;
    box-shadow: {btn_danger_shadow};
    transition: background-color 150ms ease;
}}
button.cta-danger:hover:not(:disabled) {{
    background-image: linear-gradient(180deg, {rose_hover} 0%, {rose_hover} 100%);
    background-color: {rose_hover};
}}
button.cta-danger:disabled {{
    background-image: none;
    background-color: {dormant_btn_bg};
    color: {muted};
    box-shadow: none;
    opacity: 0.85;
}}

button.btn-secondary {{
    background-image: none;
    background-color: {subtle_bg};
    border: 1px solid {btn_border};
    color: {fg};
    border-radius: 10px;
    padding: 0 15px;
    min-height: 34px;
    font-size: 12.5px;
    font-weight: 500;
    box-shadow: none;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
button.btn-secondary:hover:not(:disabled) {{
    background-color: {subtle_hover};
    border-color: {input_border_hover};
}}

button.btn-subtle {{
    background-image: none;
    background-color: {subtle_bg};
    border: 1px solid {btn_border};
    color: {fg};
    border-radius: 9px;
    padding: 0 12px;
    min-height: 32px;
    font-size: 12px;
    font-weight: 500;
    box-shadow: none;
    transition: background-color 140ms ease, border-color 140ms ease;
}}
button.btn-subtle:hover:not(:disabled) {{
    background-color: {subtle_hover};
    border-color: {input_border_hover};
}}

/* Grounded comfortable Back & secondary navigation buttons */
button.btn-ghost-nav {{
    background-image: none;
    background-color: {subtle_bg};
    border: 1px solid {btn_border};
    box-shadow: none;
    color: {fg};
    border-radius: 10px;
    padding: 0 15px;
    min-height: 34px;
    font-size: 12.5px;
    font-weight: 500;
    transition: background-color 140ms ease, border-color 140ms ease, color 140ms ease;
}}
button.btn-ghost-nav:hover:not(:disabled) {{
    background-color: {subtle_hover};
    border-color: {input_border_hover};
}}

button.btn-hero-secondary {{
    min-height: 38px;
    padding: 0 20px;
    font-size: 13px;
}}

button.btn-ghost {{
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    color: {muted};
    border-radius: 9px;
    padding: 0 12px;
    min-height: 32px;
    font-size: 12.5px;
    font-weight: 500;
    transition: background-color 140ms ease, color 140ms ease;
}}
button.btn-ghost:hover:not(:disabled) {{
    color: {fg};
    background-color: {subtle_bg};
}}

button.btn-ghost-danger:hover:not(:disabled) {{
    color: {rose_text};
    background-color: {rose_soft};
    border-color: {rose_ring};
}}

/* Soft-tinted Edit mini-pills on Review */
button.link-edit {{
    background-image: none;
    background-color: {primary_soft};
    border: none;
    box-shadow: none;
    border-radius: 7px;
    color: {primary_text};
    font-size: 11.5px;
    font-weight: 600;
    padding: 0 10px;
    min-height: 24px;
    transition: background-color 140ms ease;
}}
button.link-edit:hover {{
    background-color: {selection_bg};
}}

/* Sleek 6px progress bar */
progressbar.install-progress trough {{
    background-color: {track_bg};
    border: none;
    border-radius: 999px;
    min-height: 6px;
}}
progressbar.install-progress progress {{
    background-image: linear-gradient(90deg, {primary}, {primary_hi});
    border-radius: 999px;
    min-height: 6px;
}}

.progress-pct {{
    font-size: 34px;
    font-weight: 500;
    letter-spacing: -0.025em;
    color: {primary_text};
}}

.stage-row-label {{
    font-size: 13px;
    font-weight: 400;
    color: {muted_soft};
}}
.stage-row-label.active {{
    color: {fg};
    font-weight: 600;
}}
.stage-row-label.done {{
    color: {step_done_fg};
    font-weight: 400;
}}

/* Discover Kanso OS showcase card */
.tip-footnote {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: 14px;
    padding: 14px 16px;
    box-shadow: {card_shadow}, inset 0 1px 0 {sheen_top};
}}

.tip-dot {{
    min-width: 6px;
    min-height: 6px;
    border-radius: 999px;
    background-color: {input_border};
}}
.tip-dot.active {{
    min-width: 16px;
    background-color: {primary};
}}

.nested-expander > title {{
    color: {muted};
    font-size: 12px;
    font-weight: 500;
    padding: 2px 0;
}}
.nested-expander > title:hover {{
    color: {fg};
}}

.log-view {{
    background-color: {input_bg};
    color: {muted};
    border: 1px solid {card_border};
    font-family: "JetBrainsMono Nerd Font", "JetBrains Mono", monospace;
    font-size: 11.5px;
    padding: 10px;
    border-radius: 9px;
}}

.legend-label {{
    font-size: 11.5px;
    font-weight: 500;
    color: {fg};
}}

.legend-size {{
    font-size: 11.5px;
    font-weight: 400;
    color: {muted_soft};
}}

.disk-bar-caption {{
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.04em;
    color: {muted};
}}

.disk-bar-meta {{
    font-size: 11.5px;
    font-weight: 400;
    color: {muted};
}}

.disk-bar-status-danger {{
    font-size: 11.5px;
    font-weight: 500;
    color: {rose_text};
}}

/* Legible top-right window controls */
.window-btn {{
    background: transparent;
    border: none;
    box-shadow: none;
    border-radius: 999px;
    min-width: 30px;
    min-height: 30px;
    padding: 0;
    color: {win_btn_fg};
    transition: background-color 140ms ease, color 140ms ease;
}}
.window-btn:hover {{
    background-color: {subtle_hover};
    color: {fg};
}}
.window-btn.close:hover {{
    background-color: {rose_soft};
    color: {rose_text};
}}
"#,
        canvas_bg = canvas_bg,
        canvas_grad = canvas_grad,
        canvas_glow_a = canvas_glow_a,
        canvas_glow_b = canvas_glow_b,
        primary = primary,
        primary_hover = primary_hover,
        primary_text = primary_text,
        primary_hi = primary_hi,
        on_primary = on_primary,
        primary_ring = primary_ring,
        primary_soft = primary_soft,
        primary_halo = primary_halo,
        selection_bg = selection_bg,
        sage = sage,
        sage_text = sage_text,
        sage_soft = sage_soft,
        sage_border = sage_border,
        amber = amber,
        amber_text = amber_text,
        amber_soft = amber_soft,
        amber_border = amber_border,
        rose = rose,
        rose_hover = rose_hover,
        rose_text = rose_text,
        on_rose = on_rose,
        rose_soft = rose_soft,
        rose_ring = rose_ring,
        fg = fg,
        muted = muted,
        muted_soft = muted_soft,
        eyebrow = eyebrow,
        win_btn_fg = win_btn_fg,
        card_bg = card_bg,
        card_hover = card_hover,
        card_selected = card_selected,
        card_border = card_border,
        hair_inner = hair_inner,
        sheen_top = sheen_top,
        card_shadow = card_shadow,
        footnote_bg = footnote_bg,
        subtle_bg = subtle_bg,
        subtle_hover = subtle_hover,
        btn_border = btn_border,
        rail_bg = rail_bg,
        input_bg = input_bg,
        input_border = input_border,
        input_border_hover = input_border_hover,
        check_border = check_border,
        surface_solid = surface_solid,
        track_bg = track_bg,
        dormant_btn_bg = dormant_btn_bg,
        btn_shadow = btn_shadow,
        btn_danger_shadow = btn_danger_shadow,
        btn_grad_top = btn_grad_top,
        btn_grad_bot = btn_grad_bot,
        btn_danger_top = btn_danger_top,
        switch_track_off = switch_track_off,
        switch_knob_off = switch_knob_off,
        switch_knob_border = switch_knob_border,
        row_selected_bg = row_selected_bg,
        scroll_thumb = scroll_thumb,
        scroll_thumb_hover = scroll_thumb_hover,
        step_done_fg = step_done_fg,
        step_future_fg = step_future_fg,
    )
}
