//! Kanso OS installer palette loading and color utilities.
//!
//! Reads the active desktop palette from `~/.local/state/kanso/gtk-apps-theme.json`
//! and falls back to the luminous Y2K Air palette when running standalone in the
//! minimal kmscon boot environment.

use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ThemePalette {
    pub bg: String,
    pub surface: String,
    pub elevated: String,
    pub fg: String,
    pub fg_muted: String,
    pub primary: String,
    pub red: String,
    pub yellow: String,
    pub green: String,
    pub blue: String,
    pub is_light: bool,
    pub theme_id: String,
}

impl ThemePalette {
    /// Y2K Air dark fallback palette (matches `themes/y2k_air/palette.toml`).
    pub fn y2k_air_dark() -> Self {
        Self {
            bg: "#0a192c".to_string(),
            surface: "#132845".to_string(),
            elevated: "#1c385e".to_string(),
            fg: "#f4faff".to_string(),
            fg_muted: "#b2cee2".to_string(),
            primary: "#62d6f5".to_string(),
            red: "#ff7588".to_string(),
            yellow: "#fbd38d".to_string(),
            green: "#68d391".to_string(),
            blue: "#63b3ed".to_string(),
            is_light: false,
            theme_id: "y2k_air".to_string(),
        }
    }

    /// Y2K Air light fallback palette.
    pub fn y2k_air_light() -> Self {
        Self {
            bg: "#edf5fb".to_string(),
            surface: "#ffffff".to_string(),
            elevated: "#dfecf6".to_string(),
            fg: "#0d2238".to_string(),
            fg_muted: "#44627c".to_string(),
            primary: "#0d7ea8".to_string(),
            red: "#c23b50".to_string(),
            yellow: "#9a6c16".to_string(),
            green: "#1f7d4c".to_string(),
            blue: "#2563eb".to_string(),
            is_light: true,
            theme_id: "y2k_air".to_string(),
        }
    }

    /// Load the active user theme palette, falling back to Y2K Air dark.
    pub fn load_active() -> Self {
        let Some(state_dir) = user_state_dir() else {
            return Self::y2k_air_dark();
        };
        Self::load_from_state_dir(&state_dir)
    }

    /// Load palette from an explicit Kanso state directory.
    pub fn load_from_state_dir(state_dir: &Path) -> Self {
        let mode_is_light = fs::read_to_string(state_dir.join("appearance-mode"))
            .map(|s| s.trim().eq_ignore_ascii_case("light"))
            .unwrap_or(false);
        let mut palette = if mode_is_light {
            Self::y2k_air_light()
        } else {
            Self::y2k_air_dark()
        };

        let json_path = state_dir.join("gtk-apps-theme.json");
        let Ok(raw) = fs::read_to_string(json_path) else {
            return palette;
        };
        let Ok(value) = serde_json::from_str::<serde_json::Value>(&raw) else {
            return palette;
        };
        let Some(obj) = value.as_object() else {
            return palette;
        };

        let pick = |key: &str, target: &mut String| {
            if let Some(s) = obj.get(key).and_then(|v| v.as_str())
                && is_hex_color(s)
            {
                *target = s.to_string();
            }
        };
        pick("bg", &mut palette.bg);
        pick("surface", &mut palette.surface);
        pick("elevated", &mut palette.elevated);
        pick("fg", &mut palette.fg);
        pick("fg-muted", &mut palette.fg_muted);
        pick("primary", &mut palette.primary);
        pick("red", &mut palette.red);
        pick("yellow", &mut palette.yellow);
        pick("green", &mut palette.green);
        pick("blue", &mut palette.blue);
        if let Some(id) = obj.get("theme").and_then(|v| v.as_str()) {
            palette.theme_id = id.to_string();
        }
        palette.is_light = relative_luminance(&palette.bg) > 0.35;
        palette
    }

    /// Return high-contrast ink hex color suitable for placing on `bg_hex`.
    pub fn ink_on(&self, bg_hex: &str) -> &'static str {
        if relative_luminance(bg_hex) > 0.35 {
            "#081523"
        } else {
            "#f8fcff"
        }
    }
}

/// Resolve `~/.local/state/kanso` using environment variables (never hardcoded home paths).
pub fn user_state_dir() -> Option<PathBuf> {
    if let Ok(xdg) = std::env::var("XDG_STATE_HOME")
        && !xdg.is_empty()
    {
        return Some(PathBuf::from(xdg).join("kanso"));
    }
    let home = std::env::var("HOME").ok()?;
    if home.is_empty() {
        return None;
    }
    Some(PathBuf::from(home).join(".local").join("state").join("kanso"))
}

pub fn is_hex_color(value: &str) -> bool {
    let trimmed = value.strip_prefix('#').unwrap_or(value);
    trimmed.len() == 6 && trimmed.bytes().all(|b| b.is_ascii_hexdigit())
}

pub fn parse_hex_rgb(hex: &str) -> (u8, u8, u8) {
    let cleaned = hex.trim().strip_prefix('#').unwrap_or(hex.trim());
    if cleaned.len() < 6 {
        return (10, 25, 44);
    }
    let r = u8::from_str_radix(&cleaned[0..2], 16).unwrap_or(10);
    let g = u8::from_str_radix(&cleaned[2..4], 16).unwrap_or(25);
    let b = u8::from_str_radix(&cleaned[4..6], 16).unwrap_or(44);
    (r, g, b)
}

pub fn parse_hex_rgb_f64(hex: &str) -> (f64, f64, f64) {
    let (r, g, b) = parse_hex_rgb(hex);
    (f64::from(r) / 255.0, f64::from(g) / 255.0, f64::from(b) / 255.0)
}

pub fn rgba_css(hex: &str, alpha: f64) -> String {
    let (r, g, b) = parse_hex_rgb(hex);
    format!("rgba({r}, {g}, {b}, {alpha:.3})")
}

pub fn relative_luminance(hex: &str) -> f64 {
    let (r, g, b) = parse_hex_rgb_f64(hex);
    let linearize = |c: f64| {
        if c <= 0.04045 {
            c / 12.92
        } else {
            ((c + 0.055) / 1.055).powf(2.4)
        }
    };
    0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn loads_palette_json_and_computes_contrast() {
        let dir = std::env::temp_dir().join(format!("kanso-theme-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&dir).expect("mkdir");
        fs::write(
            dir.join("gtk-apps-theme.json"),
            r##"{"bg":"#102529","primary":"#77dfbf","theme":"sea_glass"}"##,
        )
        .expect("write");
        let loaded = ThemePalette::load_from_state_dir(&dir);
        assert_eq!(loaded.bg, "#102529");
        assert_eq!(loaded.primary, "#77dfbf");
        assert_eq!(loaded.theme_id, "sea_glass");
        assert!(!loaded.is_light);
        assert_eq!(loaded.ink_on("#62d6f5"), "#081523");
        assert_eq!(loaded.ink_on("#0a192c"), "#f8fcff");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn fallback_palette_valid_hex() {
        let dark = ThemePalette::y2k_air_dark();
        assert!(is_hex_color(&dark.bg));
        assert!(is_hex_color(&dark.primary));
        assert!(!dark.is_light);

        let light = ThemePalette::y2k_air_light();
        assert!(is_hex_color(&light.bg));
        assert!(light.is_light);
    }
}
