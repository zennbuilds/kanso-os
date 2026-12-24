//! Disk discovery, free-space dual-boot analysis, partition planning, and visual segment layout.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;
use std::process::Command;

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::config::DiskMode;
use crate::firmware::Firmware;

pub const EFI_GUID: &str = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b";
pub const WINDOWS_DATA_GUID: &str = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7";
pub const BIOS_BOOT_GUID: &str = "21686148-6449-6e6f-744e-656564454649";
pub const MIN_ESP_MIB: i64 = 260;
pub const MIN_SHARED_ESP_MIB: i64 = 1024;
pub const DEFAULT_ESP_MIB: i64 = 1024;
pub const BIOS_BOOT_MIB: i64 = 1;
pub const MIN_ROOT_MIB: i64 = 20 * 1024;
pub const GPT_ALIGN_START_MIB: i64 = 1;
pub const MIN_FULL_DISK_MIB: i64 = GPT_ALIGN_START_MIB + DEFAULT_ESP_MIB + MIN_ROOT_MIB + 2;
pub const MIN_BIOS_FULL_DISK_MIB: i64 = MIN_FULL_DISK_MIB + BIOS_BOOT_MIB;
pub const MIN_BIOS_FREE_SPACE_MIB: i64 = BIOS_BOOT_MIB + DEFAULT_ESP_MIB + MIN_ROOT_MIB;
pub const MBR_BOOT_CODE_BYTES: usize = 440;
pub const BOOT_MEDIA_MOUNTPOINTS: &[&str] = &["/run/archiso/bootmnt", "/run/kanso-iso/bootmnt"];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ExistingPartition {
    pub path: String,
    pub number: u32,
    pub start_mib: i64,
    pub end_mib: i64,
    pub size_mib: i64,
    pub fstype: String,
    pub parttype: String,
    pub label: String,
    pub os_hint: String,
    pub mountpoint: String,
}

impl ExistingPartition {
    pub fn is_esp(&self) -> bool {
        if !self.parttype.is_empty() {
            return self.parttype.eq_ignore_ascii_case(EFI_GUID);
        }
        matches!(self.fstype.to_ascii_lowercase().as_str(), "vfat" | "fat32")
            && self.size_mib >= MIN_ESP_MIB
            && self.size_mib <= 4096
    }

    pub fn is_bios_boot(&self) -> bool {
        self.parttype.eq_ignore_ascii_case(BIOS_BOOT_GUID)
    }
}

pub fn is_critical_system_mountpoint(mp: &str) -> bool {
    matches!(mp, "/" | "/boot" | "/usr" | "/var" | "/etc" | "/home" | "/nix")
        || mp.starts_with("/run/")
        || mp.starts_with("/sys")
        || mp.starts_with("/proc")
        || mp.starts_with("/dev")
}

/// Allocate `count` free GPT partition numbers in `1..=128`.
/// Prefers consecutive slots after `max` when they fit; otherwise reuses the lowest unused slots.
fn allocate_gpt_partition_numbers(
    existing: &[ExistingPartition],
    count: usize,
) -> Result<Vec<u32>, String> {
    let used: BTreeSet<u32> = existing.iter().map(|p| p.number).collect();
    let max_num = used.iter().copied().max().unwrap_or(0);
    if max_num.saturating_add(count as u32) <= 128 && (max_num as usize) + count <= 128 {
        return Ok((max_num + 1..=max_num + count as u32).collect());
    }
    let free: Vec<u32> = (1u32..=128).filter(|n| !used.contains(n)).take(count).collect();
    if free.len() < count {
        return Err(
            "This GPT drive does not have enough free partition slots (maximum 128 entries). Remove an unused partition or use Full Disk mode."
                .to_string(),
        );
    }
    Ok(free)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct FreeRegion {
    pub start_mib: i64,
    pub end_mib: i64,
}

impl FreeRegion {
    pub fn size_mib(self) -> i64 {
        (self.end_mib - self.start_mib).max(0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DiskInfo {
    pub path: String,
    pub model: String,
    pub size_bytes: u64,
    pub transport: String,
    pub removable: bool,
    pub partitions: Vec<ExistingPartition>,
    pub free_regions: Vec<FreeRegion>,
    pub is_boot_media: bool,
    pub serial: String,
    /// `"gpt"`, `"msdos"`, or `""` when unknown.
    pub partition_table: String,
    pub mbr_boot_code_present: Option<bool>,
    #[serde(default)]
    pub active_holders: Vec<String>,
}

impl DiskInfo {
    pub fn size_mib(&self) -> i64 {
        (self.size_bytes / (1024 * 1024)) as i64
    }

    pub fn size_gib(&self) -> f64 {
        self.size_bytes as f64 / (1024.0 * 1024.0 * 1024.0)
    }

    pub fn mounted_partitions(&self) -> Vec<&ExistingPartition> {
        self.partitions
            .iter()
            .filter(|p| !p.mountpoint.is_empty())
            .collect()
    }

    pub fn existing_esp(&self) -> Option<&ExistingPartition> {
        self.partitions
            .iter()
            .find(|p| p.is_esp() && p.size_mib >= MIN_SHARED_ESP_MIB)
    }

    pub fn any_esp(&self) -> Option<&ExistingPartition> {
        self.partitions.iter().find(|p| p.is_esp())
    }

    pub fn existing_bios_boot_partition(&self) -> Option<&ExistingPartition> {
        self.partitions.iter().find(|p| p.is_bios_boot())
    }

    pub fn largest_free_region(&self) -> Option<FreeRegion> {
        self.free_regions.iter().copied().max_by_key(|r| r.size_mib())
    }

    pub fn detected_oses(&self) -> Vec<String> {
        let mut seen = Vec::new();
        for part in &self.partitions {
            if !part.os_hint.is_empty()
                && part.os_hint != "EFI System Partition"
                && !seen.contains(&part.os_hint)
            {
                seen.push(part.os_hint.clone());
            }
        }
        seen
    }

    pub fn all_detected_hints(&self) -> Vec<String> {
        let mut seen = Vec::new();
        for part in &self.partitions {
            if !part.os_hint.is_empty() && !seen.contains(&part.os_hint) {
                seen.push(part.os_hint.clone());
            }
        }
        seen
    }

    pub fn transport_badge(&self) -> &'static str {
        match self.transport.to_ascii_lowercase().as_str() {
            "nvme" => "NVMe",
            "sata" => "SATA",
            "usb" => "USB",
            "virtio" => "VirtIO",
            "mmc" => "eMMC",
            _ if self.removable => "Removable",
            _ => "Drive",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlannedPartition {
    /// `"bios-boot"` | `"boot"` | `"esp"` | `"root"` | `"luks-root"`
    pub role: String,
    pub path: String,
    pub number: u32,
    pub start_mib: i64,
    pub end_mib: i64,
    /// `"none"` | `"fat32"` | `"btrfs"` | `"luks2+btrfs"`
    pub filesystem: String,
    pub format_partition: bool,
    pub mountpoint: String,
    pub note: String,
}

impl PlannedPartition {
    pub fn size_mib(&self) -> i64 {
        (self.end_mib - self.start_mib).max(0)
    }
}

/// Visual segment kind shared identically by GTK4 Cairo `DiskBar` and Ratatui TUI `DiskBar`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SegmentKind {
    Windows,
    Linux,
    MacOs,
    Esp,
    OtherOs,
    FreeSpace,
    Erased,
    BiosBoot,
    KansoBoot,
    KansoRoot,
    KansoLuksRoot,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct VisualSegment {
    pub kind: SegmentKind,
    pub label: String,
    pub path: String,
    pub filesystem: String,
    pub action: String,
    pub start_mib: i64,
    pub end_mib: i64,
    pub note: String,
}

impl VisualSegment {
    pub fn size_mib(&self) -> i64 {
        (self.end_mib - self.start_mib).max(0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PartitionPlan {
    pub disk: DiskInfo,
    pub mode: DiskMode,
    pub luks_enabled: bool,
    pub wipe_disk: bool,
    pub esp_partition: PlannedPartition,
    pub root_partition: PlannedPartition,
    pub preserved_partitions: Vec<ExistingPartition>,
    pub warnings: Vec<String>,
    pub firmware: Firmware,
    pub bios_boot_partition: Option<PlannedPartition>,
}

impl PartitionPlan {
    pub fn all_planned(&self) -> Vec<&PlannedPartition> {
        let mut out = Vec::with_capacity(3);
        if let Some(ref bios) = self.bios_boot_partition {
            out.push(bios);
        }
        out.push(&self.esp_partition);
        out.push(&self.root_partition);
        out
    }

    /// Proportional segments describing the drive's **current** state (Before).
    pub fn before_segments(&self) -> Vec<VisualSegment> {
        disk_before_segments(&self.disk, self.wipe_disk)
    }

    /// Proportional segments describing the drive's **planned** state (After).
    pub fn after_segments(&self) -> Vec<VisualSegment> {
        let mut segs: Vec<VisualSegment> = Vec::new();
        for part in &self.preserved_partitions {
            segs.push(VisualSegment {
                kind: classify_existing(part),
                label: if part.os_hint.is_empty() {
                    part.label.clone()
                } else {
                    part.os_hint.clone()
                },
                path: part.path.clone(),
                filesystem: if part.fstype.is_empty() {
                    "raw".to_string()
                } else {
                    part.fstype.clone()
                },
                action: "KEEP".to_string(),
                start_mib: part.start_mib,
                end_mib: part.end_mib,
                note: if part.os_hint.is_empty() {
                    "Preserved untouched".to_string()
                } else {
                    format!("Preserved ({})", part.os_hint)
                },
            });
        }
        for planned in self.all_planned() {
            let (kind, label, action) = match planned.role.as_str() {
                "bios-boot" => (SegmentKind::BiosBoot, "BIOS Boot".to_string(), "CREATE"),
                "esp" if !planned.format_partition => (
                    SegmentKind::Esp,
                    "Shared EFI".to_string(),
                    "REUSE",
                ),
                "esp" | "boot" => (SegmentKind::KansoBoot, "Boot".to_string(), "FORMAT"),
                "luks-root" => (SegmentKind::KansoLuksRoot, "Kanso OS (Encrypted)".to_string(), "FORMAT"),
                _ => (SegmentKind::KansoRoot, "Kanso OS".to_string(), "FORMAT"),
            };
            segs.push(VisualSegment {
                kind,
                label,
                path: planned.path.clone(),
                filesystem: planned.filesystem.clone(),
                action: action.to_string(),
                start_mib: planned.start_mib,
                end_mib: planned.end_mib,
                note: planned.note.clone(),
            });
        }
        segs.sort_by_key(|s| (s.start_mib, s.end_mib));
        fill_gaps_as_free(segs, self.disk.size_mib())
    }

    /// Plain-text summary table for logs and accessible descriptions.
    pub fn render_preview(&self) -> String {
        let table_label = match self.disk.partition_table.as_str() {
            "gpt" => "GPT",
            "msdos" => "MBR (msdos)",
            _ => "unknown",
        };
        let table_suffix = if self.wipe_disk && self.disk.partition_table != "gpt" {
            " — replaced with GPT (full-disk erase)"
        } else {
            ""
        };
        let mut lines = vec![
            format!(
                "Target Drive : {} ({}, {:.1} GiB)",
                self.disk.path,
                if self.disk.model.is_empty() {
                    "Storage Drive"
                } else {
                    &self.disk.model
                },
                self.disk.size_gib()
            ),
            format!("Firmware     : {}", self.firmware.bootloader_label()),
            format!("Partition tbl: {table_label}{table_suffix}"),
            format!(
                "Install Mode : {}",
                if self.mode == DiskMode::FullDisk {
                    "Full Disk (erases entire drive)"
                } else {
                    "Free Space (Dual-Boot — preserves existing OS)"
                }
            ),
            format!(
                "Encryption   : {}",
                if self.luks_enabled {
                    "LUKS2 (Argon2id) + Btrfs zstd"
                } else {
                    "Standard Btrfs zstd (no LUKS2)"
                }
            ),
            String::new(),
            format!(
                "{:<16} {:<10} {:<14} {:>10}  Role / Note",
                "Partition", "Action", "Filesystem", "Size"
            ),
            "-".repeat(74),
        ];

        for part in &self.preserved_partitions {
            let hint = if part.os_hint.is_empty() {
                "Preserved".to_string()
            } else {
                format!("Preserved ({})", part.os_hint)
            };
            lines.push(format!(
                "{:<16} {:<10} {:<14} {:>10}  {}",
                part.path,
                "KEEP",
                if part.fstype.is_empty() { "raw" } else { &part.fstype },
                format_mib(part.size_mib),
                hint
            ));
        }

        if self.mode == DiskMode::FullDisk && !self.disk.partitions.is_empty() {
            lines.push(format!(
                "  Existing partitions on {} that Full Disk mode will erase:",
                self.disk.path
            ));
            for part in &self.disk.partitions {
                let hint = if !part.os_hint.is_empty() {
                    part.os_hint.as_str()
                } else if !part.fstype.is_empty() {
                    part.fstype.as_str()
                } else {
                    "unknown contents"
                };
                lines.push(format!(
                    "{:<16} {:<10} {:<14} {:>10}  {}",
                    part.path,
                    "ERASE",
                    if part.fstype.is_empty() { "raw" } else { &part.fstype },
                    format_mib(part.size_mib),
                    hint
                ));
            }
        }

        for planned in self.all_planned() {
            let action = if planned.role == "bios-boot" {
                "CREATE"
            } else if planned.format_partition {
                "FORMAT"
            } else {
                "REUSE"
            };
            let note = if planned.note.is_empty() {
                &planned.mountpoint
            } else {
                &planned.note
            };
            lines.push(format!(
                "{:<16} {:<10} {:<14} {:>10}  {}",
                planned.path,
                action,
                planned.filesystem,
                format_mib(planned.size_mib()),
                note
            ));
        }

        if !self.warnings.is_empty() {
            lines.push(String::new());
            for warning in &self.warnings {
                lines.push(format!("  ! {warning}"));
            }
        }
        lines.join("\n")
    }
}

pub fn disk_before_segments(disk: &DiskInfo, mark_erased: bool) -> Vec<VisualSegment> {
    let mut segs: Vec<VisualSegment> = Vec::new();
    for part in &disk.partitions {
        let is_erased = mark_erased;
        segs.push(VisualSegment {
            kind: if is_erased {
                SegmentKind::Erased
            } else {
                classify_existing(part)
            },
            label: if !part.os_hint.is_empty() {
                part.os_hint.clone()
            } else if !part.label.is_empty() {
                part.label.clone()
            } else if !part.fstype.is_empty() {
                part.fstype.to_ascii_uppercase()
            } else {
                "Partition".to_string()
            },
            path: part.path.clone(),
            filesystem: if part.fstype.is_empty() {
                "raw".to_string()
            } else {
                part.fstype.clone()
            },
            action: if is_erased { "ERASE" } else { "EXISTING" }.to_string(),
            start_mib: part.start_mib,
            end_mib: part.end_mib,
            note: if is_erased {
                "Will be erased by Full Disk install".to_string()
            } else if !part.mountpoint.is_empty() {
                format!("Currently mounted at {}", part.mountpoint)
            } else {
                "Existing partition".to_string()
            },
        });
    }
    segs.sort_by_key(|s| (s.start_mib, s.end_mib));
    fill_gaps_as_free(segs, disk.size_mib())
}

fn classify_existing(part: &ExistingPartition) -> SegmentKind {
    let hint = part.os_hint.to_ascii_lowercase();
    if part.is_esp() || hint.contains("efi") {
        SegmentKind::Esp
    } else if hint.contains("windows") {
        SegmentKind::Windows
    } else if hint.contains("macos") {
        SegmentKind::MacOs
    } else if hint.contains("linux") || hint.contains("kanso") {
        SegmentKind::Linux
    } else {
        SegmentKind::OtherOs
    }
}

fn fill_gaps_as_free(segs: Vec<VisualSegment>, total_mib: i64) -> Vec<VisualSegment> {
    if total_mib <= 0 {
        return segs;
    }
    let mut out = Vec::with_capacity(segs.len() + 2);
    let mut cursor: i64 = 0;
    for seg in segs {
        if seg.start_mib - cursor >= 128 {
            out.push(VisualSegment {
                kind: SegmentKind::FreeSpace,
                label: "Free Space".to_string(),
                path: String::new(),
                filesystem: "unallocated".to_string(),
                action: "FREE".to_string(),
                start_mib: cursor,
                end_mib: seg.start_mib,
                note: "Unallocated space".to_string(),
            });
        }
        cursor = cursor.max(seg.end_mib);
        out.push(seg);
    }
    if total_mib - cursor >= 128 {
        out.push(VisualSegment {
            kind: SegmentKind::FreeSpace,
            label: "Free Space".to_string(),
            path: String::new(),
            filesystem: "unallocated".to_string(),
            action: "FREE".to_string(),
            start_mib: cursor,
            end_mib: total_mib,
            note: "Unallocated space".to_string(),
        });
    }
    out
}

pub fn format_mib(mib: i64) -> String {
    if mib >= 1024 {
        format!("{:.1} GiB", mib as f64 / 1024.0)
    } else {
        format!("{mib} MiB")
    }
}

/// Human-friendly storage size (`512 GiB` when whole, `231.5 GiB` otherwise).
pub fn format_size_clean(mib: i64) -> String {
    if mib >= 1024 {
        let gib = mib as f64 / 1024.0;
        if (gib - gib.round()).abs() < 0.05 {
            format!("{:.0} GiB", gib.round())
        } else {
            format!("{gib:.1} GiB")
        }
    } else {
        format!("{mib} MiB")
    }
}

/// Minimum unallocated free space needed for a non-destructive Free-Space install on `disk`.
pub fn required_free_space_mib(disk: &DiskInfo, firmware: Firmware) -> i64 {
    if firmware == Firmware::Bios {
        MIN_BIOS_FREE_SPACE_MIB
    } else if disk.existing_esp().is_some() {
        MIN_ROOT_MIB
    } else {
        DEFAULT_ESP_MIB + MIN_ROOT_MIB
    }
}

/// Choose the safest default drive & install mode shared by both GUI and TUI.
/// Prefers a healthy drive with an existing OS/data partition and enough free space (Dual-Boot).
pub fn select_default_disk_and_mode(usable: &[DiskInfo]) -> (usize, DiskMode) {
    let fits_free_space = |d: &DiskInfo| {
        let req = required_free_space_mib(d, Firmware::Uefi);
        d.largest_free_region().is_some_and(|r| r.size_mib() >= req)
    };
    let has_existing_data = |d: &DiskInfo| {
        !d.detected_oses().is_empty() || d.partitions.iter().any(|p| !p.is_esp())
    };
    let best_idx = usable
        .iter()
        .position(|d| {
            validate_target_disk(d).is_ok() && has_existing_data(d) && fits_free_space(d)
        })
        .or_else(|| usable.iter().position(|d| validate_target_disk(d).is_ok()))
        .unwrap_or(0);
    let mode = usable
        .get(best_idx)
        .map(|d| {
            if has_existing_data(d) && fits_free_space(d) {
                DiskMode::FreeSpace
            } else {
                DiskMode::FullDisk
            }
        })
        .unwrap_or(DiskMode::FullDisk);
    (best_idx, mode)
}

/// Unmount all mounted partitions (or deactivate active swap) on a non-boot-media disk
/// so users can recover cleanly from busy drives without dropping to a terminal.
pub fn unmount_disk_partitions(disk: &DiskInfo) -> Result<(), String> {
    if disk.is_boot_media {
        return Err("Refusing to unmount the live USB boot media.".to_string());
    }
    if !disk.active_holders.is_empty() {
        return Err(format!(
            "Cannot unmount {} while active LVM/LUKS/RAID volumes are open ({}). Close or deactivate them first.",
            disk.path,
            disk.active_holders.join(", ")
        ));
    }
    let mounted = disk.mounted_partitions();
    if mounted.is_empty() {
        return Ok(());
    }
    for part in &mounted {
        if is_critical_system_mountpoint(&part.mountpoint) {
            return Err(format!(
                "Refusing to unmount {} because it is mounted at critical system path '{}'.",
                part.path, part.mountpoint
            ));
        }
    }
    let mut errors = Vec::new();
    for part in mounted {
        let is_swap = part.mountpoint == "[SWAP]";
        let tool = if is_swap { "swapoff" } else { "umount" };
        let out = Command::new(tool)
            .arg(&part.path)
            .output()
            .map_err(|e| format!("Failed to run {tool} on {}: {e}", part.path))?;
        if !out.status.success() {
            let msg = String::from_utf8_lossy(&out.stderr).trim().to_string();
            errors.push(format!("{}: {}", part.path, if msg.is_empty() { "busy" } else { &msg }));
        }
    }
    if errors.is_empty() {
        Ok(())
    } else {
        Err(format!("Could not unmount all partitions: {}", errors.join("; ")))
    }
}

pub fn partition_path(disk_path: &str, number: u32) -> Result<String, String> {
    if disk_path.is_empty() {
        return Err("Disk path must not be empty.".to_string());
    }
    if number < 1 {
        return Err(format!("Partition number must be positive, got {number}."));
    }
    if disk_path.bytes().last().is_some_and(|b| b.is_ascii_digit()) {
        Ok(format!("{disk_path}p{number}"))
    } else {
        Ok(format!("{disk_path}{number}"))
    }
}

pub fn parent_disk_path<'a>(partition: &str, disk_paths: &'a [&str]) -> Option<&'a str> {
    for &disk in disk_paths {
        if disk.is_empty() || !partition.starts_with(disk) {
            continue;
        }
        let suffix = &partition[disk.len()..];
        if disk.bytes().last().is_some_and(|b| b.is_ascii_digit()) {
            if let Some(num) = suffix.strip_prefix('p')
                && !num.is_empty()
                && num.bytes().all(|b| b.is_ascii_digit())
                && num.parse::<u32>().ok().is_some_and(|n| n >= 1)
            {
                return Some(disk);
            }
        } else if !suffix.is_empty()
            && suffix.bytes().all(|b| b.is_ascii_digit())
            && suffix.parse::<u32>().ok().is_some_and(|n| n >= 1)
        {
            return Some(disk);
        }
    }
    None
}

pub fn boot_media_sources(mounts_text: &str) -> BTreeSet<String> {
    let mut sources = BTreeSet::new();
    for line in mounts_text.lines() {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() < 3 {
            continue;
        }
        let (source, mountpoint, fstype) = (fields[0], fields[1], fields[2]);
        if BOOT_MEDIA_MOUNTPOINTS.contains(&mountpoint) || fstype == "iso9660" {
            sources.insert(source.to_string());
        }
    }
    sources
}

/// Stable SHA-256 identity for a confirmed target drive.
pub fn disk_fingerprint(disk: &DiskInfo) -> String {
    let mut lines = vec![
        format!("path={}", disk.path),
        format!("model={}", disk.model),
        format!("serial={}", disk.serial),
        format!("size_bytes={}", disk.size_bytes),
        format!("transport={}", disk.transport),
        format!("removable={}", if disk.removable { "True" } else { "False" }),
        format!("partition_table={}", disk.partition_table),
        format!(
            "mbr_boot_code_present={}",
            match disk.mbr_boot_code_present {
                Some(true) => "True",
                Some(false) => "False",
                None => "None",
            }
        ),
    ];
    let mut parts: Vec<&ExistingPartition> = disk.partitions.iter().collect();
    parts.sort_by(|a, b| (a.number, &a.path).cmp(&(b.number, &b.path)));
    for part in parts {
        lines.push(format!(
            "{}|{}|{}|{}|{}|{}|{}|{}",
            part.path,
            part.number,
            part.start_mib,
            part.end_mib,
            part.size_mib,
            part.fstype,
            part.parttype,
            part.label
        ));
    }
    let mut hasher = Sha256::new();
    hasher.update(lines.join("\n").as_bytes());
    format!("{:x}", hasher.finalize())
}

pub fn validate_disk_identity(disk: &DiskInfo, expected_fingerprint: &str) -> Result<(), String> {
    if expected_fingerprint.is_empty() {
        return Ok(());
    }
    if disk_fingerprint(disk) != expected_fingerprint {
        return Err(format!(
            "Target drive {} ({}) no longer matches the drive you confirmed earlier — it may \
             have been replaced, replugged, or its partitions changed. Returning to disk selection \
             so you can confirm the correct drive again.",
            disk.path,
            if disk.model.is_empty() {
                "Storage Drive"
            } else {
                &disk.model
            }
        ));
    }
    Ok(())
}

pub fn validate_target_disk(disk: &DiskInfo) -> Result<(), String> {
    let label = format!(
        "{} ({}, {})",
        disk.path,
        if disk.model.is_empty() {
            "Storage Drive"
        } else {
            &disk.model
        },
        format_mib(disk.size_mib())
    );
    if disk.is_boot_media {
        return Err(format!(
            "{label} is the live USB boot media. Installing onto it would erase the \
             installer itself — choose a different internal drive."
        ));
    }
    if !disk.active_holders.is_empty() {
        return Err(format!(
            "{label} has active LVM/LUKS/RAID volumes ({}). Close or deactivate them before installing onto this drive.",
            disk.active_holders.join(", ")
        ));
    }
    let mounted = disk.mounted_partitions();
    if !mounted.is_empty() {
        let details: Vec<String> = mounted
            .iter()
            .map(|p| format!("{} mounted at {}", p.path, p.mountpoint))
            .collect();
        return Err(format!(
            "{label} is busy ({}). Unmount its partitions first, then choose the drive again.",
            details.join(", ")
        ));
    }
    if disk.size_mib() < MIN_ROOT_MIB {
        return Err(format!(
            "{label} is too small: Kanso OS needs at least {} for the Btrfs root filesystem \
             (plus a boot partition in Full Disk mode).",
            format_mib(MIN_ROOT_MIB)
        ));
    }
    Ok(())
}

pub fn infer_os_hint(fstype: &str, parttype: &str, label: &str) -> String {
    let fs = fstype.to_ascii_lowercase();
    let pt = parttype.to_ascii_lowercase();
    let lbl = label.to_ascii_lowercase();
    if pt == EFI_GUID {
        return "EFI System Partition".to_string();
    }
    if fs == "bitlocker" {
        return "Windows (BitLocker)".to_string();
    }
    if fs == "ntfs" || lbl.contains("windows") {
        return "Windows".to_string();
    }
    if fs == "btrfs" && lbl.contains("kanso") {
        return "Kanso OS".to_string();
    }
    if fs == "linux_raid_member" {
        return "Linux RAID Member".to_string();
    }
    if fs == "zfs_member" {
        return "ZFS Pool Member".to_string();
    }
    if fs == "lvm2_member" {
        return "Linux LVM Volume".to_string();
    }
    if fs == "bcache" {
        return "Linux bcache".to_string();
    }
    if matches!(fs.as_str(), "ext4" | "btrfs" | "xfs" | "f2fs") {
        return format!("Linux ({fs})");
    }
    if fs == "crypto_luks" {
        return "Encrypted Linux (LUKS)".to_string();
    }
    if fs == "apfs" {
        return "macOS".to_string();
    }
    String::new()
}

pub fn parse_partition_table(parted_output: &str) -> String {
    for raw in parted_output.lines() {
        let line = raw.trim().trim_end_matches(';');
        if !line.starts_with("/dev/") {
            continue;
        }
        let fields: Vec<&str> = line.split(':').collect();
        if fields.len() > 5 {
            let label = fields[5].to_ascii_lowercase();
            if label == "gpt" || label == "msdos" {
                return label;
            }
        }
        return String::new();
    }
    String::new()
}

pub fn mbr_boot_code_present(device_path: &Path) -> Option<bool> {
    use std::io::Read;
    let mut file = fs::File::open(device_path).ok()?;
    let mut buf = [0u8; MBR_BOOT_CODE_BYTES];
    let n = file.read(&mut buf).ok()?;
    if n < MBR_BOOT_CODE_BYTES {
        return None;
    }
    Some(buf.iter().any(|&b| b != 0))
}

/// Parse `parted -s -m <disk> unit MiB print free` conservatively for overlap safety.
pub fn parse_parted_free_mib(parted_output: &str) -> (Vec<ExistingPartition>, Vec<FreeRegion>) {
    let mut partitions = Vec::new();
    let mut free_regions = Vec::new();
    let mut disk_path = String::new();

    for raw in parted_output.lines() {
        let line = raw.trim().trim_end_matches(';');
        if line.is_empty() || line == "BYT" {
            continue;
        }
        let fields: Vec<&str> = line.split(':').collect();
        if fields[0].starts_with("/dev/") {
            disk_path = fields[0].to_string();
            continue;
        }
        if fields.len() < 5 {
            continue;
        }
        let (slot, start_s, end_s, size_s, fstype) =
            (fields[0], fields[1], fields[2], fields[3], fields[4]);
        let (Ok(raw_start), Ok(raw_end), Ok(raw_size)) = (
            start_s.trim_end_matches("MiB").parse::<f64>(),
            end_s.trim_end_matches("MiB").parse::<f64>(),
            size_s.trim_end_matches("MiB").parse::<f64>(),
        ) else {
            continue;
        };

        if fstype == "free" {
            let start_mib = raw_start.ceil() as i64;
            let end_mib = raw_end.floor() as i64;
            if end_mib - start_mib >= 16 {
                free_regions.push(FreeRegion { start_mib, end_mib });
            }
        } else {
            let start_mib = raw_start.floor() as i64;
            let end_mib = raw_end.ceil() as i64;
            let size_mib = raw_size as i64;
            let Ok(num) = slot.parse::<u32>() else {
                continue;
            };
            let label = fields.get(5).copied().unwrap_or("").to_string();
            let flags = fields.get(6).copied().unwrap_or("").to_ascii_lowercase();
            let parttype = if flags.contains("bios_grub") {
                BIOS_BOOT_GUID.to_string()
            } else if flags.contains("esp") {
                EFI_GUID.to_string()
            } else {
                String::new()
            };
            let path = if disk_path.is_empty() {
                format!("part{num}")
            } else {
                partition_path(&disk_path, num).unwrap_or_else(|_| format!("part{num}"))
            };
            let os_hint = infer_os_hint(fstype, &parttype, &label);
            partitions.push(ExistingPartition {
                path,
                number: num,
                start_mib,
                end_mib,
                size_mib,
                fstype: fstype.to_string(),
                parttype,
                label,
                os_hint,
                mountpoint: String::new(),
            });
        }
    }
    (partitions, free_regions)
}

pub fn parse_lsblk_disks(
    lsblk_json: &str,
    parted_outputs: &std::collections::HashMap<String, String>,
) -> Result<Vec<DiskInfo>, String> {
    let payload: serde_json::Value =
        serde_json::from_str(lsblk_json).map_err(|e| format!("Invalid lsblk JSON: {e}"))?;
    let mut disks = Vec::new();
    let Some(devs) = payload.get("blockdevices").and_then(|v| v.as_array()) else {
        return Ok(disks);
    };

    for dev in devs {
        if dev.get("type").and_then(|v| v.as_str()) != Some("disk") {
            continue;
        }
        let path = dev
            .get("path")
            .and_then(|v| v.as_str())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| {
                format!(
                    "/dev/{}",
                    dev.get("name").and_then(|v| v.as_str()).unwrap_or("")
                )
            });
        if path.starts_with("/dev/loop")
            || path.starts_with("/dev/zram")
            || path.starts_with("/dev/sr")
            || path.starts_with("/dev/fd")
            || (path.starts_with("/dev/mmcblk")
                && (path.contains("boot") || path.contains("rpmb")))
        {
            continue;
        }
        let is_ro = match dev.get("ro") {
            Some(serde_json::Value::Bool(b)) => *b,
            Some(serde_json::Value::Number(n)) => n.as_u64() == Some(1),
            Some(serde_json::Value::String(s)) => s == "1" || s.eq_ignore_ascii_case("true"),
            _ => false,
        };
        if is_ro {
            continue;
        }
        let size_bytes = dev.get("size").and_then(|v| v.as_u64()).unwrap_or(0);
        if size_bytes < (MIN_ROOT_MIB as u64) * 1024 * 1024 {
            continue;
        }

        let (parted_parts, free_regions) = match parted_outputs.get(&path) {
            Some(out) => parse_parted_free_mib(out),
            None => (Vec::new(), Vec::new()),
        };
        let partition_table = parted_outputs
            .get(&path)
            .map(|out| parse_partition_table(out))
            .unwrap_or_default();

        let disk_fstype = dev
            .get("fstype")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        let disk_mps = extract_mountpoints(dev);
        let mut is_boot_media = disk_fstype == "iso9660"
            || disk_mps
                .iter()
                .any(|mp| BOOT_MEDIA_MOUNTPOINTS.contains(&mp.as_str()));
        let mut active_holders: Vec<String> = Vec::new();

        let mut existing = Vec::new();
        let mut known_paths = BTreeSet::new();
        if let Some(children) = dev.get("children").and_then(|v| v.as_array()) {
            for (idx, child) in children.iter().enumerate() {
                let cpath = child
                    .get("path")
                    .and_then(|v| v.as_str())
                    .map(ToOwned::to_owned)
                    .unwrap_or_else(|| {
                        format!(
                            "/dev/{}",
                            child.get("name").and_then(|v| v.as_str()).unwrap_or("")
                        )
                    });
                let csize_mib = (child.get("size").and_then(|v| v.as_u64()).unwrap_or(0)
                    / (1024 * 1024)) as i64;
                let cfstype = child.get("fstype").and_then(|v| v.as_str()).unwrap_or("");
                let cparttype = child.get("parttype").and_then(|v| v.as_str()).unwrap_or("");
                let clabel = child.get("label").and_then(|v| v.as_str()).unwrap_or("");
                let child_mps = extract_mountpoints(child);
                let mut nested_mounts = Vec::new();
                inspect_lsblk_subtree(
                    child,
                    false,
                    &mut is_boot_media,
                    &mut active_holders,
                    &mut nested_mounts,
                );
                let mountpoint = child_mps
                    .first()
                    .or_else(|| nested_mounts.first())
                    .cloned()
                    .unwrap_or_default();
                let matched = parted_parts.iter().find(|p| p.path == cpath);
                let fstype = if !cfstype.is_empty() {
                    cfstype.to_string()
                } else {
                    matched.map(|p| p.fstype.clone()).unwrap_or_default()
                };
                let parttype = if !cparttype.is_empty() {
                    cparttype.to_string()
                } else {
                    matched.map(|p| p.parttype.clone()).unwrap_or_default()
                };
                let label = if !clabel.is_empty() {
                    clabel.to_string()
                } else {
                    matched.map(|p| p.label.clone()).unwrap_or_default()
                };
                let os_hint = infer_os_hint(&fstype, &parttype, &label);
                known_paths.insert(cpath.clone());
                existing.push(ExistingPartition {
                    path: cpath,
                    number: matched.map(|p| p.number).unwrap_or((idx + 1) as u32),
                    start_mib: matched.map(|p| p.start_mib).unwrap_or(0),
                    end_mib: matched.map(|p| p.end_mib).unwrap_or(csize_mib),
                    size_mib: matched.map(|p| p.size_mib).unwrap_or(csize_mib),
                    fstype,
                    parttype,
                    label,
                    os_hint,
                    mountpoint,
                });
            }
        }
        for part in parted_parts {
            if !known_paths.contains(&part.path) {
                existing.push(part);
            }
        }

        disks.push(DiskInfo {
            path,
            model: dev
                .get("model")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            size_bytes,
            transport: dev
                .get("tran")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            removable: match dev.get("rm") {
                Some(serde_json::Value::Bool(b)) => *b,
                Some(serde_json::Value::Number(n)) => n.as_u64() == Some(1),
                Some(serde_json::Value::String(s)) => s == "1" || s.eq_ignore_ascii_case("true"),
                _ => false,
            },
            partitions: existing,
            free_regions,
            is_boot_media,
            serial: dev
                .get("serial")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            partition_table,
            mbr_boot_code_present: None,
            active_holders,
        });
    }
    Ok(disks)
}

fn inspect_lsblk_subtree(
    node: &serde_json::Value,
    is_nested: bool,
    is_boot_media: &mut bool,
    active_holders: &mut Vec<String>,
    nested_mounts: &mut Vec<String>,
) {
    let fstype = node
        .get("fstype")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let mps = extract_mountpoints(node);
    if fstype == "iso9660"
        || mps
            .iter()
            .any(|mp| BOOT_MEDIA_MOUNTPOINTS.contains(&mp.as_str()))
    {
        *is_boot_media = true;
    }
    let dtype = node
        .get("type")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if matches!(dtype.as_str(), "crypt" | "lvm" | "dm" | "bcache" | "mpath")
        || dtype.starts_with("raid")
    {
        let node_path = node
            .get("path")
            .and_then(|v| v.as_str())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| {
                format!(
                    "/dev/{}",
                    node.get("name").and_then(|v| v.as_str()).unwrap_or("")
                )
            });
        let entry = format!("{node_path} ({dtype})");
        if !active_holders.contains(&entry) {
            active_holders.push(entry);
        }
    }
    if is_nested {
        for mp in mps {
            if !nested_mounts.contains(&mp) {
                nested_mounts.push(mp);
            }
        }
    }
    if let Some(children) = node.get("children").and_then(|v| v.as_array()) {
        for child in children {
            inspect_lsblk_subtree(child, true, is_boot_media, active_holders, nested_mounts);
        }
    }
}

fn extract_mountpoints(dev: &serde_json::Value) -> Vec<String> {
    if let Some(arr) = dev.get("mountpoints").and_then(|v| v.as_array()) {
        return arr
            .iter()
            .filter_map(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .map(ToOwned::to_owned)
            .collect();
    }
    if let Some(s) = dev.get("mountpoint").and_then(|v| v.as_str())
        && !s.is_empty()
    {
        return vec![s.to_string()];
    }
    Vec::new()
}

/// Discover live Linux block devices using `lsblk`, `parted`, and `/proc/mounts`.
pub fn discover_disks() -> Result<Vec<DiskInfo>, String> {
    let columns = "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,FSTYPE,PARTTYPE,LABEL,MOUNTPOINTS";
    let mut lsblk = Command::new("lsblk")
        .args(["-J", "-b", "-o", columns])
        .output()
        .map_err(|e| format!("Failed to run lsblk: {e}"))?;
    if !lsblk.status.success() {
        lsblk = Command::new("lsblk")
            .args([
                "-J",
                "-b",
                "-o",
                "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,FSTYPE,PARTTYPE,LABEL,MOUNTPOINT",
            ])
            .output()
            .map_err(|e| format!("Failed to run lsblk fallback: {e}"))?;
        if !lsblk.status.success() {
            return Err(format!(
                "lsblk failed: {}",
                String::from_utf8_lossy(&lsblk.stderr).trim()
            ));
        }
    }
    let stdout = String::from_utf8_lossy(&lsblk.stdout).to_string();
    let empty = std::collections::HashMap::new();
    let preliminary = parse_lsblk_disks(&stdout, &empty)?;
    let mut parted_map = std::collections::HashMap::new();
    for disk in &preliminary {
        if let Ok(proc_out) = Command::new("parted")
            .args(["-s", "-m", &disk.path, "unit", "MiB", "print", "free"])
            .output()
            && proc_out.status.success()
            && !proc_out.stdout.is_empty()
        {
            parted_map.insert(
                disk.path.clone(),
                String::from_utf8_lossy(&proc_out.stdout).to_string(),
            );
        }
    }

    let mut disks = parse_lsblk_disks(&stdout, &parted_map)?;
    for disk in &mut disks {
        disk.mbr_boot_code_present = mbr_boot_code_present(Path::new(&disk.path));
    }

    let mounts_text = fs::read_to_string("/proc/mounts").unwrap_or_default();
    let boot_sources = boot_media_sources(&mounts_text);
    if !boot_sources.is_empty() {
        let disk_paths: Vec<&str> = disks.iter().map(|d| d.path.as_str()).collect();
        let mut boot_disks: BTreeSet<String> = BTreeSet::new();
        for source in boot_sources {
            let mut candidates = vec![source.clone()];
            if source.starts_with("/dev/")
                && let Ok(resolved) = fs::canonicalize(&source)
            {
                let res_str = resolved.to_string_lossy().to_string();
                if res_str != source {
                    candidates.push(res_str);
                }
            }
            for cand in candidates {
                if let Some(owner) = parent_disk_path(&cand, &disk_paths) {
                    boot_disks.insert(owner.to_string());
                } else if disk_paths.contains(&cand.as_str()) {
                    boot_disks.insert(cand);
                }
            }
        }
        for disk in &mut disks {
            if boot_disks.contains(&disk.path) {
                disk.is_boot_media = true;
            }
        }
    }
    Ok(disks)
}

/// Realistic simulated drives used for `--dry-run` visual QA and safe demos.
pub fn dry_run_fixture_disks() -> Vec<DiskInfo> {
    let gib = 1024u64 * 1024 * 1024;
    vec![
        DiskInfo {
            path: "/dev/nvme0n1".to_string(),
            model: "Samsung SSD 990 PRO".to_string(),
            size_bytes: 512 * gib,
            transport: "nvme".to_string(),
            removable: false,
            partitions: vec![
                ExistingPartition {
                    path: "/dev/nvme0n1p1".to_string(),
                    number: 1,
                    start_mib: 1,
                    end_mib: 513,
                    size_mib: 512,
                    fstype: "vfat".to_string(),
                    parttype: EFI_GUID.to_string(),
                    label: "SYSTEM".to_string(),
                    os_hint: "EFI System Partition".to_string(),
                    mountpoint: String::new(),
                },
                ExistingPartition {
                    path: "/dev/nvme0n1p2".to_string(),
                    number: 2,
                    start_mib: 513,
                    end_mib: 287_233,
                    size_mib: 286_720,
                    fstype: "ntfs".to_string(),
                    parttype: WINDOWS_DATA_GUID.to_string(),
                    label: "Windows".to_string(),
                    os_hint: "Windows".to_string(),
                    mountpoint: String::new(),
                },
            ],
            free_regions: vec![FreeRegion {
                start_mib: 287_233,
                end_mib: 524_286,
            }],
            is_boot_media: false,
            serial: "S6Z2NX0T123456".to_string(),
            partition_table: "gpt".to_string(),
            mbr_boot_code_present: Some(false),
            active_holders: Vec::new(),
        },
        DiskInfo {
            path: "/dev/nvme1n1".to_string(),
            model: "WD Black SN850X".to_string(),
            size_bytes: 1000 * gib,
            transport: "nvme".to_string(),
            removable: false,
            partitions: Vec::new(),
            free_regions: vec![FreeRegion {
                start_mib: 1,
                end_mib: 1_023_998,
            }],
            is_boot_media: false,
            serial: "WDS100T2X0E-001".to_string(),
            partition_table: "gpt".to_string(),
            mbr_boot_code_present: Some(false),
            active_holders: Vec::new(),
        },
        DiskInfo {
            path: "/dev/sda".to_string(),
            model: "Crucial MX500".to_string(),
            size_bytes: 256 * gib,
            transport: "sata".to_string(),
            removable: false,
            partitions: vec![ExistingPartition {
                path: "/dev/sda1".to_string(),
                number: 1,
                start_mib: 1,
                end_mib: 262_142,
                size_mib: 262_141,
                fstype: "ext4".to_string(),
                parttype: String::new(),
                label: "Backups".to_string(),
                os_hint: "Linux (ext4)".to_string(),
                mountpoint: "/mnt/backup".to_string(),
            }],
            free_regions: Vec::new(),
            is_boot_media: false,
            serial: "CT250MX500SSD1".to_string(),
            partition_table: "gpt".to_string(),
            mbr_boot_code_present: Some(false),
            active_holders: Vec::new(),
        },
        DiskInfo {
            path: "/dev/sdb".to_string(),
            model: "SanDisk Ultra USB".to_string(),
            size_bytes: 32 * gib,
            transport: "usb".to_string(),
            removable: true,
            partitions: vec![ExistingPartition {
                path: "/dev/sdb1".to_string(),
                number: 1,
                start_mib: 1,
                end_mib: 4096,
                size_mib: 4095,
                fstype: "iso9660".to_string(),
                parttype: String::new(),
                label: "KANSO_LIVE".to_string(),
                os_hint: String::new(),
                mountpoint: "/run/archiso/bootmnt".to_string(),
            }],
            free_regions: Vec::new(),
            is_boot_media: true,
            serial: "4C530001234567".to_string(),
            partition_table: "msdos".to_string(),
            mbr_boot_code_present: Some(true),
            active_holders: Vec::new(),
        },
    ]
}

/// Compute a safe, validated `PartitionPlan` for Full Disk or Free-Space Dual-Boot.
pub fn build_partition_plan(
    disk: &DiskInfo,
    mode: DiskMode,
    luks_enabled: bool,
    free_region: Option<FreeRegion>,
    reuse_esp_path: Option<&str>,
    firmware: Firmware,
) -> Result<PartitionPlan, String> {
    validate_target_disk(disk)?;

    let root_fs = if luks_enabled { "luks2+btrfs" } else { "btrfs" };
    let root_role = if luks_enabled { "luks-root" } else { "root" };
    let mut warnings = Vec::new();
    let model = if disk.model.is_empty() {
        "Storage Drive"
    } else {
        &disk.model
    };

    if mode == DiskMode::FullDisk {
        let usable_end = disk.size_mib() - 2;
        let (bios_boot, esp, root) = if firmware == Firmware::Bios {
            if disk.size_mib() < MIN_BIOS_FULL_DISK_MIB {
                return Err(format!(
                    "Disk {} ({model}, {}) is too small for a BIOS Full Disk install: at least {} \
                     is required ({} BIOS boot + {} FAT32 /boot + {} Btrfs root with room for \
                     snapshots). Choose a larger drive.",
                    disk.path,
                    format_mib(disk.size_mib()),
                    format_mib(MIN_BIOS_FULL_DISK_MIB),
                    format_mib(BIOS_BOOT_MIB),
                    format_mib(DEFAULT_ESP_MIB),
                    format_mib(MIN_ROOT_MIB),
                ));
            }
            let bios_boot_end = GPT_ALIGN_START_MIB + BIOS_BOOT_MIB;
            let boot_end = bios_boot_end + DEFAULT_ESP_MIB;
            (
                Some(PlannedPartition {
                    role: "bios-boot".to_string(),
                    path: partition_path(&disk.path, 1)?,
                    number: 1,
                    start_mib: GPT_ALIGN_START_MIB,
                    end_mib: bios_boot_end,
                    filesystem: "none".to_string(),
                    format_partition: false,
                    mountpoint: String::new(),
                    note: "BIOS boot partition (EF02, Limine stage 2)".to_string(),
                }),
                PlannedPartition {
                    role: "boot".to_string(),
                    path: partition_path(&disk.path, 2)?,
                    number: 2,
                    start_mib: bios_boot_end,
                    end_mib: boot_end,
                    filesystem: "fat32".to_string(),
                    format_partition: true,
                    mountpoint: "/boot".to_string(),
                    note: "FAT32 /boot (kernel, initramfs, Limine BIOS files)".to_string(),
                },
                PlannedPartition {
                    role: root_role.to_string(),
                    path: partition_path(&disk.path, 3)?,
                    number: 3,
                    start_mib: boot_end,
                    end_mib: usable_end,
                    filesystem: root_fs.to_string(),
                    format_partition: true,
                    mountpoint: "/".to_string(),
                    note: "Kanso OS Btrfs (@, @home, @snapshots, @factory)".to_string(),
                },
            )
        } else {
            if disk.size_mib() < MIN_FULL_DISK_MIB {
                return Err(format!(
                    "Disk {} ({model}, {}) is too small for a Full Disk install: at least {} is \
                     required ({} EFI + {} Btrfs root with room for snapshots). Choose a larger \
                     drive or use Free Space mode on a bigger disk.",
                    disk.path,
                    format_mib(disk.size_mib()),
                    format_mib(MIN_FULL_DISK_MIB),
                    format_mib(DEFAULT_ESP_MIB),
                    format_mib(MIN_ROOT_MIB),
                ));
            }
            let esp_end = GPT_ALIGN_START_MIB + DEFAULT_ESP_MIB;
            (
                None,
                PlannedPartition {
                    role: "esp".to_string(),
                    path: partition_path(&disk.path, 1)?,
                    number: 1,
                    start_mib: GPT_ALIGN_START_MIB,
                    end_mib: esp_end,
                    filesystem: "fat32".to_string(),
                    format_partition: true,
                    mountpoint: "/boot".to_string(),
                    note: "EFI System Partition (Limine + kernels)".to_string(),
                },
                PlannedPartition {
                    role: root_role.to_string(),
                    path: partition_path(&disk.path, 2)?,
                    number: 2,
                    start_mib: esp_end,
                    end_mib: usable_end,
                    filesystem: root_fs.to_string(),
                    format_partition: true,
                    mountpoint: "/".to_string(),
                    note: "Kanso OS Btrfs (@, @home, @snapshots, @factory)".to_string(),
                },
            )
        };

        let detected = disk.detected_oses();
        if !detected.is_empty() {
            warnings.push(format!(
                "Full Disk mode will erase existing OS data on {}: {}.",
                disk.path,
                detected.join(", ")
            ));
        } else if !disk.partitions.is_empty() {
            warnings.push(format!(
                "Full Disk mode will erase {} existing partition(s) on {}.",
                disk.partitions.len(),
                disk.path
            ));
        }
        let pool_parts: Vec<&str> = disk
            .partitions
            .iter()
            .filter(|p| {
                matches!(
                    p.fstype.to_ascii_lowercase().as_str(),
                    "linux_raid_member" | "zfs_member" | "lvm2_member" | "bcache"
                )
            })
            .map(|p| p.path.as_str())
            .collect();
        if !pool_parts.is_empty() {
            warnings.push(format!(
                "Warning: {} belong(s) to a RAID array, ZFS pool, LVM volume group, or bcache device. Erasing this drive may break that volume.",
                pool_parts.join(", ")
            ));
        }
        if disk.partition_table == "msdos" {
            warnings.push(format!(
                "Full Disk mode replaces the MBR (msdos) partition table on {} with GPT.",
                disk.path
            ));
        }
        if luks_enabled {
            warnings.push(
                "LUKS2 unlock runs before Bluetooth starts: ensure a built-in, wired, or 2.4GHz USB keyboard is available."
                    .to_string(),
            );
        }

        return Ok(PartitionPlan {
            disk: disk.clone(),
            mode,
            luks_enabled,
            wipe_disk: true,
            esp_partition: esp,
            root_partition: root,
            preserved_partitions: Vec::new(),
            warnings,
            firmware,
            bios_boot_partition: bios_boot,
        });
    }

    // Free Space (Dual-Boot) mode — strictly non-destructive to all existing partitions.
    let raw_region = free_region
        .or_else(|| disk.largest_free_region())
        .ok_or_else(|| {
            format!(
                "No unallocated free space detected on {}. Shrink an existing partition first or use Full Disk mode.",
                disk.path
            )
        })?;

    if raw_region.start_mib < GPT_ALIGN_START_MIB
        || raw_region.end_mib > disk.size_mib()
        || raw_region.end_mib <= raw_region.start_mib
    {
        return Err(format!(
            "Selected free region [{}, {}] MiB is outside drive {} ({}). The earlier selection is stale — choose the drive again.",
            raw_region.start_mib,
            raw_region.end_mib,
            disk.path,
            format_mib(disk.size_mib()),
        ));
    }

    // Reserve at least 2 MiB at the end of the disk to protect the backup GPT header.
    let safe_end = raw_region.end_mib.min(disk.size_mib() - 2);
    if safe_end <= raw_region.start_mib {
        return Err(format!(
            "Selected free region [{}, {}] MiB leaves no safe room before the backup GPT header on {}.",
            raw_region.start_mib, raw_region.end_mib, disk.path
        ));
    }
    let region = FreeRegion {
        start_mib: raw_region.start_mib,
        end_mib: safe_end,
    };

    if disk
        .partitions
        .iter()
        .any(|p| p.fstype.eq_ignore_ascii_case("bitlocker"))
    {
        warnings.push(
            "Windows BitLocker encryption was detected on this drive. Back up your 48-digit BitLocker recovery key before dual-booting."
                .to_string(),
        );
    }

    let unknown: Vec<&str> = disk
        .partitions
        .iter()
        .filter(|p| p.start_mib < GPT_ALIGN_START_MIB || p.end_mib <= p.start_mib)
        .map(|p| p.path.as_str())
        .collect();
    if !unknown.is_empty() {
        return Err(format!(
            "Could not determine exact partition boundaries for {} on {}. Free-Space mode needs boundaries from parted; rescan the drive.",
            unknown.join(", "),
            disk.path
        ));
    }

    for existing in &disk.partitions {
        if existing.end_mib > region.start_mib && existing.start_mib < region.end_mib {
            return Err(format!(
                "Selected free region [{}, {}] MiB overlaps existing partition {}.",
                region.start_mib, region.end_mib, existing.path
            ));
        }
    }

    if firmware == Firmware::Bios {
        if disk.partition_table != "gpt" {
            let table_desc = if disk.partition_table == "msdos" {
                "MBR (msdos)"
            } else {
                "an unknown partition table"
            };
            return Err(format!(
                "BIOS Free Space (dual-boot) install requires a GPT disk, but {} uses {table_desc}. \
                 Installing Limine BIOS into a shared MBR would overwrite the existing bootloader, and \
                 converting MBR to GPT would destroy existing partitions, so this combination is refused \
                 before any writes. Use Full Disk BIOS mode, or boot via UEFI for dual-boot.",
                disk.path
            ));
        }
        if reuse_esp_path.is_some() {
            return Err(
                "BIOS mode never reuses an EFI System Partition as /boot. Clear the shared EFI partition choice, or boot via UEFI."
                    .to_string(),
            );
        }
        if let Some(bios_part) = disk.existing_bios_boot_partition() {
            return Err(format!(
                "{} already has a BIOS boot partition ({}, EF02) belonging to an existing BIOS bootloader setup. \
                 Refusing to overwrite it. Use Full Disk BIOS mode, or boot via UEFI.",
                disk.path, bios_part.path
            ));
        }
        if let Some(esp_part) = disk.any_esp() {
            return Err(format!(
                "{} has an EFI System Partition ({}), which means its existing OS was installed for UEFI. \
                 Legacy-BIOS Limine cannot start UEFI boot entries. Boot the installer via UEFI to dual-boot \
                 safely, or choose Full Disk BIOS mode.",
                disk.path, esp_part.path
            ));
        }
        match disk.mbr_boot_code_present {
            Some(true) => {
                return Err(format!(
                    "{} already has MBR boot code from an existing bootloader. Installing Limine BIOS would \
                     overwrite that bootloader, so this combination is refused. Choose Full Disk BIOS mode, \
                     or boot via UEFI for dual-boot.",
                    disk.path
                ));
            }
            None => {
                return Err(format!(
                    "Could not verify that the MBR boot-code area of {} is empty. Rescan the drive, or \
                     choose Full Disk BIOS mode / a UEFI boot.",
                    disk.path
                ));
            }
            Some(false) => {}
        }
        if region.size_mib() < MIN_BIOS_FREE_SPACE_MIB {
            return Err(format!(
                "Selected free space ({}) is too small for a BIOS dual-boot install: at least {} is required ({} BIOS boot + {} FAT32 /boot + {} Btrfs root).",
                format_mib(region.size_mib()),
                format_mib(MIN_BIOS_FREE_SPACE_MIB),
                format_mib(BIOS_BOOT_MIB),
                format_mib(DEFAULT_ESP_MIB),
                format_mib(MIN_ROOT_MIB),
            ));
        }
        let slots = allocate_gpt_partition_numbers(&disk.partitions, 3)?;
        let (bios_num, boot_num, root_num) = (slots[0], slots[1], slots[2]);
        let bios_boot_end = region.start_mib + BIOS_BOOT_MIB;
        let boot_end = bios_boot_end + DEFAULT_ESP_MIB;
        if luks_enabled {
            warnings.push(
                "LUKS2 unlock runs before Bluetooth starts: ensure a built-in, wired, or 2.4GHz USB keyboard is available."
                    .to_string(),
            );
        }
        warnings.push(
            "BIOS (GPT) dual-boot: Limine BIOS is written to the protective MBR and the new EF02 partition; all existing partitions are preserved untouched."
                .to_string(),
        );
        return Ok(PartitionPlan {
            disk: disk.clone(),
            mode,
            luks_enabled,
            wipe_disk: false,
            bios_boot_partition: Some(PlannedPartition {
                role: "bios-boot".to_string(),
                path: partition_path(&disk.path, bios_num)?,
                number: bios_num,
                start_mib: region.start_mib,
                end_mib: bios_boot_end,
                filesystem: "none".to_string(),
                format_partition: false,
                mountpoint: String::new(),
                note: "BIOS boot partition (EF02, Limine stage 2)".to_string(),
            }),
            esp_partition: PlannedPartition {
                role: "boot".to_string(),
                path: partition_path(&disk.path, boot_num)?,
                number: boot_num,
                start_mib: bios_boot_end,
                end_mib: boot_end,
                filesystem: "fat32".to_string(),
                format_partition: true,
                mountpoint: "/boot".to_string(),
                note: "FAT32 /boot (kernel, initramfs, Limine BIOS files) in free space".to_string(),
            },
            root_partition: PlannedPartition {
                role: root_role.to_string(),
                path: partition_path(&disk.path, root_num)?,
                number: root_num,
                start_mib: boot_end,
                end_mib: region.end_mib,
                filesystem: root_fs.to_string(),
                format_partition: true,
                mountpoint: "/".to_string(),
                note: "Kanso OS Btrfs in unallocated space (dual-boot safe)".to_string(),
            },
            preserved_partitions: disk.partitions.clone(),
            warnings,
            firmware,
        });
    }

    // UEFI Free Space
    if disk.partition_table != "gpt" {
        let table_desc = if disk.partition_table == "msdos" {
            "an MBR (msdos)"
        } else {
            "an unknown or unsupported"
        };
        return Err(format!(
            "UEFI Free Space (dual-boot) install requires a GPT disk, but {} uses {table_desc} \
             partition table. Converting to GPT would destroy the existing layout, so this \
             combination is refused before any writes. Use Full Disk mode, or boot via legacy BIOS.",
            disk.path
        ));
    }

    let existing_esp: Option<&ExistingPartition> = if let Some(esp_path) = reuse_esp_path {
        let part = disk
            .partitions
            .iter()
            .find(|p| p.path == esp_path)
            .ok_or_else(|| format!("Requested EFI System Partition {esp_path} not found on {}.", disk.path))?;
        if !part.is_esp() {
            return Err(format!(
                "Requested EFI System Partition {esp_path} on {} does not look like an EFI System Partition (FAT32, 260 MiB–4 GiB). Refusing to reuse it as /boot.",
                disk.path
            ));
        }
        if part.size_mib < MIN_SHARED_ESP_MIB {
            return Err(format!(
                "Requested EFI System Partition {esp_path} on {} is only {}; sharing /boot requires at least {} (900 MiB free). Omit reuse_esp_path to create a dedicated Kanso EFI partition instead.",
                disk.path,
                format_mib(part.size_mib),
                format_mib(MIN_SHARED_ESP_MIB),
            ));
        }
        Some(part)
    } else {
        disk.existing_esp()
    };

    if existing_esp.is_none() && disk.any_esp().is_some() {
        warnings.push(
            "Your existing EFI partition is smaller than 1 GiB, so Kanso OS will create its own 1 GiB EFI partition and leave existing boot files untouched."
                .to_string(),
        );
    }

    let mut preserved = disk.partitions.clone();

    let (esp, root) = if let Some(shared_esp) = existing_esp {
        if region.size_mib() < MIN_ROOT_MIB {
            return Err(format!(
                "Selected free space ({}) is smaller than the 20 GiB minimum.",
                format_mib(region.size_mib())
            ));
        }
        let slots = allocate_gpt_partition_numbers(&disk.partitions, 1)?;
        let root_num = slots[0];
        preserved.retain(|p| p.path != shared_esp.path);
        (
            PlannedPartition {
                role: "esp".to_string(),
                path: shared_esp.path.clone(),
                number: shared_esp.number,
                start_mib: shared_esp.start_mib,
                end_mib: shared_esp.end_mib,
                filesystem: if shared_esp.fstype.is_empty() {
                    "fat32".to_string()
                } else {
                    shared_esp.fstype.clone()
                },
                format_partition: false,
                mountpoint: "/boot".to_string(),
                note: "Shared EFI System Partition (preserved; Limine installed alongside existing OS)".to_string(),
            },
            PlannedPartition {
                role: root_role.to_string(),
                path: partition_path(&disk.path, root_num)?,
                number: root_num,
                start_mib: region.start_mib,
                end_mib: region.end_mib,
                filesystem: root_fs.to_string(),
                format_partition: true,
                mountpoint: "/".to_string(),
                note: "Kanso OS Btrfs in unallocated space (dual-boot safe)".to_string(),
            },
        )
    } else {
        let required_total = DEFAULT_ESP_MIB + MIN_ROOT_MIB;
        if region.size_mib() < required_total {
            return Err(format!(
                "No existing EFI partition found; free space ({}) must be at least 21 GiB to create EFI + Kanso root.",
                format_mib(region.size_mib())
            ));
        }
        let slots = allocate_gpt_partition_numbers(&disk.partitions, 2)?;
        let (esp_num, root_num) = (slots[0], slots[1]);
        let esp_end = region.start_mib + DEFAULT_ESP_MIB;
        (
            PlannedPartition {
                role: "esp".to_string(),
                path: partition_path(&disk.path, esp_num)?,
                number: esp_num,
                start_mib: region.start_mib,
                end_mib: esp_end,
                filesystem: "fat32".to_string(),
                format_partition: true,
                mountpoint: "/boot".to_string(),
                note: "New EFI System Partition inside free space".to_string(),
            },
            PlannedPartition {
                role: root_role.to_string(),
                path: partition_path(&disk.path, root_num)?,
                number: root_num,
                start_mib: esp_end,
                end_mib: region.end_mib,
                filesystem: root_fs.to_string(),
                format_partition: true,
                mountpoint: "/".to_string(),
                note: "Kanso OS Btrfs in unallocated space (dual-boot safe)".to_string(),
            },
        )
    };

    if luks_enabled {
        warnings.push(
            "LUKS2 unlock runs before Bluetooth starts: ensure a built-in, wired, or 2.4GHz USB keyboard is available."
                .to_string(),
        );
    }

    Ok(PartitionPlan {
        disk: disk.clone(),
        mode,
        luks_enabled,
        wipe_disk: false,
        esp_partition: esp,
        root_partition: root,
        preserved_partitions: preserved,
        warnings,
        firmware,
        bios_boot_partition: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_windows_disk() -> DiskInfo {
        dry_run_fixture_disks().remove(0)
    }

    #[test]
    fn partition_path_and_parent_lookup() {
        assert_eq!(partition_path("/dev/nvme0n1", 2).expect("ok"), "/dev/nvme0n1p2");
        assert_eq!(partition_path("/dev/sda", 1).expect("ok"), "/dev/sda1");
        assert_eq!(parent_disk_path("/dev/nvme0n1p3", &["/dev/nvme0n1", "/dev/sda"]), Some("/dev/nvme0n1"));
        assert_eq!(parent_disk_path("/dev/sda2", &["/dev/nvme0n1", "/dev/sda"]), Some("/dev/sda"));
        assert_eq!(parent_disk_path("/dev/sda", &["/dev/sda"]), None);
    }

    #[test]
    fn dual_boot_preserves_windows_and_builds_clean_visual_segments() {
        let disk = sample_windows_disk();
        // Fixture Windows ESP is 512 MiB (< 1024 MiB), so Kanso must leave it untouched
        // and create its own dedicated 1024 MiB KANSO-ESP + LUKS root inside free space.
        let plan = build_partition_plan(&disk, DiskMode::FreeSpace, true, None, None, Firmware::Uefi)
            .expect("plan");
        assert!(!plan.wipe_disk);
        assert!(plan.esp_partition.format_partition);
        assert_eq!(plan.esp_partition.size_mib(), DEFAULT_ESP_MIB);
        assert_eq!(plan.esp_partition.path, "/dev/nvme0n1p3");
        assert_eq!(plan.root_partition.path, "/dev/nvme0n1p4");
        assert_eq!(plan.root_partition.filesystem, "luks2+btrfs");
        assert_eq!(plan.preserved_partitions.len(), 2);
        assert!(plan.preserved_partitions.iter().any(|p| p.os_hint == "Windows"));
        assert!(plan.preserved_partitions.iter().any(|p| p.path == "/dev/nvme0n1p1"));
        assert!(plan.warnings.iter().any(|w| w.contains("smaller than 1 GiB")));

        let before = plan.before_segments();
        let after = plan.after_segments();
        assert!(before.iter().any(|s| s.kind == SegmentKind::Windows));
        assert!(before.iter().any(|s| s.kind == SegmentKind::FreeSpace));
        assert!(after.iter().any(|s| s.kind == SegmentKind::Windows && s.action == "KEEP"));
        assert!(after.iter().any(|s| s.kind == SegmentKind::Esp && s.action == "KEEP"));
        assert!(after.iter().any(|s| s.kind == SegmentKind::KansoBoot && s.action == "FORMAT"));
        assert!(after.iter().any(|s| s.kind == SegmentKind::KansoLuksRoot));
        for pair in after.windows(2) {
            assert!(pair[0].end_mib <= pair[1].start_mib, "segments must not overlap");
        }
    }

    #[test]
    fn shared_esp_requires_1024_mib_and_clamps_backup_gpt_tail() {
        let mut disk = sample_windows_disk();
        // Explicit reuse of 512 MiB ESP must be refused.
        let err = build_partition_plan(
            &disk,
            DiskMode::FreeSpace,
            false,
            None,
            Some("/dev/nvme0n1p1"),
            Firmware::Uefi,
        )
        .expect_err("512 MiB ESP reuse must be refused");
        assert!(err.contains("1.0 GiB") || err.contains("900 MiB"));

        // Unknown partition table must be refused for UEFI FreeSpace.
        let mut unknown_pt = disk.clone();
        unknown_pt.partition_table.clear();
        assert!(
            build_partition_plan(&unknown_pt, DiskMode::FreeSpace, false, None, None, Firmware::Uefi)
                .is_err()
        );

        // Enlarge ESP to 1024 MiB -> reused cleanly, and free-region end at disk tail is clamped by 2 MiB.
        disk.partitions[0].end_mib = 1025;
        disk.partitions[0].size_mib = 1024;
        let tail_region = FreeRegion {
            start_mib: 287_233,
            end_mib: disk.size_mib(),
        };
        let plan = build_partition_plan(
            &disk,
            DiskMode::FreeSpace,
            false,
            Some(tail_region),
            None,
            Firmware::Uefi,
        )
        .expect("1024 MiB ESP reused");
        assert!(!plan.esp_partition.format_partition);
        assert_eq!(plan.esp_partition.path, "/dev/nvme0n1p1");
        assert_eq!(plan.root_partition.end_mib, disk.size_mib() - 2);
    }

    #[test]
    fn lsblk_recursive_holders_ventoy_ro_and_bitlocker() {
        let gib = 1024u64 * 1024 * 1024;
        let json = serde_json::json!({
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "path": "/dev/nvme0n1",
                    "type": "disk",
                    "size": 100 * gib,
                    "ro": false,
                    "rm": false,
                    "children": [
                        {
                            "name": "nvme0n1p1",
                            "path": "/dev/nvme0n1p1",
                            "type": "part",
                            "size": 100 * gib,
                            "fstype": "crypto_LUKS",
                            "children": [
                                {
                                    "name": "cryptroot",
                                    "path": "/dev/mapper/cryptroot",
                                    "type": "crypt",
                                    "size": 99 * gib,
                                    "mountpoints": ["/mnt/existing"],
                                    "children": [
                                        {
                                            "name": "vg0-root",
                                            "path": "/dev/mapper/vg0-root",
                                            "type": "lvm",
                                            "size": 99 * gib,
                                            "mountpoints": ["/"]
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                },
                {
                    "name": "sda",
                    "path": "/dev/sda",
                    "type": "disk",
                    "size": 64 * gib,
                    "ro": false,
                    "rm": true,
                    "children": [
                        {
                            "name": "sda1",
                            "path": "/dev/sda1",
                            "type": "part",
                            "size": 64 * gib,
                            "fstype": "exfat",
                            "children": [
                                {
                                    "name": "ventoy",
                                    "path": "/dev/mapper/ventoy",
                                    "type": "dm",
                                    "size": 4 * gib,
                                    "fstype": "iso9660",
                                    "mountpoints": ["/run/archiso/bootmnt"]
                                }
                            ]
                        }
                    ]
                },
                {
                    "name": "mmcblk0boot0",
                    "path": "/dev/mmcblk0boot0",
                    "type": "disk",
                    "size": 40 * gib,
                    "ro": false
                },
                {
                    "name": "sdb",
                    "path": "/dev/sdb",
                    "type": "disk",
                    "size": 64 * gib,
                    "ro": true
                },
                {
                    "name": "nvme1n1",
                    "path": "/dev/nvme1n1",
                    "type": "disk",
                    "size": 512 * gib,
                    "ro": false,
                    "rm": false,
                    "children": [
                        {
                            "name": "nvme1n1p1",
                            "path": "/dev/nvme1n1p1",
                            "type": "part",
                            "size": 200 * gib,
                            "fstype": "BitLocker"
                        }
                    ]
                }
            ]
        })
        .to_string();

        let disks = parse_lsblk_disks(&json, &std::collections::HashMap::new()).expect("parse");
        // mmcblk0boot0 and ro=true sdb must be skipped
        assert_eq!(disks.len(), 3);
        let locked = &disks[0];
        assert!(locked.active_holders.iter().any(|h| h.contains("/dev/mapper/cryptroot (crypt)")));
        assert!(locked.active_holders.iter().any(|h| h.contains("/dev/mapper/vg0-root (lvm)")));
        assert_eq!(locked.partitions[0].mountpoint, "/mnt/existing");
        assert!(validate_target_disk(locked).expect_err("active holders").contains("LVM/LUKS/RAID"));

        let ventoy = &disks[1];
        assert!(ventoy.is_boot_media);
        assert!(validate_target_disk(ventoy).expect_err("ventoy").contains("live USB"));

        let bitlocker = &disks[2];
        assert_eq!(bitlocker.partitions[0].os_hint, "Windows (BitLocker)");
        let mut bl_with_free = bitlocker.clone();
        bl_with_free.partition_table = "gpt".to_string();
        bl_with_free.partitions[0].start_mib = 1;
        bl_with_free.partitions[0].end_mib = 200 * 1024;
        bl_with_free.free_regions = vec![FreeRegion {
            start_mib: 200 * 1024,
            end_mib: 500 * 1024,
        }];
        let (idx, mode) = select_default_disk_and_mode(&[bl_with_free.clone()]);
        assert_eq!(idx, 0);
        assert_eq!(mode, DiskMode::FreeSpace);
        let plan = build_partition_plan(&bl_with_free, DiskMode::FreeSpace, false, None, None, Firmware::Uefi)
            .expect("bitlocker plan");
        assert!(plan.warnings.iter().any(|w| w.contains("BitLocker recovery key")));
    }

    #[test]
    fn refuses_unsafe_boot_media_mounted_and_small_disks() {
        let fixtures = dry_run_fixture_disks();
        let mounted = &fixtures[2];
        let usb = &fixtures[3];
        assert!(validate_target_disk(mounted).expect_err("mounted").contains("busy"));
        assert!(validate_target_disk(usb).expect_err("usb").contains("live USB"));
    }

    #[test]
    fn blocks_bios_mbr_and_uefi_mbr_dual_boot() {
        let mut mbr_disk = sample_windows_disk();
        mbr_disk.partition_table = "msdos".to_string();
        assert!(
            build_partition_plan(&mbr_disk, DiskMode::FreeSpace, false, None, None, Firmware::Bios)
                .is_err()
        );
        assert!(
            build_partition_plan(&mbr_disk, DiskMode::FreeSpace, false, None, None, Firmware::Uefi)
                .is_err()
        );
    }

    #[test]
    fn bios_full_disk_and_free_space_gpt_plans() {
        let mut blank = dry_run_fixture_disks().remove(1);
        let full = build_partition_plan(&blank, DiskMode::FullDisk, false, None, None, Firmware::Bios)
            .expect("bios full");
        assert!(full.bios_boot_partition.is_some());
        assert_eq!(full.esp_partition.role, "boot");
        assert_eq!(full.root_partition.number, 3);

        blank.mbr_boot_code_present = Some(false);
        let free = build_partition_plan(&blank, DiskMode::FreeSpace, false, None, None, Firmware::Bios)
            .expect("bios free");
        assert!(!free.wipe_disk);
        assert!(free.bios_boot_partition.is_some());
    }

    #[test]
    fn parted_parser_uses_conservative_rounding() {
        let sample = "\
BYT;
/dev/sda:60000MiB:scsi:512:512:gpt:VirtIO Block:;
1:1.00MiB:513.50MiB:512.50MiB:fat32:ESP:boot, esp;
2:513.50MiB:30000.25MiB:29486.75MiB:ntfs:Windows:;
3:30000.25MiB:59999.90MiB:29999.65MiB:free;
";
        let (parts, free) = parse_parted_free_mib(sample);
        assert_eq!(parts.len(), 2);
        assert_eq!(parts[0].parttype, EFI_GUID);
        assert_eq!(parts[1].end_mib, 30001);
        assert_eq!(free[0].start_mib, 30001);
        assert_eq!(free[0].end_mib, 59999);
    }

    #[test]
    fn identity_fingerprint_detects_swapped_drive() {
        let disk = sample_windows_disk();
        let fp = disk_fingerprint(&disk);
        assert!(validate_disk_identity(&disk, &fp).is_ok());
        let mut swapped = disk.clone();
        swapped.serial = "DIFFERENT-SERIAL".to_string();
        assert!(validate_disk_identity(&swapped, &fp).is_err());
    }

    #[test]
    fn fat32_data_partition_is_never_misclassified_as_esp() {
        let data_part = ExistingPartition {
            path: "/dev/nvme0n1p2".to_string(),
            number: 2,
            start_mib: 1000,
            end_mib: 3048,
            size_mib: 2048,
            fstype: "vfat".to_string(),
            parttype: WINDOWS_DATA_GUID.to_string(),
            label: "RECOVERY".to_string(),
            os_hint: String::new(),
            mountpoint: String::new(),
        };
        assert!(!data_part.is_esp());

        let mut no_guid = data_part.clone();
        no_guid.parttype.clear();
        assert!(no_guid.is_esp());

        let mut disk = sample_windows_disk();
        disk.partitions = vec![data_part];
        disk.free_regions = vec![FreeRegion {
            start_mib: 4000,
            end_mib: 100_000,
        }];
        let plan = build_partition_plan(&disk, DiskMode::FreeSpace, false, None, None, Firmware::Uefi)
            .expect("plan should create dedicated ESP instead of reusing FAT32 data");
        assert!(plan.esp_partition.format_partition);
        assert_ne!(plan.esp_partition.path, "/dev/nvme0n1p2");
    }

    #[test]
    fn refuses_unmounting_critical_system_mountpoints() {
        for mp in ["/", "/boot", "/run/archiso/bootmnt"] {
            let mut disk = dry_run_fixture_disks().remove(2);
            disk.partitions[0].mountpoint = mp.to_string();
            let err = unmount_disk_partitions(&disk).expect_err("must refuse critical mount");
            assert!(err.contains("critical system path"));
        }
    }

    #[test]
    fn lsblk_handles_numeric_rm_and_bcache_mpath_holders() {
        let json = r#"{
            "blockdevices": [
                {
                    "name": "nvme2n1",
                    "path": "/dev/nvme2n1",
                    "type": "disk",
                    "size": 536870912000,
                    "model": "Test NVMe",
                    "serial": "ABC123",
                    "tran": "nvme",
                    "rm": 1,
                    "ro": 0,
                    "children": [
                        {
                            "name": "nvme2n1p1",
                            "path": "/dev/nvme2n1p1",
                            "type": "part",
                            "size": 536870912000,
                            "fstype": "bcache",
                            "children": [
                                {
                                    "name": "bcache0",
                                    "path": "/dev/bcache0",
                                    "type": "bcache",
                                    "size": 536870912000
                                }
                            ]
                        }
                    ]
                },
                {
                    "name": "sda",
                    "path": "/dev/sda",
                    "type": "disk",
                    "size": 536870912000,
                    "model": "Multipath Disk",
                    "serial": "MP01",
                    "tran": "sas",
                    "rm": "0",
                    "ro": 0,
                    "children": [
                        {
                            "name": "mpatha",
                            "path": "/dev/mapper/mpatha",
                            "type": "mpath",
                            "size": 536870912000
                        }
                    ]
                }
            ]
        }"#;
        let disks = parse_lsblk_disks(json, &std::collections::HashMap::new()).expect("parse");
        assert_eq!(disks.len(), 2);
        assert!(disks[0].removable);
        assert!(disks[0].active_holders.iter().any(|h| h.contains("bcache")));
        assert!(disks[1].active_holders.iter().any(|h| h.contains("mpath")));
    }

    #[test]
    fn full_disk_warns_on_non_empty_exfat_and_pool_members() {
        let mut exfat_disk = dry_run_fixture_disks().remove(1);
        exfat_disk.partitions = vec![ExistingPartition {
            path: "/dev/nvme1n1p1".to_string(),
            number: 1,
            start_mib: 1,
            end_mib: 100_000,
            size_mib: 99_999,
            fstype: "exfat".to_string(),
            parttype: WINDOWS_DATA_GUID.to_string(),
            label: "Media".to_string(),
            os_hint: String::new(),
            mountpoint: String::new(),
        }];
        let plan_exfat = build_partition_plan(&exfat_disk, DiskMode::FullDisk, false, None, None, Firmware::Uefi)
            .expect("exfat plan");
        assert!(plan_exfat.warnings.iter().any(|w| w.contains("1 existing partition(s)")));

        for fstype in ["zfs_member", "linux_raid_member", "LVM2_member"] {
            let mut pool_disk = exfat_disk.clone();
            pool_disk.partitions[0].fstype = fstype.to_string();
            pool_disk.partitions[0].os_hint = infer_os_hint(fstype, "", "");
            let plan = build_partition_plan(&pool_disk, DiskMode::FullDisk, false, None, None, Firmware::Uefi)
                .expect("pool plan");
            assert!(
                plan.warnings.iter().any(|w| w.contains("RAID array, ZFS pool, LVM volume group")),
                "expected pool warning for {fstype}"
            );
        }
    }

    #[test]
    fn gpt_partition_allocator_avoids_overflow_past_128() {
        let existing = vec![ExistingPartition {
            path: "/dev/nvme0n1p128".to_string(),
            number: 128,
            start_mib: 1,
            end_mib: 1024,
            size_mib: 1023,
            fstype: "ext4".to_string(),
            parttype: String::new(),
            label: String::new(),
            os_hint: String::new(),
            mountpoint: String::new(),
        }];
        assert_eq!(allocate_gpt_partition_numbers(&existing, 2).expect("slots"), vec![1, 2]);

        let full: Vec<ExistingPartition> = (1u32..=128)
            .map(|n| ExistingPartition {
                path: format!("/dev/nvme0n1p{n}"),
                number: n,
                start_mib: n as i64,
                end_mib: n as i64 + 1,
                size_mib: 1,
                fstype: "ext4".to_string(),
                parttype: String::new(),
                label: String::new(),
                os_hint: String::new(),
                mountpoint: String::new(),
            })
            .collect();
        assert!(allocate_gpt_partition_numbers(&full, 1).is_err());
    }
}
