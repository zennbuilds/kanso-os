//! Boot firmware detection: UEFI (`/sys/firmware/efi`) vs legacy BIOS.

use std::path::Path;

use serde::{Deserialize, Serialize};

pub const DEFAULT_SYS_FIRMWARE: &str = "/sys/firmware";

/// Firmware mode that launched the live installer.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Firmware {
    Uefi,
    Bios,
}

impl Firmware {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Uefi => "uefi",
            Self::Bios => "bios",
        }
    }

    pub fn display_label(self) -> &'static str {
        match self {
            Self::Uefi => "UEFI",
            Self::Bios => "Legacy BIOS",
        }
    }

    pub fn bootloader_label(self) -> &'static str {
        match self {
            Self::Uefi => "UEFI (Limine EFI)",
            Self::Bios => "Legacy BIOS (Limine BIOS)",
        }
    }

    pub fn parse_opt(value: &str) -> Option<Self> {
        match value.trim().to_ascii_lowercase().as_str() {
            "uefi" => Some(Self::Uefi),
            "bios" => Some(Self::Bios),
            _ => None,
        }
    }
}

/// Detect running firmware from `/sys/firmware`.
pub fn detect_firmware() -> Firmware {
    detect_firmware_at(Path::new(DEFAULT_SYS_FIRMWARE))
}

/// Detect running firmware from an injectable sysfs root.
///
/// Only a UEFI-booted kernel exposes `<sys_firmware_root>/efi`.
pub fn detect_firmware_at(sys_firmware_root: &Path) -> Firmware {
    if sys_firmware_root.join("efi").is_dir() {
        Firmware::Uefi
    } else {
        Firmware::Bios
    }
}

/// Coerce an arbitrary string into `Option<Firmware>`.
pub fn normalize_firmware(value: Option<&str>) -> Option<Firmware> {
    value.and_then(Firmware::parse_opt)
}

/// Prefer an explicit configured firmware; fall back to detected firmware.
///
/// When `require_match` is true (live unattended installs), an explicit
/// `configured` firmware that disagrees with `detected` returns an error
/// before any disk operation is planned.
pub fn resolve_firmware(
    configured: Option<Firmware>,
    detected: Firmware,
    require_match: bool,
) -> Result<Firmware, String> {
    if let Some(cfg) = configured {
        if require_match && cfg != detected {
            return Err(format!(
                "Refusing unattended install: configured firmware '{}' does not match \
                 the booting firmware '{}'. Boot the installer via {} or omit/update \
                 the 'firmware' key in cidata.",
                cfg.as_str(),
                detected.as_str(),
                cfg.as_str().to_ascii_uppercase(),
            ));
        }
        return Ok(cfg);
    }
    Ok(detected)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn detect_firmware_from_sysfs_shape() {
        let base = std::env::temp_dir().join(format!("kanso-fw-test-{}", uuid::Uuid::new_v4()));
        let uefi_root = base.join("uefi");
        let bios_root = base.join("bios");
        let missing = base.join("does-not-exist");
        fs::create_dir_all(uefi_root.join("efi")).expect("create efi dir");
        fs::create_dir_all(&bios_root).expect("create bios root");

        assert_eq!(detect_firmware_at(&uefi_root), Firmware::Uefi);
        assert_eq!(detect_firmware_at(&bios_root), Firmware::Bios);
        assert_eq!(detect_firmware_at(&missing), Firmware::Bios);

        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn resolve_firmware_enforces_match_when_requested() {
        assert_eq!(resolve_firmware(None, Firmware::Uefi, true), Ok(Firmware::Uefi));
        assert_eq!(resolve_firmware(None, Firmware::Bios, true), Ok(Firmware::Bios));
        assert_eq!(
            resolve_firmware(Some(Firmware::Uefi), Firmware::Uefi, true),
            Ok(Firmware::Uefi)
        );
        assert_eq!(
            resolve_firmware(Some(Firmware::Bios), Firmware::Uefi, false),
            Ok(Firmware::Bios)
        );
        let err = resolve_firmware(Some(Firmware::Uefi), Firmware::Bios, true)
            .expect_err("mismatch must fail");
        assert!(err.contains("uefi") && err.contains("bios"));
    }

    #[test]
    fn normalize_firmware_rejects_unknown_values() {
        assert_eq!(normalize_firmware(Some("uefi")), Some(Firmware::Uefi));
        assert_eq!(normalize_firmware(Some("BIOS")), Some(Firmware::Bios));
        assert_eq!(normalize_firmware(Some("efi")), None);
        assert_eq!(normalize_firmware(Some("")), None);
        assert_eq!(normalize_firmware(None), None);
    }
}
