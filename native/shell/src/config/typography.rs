//! Process-local Fontconfig registration, PangoFT2 font map invalidation, and font CSS.

use std::collections::HashSet;
use std::ffi::{CString, c_char, c_int, c_void};
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

use pango::glib;
use pango::glib::translate::{IntoGlib, ToGlibPtr};
use pango::prelude::*;

use crate::config::preferences::ShellPreferences;
use crate::config::theme::{Palette, read_theme_typography, resolve_theme_dir};

unsafe extern "C" {
    fn FcConfigGetCurrent() -> *mut c_void;
    fn FcConfigAppFontAddFile(config: *mut c_void, file: *const c_char) -> c_int;
    fn pango_fc_font_map_config_changed(fcfontmap: *mut c_void);
}

static GLOBAL_FONTS: OnceLock<Mutex<ThemeFonts>> = OnceLock::new();

/// Tracks process-local Fontconfig registrations so theme reloads never register duplicate TTFs.
#[derive(Debug, Default)]
pub struct ThemeFonts {
    registered_themes: HashSet<String>,
    registered_files: HashSet<PathBuf>,
}

impl ThemeFonts {
    pub fn new() -> Self {
        Self::default()
    }

    /// Register private theme fonts for `palette.theme` if not already registered.
    /// Returns `true` if any new font files were added to Fontconfig.
    pub fn register_for_palette(
        &mut self,
        palette: &Palette,
        themes_dir: &Path,
        state_themes_dir: Option<&Path>,
    ) -> bool {
        let theme = palette.theme.as_str();
        if theme.is_empty() || self.registered_themes.contains(theme) {
            return false;
        }
        if read_theme_typography(theme, themes_dir, state_themes_dir).is_none() {
            return false;
        }
        let Some(dir) = resolve_theme_dir(theme, themes_dir, state_themes_dir) else {
            return false;
        };
        let fonts_dir = dir.join("fonts");
        let mut ttf_files = Vec::new();
        collect_ttf_files(&fonts_dir, &mut ttf_files);
        ttf_files.sort();

        let config = unsafe { FcConfigGetCurrent() };
        if config.is_null() {
            return false;
        }

        let mut added_any = false;
        for file in ttf_files {
            if self.registered_files.contains(&file) {
                continue;
            }
            let Ok(c_path) = CString::new(file.as_os_str().as_bytes()) else {
                continue;
            };
            let ok = unsafe { FcConfigAppFontAddFile(config, c_path.as_ptr()) };
            if ok != 0 {
                self.registered_files.insert(file);
                added_any = true;
            }
        }

        if added_any {
            invalidate_pango_fc_font_map();
        }
        self.registered_themes.insert(theme.to_owned());
        added_any
    }

    pub fn is_theme_registered(&self, theme: &str) -> bool {
        self.registered_themes.contains(theme)
    }

    pub fn registered_file_count(&self) -> usize {
        self.registered_files.len()
    }
}

/// Register private theme fonts using the process-wide singleton cache.
pub fn register_global(
    palette: &Palette,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> bool {
    let lock = GLOBAL_FONTS.get_or_init(|| Mutex::new(ThemeFonts::new()));
    let mut guard = match lock.lock() {
        Ok(g) => g,
        Err(poisoned) => poisoned.into_inner(),
    };
    guard.register_for_palette(palette, themes_dir, state_themes_dir)
}

fn invalidate_pango_fc_font_map() {
    let fontmap = pangocairo::FontMap::default();
    if let Some(fc_type) = glib::Type::from_name("PangoFcFontMap")
        && fontmap.type_().is_a(fc_type)
    {
        let ptr: *mut pango::ffi::PangoFontMap = fontmap.to_glib_none().0;
        if !ptr.is_null() {
            unsafe {
                pango_fc_font_map_config_changed(ptr.cast::<c_void>());
            }
        }
    }
}

fn collect_ttf_files(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() {
            collect_ttf_files(&path, out);
        } else if path
            .extension()
            .and_then(|e| e.to_str())
            .is_some_and(|ext| ext.eq_ignore_ascii_case("ttf"))
        {
            out.push(path);
        }
    }
}

/// Return the effective bar font string (`shell_typography.bar_font`).
pub fn bar_font_string(
    palette: &Palette,
    prefs: &ShellPreferences,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> String {
    if prefs.font == "theme" {
        read_theme_typography(&palette.theme, themes_dir, state_themes_dir)
            .map(|t| t.bar)
            .unwrap_or_else(|| "Sans 11".to_owned())
    } else {
        prefs.font.clone()
    }
}

/// Parse the effective bar font into a `pango::FontDescription`.
pub fn bar_font(
    palette: &Palette,
    prefs: &ShellPreferences,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> pango::FontDescription {
    let spec = bar_font_string(palette, prefs, themes_dir, state_themes_dir);
    pango::FontDescription::from_string(&spec)
}

/// Format a `pango::FontDescription` as CSS `font-family`, `font-size`, `font-weight`, `font-style`.
pub fn css_font_props(font: &pango::FontDescription) -> String {
    let family_raw = font.family().map(|s| s.to_string()).unwrap_or_else(|| "Sans".to_owned());
    let family = serde_json::to_string(&family_raw).unwrap_or_else(|_| "\"Sans\"".to_owned());
    let size = f64::from(font.size()) / f64::from(pango::SCALE);
    let unit = if font.is_size_absolute() { "px" } else { "pt" };
    let weight = font.weight().into_glib();
    let style = if font.style() != pango::Style::Normal {
        "italic"
    } else {
        "normal"
    };
    format!(
        "font-family: {family}; font-size: {size}{unit}; font-weight: {weight}; font-style: {style};"
    )
}

/// Generate window/title typography CSS (`shell_typography.css`).
pub fn typography_css(
    palette: &Palette,
    themes_dir: &Path,
    state_themes_dir: Option<&Path>,
) -> String {
    let Some(typo) = read_theme_typography(&palette.theme, themes_dir, state_themes_dir) else {
        return String::new();
    };
    let body = serde_json::to_string(&typo.body).unwrap_or_else(|_| "\"Sans\"".to_owned());
    let display = serde_json::to_string(&typo.display).unwrap_or_else(|_| "\"Sans\"".to_owned());
    // Label headroom (shared with scripts/shell_typography.py): bundled
    // rounded fonts reach within ~1px of the Pango layout top at small
    // sizes; containers allocating slightly less than natural height then
    // slice glyph tops. 1.3 leading + 1px vertical padding keeps ink clear
    // of allocation edges in every shell surface.
    const LABEL_HEADROOM: &str = "label { line-height: 1.3; padding-top: 1px; padding-bottom: 1px; }\n";
    if typo.display == "Doto" || palette.is_dot() {
        format!(
            "\nwindow {{ font-family: {body}, sans-serif; }}\n.page-title, .title, .charge-value, .header-title, .section-title, .notification-title {{ font-family: {display}, sans-serif; font-weight: 900; letter-spacing: 0.4px; }}\n{LABEL_HEADROOM}"
        )
    } else {
        let display_weight = if matches!(typo.display.as_str(), "Fraunces" | "Fredoka") {
            600
        } else {
            400
        };
        format!(
            "\nwindow {{ font-family: {body}, sans-serif; }}\n.page-title, .title, .charge-value {{ font-family: {display}, sans-serif; font-weight: {display_weight}; }}\n{LABEL_HEADROOM}"
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fontconfig_and_pangoft2_symbols_link() {
        let cfg = unsafe { FcConfigGetCurrent() };
        assert!(!cfg.is_null());
        let _fn_ptr: unsafe extern "C" fn(*mut c_void) = pango_fc_font_map_config_changed;
    }

    #[test]
    fn theme_fonts_register_and_deduplicate() {
        let repo_themes = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");
        let mut p = Palette::default();
        p.theme = "y2k".to_owned();

        let mut fonts = ThemeFonts::new();
        assert!(fonts.register_for_palette(&p, &repo_themes, None));
        let count = fonts.registered_file_count();
        assert!(count >= 2);
        // Second call for the same theme must be a no-op.
        assert!(!fonts.register_for_palette(&p, &repo_themes, None));
        assert_eq!(fonts.registered_file_count(), count);
    }

    #[test]
    fn bar_font_and_typography_css_generation() {
        let repo_themes = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../themes")
            .canonicalize()
            .expect("themes dir");
        let mut p = Palette::default();
        p.theme = "y2k".to_owned();
        let prefs = ShellPreferences::default();

        let desc = bar_font(&p, &prefs, &repo_themes, None);
        let props = css_font_props(&desc);
        assert!(props.contains("\"Audiowide\""));
        assert!(props.contains("10pt"));
        assert!(props.contains("font-style: italic;"));

        let css = typography_css(&p, &repo_themes, None);
        assert!(css.contains("\"Exo 2\", sans-serif"));
        assert!(css.contains("\"Audiowide\", sans-serif"));
    }
}
