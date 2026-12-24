//! Unattended NoCloud `cidata` (JSON & YAML) configuration loader.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{Map, Value};

use crate::config::{
    DiskMode, InstallConfig, KEYBOARD_LAYOUTS, KeyboardLayout, PostInstallAction, keyboard_by_code,
};
use crate::firmware::Firmware;

pub const CIDATA_FILENAMES: &[&str] = &[
    "kanso-install.json",
    "kanso-install.yaml",
    "kanso-install.yml",
    "user-data",
];
pub const TRY_LIVE_MARKERS: &[&str] = &["kanso-try-live"];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CidataEntry {
    TryLive {
        path: PathBuf,
        keyboard_code: Option<String>,
    },
    Install {
        path: PathBuf,
    },
}

fn parse_yaml_scalar(raw: &str) -> Value {
    let value = raw.trim();
    if value.is_empty() {
        return Value::String(String::new());
    }
    if (value.starts_with('"') && value.ends_with('"') && value.len() >= 2)
        || (value.starts_with('\'') && value.ends_with('\'') && value.len() >= 2)
    {
        return Value::String(value[1..value.len() - 1].to_string());
    }
    let lower = value.to_ascii_lowercase();
    if matches!(lower.as_str(), "true" | "yes") {
        return Value::Bool(true);
    }
    if matches!(lower.as_str(), "false" | "no") {
        return Value::Bool(false);
    }
    if matches!(lower.as_str(), "null" | "none" | "~") {
        return Value::Null;
    }
    if let Some(inner) = value.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        let trimmed = inner.trim();
        if trimmed.is_empty() {
            return Value::Array(Vec::new());
        }
        return Value::Array(trimmed.split(',').map(parse_yaml_scalar).collect());
    }
    if let Ok(num) = value.parse::<i64>() {
        return Value::Number(num.into());
    }
    Value::String(value.to_string())
}

/// Dependency-free YAML subset parser supporting 1-level nesting & lists (matches legacy cidata.py).
fn parse_simple_yaml(text: &str) -> Map<String, Value> {
    let mut root: Map<String, Value> = Map::new();
    let mut current_section: Option<String> = None;
    let mut current_nested_list: Option<String> = None;
    let mut pending_top_list_key: Option<String> = None;

    for raw_line in text.lines() {
        let stripped = raw_line.trim();
        if stripped.is_empty()
            || stripped.starts_with('#')
            || stripped == "---"
            || stripped == "..."
        {
            continue;
        }
        let indent = raw_line.len() - raw_line.trim_start_matches(' ').len();

        if let Some(item_raw) = stripped.strip_prefix("- ") {
            let item = parse_yaml_scalar(item_raw);
            if let (Some(sec), Some(list_key)) = (&current_section, &current_nested_list) {
                if let Some(Value::Object(obj)) = root.get_mut(sec)
                    && let Some(Value::Array(arr)) = obj.get_mut(list_key)
                {
                    arr.push(item);
                }
            } else if let Some(top_key) = &pending_top_list_key {
                match root.get_mut(top_key) {
                    Some(Value::Array(arr)) => arr.push(item),
                    _ => {
                        root.insert(top_key.clone(), Value::Array(vec![item]));
                    }
                }
            }
            continue;
        }

        let Some((key_raw, rest_raw)) = stripped.split_once(':') else {
            continue;
        };
        let key = key_raw.trim().to_string();
        let rest = rest_raw.trim();

        if indent == 0 {
            current_nested_list = None;
            if rest.is_empty() {
                root.insert(key.clone(), Value::Object(Map::new()));
                current_section = Some(key.clone());
                pending_top_list_key = Some(key);
            } else {
                root.insert(key, parse_yaml_scalar(rest));
                current_section = None;
                pending_top_list_key = None;
            }
        } else if let Some(sec) = &current_section {
            pending_top_list_key = None;
            if !matches!(root.get(sec), Some(Value::Object(_))) {
                root.insert(sec.clone(), Value::Object(Map::new()));
            }
            if let Some(Value::Object(obj)) = root.get_mut(sec) {
                if rest.is_empty() {
                    obj.insert(key.clone(), Value::Array(Vec::new()));
                    current_nested_list = Some(key);
                } else {
                    obj.insert(key, parse_yaml_scalar(rest));
                    current_nested_list = None;
                }
            }
        }
    }
    root
}

pub fn parse_cidata_text(text: &str) -> Result<Map<String, Value>, String> {
    let stripped = text.trim_start();
    if stripped.starts_with('{') {
        let parsed: Value = serde_json::from_str(stripped)
            .map_err(|e| format!("Invalid cidata JSON payload: {e}"))?;
        return parsed
            .as_object()
            .cloned()
            .ok_or_else(|| "cidata JSON payload must be a JSON object.".to_string());
    }
    let parsed = parse_simple_yaml(text);
    if parsed.is_empty() {
        return Err("cidata payload could not be parsed as a valid JSON or YAML mapping.".to_string());
    }
    Ok(parsed)
}

fn value_as_string(v: Option<&Value>) -> Option<String> {
    match v {
        Some(Value::String(s)) => Some(s.clone()),
        Some(Value::Number(n)) => Some(n.to_string()),
        Some(Value::Bool(b)) => Some(b.to_string()),
        _ => None,
    }
}

fn value_as_bool(v: Option<&Value>) -> bool {
    match v {
        Some(Value::Bool(b)) => *b,
        Some(Value::String(s)) => matches!(s.to_ascii_lowercase().as_str(), "true" | "yes" | "1"),
        Some(Value::Number(n)) => n.as_i64().unwrap_or(0) != 0,
        _ => false,
    }
}

pub fn config_from_cidata_map(payload: &Map<String, Value>) -> Result<InstallConfig, String> {
    let data = payload
        .get("kanso")
        .and_then(|v| v.as_object())
        .unwrap_or(payload);
    let user_block = data.get("user").and_then(|v| v.as_object());
    let disk_block = data.get("disk").and_then(|v| v.as_object());
    let sec_block = data.get("security").and_then(|v| v.as_object());

    let ssh_keys = data
        .get("ssh_authorized_keys")
        .or_else(|| user_block.and_then(|u| u.get("ssh_authorized_keys")))
        .map(|v| match v {
            Value::Array(arr) => arr
                .iter()
                .filter_map(|x| x.as_str())
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(ToOwned::to_owned)
                .collect::<Vec<_>>(),
            Value::String(s) if !s.trim().is_empty() => vec![s.trim().to_string()],
            _ => Vec::new(),
        })
        .unwrap_or_default();

    let raw_fw = data
        .get("firmware")
        .or_else(|| disk_block.and_then(|d| d.get("firmware")))
        .and_then(|v| v.as_str());
    let firmware = match raw_fw {
        None | Some("") => None,
        Some(s) => match Firmware::parse_opt(s) {
            Some(fw) => Some(fw),
            None => {
                return Err(format!(
                    "Invalid cidata configuration:\n  - Firmware must be 'uefi', 'bios', or empty (auto-detect), got '{s}'."
                ));
            }
        },
    };

    let raw_mode = disk_block
        .and_then(|d| d.get("mode"))
        .or_else(|| data.get("disk_mode"))
        .and_then(|v| v.as_str())
        .unwrap_or("full_disk");
    let disk_mode = DiskMode::parse(raw_mode)
        .ok_or_else(|| format!("Invalid cidata configuration:\n  - Disk mode must be 'full_disk' or 'free_space', got '{raw_mode}'."))?;

    let raw_post = data
        .get("post_install_action")
        .and_then(|v| v.as_str())
        .unwrap_or_else(|| {
            if value_as_bool(data.get("poweroff")) {
                "poweroff"
            } else {
                "reboot"
            }
        });
    let post_install_action = match raw_post {
        "reboot" => PostInstallAction::Reboot,
        "poweroff" => PostInstallAction::Poweroff,
        "none" => PostInstallAction::None,
        other => {
            return Err(format!(
                "Invalid cidata configuration:\n  - Invalid post_install_action: '{other}'"
            ));
        }
    };

    let config = InstallConfig {
        keyboard_code: value_as_string(data.get("keyboard").or_else(|| data.get("keyboard_code")))
            .unwrap_or_else(|| "us".to_string()),
        timezone: value_as_string(data.get("timezone")).unwrap_or_else(|| "UTC".to_string()),
        locale: value_as_string(data.get("locale")).unwrap_or_else(|| "en_US.UTF-8".to_string()),
        full_name: value_as_string(
            user_block
                .and_then(|u| u.get("full_name"))
                .or_else(|| data.get("full_name")),
        )
        .unwrap_or_else(|| "Kanso User".to_string()),
        username: value_as_string(
            user_block
                .and_then(|u| u.get("username"))
                .or_else(|| data.get("username")),
        )
        .unwrap_or_else(|| "kanso".to_string()),
        password: value_as_string(
            user_block
                .and_then(|u| u.get("password"))
                .or_else(|| data.get("password")),
        )
        .unwrap_or_default(),
        hostname: value_as_string(data.get("hostname")).unwrap_or_else(|| "kanso".to_string()),
        target_disk: value_as_string(
            disk_block
                .and_then(|d| d.get("target"))
                .or_else(|| data.get("target_disk")),
        )
        .unwrap_or_else(|| "/dev/vda".to_string()),
        disk_mode,
        free_space_start_mib: disk_block
            .and_then(|d| d.get("free_space_start_mib"))
            .or_else(|| data.get("free_space_start_mib"))
            .and_then(|v| v.as_i64()),
        free_space_end_mib: disk_block
            .and_then(|d| d.get("free_space_end_mib"))
            .or_else(|| data.get("free_space_end_mib"))
            .and_then(|v| v.as_i64()),
        reuse_esp_path: disk_block
            .and_then(|d| d.get("reuse_esp_path"))
            .or_else(|| data.get("reuse_esp_path"))
            .and_then(|v| v.as_str())
            .map(ToOwned::to_owned),
        target_disk_fingerprint: String::new(),
        firmware,
        luks_enabled: value_as_bool(
            sec_block
                .and_then(|s| s.get("luks_enabled"))
                .or_else(|| data.get("luks_enabled")),
        ),
        luks_passphrase: value_as_string(
            sec_block
                .and_then(|s| s.get("luks_passphrase"))
                .or_else(|| data.get("luks_passphrase")),
        )
        .unwrap_or_default(),
        install_qemu_guest_agent: value_as_bool(
            data.get("qemu_guest_agent")
                .or_else(|| data.get("install_qemu_guest_agent")),
        ),
        ssh_authorized_keys: ssh_keys,
        post_install_action,
    };

    let errors = config.validate(true);
    if !errors.is_empty() {
        return Err(format!(
            "Invalid cidata configuration:\n  - {}",
            errors.join("\n  - ")
        ));
    }
    Ok(config)
}

pub fn load_cidata_file(path: &Path) -> Result<InstallConfig, String> {
    if path.is_dir() {
        for name in CIDATA_FILENAMES {
            let candidate = path.join(name);
            if candidate.is_file() {
                let text = fs::read_to_string(&candidate)
                    .map_err(|e| format!("Failed reading {}: {e}", candidate.display()))?;
                return config_from_cidata_map(&parse_cidata_text(&text)?);
            }
        }
        return Err(format!(
            "No cidata configuration file found inside directory: {}",
            path.display()
        ));
    }
    let text = fs::read_to_string(path)
        .map_err(|e| format!("Failed reading {}: {e}", path.display()))?;
    config_from_cidata_map(&parse_cidata_text(&text)?)
}

pub fn resolve_cidata_keyboard(raw: &str) -> Option<&'static KeyboardLayout> {
    let code = raw.trim().to_ascii_lowercase();
    if code.is_empty() {
        return None;
    }
    if let Some(kb) = keyboard_by_code(&code) {
        return Some(kb);
    }
    KEYBOARD_LAYOUTS
        .iter()
        .find(|kb| kb.xkb_layout == code && kb.xkb_variant.is_empty())
}

fn extract_try_live_keyboard(data: &Map<String, Value>) -> Option<String> {
    let raw = data
        .get("keyboard")
        .or_else(|| data.get("keyboard_code"))
        .or_else(|| data.get("xkb_layout"))
        .and_then(|v| v.as_str())?;
    resolve_cidata_keyboard(raw).map(|kb| kb.code.to_string())
}

fn find_entry_in_dir(dir: &Path) -> Option<CidataEntry> {
    if !dir.is_dir() {
        return None;
    }
    for marker in TRY_LIVE_MARKERS {
        let candidate = dir.join(marker);
        if candidate.is_file() {
            let kb = fs::read_to_string(&candidate)
                .ok()
                .and_then(|t| parse_cidata_text(t.trim()).ok())
                .and_then(|map| {
                    let data = map.get("kanso").and_then(|v| v.as_object()).unwrap_or(&map);
                    extract_try_live_keyboard(data)
                });
            return Some(CidataEntry::TryLive {
                path: candidate,
                keyboard_code: kb,
            });
        }
    }
    for name in CIDATA_FILENAMES {
        let candidate = dir.join(name);
        if candidate.is_file() {
            let Ok(text) = fs::read_to_string(&candidate) else {
                return Some(CidataEntry::Install { path: candidate });
            };
            let Ok(map) = parse_cidata_text(&text) else {
                return Some(CidataEntry::Install { path: candidate });
            };
            let data = map.get("kanso").and_then(|v| v.as_object()).unwrap_or(&map);
            let mode = data
                .get("mode")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_ascii_lowercase();
            if matches!(mode.as_str(), "try_live" | "try-live") {
                return Some(CidataEntry::TryLive {
                    path: candidate,
                    keyboard_code: extract_try_live_keyboard(data),
                });
            }
            return Some(CidataEntry::Install { path: candidate });
        }
    }
    None
}

pub fn discover_cidata_entry(search_dirs: &[&Path]) -> Option<CidataEntry> {
    for dir in search_dirs {
        if let Some(entry) = find_entry_in_dir(dir) {
            return Some(entry);
        }
    }
    for label in ["cidata", "CIDATA"] {
        let dev = PathBuf::from(format!("/dev/disk/by-label/{label}"));
        if dev.exists() {
            let mount_dir = PathBuf::from("/run/kanso-cidata");
            let _ = fs::create_dir_all(&mount_dir);
            if let Ok(status) = Command::new("mount")
                .args(["-o", "ro"])
                .arg(&dev)
                .arg(&mount_dir)
                .status()
                && status.success()
                && let Some(entry) = find_entry_in_dir(&mount_dir)
            {
                return Some(entry);
            }
        }
    }
    None
}

pub fn default_cidata_search_dirs() -> Vec<&'static Path> {
    vec![Path::new("/run/kanso-cidata"), Path::new("/mnt/cidata")]
}

pub fn discover_cidata_source(search_dirs: &[&Path]) -> Option<PathBuf> {
    match discover_cidata_entry(search_dirs) {
        Some(CidataEntry::Install { path }) => Some(path),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_json_and_yaml_cidata() {
        let json = r#"{
            "kanso": {
                "keyboard": "de",
                "timezone": "Europe/Berlin",
                "hostname": "kanso-vm",
                "firmware": "uefi",
                "user": { "full_name": "Kanso", "username": "kanso", "password": "secret" },
                "disk": { "target": "/dev/vda", "mode": "full_disk" },
                "qemu_guest_agent": true,
                "post_install_action": "poweroff"
            }
        }"#;
        let cfg = config_from_cidata_map(&parse_cidata_text(json).expect("json")).expect("cfg");
        assert_eq!(cfg.keyboard_code, "de");
        assert_eq!(cfg.firmware, Some(Firmware::Uefi));
        assert!(cfg.install_qemu_guest_agent);
        assert_eq!(cfg.post_install_action, PostInstallAction::Poweroff);

        let yaml = "\
kanso:
  keyboard: uk
  timezone: Europe/London
  hostname: box
  username: alice
  password: password123
  target_disk: /dev/vda
  ssh_authorized_keys:
    - ssh-ed25519 AAAA test
";
        let cfg2 = config_from_cidata_map(&parse_cidata_text(yaml).expect("yaml")).expect("cfg");
        assert_eq!(cfg2.username, "alice");
        assert_eq!(cfg2.ssh_authorized_keys.len(), 1);
    }

    #[test]
    fn detects_try_live_marker_and_keyboard() {
        let dir = std::env::temp_dir().join(format!("kanso-cidata-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&dir).expect("mkdir");
        fs::write(dir.join("kanso-try-live"), "keyboard: de\n").expect("write");
        let entry = discover_cidata_entry(&[dir.as_path()]);
        assert_eq!(
            entry,
            Some(CidataEntry::TryLive {
                path: dir.join("kanso-try-live"),
                keyboard_code: Some("de".to_string()),
            })
        );
        let _ = fs::remove_dir_all(&dir);
    }
}
