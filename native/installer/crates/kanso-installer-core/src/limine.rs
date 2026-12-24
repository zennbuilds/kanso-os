//! Limine bootloader configuration, Btrfs snapshot menus, and dual-boot detection.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::{Deserialize, Serialize};

use crate::firmware::Firmware;

pub const LIMINE_BIOS_STAGE_CANDIDATES: &[&str] = &["limine-bios.sys", "limine-bios.bin"];
pub const LIMINE_EFI_BINARY: &str = "BOOTX64.EFI";
pub const DEFAULT_LIMINE_SHARE_DIR: &str = "/usr/share/limine";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DetectedBootEntry {
    pub title: String,
    pub efi_path: String,
    pub protocol: String,
}

impl DetectedBootEntry {
    pub fn efi(title: impl Into<String>, efi_path: impl Into<String>) -> Self {
        Self {
            title: title.into(),
            efi_path: efi_path.into(),
            protocol: "efi".to_string(),
        }
    }
}

pub fn find_limine_bios_stage_file(share_dir: &Path) -> Option<PathBuf> {
    LIMINE_BIOS_STAGE_CANDIDATES
        .iter()
        .map(|name| share_dir.join(name))
        .find(|p| p.is_file())
}

pub fn require_bootloader_assets(firmware: Firmware, share_dir: &Path) -> Result<PathBuf, String> {
    match firmware {
        Firmware::Bios => find_limine_bios_stage_file(share_dir).ok_or_else(|| {
            format!(
                "Offline media is missing the Limine BIOS stage file ({}/limine-bios.sys). \
                 Rebuild the ISO with the 'limine' package, then retry.",
                share_dir.display()
            )
        }),
        Firmware::Uefi => {
            let efi_bin = share_dir.join(LIMINE_EFI_BINARY);
            if efi_bin.is_file() {
                Ok(efi_bin)
            } else {
                Err(format!(
                    "Offline media is missing the Limine UEFI binary ({}). \
                     Rebuild the ISO with the 'limine' package, then retry.",
                    efi_bin.display()
                ))
            }
        }
    }
}

pub fn parse_limine_scan_output(scan_output: &str) -> Vec<DetectedBootEntry> {
    let mut entries = Vec::new();
    let mut seen: BTreeSet<String> = BTreeSet::new();

    for raw in scan_output.lines() {
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        let normalized = line.replace('\\', "/");
        let lower = normalized.to_ascii_lowercase();

        if lower.contains("/efi/microsoft/boot/bootmgfw.efi")
            || lower.contains("efi/microsoft/boot/bootmgfw.efi")
        {
            let key = "/efi/microsoft/boot/bootmgfw.efi".to_string();
            if seen.insert(key) {
                entries.push(DetectedBootEntry::efi(
                    "Windows Boot Manager",
                    "/EFI/Microsoft/Boot/bootmgfw.efi",
                ));
            }
            continue;
        }

        if let Some(pos) = lower.find("/efi/") {
            let rest = &normalized[pos..];
            if let Some(end_idx) = rest.to_ascii_lowercase().find(".efi") {
                let candidate = &rest[..end_idx + 4];
                if candidate
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'/' | b'.' | b'_' | b'-'))
                {
                    let c_lower = candidate.to_ascii_lowercase();
                    if c_lower.contains("limine")
                        || c_lower.contains("kanso")
                        || c_lower.contains("bootx64.efi")
                    {
                        continue;
                    }
                    if seen.insert(c_lower) {
                        let vendor = candidate
                            .split('/')
                            .nth(2)
                            .filter(|s| !s.is_empty())
                            .unwrap_or("Other OS");
                        entries.push(DetectedBootEntry::efi(format!("{vendor} (EFI)"), candidate));
                    }
                }
            }
        }
    }
    entries
}

pub fn detect_efi_boot_entries(esp_mount: &Path, run_limine_scan: bool) -> Vec<DetectedBootEntry> {
    let mut detected = Vec::new();
    let mut seen: BTreeSet<String> = BTreeSet::new();

    if run_limine_scan
        && let Ok(proc_out) = Command::new("limine-scan").output()
        && proc_out.status.success()
        && !proc_out.stdout.is_empty()
    {
        for entry in parse_limine_scan_output(&String::from_utf8_lossy(&proc_out.stdout)) {
            if seen.insert(entry.efi_path.to_ascii_lowercase()) {
                detected.push(entry);
            }
        }
    }

    let win_efi = esp_mount.join("EFI").join("Microsoft").join("Boot").join("bootmgfw.efi");
    if win_efi.is_file() && seen.insert("/efi/microsoft/boot/bootmgfw.efi".to_string()) {
        detected.push(DetectedBootEntry::efi(
            "Windows Boot Manager",
            "/EFI/Microsoft/Boot/bootmgfw.efi",
        ));
    }
    detected
}

pub fn build_kernel_cmdline(
    root_uuid: &str,
    subvol: &str,
    luks_uuid: Option<&str>,
    readonly: bool,
    extra_params: &[&str],
) -> String {
    let mut tokens = Vec::with_capacity(10);
    if let Some(uuid) = luks_uuid {
        tokens.push(format!("rd.luks.name={uuid}=cryptroot"));
        tokens.push("root=/dev/mapper/cryptroot".to_string());
    } else {
        tokens.push(format!("root=UUID={root_uuid}"));
    }
    tokens.push(format!("rootflags=subvol={subvol}"));
    tokens.push(if readonly { "ro" } else { "rw" }.to_string());
    tokens.extend(
        ["quiet", "splash", "loglevel=3", "rd.udev.log_level=3"]
            .into_iter()
            .map(ToOwned::to_owned),
    );
    tokens.extend(extra_params.iter().map(|s| (*s).to_string()));
    tokens.join(" ")
}

#[allow(clippy::too_many_arguments)]
pub fn generate_limine_conf(
    root_uuid: &str,
    luks_uuid: Option<&str>,
    ucode_image: Option<&str>,
    detected_entries: &[DetectedBootEntry],
    snapshots: &[String],
    include_fallback_uki: Option<bool>,
    timeout: u32,
    firmware: Firmware,
) -> String {
    let (filtered_entries, effective_uki): (Vec<&DetectedBootEntry>, bool) = match firmware {
        Firmware::Bios => (
            detected_entries
                .iter()
                .filter(|e| e.protocol != "efi")
                .collect(),
            false,
        ),
        Firmware::Uefi => (
            detected_entries.iter().collect(),
            include_fallback_uki.unwrap_or(true),
        ),
    };

    let primary_cmdline = build_kernel_cmdline(root_uuid, "@", luks_uuid, false, &[]);
    let factory_cmdline = build_kernel_cmdline(root_uuid, "@factory", luks_uuid, true, &[]);

    let firmware_note = match firmware {
        Firmware::Bios => "# Boot firmware: BIOS (Limine BIOS, linux protocol entries only)",
        Firmware::Uefi => "# Boot firmware: UEFI (Limine EFI)",
    };

    let mut lines = vec![
        "# Kanso OS Limine Bootloader Configuration".to_string(),
        firmware_note.to_string(),
        format!("timeout: {timeout}"),
        "default_entry: 1".to_string(),
        "quiet: no".to_string(),
        "interface_branding: Kanso OS".to_string(),
        "interface_branding_colour: 6".to_string(),
        "term_background: 0a192c".to_string(),
        "term_foreground: f4faff".to_string(),
        "term_palette: 000000;ff7588;68d391;fbd38d;63b3ed;b888f5;62d6f5;f4faff".to_string(),
        "term_palette_bright: 30404e;ff8f9f;82e0a5;ffe0a8;82c4f8;d2acff;9ce6f8;ffffff".to_string(),
        "term_background_bright: 132845".to_string(),
        "term_foreground_bright: 62d6f5".to_string(),
        String::new(),
        "/Kanso OS".to_string(),
        "    protocol: linux".to_string(),
        "    path: boot():/vmlinuz-linux".to_string(),
        format!("    cmdline: {primary_cmdline}"),
    ];
    if let Some(ucode) = ucode_image {
        lines.push(format!("    module_path: boot():/{}", ucode.trim_start_matches('/')));
    }
    lines.push("    module_path: boot():/initramfs-linux.img".to_string());

    if effective_uki {
        lines.extend([
            String::new(),
            "/Kanso OS (Fallback UKI)".to_string(),
            "    protocol: efi".to_string(),
            "    path: boot():/kanso-fallback.efi".to_string(),
        ]);
    }

    for entry in filtered_entries {
        lines.extend([
            String::new(),
            format!("/{}", entry.title),
            format!("    protocol: {}", entry.protocol),
            format!("    path: boot():{}", entry.efi_path),
        ]);
    }

    lines.extend([
        String::new(),
        "# --- KANSO-SNAPSHOTS-START ---".to_string(),
        "/+Kanso OS Snapshots".to_string(),
        "    //Factory Baseline (@factory)".to_string(),
        "    protocol: linux".to_string(),
        "    path: boot():/vmlinuz-linux".to_string(),
        format!("    cmdline: {factory_cmdline}"),
    ]);
    if let Some(ucode) = ucode_image {
        lines.push(format!("    module_path: boot():/{}", ucode.trim_start_matches('/')));
    }
    lines.push("    module_path: boot():/initramfs-linux.img".to_string());

    for snap in snapshots {
        let snap_subvol = format!("@snapshots/{snap}");
        let snap_cmdline = build_kernel_cmdline(root_uuid, &snap_subvol, luks_uuid, true, &[]);
        lines.extend([
            format!("    //Snapshot {snap}"),
            "    protocol: linux".to_string(),
            "    path: boot():/vmlinuz-linux".to_string(),
            format!("    cmdline: {snap_cmdline}"),
        ]);
        if let Some(ucode) = ucode_image {
            lines.push(format!("    module_path: boot():/{}", ucode.trim_start_matches('/')));
        }
        lines.push("    module_path: boot():/initramfs-linux.img".to_string());
    }

    lines.push("# --- KANSO-SNAPSHOTS-END ---".to_string());
    lines.push(String::new());
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_windows_and_other_efi_entries() {
        let out = "\
path: boot():/EFI/Microsoft/Boot/bootmgfw.efi
path: boot():/EFI/fedora/grubx64.efi
path: boot():/EFI/Kanso/BOOTX64.EFI
path: boot():/EFI/BOOT/BOOTX64.EFI
";
        let entries = parse_limine_scan_output(out);
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].title, "Windows Boot Manager");
        assert_eq!(entries[1].title, "fedora (EFI)");
    }

    #[test]
    fn bios_conf_omits_efi_entries_and_uki() {
        let entries = vec![DetectedBootEntry::efi("Windows Boot Manager", "/EFI/Microsoft/Boot/bootmgfw.efi")];
        let conf = generate_limine_conf(
            "root-123",
            Some("luks-456"),
            Some("amd-ucode.img"),
            &entries,
            &["pre-update".to_string()],
            None,
            4,
            Firmware::Bios,
        );
        assert!(!conf.contains("Fallback UKI"));
        assert!(!conf.contains("Windows Boot Manager"));
        assert!(conf.contains("rd.luks.name=luks-456=cryptroot"));
        assert!(conf.contains("module_path: boot():/amd-ucode.img"));
        assert!(conf.contains("Factory Baseline (@factory)"));
        assert!(conf.contains("Snapshot pre-update"));
        assert!(conf.contains("# --- KANSO-SNAPSHOTS-START ---"));
        assert!(conf.contains("# --- KANSO-SNAPSHOTS-END ---"));
    }
}
