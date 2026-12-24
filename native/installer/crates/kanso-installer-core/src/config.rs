//! Installer configuration, validation, catalogs, password strength, and state persistence.

use std::collections::BTreeSet;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

use chrono::Utc;
use chrono_tz::Tz;
use serde::{Deserialize, Serialize};

use crate::firmware::Firmware;

pub const RESERVED_USERNAMES: &[&str] = &[
    "root",
    "live",
    "daemon",
    "bin",
    "sys",
    "sync",
    "nobody",
    "greeter",
    "kanso-live",
    "installer",
    "systemd-network",
    "systemd-resolve",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct KeyboardLayout {
    pub code: &'static str,
    pub label: &'static str,
    pub group: &'static str,
    pub xkb_layout: &'static str,
    pub xkb_variant: &'static str,
    pub vconsole_keymap: &'static str,
}

/// Curated keyboard layouts preserving all 16 original codes plus common international layouts.
pub const KEYBOARD_LAYOUTS: &[KeyboardLayout] = &[
    KeyboardLayout { code: "us", label: "English (US)", group: "QWERTY", xkb_layout: "us", xkb_variant: "", vconsole_keymap: "us" },
    KeyboardLayout { code: "us-intl", label: "English (US International)", group: "QWERTY", xkb_layout: "us", xkb_variant: "intl", vconsole_keymap: "us-acentos" },
    KeyboardLayout { code: "uk", label: "English (UK)", group: "QWERTY", xkb_layout: "gb", xkb_variant: "", vconsole_keymap: "uk" },
    KeyboardLayout { code: "ca", label: "English / French (Canada)", group: "QWERTY", xkb_layout: "ca", xkb_variant: "", vconsole_keymap: "cf" },
    KeyboardLayout { code: "de", label: "German (Germany)", group: "QWERTZ", xkb_layout: "de", xkb_variant: "", vconsole_keymap: "de-latin1" },
    KeyboardLayout { code: "ch", label: "Swiss (German / French)", group: "QWERTZ", xkb_layout: "ch", xkb_variant: "", vconsole_keymap: "sg-latin1" },
    KeyboardLayout { code: "fr", label: "French (France)", group: "AZERTY", xkb_layout: "fr", xkb_variant: "", vconsole_keymap: "fr-latin1" },
    KeyboardLayout { code: "be", label: "Belgian (Dutch / French)", group: "AZERTY", xkb_layout: "be", xkb_variant: "", vconsole_keymap: "be-latin1" },
    KeyboardLayout { code: "es", label: "Spanish (Spain)", group: "QWERTY", xkb_layout: "es", xkb_variant: "", vconsole_keymap: "es" },
    KeyboardLayout { code: "latam", label: "Spanish (Latin America)", group: "QWERTY", xkb_layout: "latam", xkb_variant: "", vconsole_keymap: "la-latin1" },
    KeyboardLayout { code: "it", label: "Italian (Italy)", group: "QWERTY", xkb_layout: "it", xkb_variant: "", vconsole_keymap: "it" },
    KeyboardLayout { code: "pt", label: "Portuguese (Portugal)", group: "QWERTY", xkb_layout: "pt", xkb_variant: "", vconsole_keymap: "pt-latin1" },
    KeyboardLayout { code: "br", label: "Portuguese (Brazil ABNT2)", group: "QWERTY", xkb_layout: "br", xkb_variant: "", vconsole_keymap: "br-abnt2" },
    KeyboardLayout { code: "nl", label: "Dutch (Netherlands)", group: "QWERTY", xkb_layout: "nl", xkb_variant: "", vconsole_keymap: "nl" },
    KeyboardLayout { code: "se", label: "Swedish (Sweden)", group: "QWERTY", xkb_layout: "se", xkb_variant: "", vconsole_keymap: "sv-latin1" },
    KeyboardLayout { code: "no", label: "Norwegian (Norway)", group: "QWERTY", xkb_layout: "no", xkb_variant: "", vconsole_keymap: "no-latin1" },
    KeyboardLayout { code: "dk", label: "Danish (Denmark)", group: "QWERTY", xkb_layout: "dk", xkb_variant: "", vconsole_keymap: "dk-latin1" },
    KeyboardLayout { code: "fi", label: "Finnish (Finland)", group: "QWERTY", xkb_layout: "fi", xkb_variant: "", vconsole_keymap: "fi" },
    KeyboardLayout { code: "pl", label: "Polish (Poland)", group: "QWERTY", xkb_layout: "pl", xkb_variant: "", vconsole_keymap: "pl" },
    KeyboardLayout { code: "cz", label: "Czech (Czechia)", group: "QWERTZ", xkb_layout: "cz", xkb_variant: "", vconsole_keymap: "cz-lat2" },
    KeyboardLayout { code: "hu", label: "Hungarian (Hungary)", group: "QWERTZ", xkb_layout: "hu", xkb_variant: "", vconsole_keymap: "hu" },
    KeyboardLayout { code: "tr", label: "Turkish (Turkey)", group: "QWERTY", xkb_layout: "tr", xkb_variant: "", vconsole_keymap: "trq" },
    KeyboardLayout { code: "gr", label: "Greek (Greece)", group: "QWERTY", xkb_layout: "gr", xkb_variant: "", vconsole_keymap: "gr" },
    KeyboardLayout { code: "ru", label: "Russian (Russia)", group: "JCUKEN", xkb_layout: "ru", xkb_variant: "", vconsole_keymap: "ru" },
    KeyboardLayout { code: "ua", label: "Ukrainian (Ukraine)", group: "JCUKEN", xkb_layout: "ua", xkb_variant: "", vconsole_keymap: "ua" },
    KeyboardLayout { code: "jp", label: "Japanese (JP 106)", group: "QWERTY", xkb_layout: "jp", xkb_variant: "", vconsole_keymap: "jp106" },
    KeyboardLayout { code: "us-colemak", label: "English (US Colemak)", group: "Colemak", xkb_layout: "us", xkb_variant: "colemak", vconsole_keymap: "colemak" },
    KeyboardLayout { code: "us-dvorak", label: "English (US Dvorak)", group: "Dvorak", xkb_layout: "us", xkb_variant: "dvorak", vconsole_keymap: "dvorak" },
    KeyboardLayout { code: "fr-bepo", label: "French (BÉPO)", group: "BÉPO", xkb_layout: "fr", xkb_variant: "bepo", vconsole_keymap: "fr-bepo" },
    KeyboardLayout { code: "de-neo", label: "German (Neo 2)", group: "Neo", xkb_layout: "de", xkb_variant: "neo", vconsole_keymap: "neo" },
];

pub fn keyboard_by_code(code: &str) -> Option<&'static KeyboardLayout> {
    KEYBOARD_LAYOUTS.iter().find(|k| k.code == code)
}

pub fn filter_keyboards(query: &str) -> Vec<&'static KeyboardLayout> {
    let q = query.trim().to_ascii_lowercase();
    if q.is_empty() {
        return KEYBOARD_LAYOUTS.iter().collect();
    }
    KEYBOARD_LAYOUTS
        .iter()
        .filter(|k| {
            k.code.to_ascii_lowercase().contains(&q)
                || k.label.to_ascii_lowercase().contains(&q)
                || k.group.to_ascii_lowercase().contains(&q)
                || k.xkb_layout.to_ascii_lowercase().contains(&q)
        })
        .collect()
}

pub const COMMON_TIMEZONES: &[&str] = &[
    "UTC",
    "America/New_York",
    "America/Chicago",
    "America/Denver",
    "America/Los_Angeles",
    "America/Toronto",
    "America/Sao_Paulo",
    "America/Mexico_City",
    "Europe/London",
    "Europe/Dublin",
    "Europe/Berlin",
    "Europe/Paris",
    "Europe/Amsterdam",
    "Europe/Brussels",
    "Europe/Madrid",
    "Europe/Rome",
    "Europe/Stockholm",
    "Europe/Oslo",
    "Europe/Copenhagen",
    "Europe/Helsinki",
    "Europe/Warsaw",
    "Europe/Prague",
    "Europe/Vienna",
    "Europe/Zurich",
    "Europe/Athens",
    "Europe/Istanbul",
    "Europe/Kyiv",
    "Asia/Tokyo",
    "Asia/Seoul",
    "Asia/Singapore",
    "Asia/Shanghai",
    "Asia/Hong_Kong",
    "Asia/Taipei",
    "Asia/Kolkata",
    "Asia/Dubai",
    "Australia/Sydney",
    "Australia/Melbourne",
    "Pacific/Auckland",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LocaleOption {
    pub code: &'static str,
    pub label: &'static str,
}

pub const SUPPORTED_LOCALES: &[LocaleOption] = &[
    LocaleOption { code: "en_US.UTF-8", label: "English (United States)" },
    LocaleOption { code: "en_GB.UTF-8", label: "English (United Kingdom)" },
    LocaleOption { code: "en_CA.UTF-8", label: "English (Canada)" },
    LocaleOption { code: "en_AU.UTF-8", label: "English (Australia)" },
    LocaleOption { code: "de_DE.UTF-8", label: "Deutsch (Deutschland)" },
    LocaleOption { code: "de_AT.UTF-8", label: "Deutsch (Österreich)" },
    LocaleOption { code: "de_CH.UTF-8", label: "Deutsch (Schweiz)" },
    LocaleOption { code: "fr_FR.UTF-8", label: "Français (France)" },
    LocaleOption { code: "fr_CA.UTF-8", label: "Français (Canada)" },
    LocaleOption { code: "es_ES.UTF-8", label: "Español (España)" },
    LocaleOption { code: "es_MX.UTF-8", label: "Español (México)" },
    LocaleOption { code: "it_IT.UTF-8", label: "Italiano (Italia)" },
    LocaleOption { code: "pt_BR.UTF-8", label: "Português (Brasil)" },
    LocaleOption { code: "pt_PT.UTF-8", label: "Português (Portugal)" },
    LocaleOption { code: "nl_NL.UTF-8", label: "Nederlands (Nederland)" },
    LocaleOption { code: "sv_SE.UTF-8", label: "Svenska (Sverige)" },
    LocaleOption { code: "nb_NO.UTF-8", label: "Norsk Bokmål (Norge)" },
    LocaleOption { code: "da_DK.UTF-8", label: "Dansk (Danmark)" },
    LocaleOption { code: "fi_FI.UTF-8", label: "Suomi (Suomi)" },
    LocaleOption { code: "pl_PL.UTF-8", label: "Polski (Polska)" },
    LocaleOption { code: "cs_CZ.UTF-8", label: "Čeština (Česko)" },
    LocaleOption { code: "ja_JP.UTF-8", label: "日本語 (日本)" },
    LocaleOption { code: "ko_KR.UTF-8", label: "한국어 (대한민국)" },
    LocaleOption { code: "zh_CN.UTF-8", label: "中文 (简体)" },
];

/// Discover IANA timezones from `/usr/share/zoneinfo`, ordered with `COMMON_TIMEZONES` first.
pub fn discover_timezones() -> Vec<String> {
    let mut seen: BTreeSet<String> = BTreeSet::new();
    let mut out: Vec<String> = Vec::with_capacity(COMMON_TIMEZONES.len() + 300);
    for &tz in COMMON_TIMEZONES {
        if seen.insert(tz.to_string()) {
            out.push(tz.to_string());
        }
    }

    let mut extra: Vec<String> = Vec::new();
    let zoneinfo = Path::new("/usr/share/zoneinfo");
    if zoneinfo.is_dir() {
        let areas = [
            "Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic",
            "Australia", "Europe", "Indian", "Pacific", "Etc",
        ];
        for area in areas {
            collect_zoneinfo_entries(&zoneinfo.join(area), area, &mut extra);
        }
    }
    extra.sort();
    for tz in extra {
        if validate_timezone(&tz) && seen.insert(tz.clone()) {
            out.push(tz);
        }
    }
    out
}

fn collect_zoneinfo_entries(dir: &Path, prefix: &str, out: &mut Vec<String>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('.') {
            continue;
        }
        let rel = format!("{prefix}/{name}");
        if path.is_dir() {
            collect_zoneinfo_entries(&path, &rel, out);
        } else if path.is_file() {
            out.push(rel);
        }
    }
}

pub fn filter_timezones<'a>(all: &'a [String], query: &str) -> Vec<&'a str> {
    let q = query.trim().to_ascii_lowercase().replace(' ', "_");
    if q.is_empty() {
        return all.iter().map(String::as_str).collect();
    }
    all.iter()
        .filter(|tz| tz.to_ascii_lowercase().contains(&q))
        .map(String::as_str)
        .collect()
}

/// Format the current local time and UTC offset for a given IANA timezone.
pub fn local_time_preview(tz_name: &str) -> Option<String> {
    let tz: Tz = tz_name.parse().ok()?;
    let now = Utc::now().with_timezone(&tz);
    Some(now.format("%H:%M · %a %d %b (UTC%:z)").to_string())
}

/// Format an IANA timezone cleanly for consumer UI (e.g. `America/New_York` -> `New York · America`).
pub fn format_timezone_display(tz: &str) -> String {
    if tz == "UTC" {
        return "UTC (Coordinated Universal Time)".to_string();
    }
    let cleaned = tz.replace('_', " ");
    let parts: Vec<&str> = cleaned.split('/').collect();
    if parts.len() >= 2 {
        let city = parts[parts.len() - 1];
        let region = parts[..parts.len() - 1].join(" / ");
        format!("{city} · {region}")
    } else {
        cleaned
    }
}

/// Detect the live system's timezone from `/etc/localtime` symlink, falling back to `"UTC"`.
pub fn detect_system_timezone() -> String {
    if let Ok(target) = fs::read_link("/etc/localtime") {
        let path_str = target.to_string_lossy();
        if let Some(idx) = path_str.find("zoneinfo/") {
            let candidate = &path_str[idx + "zoneinfo/".len()..];
            if validate_timezone(candidate) {
                return candidate.to_string();
            }
        }
    }
    "UTC".to_string()
}

/// Validate a display name (rejects `:` GECOS separator and control breaks).
pub fn validate_full_name(value: &str) -> Option<String> {
    if value.contains(['\n', '\r', '\0', ':']) {
        return Some("Display name cannot contain colons (:) or line breaks.".to_string());
    }
    None
}

/// Validate `UTC` or an `Area/City` zoneinfo name; reject traversal and metachars.
pub fn validate_timezone(value: &str) -> bool {
    if value.is_empty() || value.contains("..") {
        return false;
    }
    if value == "UTC" {
        return true;
    }
    let parts: Vec<&str> = value.split('/').collect();
    if parts.len() < 2 {
        return false;
    }
    let first = parts[0];
    let first_ok = !first.is_empty()
        && first.bytes().next().is_some_and(|b| b.is_ascii_alphabetic() || b == b'_')
        && first
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'+' | b'-'));
    if !first_ok {
        return false;
    }
    parts[1..].iter().all(|seg| {
        !seg.is_empty()
            && seg
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'+' | b'-'))
    })
}

pub fn validate_locale(value: &str) -> bool {
    if value.is_empty() || value.len() > 64 || value.contains("..") {
        return false;
    }
    value
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'@' | b'.' | b'-'))
}

pub fn validate_username(value: &str) -> Option<String> {
    let bytes = value.as_bytes();
    let valid_shape = !bytes.is_empty()
        && bytes.len() <= 32
        && (bytes[0].is_ascii_lowercase() || bytes[0] == b'_')
        && bytes
            .iter()
            .all(|&b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-');
    if !valid_shape {
        return Some(
            "Username must start with a lowercase letter or underscore and contain only a-z, 0-9, _, - (max 32 chars)."
                .to_string(),
        );
    }
    if RESERVED_USERNAMES.contains(&value) {
        return Some(format!("Username '{value}' is reserved by the system."));
    }
    None
}

pub fn validate_hostname(value: &str) -> bool {
    let bytes = value.as_bytes();
    if bytes.is_empty() || bytes.len() > 63 {
        return false;
    }
    let first_ok = bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit();
    let last_ok = bytes[bytes.len() - 1].is_ascii_lowercase() || bytes[bytes.len() - 1].is_ascii_digit();
    first_ok
        && last_ok
        && bytes
            .iter()
            .all(|&b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

pub fn validate_device_path(value: &str) -> bool {
    let Some(rest) = value.strip_prefix("/dev/") else {
        return false;
    };
    !rest.is_empty()
        && !value.contains("..")
        && rest
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'/' | b'-'))
}

/// Validate a password plus confirmation.
/// Spaces, quotes, and shell metacharacters are allowed (secrets go via stdin).
pub fn validate_password_pair(
    password: &str,
    confirmation: &str,
    min_length: usize,
    label: &str,
) -> Vec<String> {
    let mut errors = Vec::new();
    if password.chars().count() < min_length {
        errors.push(format!("{label} must be at least {min_length} characters."));
    }
    if password != confirmation {
        errors.push(format!(
            "{label}s did not match — type the same {} twice.",
            label.to_ascii_lowercase()
        ));
    }
    if password.contains(['\n', '\r', '\0']) {
        errors.push(format!("{label} must not contain line breaks."));
    }
    errors
}

/// Live password strength feedback for account and LUKS2 passphrases.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PasswordStrength {
    /// 0 (empty) to 4 (strong).
    pub score: u8,
    pub label: &'static str,
    pub hint: &'static str,
}

pub fn evaluate_password_strength(password: &str, min_length: usize) -> PasswordStrength {
    let len = password.chars().count();
    if len == 0 {
        return PasswordStrength {
            score: 0,
            label: "Empty",
            hint: "A short memorable phrase works best.",
        };
    }
    if len < min_length {
        return PasswordStrength {
            score: 1,
            label: "Too short",
            hint: if min_length >= 8 {
                "Encryption needs at least 8 characters."
            } else {
                "Use at least 4 characters (longer is safer)."
            },
        };
    }
    let has_lower = password.chars().any(|c| c.is_ascii_lowercase());
    let has_upper = password.chars().any(|c| c.is_ascii_uppercase());
    let has_digit = password.chars().any(|c| c.is_ascii_digit());
    let has_symbol = password.chars().any(|c| !c.is_ascii_alphanumeric());
    let variety = u8::from(has_lower) + u8::from(has_upper) + u8::from(has_digit) + u8::from(has_symbol);

    let mut points: u8 = 0;
    if len >= 8 {
        points += 1;
    }
    if len >= 12 {
        points += 1;
    }
    if len >= 16 {
        points += 1;
    }
    if variety >= 2 {
        points += 1;
    }
    if variety >= 3 {
        points += 1;
    }

    match points {
        0..=1 => PasswordStrength {
            score: 1,
            label: "Weak",
            hint: "Add a few more words or a number.",
        },
        2 => PasswordStrength {
            score: 2,
            label: "Fair",
            hint: "12+ characters makes it much stronger.",
        },
        3 => PasswordStrength {
            score: 3,
            label: "Good",
            hint: "Solid choice for everyday protection.",
        },
        _ => PasswordStrength {
            score: 4,
            label: "Strong",
            hint: "Very hard to guess.",
        },
    }
}

/// Derive a clean lowercase Linux username from a display name.
pub fn suggest_username(full_name: &str) -> String {
    let first_word = full_name.split_whitespace().next().unwrap_or("");
    let mut slug = String::new();
    for ch in first_word.chars() {
        let lower = ch.to_ascii_lowercase();
        if lower.is_ascii_lowercase() || (lower.is_ascii_digit() && !slug.is_empty()) || (lower == '-' && !slug.is_empty()) {
            slug.push(lower);
            if slug.len() >= 20 {
                break;
            }
        }
    }
    if slug.is_empty() {
        "kanso".to_string()
    } else if RESERVED_USERNAMES.contains(&slug.as_str()) {
        format!("{slug}-user")
    } else {
        slug
    }
}

/// Derive a friendly RFC-1123 hostname from username and chassis type.
pub fn suggest_hostname(username: &str, is_laptop: bool) -> String {
    let clean: String = username
        .chars()
        .map(|c| c.to_ascii_lowercase())
        .filter(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
        .take(20)
        .collect();
    let suffix = if is_laptop { "laptop" } else { "pc" };
    if clean.is_empty() || clean == "kanso" {
        format!("kanso-{suffix}")
    } else {
        format!("{clean}-{suffix}")
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum DiskMode {
    #[default]
    FullDisk,
    FreeSpace,
}

impl DiskMode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::FullDisk => "full_disk",
            Self::FreeSpace => "free_space",
        }
    }

    pub fn parse(value: &str) -> Option<Self> {
        match value {
            "full_disk" => Some(Self::FullDisk),
            "free_space" => Some(Self::FreeSpace),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum PostInstallAction {
    #[default]
    Reboot,
    Poweroff,
    None,
}

impl PostInstallAction {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Reboot => "reboot",
            Self::Poweroff => "poweroff",
            Self::None => "none",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct InstallConfig {
    pub keyboard_code: String,
    pub timezone: String,
    pub locale: String,
    pub full_name: String,
    pub username: String,
    pub password: String,
    pub hostname: String,
    pub target_disk: String,
    pub disk_mode: DiskMode,
    pub free_space_start_mib: Option<i64>,
    pub free_space_end_mib: Option<i64>,
    pub reuse_esp_path: Option<String>,
    pub target_disk_fingerprint: String,
    #[serde(serialize_with = "serialize_opt_firmware", deserialize_with = "deserialize_opt_firmware")]
    pub firmware: Option<Firmware>,
    pub luks_enabled: bool,
    pub luks_passphrase: String,
    pub install_qemu_guest_agent: bool,
    pub ssh_authorized_keys: Vec<String>,
    pub post_install_action: PostInstallAction,
}

fn serialize_opt_firmware<S>(value: &Option<Firmware>, serializer: S) -> Result<S::Ok, S::Error>
where
    S: serde::Serializer,
{
    match value {
        Some(fw) => serializer.serialize_str(fw.as_str()),
        None => serializer.serialize_str(""),
    }
}

fn deserialize_opt_firmware<'de, D>(deserializer: D) -> Result<Option<Firmware>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let opt = Option::<String>::deserialize(deserializer)?;
    Ok(opt.and_then(|s| Firmware::parse_opt(&s)))
}

impl Default for InstallConfig {
    fn default() -> Self {
        Self {
            keyboard_code: "us".to_string(),
            timezone: "UTC".to_string(),
            locale: "en_US.UTF-8".to_string(),
            full_name: String::new(),
            username: "kanso".to_string(),
            password: String::new(),
            hostname: "kanso".to_string(),
            target_disk: String::new(),
            disk_mode: DiskMode::FullDisk,
            free_space_start_mib: None,
            free_space_end_mib: None,
            reuse_esp_path: None,
            target_disk_fingerprint: String::new(),
            firmware: None,
            luks_enabled: false,
            luks_passphrase: String::new(),
            install_qemu_guest_agent: false,
            ssh_authorized_keys: Vec::new(),
            post_install_action: PostInstallAction::Reboot,
        }
    }
}

impl InstallConfig {
    pub fn keyboard(&self) -> &'static KeyboardLayout {
        keyboard_by_code(&self.keyboard_code).unwrap_or(&KEYBOARD_LAYOUTS[0])
    }

    pub fn validate(&self, require_password: bool) -> Vec<String> {
        let mut errors = Vec::new();
        if keyboard_by_code(&self.keyboard_code).is_none() {
            errors.push(format!("Unsupported keyboard layout: '{}'", self.keyboard_code));
        }
        if !validate_timezone(&self.timezone) {
            errors.push(format!(
                "Invalid timezone: '{}'. Use UTC or an Area/City name such as Europe/London.",
                self.timezone
            ));
        }
        if !validate_locale(&self.locale) {
            errors.push(format!("Invalid locale: '{}'.", self.locale));
        }
        if let Some(err) = validate_full_name(&self.full_name) {
            errors.push(err);
        }
        if let Some(err) = validate_username(&self.username) {
            errors.push(err);
        }
        if require_password && self.password.chars().count() < 4 {
            errors.push(
                "Password must be at least 4 characters (spaces and symbols are allowed)."
                    .to_string(),
            );
        }
        if self.password.contains(['\n', '\r', '\0']) {
            errors.push("Password must not contain line breaks.".to_string());
        }
        if !validate_hostname(&self.hostname) {
            errors.push("Hostname must be lowercase letters, digits, or hyphens (RFC 1123).".to_string());
        }
        if !validate_device_path(&self.target_disk) {
            errors.push(format!(
                "Target disk must be a valid block device path under /dev/, got '{}'.",
                self.target_disk
            ));
        }
        if let Some(ref esp) = self.reuse_esp_path
            && !validate_device_path(esp)
        {
            errors.push(format!(
                "Reuse EFI System Partition path must be a valid block device under /dev/, got '{esp}'."
            ));
        }
        if self.disk_mode == DiskMode::FreeSpace {
            match (self.free_space_start_mib, self.free_space_end_mib) {
                (Some(start), Some(end)) => {
                    if end - start < 20 * 1024 {
                        errors.push(
                            "Free-space dual-boot requires at least 20 GiB of contiguous unallocated space."
                                .to_string(),
                        );
                    }
                }
                _ => {
                    errors.push(
                        "Free-space dual-boot mode requires start and end MiB boundaries."
                            .to_string(),
                    );
                }
            }
        }
        if self.luks_enabled && require_password && self.luks_passphrase.chars().count() < 8 {
            errors.push("LUKS2 encryption passphrase must be at least 8 characters.".to_string());
        }
        if self.luks_passphrase.contains(['\n', '\r', '\0']) {
            errors.push("LUKS2 encryption passphrase must not contain line breaks.".to_string());
        }
        errors
    }
}

/// Wizard state persisted atomically across exit-code-75 kmscon keyboard reloads.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct WizardState {
    /// 0=Welcome, 1=Region, 2=Account, 3=Storage, 4=Security, 5=Review, 6=Install.
    pub step: u8,
    pub config: InstallConfig,
    pub confirmed_destructive: bool,
    pub keymap_reloaded: bool,
}

impl WizardState {
    pub fn clamped(mut self) -> Self {
        if self.step > 6 {
            self.step = 0;
        }
        self
    }
}

pub fn save_wizard_state(state: &WizardState, state_file: &Path) -> std::io::Result<()> {
    if let Some(parent) = state_file.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp = state_file.with_extension("tmp");
    let data = serde_json::to_string_pretty(state)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    let mut file = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(&tmp)?;
    if let Err(err) = file.write_all(format!("{data}\n").as_bytes()) {
        let _ = fs::remove_file(&tmp);
        return Err(err);
    }
    drop(file);
    fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600))?;
    fs::rename(&tmp, state_file)?;
    Ok(())
}

/// Load wizard state safely; corrupt/truncated JSON falls back to fresh defaults.
pub fn load_wizard_state(state_file: &Path) -> WizardState {
    let Ok(raw) = fs::read_to_string(state_file) else {
        return WizardState::default();
    };
    serde_json::from_str::<WizardState>(&raw)
        .map(WizardState::clamped)
        .unwrap_or_default()
}

/// Write `keymap.env` read by `/root/.automated_script.sh` after exit code 75.
pub fn write_keymap_reload_env(layout: &KeyboardLayout, state_dir: &Path) -> std::io::Result<PathBuf> {
    fs::create_dir_all(state_dir)?;
    let env_file = state_dir.join("keymap.env");
    let content = format!(
        "KANSO_XKB_LAYOUT={}\nKANSO_XKB_VARIANT={}\nKANSO_VCONSOLE_KEYMAP={}\n",
        layout.xkb_layout, layout.xkb_variant, layout.vconsole_keymap
    );
    fs::write(&env_file, content)?;
    Ok(env_file)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_username_hostname_timezone_and_passwords() {
        assert!(validate_username("kanso").is_none());
        assert!(validate_username("alice_01").is_none());
        assert!(validate_username("root").is_some());
        assert!(validate_username("kanso-live").is_some());
        assert!(validate_username("Alice").is_some());
        assert!(validate_username("").is_some());

        assert!(validate_hostname("kanso-laptop"));
        assert!(validate_hostname("a"));
        assert!(!validate_hostname("-bad"));
        assert!(!validate_hostname("bad-"));
        assert!(!validate_hostname("BadHost"));

        assert!(validate_timezone("UTC"));
        assert!(validate_timezone("Europe/Berlin"));
        assert!(validate_timezone("America/Argentina/Buenos_Aires"));
        assert!(!validate_timezone("../etc/passwd"));
        assert!(!validate_timezone("Europe"));
        assert!(!validate_timezone("UTC;reboot"));

        assert!(validate_password_pair("my pass! 'quote'", "my pass! 'quote'", 4, "Password").is_empty());
        assert!(!validate_password_pair("abc", "abc", 4, "Password").is_empty());
        assert!(!validate_password_pair("abcd", "abce", 4, "Password").is_empty());
        assert!(!validate_password_pair("bad\nline", "bad\nline", 4, "Password").is_empty());
        assert!(!validate_password_pair("short", "short", 8, "LUKS2 passphrase").is_empty());
    }

    #[test]
    fn password_strength_and_suggestions() {
        assert_eq!(evaluate_password_strength("", 4).score, 0);
        assert_eq!(evaluate_password_strength("ab", 4).score, 1);
        assert!(evaluate_password_strength("Correct-Horse-99!", 8).score >= 4);

        assert_eq!(suggest_username("Alex Rivera"), "alex");
        assert_eq!(suggest_username("Root Admin"), "root-user");
        assert_eq!(suggest_hostname("alex", true), "alex-laptop");
        assert_eq!(suggest_hostname("alex", false), "alex-pc");
        assert_eq!(suggest_hostname("kanso", true), "kanso-laptop");
        assert_eq!(suggest_hostname("kanso", false), "kanso-pc");
        assert!(validate_full_name("Alex Rivera").is_none());
        assert!(validate_full_name("Alex:Admin").is_some());
        assert_eq!(format_timezone_display("America/New_York"), "New York · America");
        assert_eq!(format_timezone_display("UTC"), "UTC (Coordinated Universal Time)");
    }

    #[test]
    fn state_persistence_is_atomic_and_recovers_from_corruption() {
        let dir = std::env::temp_dir().join(format!("kanso-state-{}", uuid::Uuid::new_v4()));
        let state_file = dir.join("state.json");
        let mut state = WizardState {
            step: 3,
            confirmed_destructive: true,
            ..Default::default()
        };
        state.config.keyboard_code = "de".to_string();
        state.config.timezone = "Europe/Berlin".to_string();
        state.config.firmware = Some(Firmware::Uefi);

        save_wizard_state(&state, &state_file).expect("save");
        let mode = fs::metadata(&state_file).expect("meta").permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
        let reloaded = load_wizard_state(&state_file);
        assert_eq!(reloaded, state);

        let env_path = write_keymap_reload_env(reloaded.config.keyboard(), &dir).expect("keymap");
        let env_text = fs::read_to_string(env_path).expect("read env");
        assert!(env_text.contains("KANSO_XKB_LAYOUT=de"));
        assert!(env_text.contains("KANSO_VCONSOLE_KEYMAP=de-latin1"));

        fs::write(&state_file, "{truncated").expect("corrupt");
        let recovered = load_wizard_state(&state_file);
        assert_eq!(recovered.step, 0);
        assert!(!recovered.confirmed_destructive);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn keyboard_and_timezone_search_work() {
        let kb = filter_keyboards("colemak");
        assert_eq!(kb.len(), 1);
        assert_eq!(kb[0].code, "us-colemak");

        let tzs = discover_timezones();
        assert!(tzs.iter().any(|t| t == "UTC"));
        assert!(tzs.iter().any(|t| t == "Europe/Berlin"));
        assert!(!filter_timezones(&tzs, "new york").is_empty());
        assert!(local_time_preview("Europe/Berlin").is_some());
    }
}
