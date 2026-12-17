//! Theme palette loading, color math, theme.json metadata, and icon resolution.

use std::path::{Path, PathBuf};

use gio::prelude::*;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::config::preferences::{ShellPreferences, expand_tilde};

pub const VALID_MATERIALS: &[&str] = &[
    "sea_glass",
    "cloud",
    "y2k",
    "y2k_v2",
    "y2k_light",
    "y2k_air",
    "dot_mono",
    "dot_spectrum",
];
pub const Y2K_MATERIALS: &[&str] = &["y2k", "y2k_v2", "y2k_light", "y2k_air"];
pub const Y2K_THEMES: &[&str] = &["y2k", "y2k_light", "y2k_air"];
pub const Y2K_ASSETS: &[&str] = &["y2k", "y2k_v2", "y2k_light", "y2k_air"];
pub const DOT_MATERIALS: &[&str] = &["dot_mono", "dot_spectrum"];
pub const DOT_THEMES: &[&str] = &["dot_mono", "dot_spectrum"];

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Palette {
    pub bg: String,
    pub surface: String,
    pub elevated: String,
    pub fg: String,
    #[serde(rename = "fg-muted")]
    pub fg_muted: String,
    pub primary: String,
    pub blue: String,
    pub red: String,
    pub green: String,
    pub yellow: String,
    pub material: Option<String>,
    pub blur_size: u8,
    pub surface_opacity: f64,
    pub theme: String,
    pub icon_shell_dir: Option<String>,
}

impl Default for Palette {
    fn default() -> Self {
        Self {
            bg: "#11111b".to_owned(),
            surface: "#1e1e2e".to_owned(),
            elevated: "#313244".to_owned(),
            fg: "#cdd6f4".to_owned(),
            fg_muted: "#a6adc8".to_owned(),
            primary: "#cba6f7".to_owned(),
            blue: "#89b4fa".to_owned(),
            red: "#f38ba8".to_owned(),
            green: "#a6e3a1".to_owned(),
            yellow: "#f9e2af".to_owned(),
            material: None,
            blur_size: 7,
            surface_opacity: 1.0,
            theme: String::new(),
            icon_shell_dir: None,
        }
    }
}

impl Palette {
    /// Load and sanitize `~/.local/state/kanso/gtk-apps-theme.json`, matching `gtk_menu.load_palette()`.
    pub fn load_from_path(path: &Path) -> Self {
        let Ok(text) = std::fs::read_to_string(path) else {
            return Self::default();
        };
        let Ok(doc) = serde_json::from_str::<Value>(&text) else {
            return Self::default();
        };
        Self::from_json_value(&doc)
    }

    pub fn from_json_value(doc: &Value) -> Self {
        let Some(obj) = doc.as_object() else {
            return Self::default();
        };
        let mut p = Self::default();
        sanitize_hex(obj.get("bg"), &mut p.bg);
        sanitize_hex(obj.get("surface"), &mut p.surface);
        sanitize_hex(obj.get("elevated"), &mut p.elevated);
        sanitize_hex(obj.get("fg"), &mut p.fg);
        sanitize_hex(obj.get("fg-muted"), &mut p.fg_muted);
        sanitize_hex(obj.get("primary"), &mut p.primary);
        sanitize_hex(obj.get("blue"), &mut p.blue);
        sanitize_hex(obj.get("red"), &mut p.red);
        sanitize_hex(obj.get("green"), &mut p.green);
        sanitize_hex(obj.get("yellow"), &mut p.yellow);

        if let Some(m) = obj.get("material").and_then(|v| v.as_str())
            && VALID_MATERIALS.contains(&m)
        {
            p.material = Some(m.to_owned());
        }
        if let Some(blur) = obj.get("blur_size").and_then(|v| v.as_i64())
            && (0..=20).contains(&blur)
        {
            p.blur_size = blur as u8;
        }
        if let Some(opacity) = obj.get("surface_opacity").and_then(|v| v.as_f64())
            && opacity.is_finite()
            && (0.3..=1.0).contains(&opacity)
        {
            p.surface_opacity = opacity;
        }
        if let Some(theme) = obj.get("theme").and_then(|v| v.as_str())
            && is_valid_theme_id(theme)
        {
            p.theme = theme.to_owned();
        }
        if let Some(dir) = obj.get("icon_shell_dir").and_then(|v| v.as_str())
            && dir.starts_with('/')
            && !dir.contains("..")
        {
            p.icon_shell_dir = Some(dir.to_owned());
        }
        p
    }

    /// Light-mode check matching Python `sum(int(fg[i:i+2], 16) for i in (1, 3, 5)) < 380`.
    pub fn is_light(&self) -> bool {
        let Some((r, g, b)) = parse_hex_rgb(&self.fg) else {
            return false;
        };
        u16::from(r) + u16::from(g) + u16::from(b) < 380
    }

    pub fn is_y2k_material(&self) -> bool {
        self.material
            .as_deref()
            .is_some_and(|m| Y2K_MATERIALS.contains(&m))
    }

    pub fn is_y2k_v2_plus(&self) -> bool {
        self.material
            .as_deref()
            .is_some_and(|m| matches!(m, "y2k_v2" | "y2k_light" | "y2k_air"))
    }

    pub fn is_y2k_theme_or_material(&self) -> bool {
        Y2K_THEMES.contains(&self.theme.as_str()) || self.is_y2k_material()
    }

    pub fn is_y2k_air(&self) -> bool {
        self.material.as_deref() == Some("y2k_air") || self.theme == "y2k_air"
    }

    pub fn is_y2k_light(&self) -> bool {
        self.material.as_deref() == Some("y2k_light") || self.theme == "y2k_light"
    }

    pub fn is_dot(&self) -> bool {
        DOT_THEMES.contains(&self.theme.as_str())
            || self
                .material
                .as_deref()
                .is_some_and(|m| DOT_MATERIALS.contains(&m))
    }

    pub fn is_dot_mono(&self) -> bool {
        self.material.as_deref() == Some("dot_mono") || self.theme == "dot_mono"
    }

    pub fn is_dot_spectrum(&self) -> bool {
        self.material.as_deref() == Some("dot_spectrum") || self.theme == "dot_spectrum"
    }

    pub fn is_cloud(&self) -> bool {
        self.material.as_deref() == Some("cloud") || self.theme == "cloud"
    }

    pub fn with_surface_opacity(&self, opacity: f64) -> Self {
        let mut copy = self.clone();
        copy.surface_opacity = opacity;
        copy
    }

    pub fn with_blur_size(&self, blur_size: u8) -> Self {
        let mut copy = self.clone();
        copy.blur_size = blur_size;
        copy
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ThemeTypography {
    pub body: String,
    pub display: String,
    pub bar: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct ThemeDocument {
    pub schema: u32,
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub typography: Option<ThemeTypography>,
}

/// Validate a theme identifier (`^[a-z][a-z0-9_-]{0,47}$`).
pub fn is_valid_theme_id(id: &str) -> bool {
    let bytes = id.as_bytes();
    if bytes.is_empty() || bytes.len() > 48 {
        return false;
    }
    if !bytes[0].is_ascii_lowercase() {
        return false;
    }
    bytes[1..]
        .iter()
        .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || *b == b'_' || *b == b'-')
}

/// Locate a theme's directory under built-in `themes_dir` or optional user `state_themes_dir`.
pub fn resolve_theme_dir(
    theme: &str,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> Option<PathBuf> {
    if !is_valid_theme_id(theme) {
        return None;
    }
    let builtin = themes_dir.join(theme);
    if builtin.is_dir() {
        return Some(builtin);
    }
    if let Some(user_dir) = state_themes_dir {
        let candidate = user_dir.join(theme);
        if candidate.is_dir() {
            return Some(candidate);
        }
    }
    None
}

/// Read validated `typography` from `theme.json`, returning `None` if absent or invalid.
pub fn read_theme_typography(
    theme: &str,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> Option<ThemeTypography> {
    let dir = resolve_theme_dir(theme, themes_dir, state_themes_dir)?;
    let text = std::fs::read_to_string(dir.join("theme.json")).ok()?;
    let doc: ThemeDocument = serde_json::from_str(&text).ok()?;
    if doc.schema != 1 || doc.id != theme {
        return None;
    }
    let typo = doc.typography?;
    for val in [&typo.body, &typo.display, &typo.bar] {
        if !is_valid_typography_font(val) {
            return None;
        }
    }
    let desc = pango::FontDescription::from_string(&typo.bar);
    let pts = f64::from(desc.size()) / f64::from(pango::SCALE);
    if desc.family().is_none() || !(8.0..=20.0).contains(&pts) {
        return None;
    }
    Some(typo)
}

fn is_valid_typography_font(value: &str) -> bool {
    let bytes = value.as_bytes();
    if bytes.is_empty() || bytes.len() > 80 {
        return false;
    }
    if !bytes[0].is_ascii_alphanumeric() {
        return false;
    }
    bytes
        .iter()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b' ' | b',' | b'.' | b'-'))
}

/// Parse `#RRGGBB` (or `#RRGGBBAA`, ignoring alpha) into `(r, g, b)` bytes.
pub fn parse_hex_rgb(hex: &str) -> Option<(u8, u8, u8)> {
    let raw = hex.strip_prefix('#')?;
    if raw.len() != 6 && raw.len() != 8 {
        return None;
    }
    if !raw.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let r = u8::from_str_radix(&raw[0..2], 16).ok()?;
    let g = u8::from_str_radix(&raw[2..4], 16).ok()?;
    let b = u8::from_str_radix(&raw[4..6], 16).ok()?;
    Some((r, g, b))
}

/// Parse `#RRGGBB` into normalized `[0.0, 1.0]` RGB channels.
pub fn parse_hex_rgb_f64(hex: &str) -> Option<(f64, f64, f64)> {
    let (r, g, b) = parse_hex_rgb(hex)?;
    Some((f64::from(r) / 255.0, f64::from(g) / 255.0, f64::from(b) / 255.0))
}

/// Relative WCAG luminance matching `theme_engine.luminance`.
pub fn luminance(hex: &str) -> f64 {
    let Some((r, g, b)) = parse_hex_rgb_f64(hex) else {
        return 0.0;
    };
    let lin = |x: f64| {
        if x <= 0.04045 {
            x / 12.92
        } else {
            ((x + 0.055) / 1.055).powf(2.4)
        }
    };
    0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
}

/// Keep the theme's preferred ink when it meets ordinary text contrast.
pub fn contrast_ink<'a>(background: &str, preferred: &'a str) -> &'a str {
    let bg = luminance(background) + 0.05;
    let fg = luminance(preferred) + 0.05;
    if bg.max(fg) / bg.min(fg) >= 4.5 {
        preferred
    } else if 1.05 / bg >= bg / 0.05 {
        "#ffffff"
    } else {
        "#000000"
    }
}

/// Format `#RRGGBB` + alpha as CSS `rgba(r, g, b, a.aaa)` matching `shell_material.py`.
pub fn rgba_css(hex: &str, alpha: f64) -> String {
    let (r, g, b) = parse_hex_rgb(hex).unwrap_or((0, 0, 0));
    format!("rgba({r}, {g}, {b}, {alpha:.3})")
}

/// Format `#RRGGBB` + alpha as compact CSS `rgba(r,g,b,a)` matching `surface_effects.py`.
pub fn rgba_compact(hex: &str, alpha: f64) -> String {
    let (r, g, b) = parse_hex_rgb(hex).unwrap_or((0, 0, 0));
    format!("rgba({r},{g},{b},{alpha})")
}

/// Register `assets/shell/icons` on the GTK display's default IconTheme.
pub fn register_icon_search_path(display: &gdk4::Display, assets_icons_dir: &Path) {
    let icon_theme = gtk4::IconTheme::for_display(display);
    icon_theme.add_search_path(assets_icons_dir);
}

/// Resolve a named shell icon (using compiled Dot SVGs or theme-owned SVGs),
/// matching `shell_icons.gicon()`.
pub fn resolve_icon(name: &str, palette: &Palette, themes_dir: &Path) -> gio::Icon {
    if is_safe_icon_name(name) {
        let mode = if palette.is_light() { "light" } else { "dark" };
        let stripped = name
            .strip_prefix("kanso-")
            .unwrap_or(name)
            .strip_suffix("-symbolic")
            .unwrap_or(name.strip_prefix("kanso-").unwrap_or(name));
        let filename = format!("{stripped}.svg");

        if let Some(shell_dir) = palette.icon_shell_dir.as_deref() {
            let custom = Path::new(shell_dir).join(&filename);
            if custom.is_file() {
                return gio::FileIcon::new(&gio::File::for_path(custom)).upcast();
            }
        }

        for tid in theme_asset_candidates(palette) {
            let asset = themes_dir.join(tid).join("icons").join(mode).join(&filename);
            if asset.is_file() {
                return gio::FileIcon::new(&gio::File::for_path(asset)).upcast();
            }
        }
    }
    gio::ThemedIcon::new(name).upcast()
}

/// Resolve the bar launcher button icon, matching `shell_preferences.launcher_gicon()`.
pub fn resolve_launcher_icon(
    prefs: &ShellPreferences,
    palette: &Palette,
    themes_dir: &Path,
) -> gio::Icon {
    if !prefs.launcher_custom_icon.is_empty() {
        let custom = expand_tilde(&prefs.launcher_custom_icon);
        if custom.is_file() {
            return gio::FileIcon::new(&gio::File::for_path(custom)).upcast();
        }
    }
    let mut icon = prefs.launcher_icon.as_str();
    if icon == "theme" {
        if palette.is_dot() {
            if let Some(shell_dir) = palette.icon_shell_dir.as_deref() {
                let compiled = Path::new(shell_dir).join("dot-emblem.svg");
                if compiled.is_file() {
                    return gio::FileIcon::new(&gio::File::for_path(compiled)).upcast();
                }
            }
            let tid = if palette.is_dot_spectrum() {
                "dot_spectrum"
            } else {
                "dot_mono"
            };
            let path = themes_dir.join(tid).join("emblem.svg");
            if path.is_file() {
                return gio::FileIcon::new(&gio::File::for_path(path)).upcast();
            }
        }
        for candidate in theme_asset_candidates(palette) {
            let dir = themes_dir.join(candidate);
            let light = palette.is_light().then_some("emblem-light.svg");
            for emblem in light.into_iter().chain(["emblem.svg"]) {
                let path = dir.join(emblem);
                if path.is_file() {
                    return gio::FileIcon::new(&gio::File::for_path(path)).upcast();
                }
            }
        }
        icon = "kanso";
    }
    let themed_name = if icon == "kanso" {
        "kanso-logo-symbolic".to_owned()
    } else {
        format!("kanso-{}-symbolic", icon.replace('_', "-"))
    };
    gio::ThemedIcon::new(&themed_name).upcast()
}

/// Ordered theme IDs that may own icon or launcher artwork.
pub fn theme_asset_candidates(palette: &Palette) -> Vec<&str> {
    let mut out = Vec::with_capacity(3);
    for candidate in [
        palette.theme.as_str(),
        palette.material.as_deref().unwrap_or(""),
    ] {
        if is_valid_theme_id(candidate) && !out.contains(&candidate) {
            out.push(candidate);
        }
    }
    if [
        palette.theme.as_str(),
        palette.material.as_deref().unwrap_or(""),
    ]
    .iter()
    .any(|value| Y2K_ASSETS.contains(value))
        && !out.contains(&"y2k")
    {
        out.push("y2k");
    }
    out
}

fn is_safe_icon_name(name: &str) -> bool {
    !name.is_empty()
        && name
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

fn sanitize_hex(val: Option<&Value>, out: &mut String) {
    if let Some(s) = val.and_then(|v| v.as_str())
        && parse_hex_rgb(s).is_some()
    {
        *out = s[..7].to_owned();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn palette_sanitization_and_light_detection() {
        let doc = json!({
            "bg": "#ffffff",
            "fg": "#0f2742ff",
            "primary": "not-a-color",
            "material": "y2k_light",
            "blur_size": 12,
            "surface_opacity": 0.85,
            "theme": "y2k_light"
        });
        let p = Palette::from_json_value(&doc);
        assert_eq!(p.bg, "#ffffff");
        assert_eq!(p.fg, "#0f2742");
        assert_eq!(p.primary, Palette::default().primary);
        assert_eq!(p.material.as_deref(), Some("y2k_light"));
        assert_eq!(p.blur_size, 12);
        assert!((p.surface_opacity - 0.85).abs() < 1e-9);
        assert_eq!(p.theme, "y2k_light");
        assert!(p.is_light());

        let dark = Palette::default();
        assert!(!dark.is_light());
    }

    #[test]
    fn palette_rejects_out_of_range_optional_fields() {
        let doc = json!({
            "material": "invalid",
            "blur_size": 99,
            "surface_opacity": 0.1,
            "theme": "../escape"
        });
        let p = Palette::from_json_value(&doc);
        assert_eq!(p.material, None);
        assert_eq!(p.blur_size, 7);
        assert!((p.surface_opacity - 1.0).abs() < 1e-9);
        assert_eq!(p.theme, "");
    }

    #[test]
    fn icon_resolution_y2k_vs_themed() {
        let repo_themes = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");

        let mut p = Palette::default();
        p.theme = "y2k".to_owned();
        p.material = Some("y2k_v2".to_owned());
        let icon = resolve_icon("kanso-wifi-symbolic", &p, &repo_themes);
        assert!(icon.is::<gio::FileIcon>());

        let mut p_sea = Palette::default();
        p_sea.theme = "sea_glass".to_owned();
        p_sea.material = Some("sea_glass".to_owned());
        let themed = resolve_icon("kanso-wifi-symbolic", &p_sea, &repo_themes);
        assert!(themed.is::<gio::ThemedIcon>());

        let launcher = resolve_launcher_icon(&ShellPreferences::default(), &p, &repo_themes);
        assert!(launcher.is::<gio::FileIcon>());

        let sea_launcher = resolve_launcher_icon(&ShellPreferences::default(), &p_sea, &repo_themes);
        let sea_themed = sea_launcher.downcast::<gio::ThemedIcon>().expect("themed launcher fallback");
        assert_eq!(sea_themed.names()[0].as_str(), "kanso-logo-symbolic");

        let mut cloud = Palette::default();
        cloud.theme = "cloud".to_owned();
        cloud.material = Some("cloud".to_owned());
        cloud.fg = "#0d1f47".to_owned();
        assert!(cloud.is_cloud());
        let cloud_icon = resolve_icon("kanso-wifi-symbolic", &cloud, &repo_themes);
        assert!(cloud_icon.is::<gio::FileIcon>());
        let cloud_launcher =
            resolve_launcher_icon(&ShellPreferences::default(), &cloud, &repo_themes);
        assert!(cloud_launcher.is::<gio::FileIcon>());
    }

    #[test]
    fn read_y2k_theme_json_typography() {
        let repo_themes = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");
        let typo = read_theme_typography("y2k", &repo_themes, None).expect("y2k typography");
        assert_eq!(typo.body, "Exo 2");
        assert_eq!(typo.display, "Audiowide");
        assert_eq!(typo.bar, "Audiowide Italic 10");

        let dot_typo = read_theme_typography("dot_mono", &repo_themes, None).expect("dot_mono typography");
        assert_eq!(dot_typo.body, "Inter");
        assert_eq!(dot_typo.display, "Doto");
        assert_eq!(dot_typo.bar, "Doto Black 15");

        let mut dot_p = Palette::default();
        dot_p.theme = "dot_mono".to_owned();
        dot_p.material = Some("dot_mono".to_owned());
        assert!(dot_p.is_dot());
        assert!(dot_p.is_dot_mono());
        assert!(!dot_p.is_dot_spectrum());
        let dot_launcher = resolve_launcher_icon(&ShellPreferences::default(), &dot_p, &repo_themes);
        assert!(dot_launcher.is::<gio::FileIcon>());

        let cloud = read_theme_typography("cloud", &repo_themes, None).expect("cloud typography");
        assert_eq!(cloud.body, "Plus Jakarta Sans");
        assert_eq!(cloud.display, "Fraunces");
        assert_eq!(cloud.bar, "Plus Jakarta Sans Semi-Bold 10");
    }
}
