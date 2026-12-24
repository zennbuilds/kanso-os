//! Shell preferences, companion defaults, and notification duration parsing.

use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const APP_ID: &str = "org.kanso_os.Shell";
pub const DEFAULT_POPUP_DURATION_MS: u32 = 4500;
pub const MIN_POPUP_DURATION_MS: u32 = 1000;
pub const MAX_POPUP_DURATION_MS: u32 = 30_000;

pub const LAUNCHER_ICONS: &[&str] = &["theme", "kanso", "shooting_star", "orbit", "spark", "search"];
pub const BATTERY_LAYOUTS: &[&str] = &["beside", "icon", "inside"];
pub const LAYOUTS: &[&str] = &["pills", "continuous"];
pub const STYLES: &[&str] = &["sea_glass", "glass", "solid", "minimal"];
pub const CORNERS: &[&str] = &["rounded", "square"];
pub const PROVIDERS: &[&str] = &["custom"];
pub const COMPANION_PERSONALITIES: &[&str] = &["playful", "calm", "concise"];
pub const COMPANION_THINKING_ORBS: &[&str] = &["ribbon", "braid", "wave", "ring"];
pub const COMPANION_AVATARS: &[&str] = &["mochi", "mug", "bot"];

const BAR_ACTIONS: &[&str] = &[
    "launcher", "workspaces", "context", "tray", "cpu", "power", "awake", "night", "bluetooth",
    "network", "sound", "notifications", "clock", "charging_mode",
];

pub const FINE_TUNE_KEYS: &[&str] = &[
    "icon_size",
    "launcher_icon_size",
    "pill_padding",
    "pill_padding_h",
    "outline_width",
    "outline_strength",
    "margins",
];

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum BarPosition {
    #[default]
    Top,
    Left,
    Bottom,
    Right,
}

impl BarPosition {
    pub fn is_vertical(self) -> bool {
        matches!(self, Self::Left | Self::Right)
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Top => "top",
            Self::Left => "left",
            Self::Bottom => "bottom",
            Self::Right => "right",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Margins {
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
    pub left: i32,
}

impl Default for Margins {
    fn default() -> Self {
        Self {
            top: 10,
            right: 12,
            bottom: 14,
            left: 12,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CustomModule {
    pub label: String,
    pub command: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct ShellPreferences {
    pub provider: String,
    pub style: String,
    pub contour: bool,
    pub modules: Vec<CustomModule>,
    pub action_layout: Option<[Vec<String>; 3]>,
    pub launcher_icon: String,
    pub launcher_custom_icon: String,
    pub keep_awake_lid: bool,
    pub battery_layout: String,
    pub layout: String,
    pub position: BarPosition,
    pub show_on_all_displays: bool,
    pub visible_displays: Option<Vec<String>>,
    pub display_positions: BTreeMap<String, BarPosition>,
    pub corners: String,
    pub shadow: bool,
    pub margins: Margins,
    pub font: String,
    pub night_strength: i32,
    pub icon_size: i32,
    pub launcher_icon_size: i32,
    pub pill_padding: i32,
    pub pill_padding_h: i32,
    pub bar_transparency: i32,
    pub blur_size: i32,
    pub outline_width: i32,
    pub outline_strength: i32,
    pub translucent: bool,
    pub transparency: i32,
    pub status_led: bool,
    pub fine_tune: bool,
    pub notification_duration: u32,
}

impl Default for ShellPreferences {
    fn default() -> Self {
        Self {
            provider: "custom".to_owned(),
            style: "sea_glass".to_owned(),
            contour: true,
            modules: Vec::new(),
            action_layout: None,
            launcher_icon: "theme".to_owned(),
            launcher_custom_icon: String::new(),
            keep_awake_lid: false,
            battery_layout: "inside".to_owned(),
            layout: "pills".to_owned(),
            position: BarPosition::Top,
            show_on_all_displays: true,
            visible_displays: None,
            display_positions: BTreeMap::new(),
            corners: "rounded".to_owned(),
            shadow: true,
            margins: Margins::default(),
            font: "theme".to_owned(),
            night_strength: 60,
            icon_size: 22,
            launcher_icon_size: 28,
            pill_padding: 7,
            pill_padding_h: 14,
            bar_transparency: 30,
            blur_size: 7,
            outline_width: 2,
            outline_strength: 55,
            translucent: true,
            transparency: 30,
            status_led: true,
            fine_tune: false,
            notification_duration: DEFAULT_POPUP_DURATION_MS,
        }
    }
}

fn valid_connector(name: &str) -> bool {
    !name.is_empty() && name.len() <= 128
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
}

impl ShellPreferences {
    pub fn position_for_display(&self, connector: &str) -> BarPosition {
        self.display_positions.get(connector).copied().unwrap_or(self.position)
    }

    pub fn shows_on_display(&self, connector: &str) -> bool {
        self.show_on_all_displays
            || self.visible_displays.as_ref().is_none_or(|names| names.iter().any(|name| name == connector))
    }


    /// Validate a JSON object representing `preferences.json["shell"]`, applying defaults
    /// and matching `shell_preferences.validate()` semantics.
    pub fn validate_value(value: &Value) -> Result<Self, String> {
        let obj = value
            .as_object()
            .ok_or_else(|| "Invalid bar settings.".to_owned())?;

        let defaults = Self::default();
        let mut settings = defaults.clone();

        if let Some(v) = obj.get("provider") {
            settings.provider = v
                .as_str()
                .ok_or_else(|| "Choose an available bar appearance.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("style") {
            settings.style = v
                .as_str()
                .ok_or_else(|| "Choose an available bar appearance.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("contour") {
            settings.contour = v
                .as_bool()
                .ok_or_else(|| "Choose an available bar appearance.".to_owned())?;
        }
        if let Some(v) = obj.get("launcher_icon") {
            settings.launcher_icon = v
                .as_str()
                .ok_or_else(|| "Choose an available launcher icon and lid behavior.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("keep_awake_lid") {
            settings.keep_awake_lid = v
                .as_bool()
                .ok_or_else(|| "Choose an available launcher icon and lid behavior.".to_owned())?;
        }
        if let Some(v) = obj.get("launcher_custom_icon") {
            settings.launcher_custom_icon = v
                .as_str()
                .ok_or_else(|| "Choose an absolute SVG or PNG icon path.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("battery_layout") {
            settings.battery_layout = v
                .as_str()
                .ok_or_else(|| "Choose an available battery layout and bar shape.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("position") {
            settings.position = serde_json::from_value(v.clone())
                .map_err(|_| "Choose Top, Left, Bottom, or Right for the bar.".to_owned())?;
        }
        if let Some(v) = obj.get("show_on_all_displays") {
            settings.show_on_all_displays = v.as_bool()
                .ok_or_else(|| "Choose valid displays for the bar.".to_owned())?;
        }
        if let Some(v) = obj.get("visible_displays") {
            settings.visible_displays = serde_json::from_value(v.clone())
                .map_err(|_| "Choose valid displays for the bar.".to_owned())?;
            if let Some(names) = &settings.visible_displays {
                let mut unique = HashSet::new();
                if !names.iter().all(|name| valid_connector(name) && unique.insert(name)) {
                    return Err("Choose valid displays for the bar.".to_owned());
                }
            }
        }
        if let Some(v) = obj.get("display_positions") {
            settings.display_positions = serde_json::from_value(v.clone())
                .map_err(|_| "Choose a valid bar position for each display.".to_owned())?;
            if !settings.display_positions.keys().all(|name| valid_connector(name)) {
                return Err("Choose a valid bar position for each display.".to_owned());
            }
        }
        if let Some(v) = obj.get("layout") {
            settings.layout = v
                .as_str()
                .ok_or_else(|| "Choose an available battery layout and bar shape.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("corners") {
            settings.corners = v
                .as_str()
                .ok_or_else(|| "Choose an available battery layout and bar shape.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("shadow") {
            settings.shadow = v
                .as_bool()
                .ok_or_else(|| "Choose an available battery layout and bar shape.".to_owned())?;
        }
        if let Some(v) = obj.get("margins") {
            let m_obj = v
                .as_object()
                .ok_or_else(|| "Bar margins must be between 0 and 100 pixels.".to_owned())?;
            if m_obj.len() != 4
                || !m_obj.contains_key("top")
                || !m_obj.contains_key("right")
                || !m_obj.contains_key("bottom")
                || !m_obj.contains_key("left")
            {
                return Err("Bar margins must be between 0 and 100 pixels.".to_owned());
            }
            settings.margins = Margins {
                top: exact_int(&m_obj["top"], "Bar margins must be between 0 and 100 pixels.")?,
                right: exact_int(&m_obj["right"], "Bar margins must be between 0 and 100 pixels.")?,
                bottom: exact_int(
                    &m_obj["bottom"],
                    "Bar margins must be between 0 and 100 pixels.",
                )?,
                left: exact_int(&m_obj["left"], "Bar margins must be between 0 and 100 pixels.")?,
            };
        }
        if let Some(v) = obj.get("font") {
            settings.font = v
                .as_str()
                .ok_or_else(|| "Choose a valid bar font.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("night_strength") {
            settings.night_strength =
                exact_int(v, "Night light strength must be between 0 and 100.")?;
        }
        if let Some(v) = obj.get("outline_width") {
            settings.outline_width =
                exact_int(v, "Outline width must be 1–4 pixels and contrast 10–100%.")?;
        }
        if let Some(v) = obj.get("outline_strength") {
            settings.outline_strength =
                exact_int(v, "Outline width must be 1–4 pixels and contrast 10–100%.")?;
        }
        if let Some(v) = obj.get("translucent") {
            settings.translucent = v
                .as_bool()
                .ok_or_else(|| "Transparency must be between 0 and 70%.".to_owned())?;
        }
        if let Some(v) = obj.get("transparency") {
            settings.transparency = exact_int(v, "Transparency must be between 0 and 70%.")?;
        }
        if let Some(v) = obj.get("bar_transparency") {
            settings.bar_transparency =
                exact_int(v, "Bar transparency must be between 0 and 70%.")?;
        }
        if let Some(v) = obj.get("icon_size") {
            settings.icon_size = exact_int(v, SIZE_ERR)?;
        }
        if let Some(v) = obj.get("launcher_icon_size") {
            settings.launcher_icon_size = exact_int(v, SIZE_ERR)?;
        }
        if let Some(v) = obj.get("pill_padding") {
            settings.pill_padding = exact_int(v, SIZE_ERR)?;
        }
        if let Some(v) = obj.get("pill_padding_h") {
            settings.pill_padding_h = exact_int(v, SIZE_ERR)?;
        } else if obj.contains_key("pill_padding") {
            settings.pill_padding_h = (settings.pill_padding * 2).clamp(4, 32);
        }
        if let Some(v) = obj.get("blur_size") {
            settings.blur_size = exact_int(v, "Background blur must be between 0 and 20.")?;
        }
        if let Some(v) = obj.get("status_led") {
            settings.status_led = v
                .as_bool()
                .ok_or_else(|| "Status LED setting must be true or false.".to_owned())?;
        }
        if let Some(v) = obj.get("fine_tune") {
            settings.fine_tune = v
                .as_bool()
                .ok_or_else(|| "Fine-tune setting must be true or false.".to_owned())?;
        }
        if let Some(v) = obj.get("modules") {
            let arr = v
                .as_array()
                .ok_or_else(|| "Add up to eight custom bar actions.".to_owned())?;
            if arr.len() > 8 {
                return Err("Add up to eight custom bar actions.".to_owned());
            }
            let mut mods = Vec::with_capacity(arr.len());
            for item in arr {
                let m = item
                    .as_object()
                    .ok_or_else(|| "Use a bar action name of 1–24 characters.".to_owned())?;
                let label = m
                    .get("label")
                    .and_then(|x| x.as_str())
                    .ok_or_else(|| "Use a bar action name of 1–24 characters.".to_owned())?;
                let cmd_arr = m
                    .get("command")
                    .and_then(|x| x.as_array())
                    .ok_or_else(|| "Enter a command for the bar action.".to_owned())?;
                let mut command = Vec::with_capacity(cmd_arr.len());
                for arg in cmd_arr {
                    let s = arg
                        .as_str()
                        .ok_or_else(|| "Enter a command for the bar action.".to_owned())?;
                    command.push(s.to_owned());
                }
                mods.push(CustomModule {
                    label: label.to_owned(),
                    command,
                });
            }
            settings.modules = mods;
        }

        if let Some(layout) = obj.get("action_layout") {
            settings.action_layout = serde_json::from_value(layout.clone())
                .map_err(|_| "Choose an action list for each of the three bar positions.".to_owned())?;
        }

        if !obj.contains_key("fine_tune") {
            settings.fine_tune = settings.has_custom_tuning_raw();
        }
        if let Some(v) = obj.get("notification_duration") {
            let ms = exact_int(v, "Choose a notification duration between 1 and 30 seconds.")?;
            settings.notification_duration = u32::try_from(ms)
                .map_err(|_| "Choose a notification duration between 1 and 30 seconds.".to_owned())?;
        }

        settings.validate()
    }

    /// Validate all fields on an already-constructed `ShellPreferences`.
    pub fn validate(self) -> Result<Self, String> {
        if !PROVIDERS.contains(&self.provider.as_str()) || !STYLES.contains(&self.style.as_str()) {
            return Err("Choose an available bar appearance.".to_owned());
        }
        if !LAUNCHER_ICONS.contains(&self.launcher_icon.as_str()) {
            return Err("Choose an available launcher icon and lid behavior.".to_owned());
        }
        let custom = &self.launcher_custom_icon;
        if custom.chars().count() > 2048 || custom.contains('\0') {
            return Err("Choose an absolute SVG or PNG icon path.".to_owned());
        }
        if !custom.is_empty() {
            let expanded = expand_tilde(custom);
            let ext_ok = expanded
                .extension()
                .and_then(|e| e.to_str())
                .map(|e| matches!(e.to_ascii_lowercase().as_str(), "svg" | "png"))
                .unwrap_or(false);
            if !expanded.is_absolute() || !ext_ok {
                return Err("Choose an absolute SVG or PNG icon path.".to_owned());
            }
        }
        if !BATTERY_LAYOUTS.contains(&self.battery_layout.as_str())
            || !LAYOUTS.contains(&self.layout.as_str())
            || !CORNERS.contains(&self.corners.as_str())
        {
            return Err("Choose an available battery layout and bar shape.".to_owned());
        }
        for v in [
            self.margins.top,
            self.margins.right,
            self.margins.bottom,
            self.margins.left,
        ] {
            if !(0..=100).contains(&v) {
                return Err("Bar margins must be between 0 and 100 pixels.".to_owned());
            }
        }
        if self.font.trim().is_empty()
            || self.font.chars().count() > 160
            || self.font.chars().any(|c| (c as u32) < 32)
        {
            return Err("Choose a valid bar font.".to_owned());
        }
        if self.font != "theme" {
            let desc = pango::FontDescription::from_string(&self.font);
            let pts = f64::from(desc.size()) / f64::from(pango::SCALE);
            if desc.family().is_none() || !(8.0..=20.0).contains(&pts) {
                return Err("Choose a bar font between 8 and 20 points.".to_owned());
            }
        }
        if !(0..=100).contains(&self.night_strength) {
            return Err("Night light strength must be between 0 and 100.".to_owned());
        }
        if !(1..=4).contains(&self.outline_width) || !(10..=100).contains(&self.outline_strength) {
            return Err("Outline width must be 1–4 pixels and contrast 10–100%.".to_owned());
        }
        if !(0..=70).contains(&self.transparency) {
            return Err("Transparency must be between 0 and 70%.".to_owned());
        }
        if !(0..=70).contains(&self.bar_transparency) {
            return Err("Bar transparency must be between 0 and 70%.".to_owned());
        }
        if !(16..=32).contains(&self.icon_size)
            || !(20..=40).contains(&self.launcher_icon_size)
            || !(2..=16).contains(&self.pill_padding)
            || !(4..=32).contains(&self.pill_padding_h)
        {
            return Err(SIZE_ERR.to_owned());
        }
        if !(0..=20).contains(&self.blur_size) {
            return Err("Background blur must be between 0 and 20.".to_owned());
        }
        if !(MIN_POPUP_DURATION_MS..=MAX_POPUP_DURATION_MS).contains(&self.notification_duration) {
            return Err("Choose a notification duration between 1 and 30 seconds.".to_owned());
        }
        if self.modules.len() > 8 {
            return Err("Add up to eight custom bar actions.".to_owned());
        }
        for module in &self.modules {
            let label_len = module.label.chars().count();
            if !(1..=24).contains(&label_len) || module.label.chars().any(|c| (c as u32) < 32) {
                return Err("Use a bar action name of 1–24 characters.".to_owned());
            }
            if module.command.is_empty()
                || module.command.len() > 32
                || module
                    .command
                    .iter()
                    .any(|arg| arg.is_empty() || arg.contains('\0') || arg.chars().count() > 2048)
            {
                return Err("Enter a command for the bar action.".to_owned());
            }
        }
        if let Some(layout) = &self.action_layout {
            let mut available: HashSet<String> = BAR_ACTIONS.iter().map(|id| (*id).to_owned()).collect();
            available.extend((0..self.modules.len()).map(|index| format!("custom:{index}")));
            if layout.iter().flatten().any(|action| !available.remove(action)) {
                return Err("Each bar action can appear once.".to_owned());
            }
        }
        Ok(self)
    }

    pub fn with_theme(mut self, theme: &str) -> Self {
        if matches!(theme, "catppuccin_mocha" | "catppuccin_macchiato" | "catppuccin_frappe") {
            self.translucent = false;
        }
        self.style = match theme {
            "" => return self,
            "sea_glass" => "sea_glass",
            "liquid_glass" => "glass",
            _ => "solid",
        }.to_owned();
        self
    }

    pub fn bar_actions(&self) -> [Vec<String>; 3] {
        self.bar_actions_at(self.position)
    }

    pub fn bar_actions_at(&self, position: BarPosition) -> [Vec<String>; 3] {
        if let Some(layout) = &self.action_layout {
            return layout.clone();
        }
        let mut start = vec!["launcher".to_owned(), "workspaces".to_owned()];
        start.extend((0..self.modules.len()).map(|index| format!("custom:{index}")));
        let mut end = [
            "power", "cpu", "awake", "night", "bluetooth", "network", "sound", "notifications", "tray",
        ].map(str::to_owned).to_vec();
        let last = if position.is_vertical() {
            ["charging_mode", "clock"]
        } else {
            ["clock", "charging_mode"]
        };
        end.extend(last.map(str::to_owned));
        [start, vec!["context".to_owned()], end]
    }

    fn has_custom_tuning_raw(&self) -> bool {
        let d = Self::default();
        self.icon_size != d.icon_size
            || self.launcher_icon_size != d.launcher_icon_size
            || self.pill_padding != d.pill_padding
            || self.pill_padding_h != d.pill_padding_h
            || self.outline_width != d.outline_width
            || self.outline_strength != d.outline_strength
            || self.margins != d.margins
    }

    /// Return whether any fine-tune proportion key differs from defaults.
    pub fn has_custom_tuning(value: &Value) -> Result<bool, String> {
        let settings = Self::validate_value(value)?;
        Ok(settings.has_custom_tuning_raw())
    }

    /// Return active bar settings: stock proportions in Curated mode, custom values in Fine-tune mode.
    pub fn effective(self) -> Self {
        if self.fine_tune {
            return self;
        }
        let d = Self::default();
        Self {
            icon_size: d.icon_size,
            launcher_icon_size: d.launcher_icon_size,
            pill_padding: d.pill_padding,
            pill_padding_h: d.pill_padding_h,
            outline_width: d.outline_width,
            outline_strength: d.outline_strength,
            margins: d.margins,
            ..self
        }
    }

    /// Validate JSON and return active effective settings.
    pub fn effective_value(value: &Value) -> Result<Self, String> {
        Ok(Self::validate_value(value)?.effective())
    }

    /// Read `settings/preferences.json` and return effective shell preferences.
    pub fn read_from_path(path: &Path) -> Result<Self, String> {
        let text =
            std::fs::read_to_string(path).map_err(|e| format!("Failed to read {}: {e}", path.display()))?;
        let doc: Value = serde_json::from_str(&text)
            .map_err(|e| format!("Failed to parse {}: {e}", path.display()))?;
        let shell_val = doc
            .get("shell")
            .cloned()
            .unwrap_or_else(|| Value::Object(serde_json::Map::new()));
        Self::effective_value(&shell_val)
    }

    /// Read `settings/preferences.json` falling back to validated defaults if missing or corrupt.
    pub fn read_or_default(path: &Path) -> Self {
        Self::read_from_path(path).unwrap_or_else(|_| Self::default().effective())
    }
}

/// Whether reloading preferences requires rebuilding bar windows instead of in-place updates.
pub fn is_structural_change(old: &ShellPreferences, new: &ShellPreferences) -> bool {
    old.position != new.position
        || old.layout != new.layout
        || old.style != new.style
        || old.corners != new.corners
        || old.contour != new.contour
        || old.shadow != new.shadow
        || old.battery_layout != new.battery_layout
        || old.modules != new.modules
        || old.action_layout != new.action_layout
        || old.translucent != new.translucent
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct CompanionPreferences {
    pub enabled: bool,
    pub name: String,
    pub personality: String,
    pub hover: bool,
    pub memory: bool,
    pub context: bool,
    pub show_usage: bool,
    pub adaptive: bool,
    pub spoken_replies: bool,
    pub thinking_orb: String,
    pub avatar: String,
}

impl Default for CompanionPreferences {
    fn default() -> Self {
        Self {
            enabled: false,
            name: "Mochi".to_owned(),
            personality: "playful".to_owned(),
            hover: false,
            memory: true,
            context: false,
            show_usage: false,
            adaptive: true,
            spoken_replies: false,
            thinking_orb: "ribbon".to_owned(),
            avatar: "mochi".to_owned(),
        }
    }
}

impl CompanionPreferences {
    pub fn validate_value(value: &Value) -> Result<Self, String> {
        let obj = value
            .as_object()
            .ok_or_else(|| "Invalid companion settings.".to_owned())?;
        let mut settings = Self::default();
        if let Some(v) = obj.get("enabled") {
            settings.enabled = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("name") {
            settings.name = v
                .as_str()
                .ok_or_else(|| "Choose a companion name of 1–32 characters.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("personality") {
            settings.personality = v
                .as_str()
                .ok_or_else(|| "Choose Playful, Calm or Concise.".to_owned())?
                .to_owned();
        }
        if let Some(v) = obj.get("hover") {
            settings.hover = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("memory") {
            settings.memory = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("context") {
            settings.context = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("show_usage") {
            settings.show_usage = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("adaptive") {
            settings.adaptive = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("spoken_replies") {
            settings.spoken_replies = v
                .as_bool()
                .ok_or_else(|| "Choose valid companion switches.".to_owned())?;
        }
        if let Some(v) = obj.get("thinking_orb") {
            let raw = v
                .as_str()
                .ok_or_else(|| "Choose Ribbon, Braid, Wave or Ring.".to_owned())?;
            settings.thinking_orb = if raw == "orbits" {
                "ribbon".to_owned()
            } else {
                raw.to_owned()
            };
        }
        if let Some(v) = obj.get("avatar") {
            let raw = v
                .as_str()
                .ok_or_else(|| "Choose Mochi, Mug or Bot.".to_owned())?;
            settings.avatar = if raw == "neko" {
                "mug".to_owned()
            } else {
                raw.to_owned()
            };
        }

        let trimmed_len = settings.name.trim().chars().count();
        if !(1..=32).contains(&trimmed_len) || settings.name.chars().any(|c| (c as u32) < 32) {
            return Err("Choose a companion name of 1–32 characters.".to_owned());
        }
        if !COMPANION_PERSONALITIES.contains(&settings.personality.as_str()) {
            return Err("Choose Playful, Calm or Concise.".to_owned());
        }
        if !COMPANION_THINKING_ORBS.contains(&settings.thinking_orb.as_str()) {
            return Err("Choose Ribbon, Braid, Wave or Ring.".to_owned());
        }
        if !COMPANION_AVATARS.contains(&settings.avatar.as_str()) {
            return Err("Choose Mochi, Mug or Bot.".to_owned());
        }
        Ok(settings)
    }

    pub fn read_from_path(path: &Path) -> Result<Self, String> {
        let text =
            std::fs::read_to_string(path).map_err(|e| format!("Failed to read {}: {e}", path.display()))?;
        let doc: Value = serde_json::from_str(&text)
            .map_err(|e| format!("Failed to parse {}: {e}", path.display()))?;
        let comp_val = doc
            .get("companion")
            .cloned()
            .unwrap_or_else(|| Value::Object(serde_json::Map::new()));
        let mut prefs = Self::validate_value(&comp_val)?;
        if let Some(core_enabled) = doc
            .get("core_plugins")
            .and_then(|cp| cp.get("companion"))
            .and_then(|v| v.as_bool())
        {
            prefs.enabled = prefs.enabled && core_enabled;
        }
        Ok(prefs)
    }

    pub fn read_or_default(path: &Path) -> Self {
        Self::read_from_path(path).unwrap_or_default()
    }
}

/// Read `shell.notification_duration` from Kanso `preferences.json`,
/// defaulting to 4500ms and clamping to `1000..=30000`.
pub fn read_popup_duration(path: &Path) -> u32 {
    let Ok(text) = std::fs::read_to_string(path) else {
        return DEFAULT_POPUP_DURATION_MS;
    };
    let Ok(doc) = serde_json::from_str::<Value>(&text) else {
        return DEFAULT_POPUP_DURATION_MS;
    };
    let raw = doc
        .get("shell")
        .and_then(|s| s.get("notification_duration"))
        .and_then(Value::as_i64);
    match raw {
        Some(ms) => ms.clamp(i64::from(MIN_POPUP_DURATION_MS), i64::from(MAX_POPUP_DURATION_MS)) as u32,
        None => DEFAULT_POPUP_DURATION_MS,
    }
}

pub(crate) fn expand_tilde(raw: &str) -> PathBuf {
    if let Some(rest) = raw.strip_prefix("~/") {
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home).join(rest);
        }
    } else if raw == "~"
        && let Some(home) = std::env::var_os("HOME")
    {
        return PathBuf::from(home);
    }
    PathBuf::from(raw)
}

const SIZE_ERR: &str = "Choose status icons between 16 and 32 pixels, a launcher icon between 20 and 40 pixels, vertical pill padding between 2 and 16 pixels, and horizontal pill padding between 4 and 32 pixels.";

fn exact_int(value: &Value, err: &str) -> Result<i32, String> {
    let n = value.as_i64().ok_or_else(|| err.to_owned())?;
    i32::try_from(n).map_err(|_| err.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn bar_display_selection_and_edges_preserve_legacy_fallback() {
        let prefs = ShellPreferences::validate_value(&serde_json::json!({
            "position": "bottom",
            "show_on_all_displays": false,
            "visible_displays": ["eDP-1"],
            "display_positions": {"eDP-1": "left", "HDMI-A-1": "right"},
        })).unwrap();
        assert_eq!(prefs.position_for_display("eDP-1"), BarPosition::Left);
        assert_eq!(prefs.position_for_display("HDMI-A-1"), BarPosition::Right);
        assert_eq!(prefs.position_for_display("DP-1"), BarPosition::Bottom);
        assert!(prefs.shows_on_display("eDP-1"));
        assert!(!prefs.shows_on_display("HDMI-A-1"));
        assert!(ShellPreferences::default().shows_on_display("DP-1"));
        assert_eq!(&prefs.bar_actions_at(BarPosition::Left)[2][..2], ["power", "cpu"]);
        assert_eq!(&prefs.bar_actions_at(BarPosition::Left)[2][7..9], ["notifications", "tray"]);
        assert_eq!(&prefs.bar_actions_at(BarPosition::Left)[2][9..], ["charging_mode", "clock"]);
    }

    #[test]
    fn defaults_and_effective_curated_reset() {
        let val = json!({
            "style": "glass",
            "icon_size": 30,
            "margins": {"top": 20, "right": 20, "bottom": 20, "left": 20},
            "fine_tune": false
        });
        let eff = ShellPreferences::effective_value(&val).expect("valid");
        assert_eq!(eff.style, "glass");
        assert_eq!(eff.icon_size, ShellPreferences::default().icon_size);
        assert_eq!(eff.margins, ShellPreferences::default().margins);
    }

    #[test]
    fn omitted_fine_tune_auto_detects_custom_tuning() {
        let val = json!({
            "icon_size": 26
        });
        let validated = ShellPreferences::validate_value(&val).expect("valid");
        assert!(validated.fine_tune);
        let eff = validated.effective();
        assert_eq!(eff.icon_size, 26);
    }

    #[test]
    fn pill_padding_h_derives_from_pill_padding_when_omitted() {
        let val = json!({ "pill_padding": 10 });
        let validated = ShellPreferences::validate_value(&val).expect("valid");
        assert_eq!(validated.pill_padding_h, 20);

        let clamped = ShellPreferences::validate_value(&json!({ "pill_padding": 2 })).expect("valid");
        assert_eq!(clamped.pill_padding_h, 4);
    }

    #[test]
    fn validation_rejects_bad_inputs() {
        assert!(ShellPreferences::validate_value(&json!([])).is_err());
        assert!(ShellPreferences::validate_value(&json!({"style": "neon"})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"icon_size": 15})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"icon_size": 22.5})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"blur_size": 21})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"outline_width": 5})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"outline_strength": 9})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"transparency": 71})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"bar_transparency": -1})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"launcher_custom_icon": "relative/icon.svg"})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"launcher_custom_icon": "/tmp/icon.jpg"})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"font": "Sans 7"})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"font": "Sans 21"})).is_err());
        assert!(ShellPreferences::validate_value(&json!({"font": "   "})).is_err());
    }

    #[test]
    fn validation_accepts_valid_font_and_custom_icon() {
        let val = json!({
            "font": "Adwaita Sans 11",
            "launcher_custom_icon": "/usr/share/icons/custom.SVG",
            "modules": [{"label": "Term", "command": ["kitty"]}]
        });
        let prefs = ShellPreferences::validate_value(&val).expect("valid");
        assert_eq!(prefs.font, "Adwaita Sans 11");
        assert_eq!(prefs.modules.len(), 1);
    }

    #[test]
    fn action_layout_preserves_legacy_order_and_validates_custom_positions() {
        let legacy = serde_json::json!({
            "position": "left",
            "modules": [{"label": "Notes", "command": ["kitty", "nvim"]}],
        });
        let original = ShellPreferences::validate_value(&legacy).expect("legacy configuration");
        let [top, middle, bottom] = original.bar_actions();
        assert_eq!(top, ["launcher", "workspaces", "custom:0"]);
        assert_eq!(middle, ["context"]);
        assert!(bottom.ends_with(&["charging_mode".to_owned(), "clock".to_owned()]));

        let mut configured = legacy;
        configured["action_layout"] = serde_json::json!([[], ["power", "custom:0"], []]);
        let moved = ShellPreferences::validate_value(&configured).expect("valid arrangement");
        assert!(is_structural_change(&original, &moved));
        assert_eq!(moved.bar_actions()[1], ["power", "custom:0"]);
        assert!(moved.bar_actions()[0].is_empty());

        for bad in [
            serde_json::json!([["power"], ["power"], []]),
            serde_json::json!([["custom:1"], [], []]),
            serde_json::json!([[]]),
        ] {
            configured["action_layout"] = bad;
            assert!(ShellPreferences::validate_value(&configured).is_err());
        }
    }

    #[test]
    fn structural_change_detection() {
        let a = ShellPreferences::default();
        let mut b = a.clone();
        b.icon_size = 28;
        b.pill_padding = 12;
        assert!(!is_structural_change(&a, &b));

        b.layout = "continuous".to_owned();
        assert!(is_structural_change(&a, &b));
    }

    #[test]
    fn companion_validation() {
        let d = CompanionPreferences::validate_value(&json!({})).expect("defaults");
        assert_eq!(d, CompanionPreferences::default());
        assert!(!d.spoken_replies);
        assert_eq!(d.thinking_orb, "ribbon");
        assert_eq!(d.avatar, "mochi");
        let custom = CompanionPreferences::validate_value(&json!({"thinking_orb": "wave", "avatar": "mug"})).expect("wave+mug");
        assert_eq!(custom.thinking_orb, "wave");
        assert_eq!(custom.avatar, "mug");
        let legacy = CompanionPreferences::validate_value(&json!({"thinking_orb": "orbits", "avatar": "neko"})).expect("legacy");
        assert_eq!(legacy.thinking_orb, "ribbon");
        assert_eq!(legacy.avatar, "mug");
        assert!(CompanionPreferences::validate_value(&json!({"name": "   "})).is_err());
        assert!(CompanionPreferences::validate_value(&json!({"personality": "grumpy"})).is_err());
        assert!(CompanionPreferences::validate_value(&json!({"thinking_orb": "spiral"})).is_err());
        assert!(CompanionPreferences::validate_value(&json!({"avatar": "dragon"})).is_err());
    }

    #[test]
    fn companion_respects_core_plugin_disablement() {
        let dir = std::env::temp_dir().join(format!("kanso-core-plugin-pref-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let file = dir.join("preferences.json");
        std::fs::write(
            &file,
            r#"{"companion":{"enabled":true,"name":"Mochi","spoken_replies":true},"core_plugins":{"companion":false}}"#,
        )
        .expect("write");
        let prefs = CompanionPreferences::read_from_path(&file).expect("read");
        assert!(!prefs.enabled);
        assert!(prefs.spoken_replies);

        std::fs::write(
            &file,
            r#"{"companion":{"enabled":true,"name":"Mochi"},"core_plugins":{"companion":true}}"#,
        )
        .expect("write");
        let prefs_on = CompanionPreferences::read_from_path(&file).expect("read");
        assert!(prefs_on.enabled);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn popup_duration_parsing_and_clamping() {
        let dir = std::env::temp_dir().join(format!("kanso-pref-test-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let file = dir.join("preferences.json");
        std::fs::write(&file, r#"{"shell":{"notification_duration":4500}}"#).expect("write");
        assert_eq!(read_popup_duration(&file), 4500);

        std::fs::write(&file, r#"{"shell":{"notification_duration":200}}"#).expect("write");
        assert_eq!(read_popup_duration(&file), 1000);

        std::fs::write(&file, r#"{"shell":{"notification_duration":90000}}"#).expect("write");
        assert_eq!(read_popup_duration(&file), 30_000);

        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(read_popup_duration(Path::new("/nonexistent/preferences.json")), 4500);
    }
}
