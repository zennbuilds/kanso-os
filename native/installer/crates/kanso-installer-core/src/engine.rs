//! 8-stage offline Btrfs + LUKS2 + Limine installation engine with transactional rollback.

use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use uuid::Uuid;

use crate::config::{DiskMode, InstallConfig};
use crate::disks::{
    DiskInfo, FreeRegion, PartitionPlan, PlannedPartition, build_partition_plan, discover_disks,
    disk_fingerprint, validate_disk_identity, validate_target_disk,
};
use crate::firmware::{Firmware, resolve_firmware};
use crate::limine::{
    DEFAULT_LIMINE_SHARE_DIR, DetectedBootEntry, build_kernel_cmdline, detect_efi_boot_entries,
    find_limine_bios_stage_file, generate_limine_conf, require_bootloader_assets,
};

pub const BTRFS_MOUNT_OPTS: &str = "compress=zstd:3,noatime,ssd,space_cache=v2";
pub const DEFAULT_PAYLOAD_DIR: &str = "/opt/kanso-iso";
pub const DEFAULT_TARGET_ROOT: &str = "/mnt/kanso-target";

/// Hardware packages whose absence from the offline mirror must fail fast.
pub const CORE_HARDWARE_PACKAGES: &[&str] = &[
    "mesa",
    "intel-ucode",
    "amd-ucode",
    "vulkan-intel",
    "vulkan-radeon",
    "vulkan-virtio",
    "dkms",
    "linux-headers",
    "nvidia-open-dkms",
    "nvidia-utils",
];

pub const STAGE_NAMES: &[&str] = &[
    "Verify offline media & SHA-256 checksums",
    "Apply disk partition layout",
    "Format storage & configure encryption",
    "Write kanso-root.sfs & Btrfs subvolumes (@ + @factory)",
    "Configure system identity, user & fstab",
    "Install offline hardware-delta packages",
    "Install Limine bootloader & scan dual-boot systems",
    "Finalize & unmount target filesystems",
];

pub const STAGE_FRIENDLY_CAPTIONS: &[&str] = &[
    "Checking installation files…",
    "Preparing your drive layout…",
    "Setting up secure Btrfs storage…",
    "Copying Kanso OS to your drive…",
    "Personalizing your new account…",
    "Installing drivers for your hardware…",
    "Setting up the startup menu…",
    "Finishing up cleanly…",
];

/// Weighted progress bands `(start, end, expected_seconds)` for smooth monotonic bars.
pub const STAGE_PROGRESS_BANDS: &[(f64, f64, f64)] = &[
    (0.00, 0.12, 8.0),
    (0.12, 0.16, 2.0),
    (0.16, 0.22, 3.0),
    (0.22, 0.68, 28.0),
    (0.68, 0.80, 10.0),
    (0.80, 0.90, 6.0),
    (0.90, 0.98, 8.0),
    (0.98, 1.00, 2.0),
];

pub fn smooth_stage_fraction(stage_index: usize, status: StepStatus, stage_elapsed: f64) -> f64 {
    let idx = stage_index.clamp(1, STAGE_PROGRESS_BANDS.len()) - 1;
    let (lo, hi, expected) = STAGE_PROGRESS_BANDS[idx];
    if status == StepStatus::Done {
        return hi;
    }
    let span = (hi - lo - 0.01).max(0.01);
    let ease = 1.0 - (-stage_elapsed.max(0.0) / (expected * 0.65).max(1.0)).exp();
    (lo + span * ease).min(hi - 0.01)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum StepStatus {
    Running,
    Done,
    Error,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct StepProgress {
    pub index: usize,
    pub total: usize,
    pub name: String,
    pub caption: String,
    pub status: StepStatus,
    pub detail: String,
}

impl StepProgress {
    pub fn fraction(&self) -> f64 {
        if self.total == 0 {
            return 0.0;
        }
        let completed = if self.status == StepStatus::Done {
            self.index as f64
        } else {
            (self.index as f64 - 0.5).max(0.0)
        };
        (completed / self.total as f64).min(1.0)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InstallReport {
    pub ok: bool,
    pub dry_run: bool,
    pub firmware: String,
    pub commands: Vec<Vec<String>>,
    pub steps_completed: Vec<String>,
    pub boot_warning: String,
    pub limine_conf: String,
    pub fstab: String,
    pub detected_os_entries: Vec<DetectedBootEntry>,
    pub hardware_packages: Vec<String>,
    pub skipped_hardware_packages: Vec<String>,
}

impl InstallReport {
    fn new(dry_run: bool) -> Self {
        Self {
            ok: false,
            dry_run,
            firmware: String::new(),
            commands: Vec::new(),
            steps_completed: Vec::new(),
            boot_warning: String::new(),
            limine_conf: String::new(),
            fstab: String::new(),
            detected_os_entries: Vec::new(),
            hardware_packages: Vec::new(),
            skipped_hardware_packages: Vec::new(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct CommandOutput {
    pub status_code: i32,
    pub stdout: String,
    pub stderr: String,
}

impl CommandOutput {
    pub fn ok(stdout: impl Into<String>) -> Self {
        Self {
            status_code: 0,
            stdout: stdout.into(),
            stderr: String::new(),
        }
    }
}

/// Injectable command executor enabling deterministic unit testing with zero root/disks.
pub trait CommandRunner {
    fn run(&mut self, argv: &[String], input_text: Option<&str>) -> Result<CommandOutput, String>;
}

#[derive(Default)]
pub struct SystemCommandRunner;

impl CommandRunner for SystemCommandRunner {
    fn run(&mut self, argv: &[String], input_text: Option<&str>) -> Result<CommandOutput, String> {
        let Some((program, args)) = argv.split_first() else {
            return Err("Empty command argv".to_string());
        };
        let mut cmd = Command::new(program);
        cmd.args(args)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        if input_text.is_some() {
            cmd.stdin(Stdio::piped());
        } else {
            cmd.stdin(Stdio::null());
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Failed to spawn '{program}': {e}"))?;
        if let Some(text) = input_text
            && let Some(mut stdin) = child.stdin.take()
        {
            stdin
                .write_all(text.as_bytes())
                .map_err(|e| format!("Failed writing stdin to '{program}': {e}"))?;
        }
        let output = child
            .wait_with_output()
            .map_err(|e| format!("Failed waiting for '{program}': {e}"))?;
        Ok(CommandOutput {
            status_code: output.status.code().unwrap_or(1),
            stdout: String::from_utf8_lossy(&output.stdout).to_string(),
            stderr: String::from_utf8_lossy(&output.stderr).to_string(),
        })
    }
}

pub fn partition_hardware_packages(
    requested: &[String],
    available: &BTreeSet<String>,
    already_installed: &BTreeSet<String>,
) -> Result<(Vec<String>, Vec<String>), String> {
    let needed: Vec<String> = requested
        .iter()
        .filter(|pkg| !already_installed.contains(*pkg))
        .cloned()
        .collect();
    if available.is_empty() {
        return Ok((needed, Vec::new()));
    }
    let mut installable = Vec::new();
    let mut skipped = Vec::new();
    for pkg in needed {
        if available.contains(&pkg) {
            installable.push(pkg);
        } else {
            skipped.push(pkg);
        }
    }
    let missing_core: Vec<&str> = skipped
        .iter()
        .map(String::as_str)
        .filter(|pkg| CORE_HARDWARE_PACKAGES.contains(pkg))
        .collect();
    if !missing_core.is_empty() {
        return Err(format!(
            "Offline mirror is missing required hardware package(s): {}. Rebuild the ISO with build-offline-mirror.sh, then retry.",
            missing_core.join(", ")
        ));
    }
    Ok((installable, skipped))
}

pub fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file =
        File::open(path).map_err(|e| format!("Cannot open {}: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = file
            .read(&mut buf)
            .map_err(|e| format!("Read error on {}: {e}", path.display()))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

pub fn verify_sha256_manifest(manifest_path: &Path) -> Result<Vec<String>, String> {
    let file = File::open(manifest_path)
        .map_err(|e| format!("Cannot open {}: {e}", manifest_path.display()))?;
    let reader = BufReader::new(file);
    let base = manifest_path.parent().unwrap_or_else(|| Path::new("."));
    let mut errors = Vec::new();
    for line_res in reader.lines() {
        let raw = line_res.map_err(|e| format!("Read error on {}: {e}", manifest_path.display()))?;
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        let mut parts = line.splitn(2, |c: char| c.is_whitespace());
        let (Some(expected), Some(rel_raw)) = (parts.next(), parts.next()) else {
            errors.push(format!(
                "Malformed checksum line in {}: {line}",
                manifest_path.display()
            ));
            continue;
        };
        let expected_lower = expected.to_ascii_lowercase();
        let rel = rel_raw.trim().trim_start_matches('*');
        let target = base.join(rel);
        if !target.is_file() {
            errors.push(format!(
                "Missing artifact referenced by {}: {rel}",
                manifest_path.file_name().unwrap_or_default().to_string_lossy()
            ));
            continue;
        }
        let actual = sha256_file(&target)?;
        if actual != expected_lower {
            errors.push(format!(
                "SHA-256 mismatch for {rel}: expected {expected_lower}, got {actual}"
            ));
        }
    }
    Ok(errors)
}

pub fn build_fstab(root_uuid: &str, esp_uuid: &str, luks_enabled: bool) -> String {
    let root_spec = if luks_enabled {
        "/dev/mapper/cryptroot".to_string()
    } else {
        format!("UUID={root_uuid}")
    };
    let esp_spec = format!("UUID={esp_uuid}");
    [
        "# Static file system information generated by Kanso OS Installer.".to_string(),
        format!("{root_spec:<38} /                     btrfs {BTRFS_MOUNT_OPTS},subvol=@ 0 0"),
        format!("{root_spec:<38} /home                 btrfs {BTRFS_MOUNT_OPTS},subvol=@home 0 0"),
        format!("{root_spec:<38} /var/log              btrfs {BTRFS_MOUNT_OPTS},subvol=@var_log 0 0"),
        format!("{root_spec:<38} /var/cache/pacman/pkg btrfs {BTRFS_MOUNT_OPTS},subvol=@var_cache_pacman 0 0"),
        format!("{root_spec:<38} /.snapshots           btrfs {BTRFS_MOUNT_OPTS},subvol=@snapshots 0 0"),
        format!("{esp_spec:<38} /boot                 vfat  umask=0077 0 2"),
        String::new(),
    ]
    .join("\n")
}

type ProgressCallback<'a> = Box<dyn FnMut(StepProgress) + 'a>;
type LogCallback<'a> = Box<dyn FnMut(&str) + 'a>;

pub struct InstallEngine<'a> {
    pub config: &'a InstallConfig,
    pub plan: &'a PartitionPlan,
    pub payload_dir: PathBuf,
    pub target_root: PathBuf,
    pub limine_share_dir: PathBuf,
    pub dry_run: bool,
    pub report: InstallReport,
    preset_hw_packages: Option<Vec<String>>,
    preset_boot_entries: Option<Vec<DetectedBootEntry>>,
    skip_disk_rediscovery: bool,
    on_progress: Option<ProgressCallback<'a>>,
    on_log: Option<LogCallback<'a>>,
    runner: Box<dyn CommandRunner + 'a>,
    luks_opened: bool,
    top_mounted: bool,
    target_mounted: bool,
    created_partitions: BTreeMap<u32, String>,
    effective_firmware: Firmware,
}

impl<'a> InstallEngine<'a> {
    pub fn new(config: &'a InstallConfig, plan: &'a PartitionPlan, dry_run: bool) -> Self {
        Self {
            config,
            plan,
            payload_dir: PathBuf::from(DEFAULT_PAYLOAD_DIR),
            target_root: PathBuf::from(DEFAULT_TARGET_ROOT),
            limine_share_dir: PathBuf::from(DEFAULT_LIMINE_SHARE_DIR),
            dry_run,
            report: InstallReport::new(dry_run),
            preset_hw_packages: None,
            preset_boot_entries: None,
            skip_disk_rediscovery: false,
            on_progress: None,
            on_log: None,
            runner: Box::new(SystemCommandRunner),
            luks_opened: false,
            top_mounted: false,
            target_mounted: false,
            created_partitions: BTreeMap::new(),
            effective_firmware: plan.firmware,
        }
    }

    pub fn with_progress<F>(mut self, f: F) -> Self
    where
        F: FnMut(StepProgress) + 'a,
    {
        self.on_progress = Some(Box::new(f));
        self
    }

    pub fn with_log<F>(mut self, f: F) -> Self
    where
        F: FnMut(&str) + 'a,
    {
        self.on_log = Some(Box::new(f));
        self
    }

    pub fn with_runner<R: CommandRunner + 'a>(mut self, runner: R) -> Self {
        self.runner = Box::new(runner);
        self
    }

    pub fn with_paths(
        mut self,
        payload_dir: PathBuf,
        target_root: PathBuf,
        limine_share_dir: PathBuf,
    ) -> Self {
        self.payload_dir = payload_dir;
        self.target_root = target_root;
        self.limine_share_dir = limine_share_dir;
        self
    }

    pub fn with_presets(
        mut self,
        hw_packages: Option<Vec<String>>,
        boot_entries: Option<Vec<DetectedBootEntry>>,
        skip_disk_rediscovery: bool,
    ) -> Self {
        self.preset_hw_packages = hw_packages;
        self.preset_boot_entries = boot_entries;
        self.skip_disk_rediscovery = skip_disk_rediscovery;
        self
    }

    fn emit(&mut self, index: usize, status: StepStatus, detail: impl Into<String>) {
        let name = STAGE_NAMES[index - 1].to_string();
        let caption = STAGE_FRIENDLY_CAPTIONS[index - 1].to_string();
        let detail_str = detail.into();
        if status == StepStatus::Done {
            self.report.steps_completed.push(name.clone());
        }
        if let Some(ref mut cb) = self.on_progress {
            cb(StepProgress {
                index,
                total: STAGE_NAMES.len(),
                name,
                caption,
                status,
                detail: detail_str.clone(),
            });
        }
        if let Some(ref mut log) = self.on_log {
            log(&format!("[{index}/{}] {detail_str}", STAGE_NAMES.len()));
        }
    }

    fn log(&mut self, line: &str) {
        if let Some(ref mut cb) = self.on_log {
            cb(line);
        }
    }

    fn run_cmd(&mut self, argv: &[&str], input_text: Option<&str>, check: bool) -> Result<String, String> {
        let owned: Vec<String> = argv.iter().map(|s| (*s).to_string()).collect();
        self.report.commands.push(owned.clone());
        if let Some(ref mut cb) = self.on_log {
            cb(&format!("$ {}", owned.join(" ")));
        }
        if self.dry_run {
            return Ok(String::new());
        }
        let out = self.runner.run(&owned, input_text)?;
        if check && out.status_code != 0 {
            let details = if !out.stderr.trim().is_empty() {
                out.stderr.trim()
            } else {
                out.stdout.trim()
            };
            return Err(if details.is_empty() {
                format!("Command {} failed (exit {})", owned.join(" "), out.status_code)
            } else {
                format!(
                    "Command {} failed (exit {}):\n{details}",
                    owned.join(" "),
                    out.status_code
                )
            });
        }
        Ok(out.stdout.trim().to_string())
    }

    fn run_cmd_owned(
        &mut self,
        argv: Vec<String>,
        input_text: Option<&str>,
        check: bool,
    ) -> Result<String, String> {
        let refs: Vec<&str> = argv.iter().map(String::as_str).collect();
        self.run_cmd(&refs, input_text, check)
    }

    fn blkid_uuid(&mut self, device: &str, fallback: &str) -> Result<String, String> {
        if self.dry_run {
            self.report.commands.push(vec![
                "blkid".to_string(),
                "-s".to_string(),
                "UUID".to_string(),
                "-o".to_string(),
                "value".to_string(),
                device.to_string(),
            ]);
            return Ok(fallback.to_string());
        }
        let out = self.run_cmd(&["blkid", "-s", "UUID", "-o", "value", device], None, true)?;
        Ok(if out.is_empty() {
            fallback.to_string()
        } else {
            out
        })
    }

    fn detect_hardware_packages(&self) -> Vec<String> {
        let mut pkgs = if let Some(ref preset) = self.preset_hw_packages {
            preset.clone()
        } else if self.dry_run {
            vec![
                "intel-ucode".to_string(),
                "mesa".to_string(),
                "vulkan-virtio".to_string(),
            ]
        } else {
            Command::new("/usr/local/bin/kanso-hardware-detect")
                .output()
                .ok()
                .map(|o| {
                    String::from_utf8_lossy(&o.stdout)
                        .lines()
                        .map(str::trim)
                        .filter(|l| !l.is_empty())
                        .map(ToOwned::to_owned)
                        .collect()
                })
                .unwrap_or_default()
        };
        if self.config.install_qemu_guest_agent && !pkgs.iter().any(|p| p == "qemu-guest-agent") {
            pkgs.push("qemu-guest-agent".to_string());
        }
        pkgs
    }

    pub fn run(&mut self) -> Result<InstallReport, String> {
        let errors = self.config.validate(true);
        if !errors.is_empty() {
            return Err(format!("Cannot start installation:\n  - {}", errors.join("\n  - ")));
        }
        if !self.config.target_disk.is_empty() && self.config.target_disk != self.plan.disk.path {
            return Err(format!(
                "Refusing to install: configured target drive {} does not match the planned drive {}. \
                 Re-run disk selection so the confirmed drive is used.",
                self.config.target_disk, self.plan.disk.path
            ));
        }
        validate_disk_identity(&self.plan.disk, &self.config.target_disk_fingerprint)?;

        let effective_fw = resolve_firmware(self.config.firmware, self.plan.firmware, false)?;
        if let Some(cfg_fw) = self.config.firmware
            && cfg_fw != self.plan.firmware
        {
            return Err(format!(
                "Refusing to install: configured firmware '{}' does not match the planned firmware '{}'.",
                cfg_fw.as_str(),
                self.plan.firmware.as_str()
            ));
        }
        self.effective_firmware = effective_fw;
        self.report.firmware = effective_fw.as_str().to_string();

        let region = match (
            self.config.disk_mode,
            self.config.free_space_start_mib,
            self.config.free_space_end_mib,
        ) {
            (DiskMode::FreeSpace, Some(s), Some(e)) => Some(FreeRegion {
                start_mib: s,
                end_mib: e,
            }),
            _ => None,
        };
        let expected = build_partition_plan(
            &self.plan.disk,
            self.config.disk_mode,
            self.config.luks_enabled,
            region,
            self.config.reuse_esp_path.as_deref(),
            effective_fw,
        )?;
        if &expected != self.plan {
            return Err(
                "The partition plan differs from the confirmed layout. Select the drive again."
                    .to_string(),
            );
        }

        let top_mnt = self
            .target_root
            .parent()
            .unwrap_or_else(|| Path::new("/mnt"))
            .join("kanso-btrfs-top");

        let res = self.run_stages(&top_mnt);
        if let Err(err) = res {
            if !self.dry_run {
                self.cleanup_after_failure(&top_mnt);
                if !self.created_partitions.is_empty()
                    || self.luks_opened
                    || self.target_mounted
                    || self.top_mounted
                {
                    return Err(format!(
                        "Cleanup incomplete. Review partitions and mounted volumes before retrying. \
                         Installation error: {err}"
                    ));
                }
            }
            return Err(err);
        }
        Ok(self.report.clone())
    }

    fn cleanup_after_failure(&mut self, top_mnt: &Path) {
        let top_s = top_mnt.to_string_lossy().to_string();
        let target_s = self.target_root.to_string_lossy().to_string();
        if self.top_mounted {
            if self.run_cmd(&["umount", "-R", &top_s], None, true).is_err() {
                return;
            }
            self.top_mounted = false;
        }
        if self.target_mounted {
            if self.run_cmd(&["umount", "-R", &target_s], None, true).is_err() {
                return;
            }
            self.target_mounted = false;
        }
        if self.luks_opened {
            if self.run_cmd(&["cryptsetup", "close", "cryptroot"], None, true).is_err() {
                return;
            }
            self.luks_opened = false;
        }
        if self.plan.wipe_disk || self.created_partitions.is_empty() {
            return;
        }
        let disk = self.plan.disk.path.clone();
        let entries: Vec<(u32, String)> = self
            .created_partitions
            .iter()
            .map(|(n, g)| (*n, g.clone()))
            .collect();
        for (num, guid) in &entries {
            let num_s = num.to_string();
            let Ok(info) = self.run_cmd(&["sgdisk", "-i", &num_s, &disk], None, true) else {
                return;
            };
            let guid_lower = guid.to_ascii_lowercase();
            let matches_guid = info.lines().any(|line| {
                line.to_ascii_lowercase().starts_with("partition unique guid:")
                    && line.to_ascii_lowercase().contains(&guid_lower)
            });
            if !matches_guid {
                return;
            }
        }
        for (num, _guid) in entries.iter().rev() {
            let num_s = num.to_string();
            if self.run_cmd(&["sgdisk", "-d", &num_s, &disk], None, true).is_err() {
                return;
            }
        }
        self.created_partitions.clear();
        let _ = self.run_cmd(&["partprobe", &disk], None, false);
        let _ = self.run_cmd(&["udevadm", "settle"], None, false);
    }

    fn check_shared_esp(&self, boot_dir: &Path) -> Result<(), String> {
        for name in [
            "EFI/Kanso",
            "vmlinuz-linux",
            "initramfs-linux.img",
            "initramfs-linux-fallback.img",
            "kanso-fallback.efi",
            "intel-ucode.img",
            "amd-ucode.img",
        ] {
            if boot_dir.join(name).exists() {
                return Err(format!(
                    "The shared EFI partition already contains {name}. \
                     Kanso will not overwrite existing boot files. Use a separate EFI partition."
                ));
            }
        }
        if !self.dry_run
            && let Ok(free) = available_bytes(boot_dir)
            && free < 900 * 1024 * 1024
        {
            return Err(
                "The shared EFI partition needs at least 900 MiB free for Kanso boot files. \
                 Use a separate EFI partition or make room before retrying."
                    .to_string(),
            );
        }
        Ok(())
    }

    fn probe_shared_esp_before_write(&mut self, top_mnt: &Path, esp_path: &str) -> Result<(), String> {
        let probe_dir = top_mnt
            .parent()
            .unwrap_or_else(|| Path::new("/mnt"))
            .join("kanso-esp-probe");
        let probe_s = probe_dir.to_string_lossy().to_string();
        self.run_cmd(&["mkdir", "-p", &probe_s], None, true)?;
        let mount_res = self.run_cmd(&["mount", "-o", "ro", esp_path, &probe_s], None, true);
        if let Err(err) = mount_res {
            let _ = fs::remove_dir(&probe_dir);
            return Err(format!(
                "Could not inspect shared EFI partition {esp_path} before partitioning: {err}"
            ));
        }
        let check_res = self.check_shared_esp(&probe_dir);
        let _ = self.run_cmd(&["umount", &probe_s], None, false);
        let _ = fs::remove_dir(&probe_dir);
        check_res
    }

    fn wait_for_partition_nodes(&mut self, paths: &[String]) -> Result<(), String> {
        for path in paths {
            let dev = Path::new(path);
            let mut ready = dev.exists();
            for _ in 0..20 {
                if ready {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(250));
                ready = dev.exists();
            }
            if !ready {
                return Err(format!(
                    "The kernel did not expose the new partition device node {path} after partitioning. Rescan or reboot and retry."
                ));
            }
        }
        Ok(())
    }

    fn install_uefi(&mut self, disk: &str, partition: u32, config: &str) -> Result<bool, String> {
        let efi = self.target_root.join("boot").join("EFI");
        let source = self.target_root.join("usr/share/limine/BOOTX64.EFI");
        let fallback = efi.join("BOOT");
        let can_install_fallback =
            !fallback.join("BOOTX64.EFI").exists() && !fallback.join("limine.conf").exists();

        let mut destinations = vec![efi.join("Kanso")];
        if can_install_fallback {
            destinations.push(fallback);
        }
        let src_s = source.to_string_lossy().to_string();
        for dir in destinations {
            let dir_s = dir.to_string_lossy().to_string();
            let dst_efi = dir.join("BOOTX64.EFI").to_string_lossy().to_string();
            self.run_cmd(&["mkdir", "-p", &dir_s], None, true)?;
            self.run_cmd(&["cp", &src_s, &dst_efi], None, true)?;
            if !self.dry_run {
                fs::write(dir.join("limine.conf"), config)
                    .map_err(|e| format!("Failed writing {}: {e}", dir.join("limine.conf").display()))?;
            }
        }
        let part_s = partition.to_string();
        let efi_res = self.run_cmd(
            &[
                "efibootmgr",
                "--create",
                "--disk",
                disk,
                "--part",
                &part_s,
                "--label",
                "Kanso OS",
                "--loader",
                r"\EFI\Kanso\BOOTX64.EFI",
                "--unicode",
            ],
            None,
            true,
        );
        if efi_res.is_err() {
            if can_install_fallback {
                self.report.boot_warning =
                    "Firmware registration failed. Kanso installed its fallback at EFI/BOOT/BOOTX64.EFI. \
                     If needed, select EFI/Kanso/BOOTX64.EFI in your firmware."
                        .to_string();
                return Ok(true);
            }
            self.report.boot_warning =
                "Boot setup incomplete. Firmware registration failed and existing fallback files were preserved. \
                 Your installation is intact. Use the firmware boot menu to add or start EFI/Kanso/BOOTX64.EFI \
                 on the EFI partition. Do not reinstall."
                    .to_string();
            return Ok(false);
        }
        Ok(true)
    }

    fn create_free_space_partition(
        &mut self,
        disk: &str,
        planned: &PlannedPartition,
        type_code: &str,
        label: &str,
        exact_end: bool,
        sectors_per_mib: i64,
    ) -> Result<(), String> {
        let guid = Uuid::new_v4().to_string();
        let start_sec = planned.start_mib * sectors_per_mib;
        let end_spec = if exact_end {
            format!("{}", planned.end_mib * sectors_per_mib - 1)
        } else {
            format!("+{}M", planned.size_mib())
        };
        let argv = vec![
            "sgdisk".to_string(),
            format!("-n{}:{start_sec}:{end_spec}", planned.number),
            format!("-t{}:{type_code}", planned.number),
            format!("-u{}:{guid}", planned.number),
            format!("-c{}:{label}", planned.number),
            disk.to_string(),
        ];
        self.run_cmd_owned(argv, None, true)?;
        self.created_partitions.insert(planned.number, guid);
        Ok(())
    }

    fn run_stages(&mut self, top_mnt: &Path) -> Result<(), String> {
        self.luks_opened = false;
        self.top_mounted = false;
        self.target_mounted = false;
        self.created_partitions.clear();

        let disk = self.plan.disk.path.clone();
        let esp = self.plan.esp_partition.clone();
        let root_part = self.plan.root_partition.clone();
        let btrfs_dev = if self.plan.luks_enabled {
            "/dev/mapper/cryptroot".to_string()
        } else {
            root_part.path.clone()
        };

        // Stage 1: Verify offline media & SHA-256 checksums.
        self.emit(1, StepStatus::Running, "Checking kanso-root.sfs and offline mirror manifests");
        let root_sfs = self.payload_dir.join("kanso-root.sfs");
        let root_sha = self.payload_dir.join("kanso-root.sfs.sha256");
        let mirror_dir = self.payload_dir.join("offline-mirror");
        let mirror_sha = mirror_dir.join("SHA256SUMS");
        if !self.dry_run {
            if !root_sfs.is_file() {
                return Err(format!("Missing root image: {}", root_sfs.display()));
            }
            if root_sha.is_file() {
                let errs = verify_sha256_manifest(&root_sha)?;
                if !errs.is_empty() {
                    return Err(errs.join("; "));
                }
            }
            if mirror_sha.is_file() {
                let errs = verify_sha256_manifest(&mirror_sha)?;
                if !errs.is_empty() {
                    return Err(errs.join("; "));
                }
            }
            if self.limine_share_dir.is_dir() {
                require_bootloader_assets(self.effective_firmware, &self.limine_share_dir)?;
                if self.effective_firmware == Firmware::Bios && which("limine").is_none() {
                    return Err(
                        "Offline media is missing the 'limine' executable required for BIOS installation. \
                         Rebuild the ISO with the 'limine' package, then retry."
                            .to_string(),
                    );
                }
            }
        } else {
            std::thread::sleep(std::time::Duration::from_millis(450));
        }
        self.emit(1, StepStatus::Done, "Offline media verified");

        // Stage 2: Apply disk partition layout.
        self.emit(2, StepStatus::Running, format!("Applying {} layout to {disk}", self.plan.mode.as_str()));
        if !self.dry_run && !self.skip_disk_rediscovery {
            let disks: Vec<DiskInfo> = discover_disks()?;
            let current = disks
                .iter()
                .find(|d| d.path == disk)
                .ok_or_else(|| "The target drive disappeared. Select the drive again.".to_string())?;
            validate_target_disk(current)?;
            validate_disk_identity(current, &disk_fingerprint(&self.plan.disk))?;
        }
        if !self.dry_run
            && !self.skip_disk_rediscovery
            && self.plan.luks_enabled
            && Path::new("/dev/mapper/cryptroot").exists()
        {
            return Err(
                "/dev/mapper/cryptroot is already open. Close it with 'cryptsetup close cryptroot' before starting an encrypted install."
                    .to_string(),
            );
        }
        if !self.dry_run
            && self.effective_firmware == Firmware::Uefi
            && !esp.format_partition
            && !self.skip_disk_rediscovery
        {
            self.probe_shared_esp_before_write(top_mnt, &esp.path)?;
        }
        if self.plan.wipe_disk {
            for existing in &self.plan.disk.partitions {
                let _ = self.run_cmd(&["wipefs", "--all", "--force", &existing.path], None, false);
            }
            let _ = self.run_cmd(&["wipefs", "--all", "--force", &disk], None, false);
            self.run_cmd(&["sgdisk", "--zap-all", &disk], None, true)?;
            let _ = self.run_cmd(&["udevadm", "settle"], None, false);
            if self.effective_firmware == Firmware::Bios {
                let bios_boot = self
                    .plan
                    .bios_boot_partition
                    .as_ref()
                    .ok_or_else(|| "BIOS full-disk plan missing EF02 partition".to_string())?;
                self.run_cmd_owned(
                    vec![
                        "sgdisk".to_string(),
                        format!("-n{}:0:+{}M", bios_boot.number, bios_boot.size_mib()),
                        format!("-t{}:ef02", bios_boot.number),
                        format!("-c{}:KANSO-BIOS-BOOT", bios_boot.number),
                        disk.clone(),
                    ],
                    None,
                    true,
                )?;
                self.run_cmd_owned(
                    vec![
                        "sgdisk".to_string(),
                        format!("-n{}:0:+{}M", esp.number, esp.size_mib()),
                        format!("-t{}:8300", esp.number),
                        format!("-c{}:KANSO-BOOT", esp.number),
                        disk.clone(),
                    ],
                    None,
                    true,
                )?;
                self.run_cmd_owned(
                    vec![
                        "sgdisk".to_string(),
                        format!("-n{}:0:0", root_part.number),
                        format!("-t{}:8300", root_part.number),
                        format!("-c{}:KANSO-ROOT", root_part.number),
                        disk.clone(),
                    ],
                    None,
                    true,
                )?;
            } else {
                let esp_spec = format!("-n1:0:+{}M", esp.size_mib());
                self.run_cmd(&["sgdisk", &esp_spec, "-t1:ef00", "-c1:KANSO-ESP", &disk], None, true)?;
                self.run_cmd(&["sgdisk", "-n2:0:0", "-t2:8300", "-c2:KANSO-ROOT", &disk], None, true)?;
            }
        } else {
            let sector_bytes: i64 = if self.dry_run {
                512
            } else {
                self.run_cmd(&["blockdev", "--getss", &disk], None, true)?
                    .parse::<i64>()
                    .map_err(|_| "Could not parse logical sector size".to_string())?
            };
            if sector_bytes != 512 && sector_bytes != 4096 {
                return Err("Unsupported logical sector size for Free Space mode.".to_string());
            }
            let sectors_per_mib = (1024 * 1024) / sector_bytes;
            if let Some(bios_boot) = self.plan.bios_boot_partition.clone() {
                self.create_free_space_partition(
                    &disk,
                    &bios_boot,
                    "ef02",
                    "KANSO-BIOS-BOOT",
                    false,
                    sectors_per_mib,
                )?;
            }
            if esp.format_partition {
                let (tc, lbl) = if esp.role == "esp" {
                    ("ef00", "KANSO-ESP")
                } else {
                    ("8300", "KANSO-BOOT")
                };
                self.create_free_space_partition(&disk, &esp, tc, lbl, false, sectors_per_mib)?;
            }
            self.create_free_space_partition(&disk, &root_part, "8300", "KANSO-ROOT", true, sectors_per_mib)?;
        }
        if let Err(partprobe_err) = self.run_cmd(&["partprobe", &disk], None, true)
            && self.run_cmd(&["blockdev", "--rereadpt", &disk], None, true).is_err()
        {
            return Err(partprobe_err);
        }
        self.run_cmd(&["udevadm", "settle"], None, true)?;
        if !self.dry_run && !self.skip_disk_rediscovery {
            let mut wait_paths = vec![root_part.path.clone()];
            if esp.format_partition {
                wait_paths.push(esp.path.clone());
            }
            self.wait_for_partition_nodes(&wait_paths)?;
        }
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(350));
        }
        self.emit(2, StepStatus::Done, format!("Partitioned {disk} cleanly"));

        // Stage 3: Format storage & optional LUKS2 encryption.
        self.emit(
            3,
            StepStatus::Running,
            if self.plan.luks_enabled {
                "Formatting partitions with LUKS2 encryption"
            } else {
                "Formatting Btrfs and boot partitions"
            },
        );
        if esp.format_partition {
            let _ = self.run_cmd(&["wipefs", "--all", "--force", &esp.path], None, false);
            let boot_label = if esp.role == "boot" { "KANSO-BOOT" } else { "KANSO-ESP" };
            self.run_cmd(&["mkfs.fat", "-F32", "-n", boot_label, &esp.path], None, true)?;
        }
        let _ = self.run_cmd(&["wipefs", "--all", "--force", &root_part.path], None, false);
        let luks_uuid = if self.plan.luks_enabled {
            let pass = self.config.luks_passphrase.clone();
            self.run_cmd(
                &[
                    "cryptsetup",
                    "luksFormat",
                    "--batch-mode",
                    "--type",
                    "luks2",
                    "--pbkdf",
                    "argon2id",
                    "--cipher",
                    "aes-xts-plain64",
                    "--key-size",
                    "512",
                    "--label",
                    "KANSO-LUKS",
                    &root_part.path,
                    "-",
                ],
                Some(&pass),
                true,
            )?;
            self.run_cmd(
                &["cryptsetup", "open", &root_part.path, "cryptroot", "--key-file", "-"],
                Some(&pass),
                true,
            )?;
            self.luks_opened = true;
            Some(self.blkid_uuid(&root_part.path, "11111111-2222-3333-4444-555555555555")?)
        } else {
            None
        };
        self.run_cmd(&["mkfs.btrfs", "-f", "-L", "KANSO", &btrfs_dev], None, true)?;
        self.run_cmd(&["btrfstune", "-f", "-u", &btrfs_dev], None, true)?;
        let root_uuid = self.blkid_uuid(&btrfs_dev, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")?;
        let esp_uuid = self.blkid_uuid(&esp.path, "ABCD-1234")?;
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(350));
        }
        self.emit(3, StepStatus::Done, format!("Btrfs ready (UUID {}…)", &root_uuid[..root_uuid.len().min(8)]));

        // Stage 4: Write kanso-root.sfs & create Btrfs subvolumes + @factory snapshot.
        self.emit(4, StepStatus::Running, "Extracting Kanso OS system image into Btrfs @");
        let top_s = top_mnt.to_string_lossy().to_string();
        let target_s = self.target_root.to_string_lossy().to_string();
        self.run_cmd(&["mkdir", "-p", &top_s, &target_s], None, true)?;
        self.run_cmd(&["mount", "-o", BTRFS_MOUNT_OPTS, &btrfs_dev, &top_s], None, true)?;
        self.top_mounted = true;
        self.run_cmd(&["btrfs", "filesystem", "resize", "max", &top_s], None, true)?;
        for subvol in ["@", "@home", "@var_log", "@var_cache_pacman", "@snapshots"] {
            let p = top_mnt.join(subvol).to_string_lossy().to_string();
            self.run_cmd(&["btrfs", "subvolume", "create", &p], None, true)?;
        }
        let at_dir = top_mnt.join("@");
        let at_s = at_dir.to_string_lossy().to_string();
        let sfs_s = root_sfs.to_string_lossy().to_string();
        self.run_cmd(&["unsquashfs", "-f", "-d", &at_s, &sfs_s], None, true)?;
        self.run_cmd_owned(
            vec![
                "chmod".to_string(),
                "0755".to_string(),
                at_s.clone(),
                at_dir.join("etc").to_string_lossy().to_string(),
                at_dir.join("etc/greetd").to_string_lossy().to_string(),
                at_dir.join("etc/plymouth").to_string_lossy().to_string(),
                at_dir.join("etc/skel").to_string_lossy().to_string(),
                at_dir.join("usr").to_string_lossy().to_string(),
                at_dir.join("usr/lib").to_string_lossy().to_string(),
                at_dir.join("usr/share").to_string_lossy().to_string(),
            ],
            None,
            true,
        )?;
        for rel in [
            "etc/passwd",
            "etc/group",
            "etc/nsswitch.conf",
            "etc/os-release",
            "etc/ld.so.cache",
            "etc/greetd/config.toml",
            "etc/plymouth/plymouthd.conf",
        ] {
            let p = at_dir.join(rel);
            if self.dry_run || p.is_file() {
                let p_s = p.to_string_lossy().to_string();
                let _ = self.run_cmd(&["chmod", "0644", &p_s], None, false);
            }
        }
        let factory_s = top_mnt.join("@factory").to_string_lossy().to_string();
        self.run_cmd(&["btrfs", "subvolume", "snapshot", "-r", &at_s, &factory_s], None, true)?;
        self.run_cmd(&["umount", &top_s], None, true)?;
        self.top_mounted = false;

        let root_mount_opts = format!("{BTRFS_MOUNT_OPTS},subvol=@");
        self.run_cmd(&["mount", "-o", &root_mount_opts, &btrfs_dev, &target_s], None, true)?;
        self.target_mounted = true;
        for (sub_mount, subvol) in [
            ("home", "@home"),
            ("var/log", "@var_log"),
            ("var/cache/pacman/pkg", "@var_cache_pacman"),
            (".snapshots", "@snapshots"),
        ] {
            let td = self.target_root.join(sub_mount);
            let td_s = td.to_string_lossy().to_string();
            let opts = format!("{BTRFS_MOUNT_OPTS},subvol={subvol}");
            self.run_cmd(&["mkdir", "-p", &td_s], None, true)?;
            self.run_cmd(&["mount", "-o", &opts, &btrfs_dev, &td_s], None, true)?;
        }
        let boot_s = self.target_root.join("boot").to_string_lossy().to_string();
        self.run_cmd(&["mkdir", "-p", &boot_s], None, true)?;
        self.run_cmd(&["mount", &esp.path, &boot_s], None, true)?;
        if self.effective_firmware == Firmware::Uefi && !esp.format_partition {
            let boot_dir = self.target_root.join("boot");
            self.check_shared_esp(&boot_dir)?;
        }
        self.run_cmd(
            &[
                "arch-chroot",
                &target_s,
                "bash",
                "-c",
                "for k in /usr/lib/modules/*/vmlinuz; do [ -f \"$k\" ] && cp -f \"$k\" /boot/vmlinuz-linux && break; done",
            ],
            None,
            true,
        )?;
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(900));
        }
        self.emit(4, StepStatus::Done, "Extracted kanso-root.sfs and created @factory snapshot");

        // Stage 5: System identity, user account, locale, keymap, fstab & default theme.
        self.emit(5, StepStatus::Running, format!("Creating user '{}' and configuring system", self.config.username));
        let fstab_text = build_fstab(&root_uuid, &esp_uuid, self.plan.luks_enabled);
        self.report.fstab = fstab_text.clone();
        let kb = self.config.keyboard();
        if !self.dry_run {
            self.write_identity_files(&fstab_text, kb)?;
        }
        let zoneinfo_target = format!("/usr/share/zoneinfo/{}", self.config.timezone);
        self.run_cmd(&["arch-chroot", &target_s, "ln", "-sf", &zoneinfo_target, "/etc/localtime"], None, true)?;
        self.run_cmd(&["arch-chroot", &target_s, "hwclock", "--systohc"], None, true)?;
        self.run_cmd(&["arch-chroot", &target_s, "locale-gen"], None, true)?;
        let gecos = if self.config.full_name.is_empty() {
            &self.config.username
        } else {
            &self.config.full_name
        };
        self.run_cmd(
            &[
                "arch-chroot",
                &target_s,
                "useradd",
                "-m",
                "-G",
                "wheel,video,audio,input,network",
                "-s",
                "/usr/bin/zsh",
                "-c",
                gecos,
                &self.config.username,
            ],
            None,
            true,
        )?;
        let chpasswd_line = format!("{}:{}\n", self.config.username, self.config.password);
        self.run_cmd(&["arch-chroot", &target_s, "chpasswd"], Some(&chpasswd_line), true)?;

        if !self.dry_run {
            self.seed_default_user_theme(kb)?;
            let home_rel = format!("/home/{}", self.config.username);
            let owner = format!("{}:{}", self.config.username, self.config.username);
            let _ = self.run_cmd(&["arch-chroot", &target_s, "chown", "-R", &owner, &home_rel], None, false);
            if !self.config.ssh_authorized_keys.is_empty() {
                let ssh_dir = self.target_root.join("home").join(&self.config.username).join(".ssh");
                fs::create_dir_all(&ssh_dir).map_err(|e| format!("Failed creating .ssh: {e}"))?;
                let auth_keys = ssh_dir.join("authorized_keys");
                fs::write(&auth_keys, format!("{}\n", self.config.ssh_authorized_keys.join("\n")))
                    .map_err(|e| format!("Failed writing authorized_keys: {e}"))?;
                fs::set_permissions(&auth_keys, fs::Permissions::from_mode(0o600))
                    .map_err(|e| format!("Failed chmod authorized_keys: {e}"))?;
                let ssh_rel = format!("/home/{}/.ssh", self.config.username);
                self.run_cmd(&["arch-chroot", &target_s, "chown", "-R", &owner, &ssh_rel], None, true)?;
            }
        }
        self.run_cmd(&["arch-chroot", &target_s, "pacman-key", "--init"], None, true)?;
        self.run_cmd(
            &["arch-chroot", &target_s, "pacman-key", "--populate", "archlinux", "kanso"],
            None,
            true,
        )?;
        self.run_cmd(
            &["arch-chroot", &target_s, "install", "-d", "-o", "greeter", "-g", "greeter", "/var/lib/regreet"],
            None,
            true,
        )?;
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(500));
        }
        self.emit(5, StepStatus::Done, format!("Configured {} ({})", self.config.hostname, self.config.username));

        // Stage 6: Install offline hardware-delta packages.
        let hw_packages = self.detect_hardware_packages();
        self.report.hardware_packages = hw_packages.clone();
        self.emit(6, StepStatus::Running, format!("Installing {} hardware-delta packages offline", hw_packages.len()));
        let mut installed_hw_packages = Vec::new();
        if !hw_packages.is_empty() {
            let offline_dir = self.target_root.join("var/cache/kanso-offline");
            let offline_conf = offline_dir.join("pacman.conf");
            let target_mirror = offline_dir.join("mirror");
            let target_mirror_s = target_mirror.to_string_lossy().to_string();
            let mirror_src_s = mirror_dir.to_string_lossy().to_string();
            let offline_dir_s = offline_dir.to_string_lossy().to_string();

            self.run_cmd(&["mkdir", "-p", &target_mirror_s], None, true)?;
            self.run_cmd(&["mount", "--bind", "-o", "ro", &mirror_src_s, &target_mirror_s], None, true)?;

            let stage6_res = (|| -> Result<(), String> {
                if !self.dry_run {
                    fs::write(
                        &offline_conf,
                        "[options]\nArchitecture = x86_64\nDisableSandbox\nSigLevel = Optional TrustAll\nLocalFileSigLevel = Optional\n\n[offline]\nServer = file:///var/cache/kanso-offline/mirror\n",
                    )
                    .map_err(|e| format!("Failed writing offline pacman.conf: {e}"))?;
                }
                self.run_cmd(
                    &["arch-chroot", &target_s, "pacman", "--config", "/var/cache/kanso-offline/pacman.conf", "-Sy", "--noconfirm"],
                    None,
                    true,
                )?;
                let mut installable = hw_packages.clone();
                let mut already_installed_hw = Vec::new();
                if !self.dry_run {
                    let installed_out = self.run_cmd(&["arch-chroot", &target_s, "pacman", "-Qq"], None, false)?;
                    let installed_set: BTreeSet<String> = installed_out
                        .lines()
                        .map(str::trim)
                        .filter(|l| !l.is_empty())
                        .map(ToOwned::to_owned)
                        .collect();
                    already_installed_hw = hw_packages
                        .iter()
                        .filter(|p| installed_set.contains(*p))
                        .cloned()
                        .collect();
                    let avail_out = self.run_cmd(
                        &["arch-chroot", &target_s, "pacman", "--config", "/var/cache/kanso-offline/pacman.conf", "-Slq", "offline"],
                        None,
                        false,
                    )?;
                    let avail_set: BTreeSet<String> = avail_out
                        .lines()
                        .map(str::trim)
                        .filter(|l| !l.is_empty())
                        .map(ToOwned::to_owned)
                        .collect();
                    let (inst, skipped) = partition_hardware_packages(&hw_packages, &avail_set, &installed_set)?;
                    installable = inst;
                    self.report.skipped_hardware_packages = skipped;
                }
                if !installable.is_empty() {
                    let mut argv = vec![
                        "arch-chroot".to_string(),
                        target_s.clone(),
                        "pacman".to_string(),
                        "--config".to_string(),
                        "/var/cache/kanso-offline/pacman.conf".to_string(),
                        "-S".to_string(),
                        "--noconfirm".to_string(),
                        "--needed".to_string(),
                    ];
                    argv.extend(installable.clone());
                    self.run_cmd_owned(argv, None, true)?;
                }
                for pkg in already_installed_hw.into_iter().chain(installable) {
                    if !installed_hw_packages.contains(&pkg) {
                        installed_hw_packages.push(pkg);
                    }
                }
                Ok(())
            })();

            let _ = self.run_cmd(&["umount", &target_mirror_s], None, false);
            let _ = self.run_cmd(&["rm", "-rf", &offline_dir_s], None, false);
            stage6_res?;

            if self.config.install_qemu_guest_agent
                && installed_hw_packages.iter().any(|p| p == "qemu-guest-agent")
            {
                self.run_cmd(
                    &["arch-chroot", &target_s, "systemctl", "enable", "qemu-guest-agent.service"],
                    None,
                    true,
                )?;
            }
        }
        let skipped_note = if self.report.skipped_hardware_packages.is_empty() {
            String::new()
        } else {
            format!(
                " (skipped optional packages: {})",
                self.report.skipped_hardware_packages.join(", ")
            )
        };
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(450));
        }
        self.emit(6, StepStatus::Done, format!("Offline hardware drivers installed{skipped_note}"));

        // Stage 7: Configure Plymouth, cmdline, rebuild initramfs & install Limine.
        self.emit(7, StepStatus::Running, "Installing Limine bootloader & scanning existing systems");
        let target_cmdline = build_kernel_cmdline(&root_uuid, "@", luks_uuid.as_deref(), false, &[]);
        if !self.dry_run {
            let cmdline_file = self.target_root.join("etc/kernel/cmdline");
            if let Some(p) = cmdline_file.parent() {
                fs::create_dir_all(p).map_err(|e| format!("mkdir etc/kernel: {e}"))?;
            }
            fs::write(&cmdline_file, format!("{target_cmdline}\n"))
                .map_err(|e| format!("write cmdline: {e}"))?;
            let plymouth_conf = self.target_root.join("etc/plymouth/plymouthd.conf");
            if let Some(p) = plymouth_conf.parent() {
                fs::create_dir_all(p).map_err(|e| format!("mkdir etc/plymouth: {e}"))?;
            }
            fs::write(&plymouth_conf, "[Daemon]\nTheme=kanso\nShowDelay=0\n")
                .map_err(|e| format!("write plymouthd.conf: {e}"))?;
        }
        let _ = self.run_cmd(&["arch-chroot", &target_s, "plymouth-set-default-theme", "kanso"], None, false);
        self.run_cmd(&["arch-chroot", &target_s, "mkinitcpio", "-P"], None, true)?;

        let detected_entries = if self.effective_firmware == Firmware::Bios {
            Vec::new()
        } else if let Some(ref preset) = self.preset_boot_entries {
            preset.clone()
        } else if self.dry_run {
            if self.plan.disk.detected_oses().iter().any(|o| o.contains("Windows")) {
                vec![DetectedBootEntry::efi(
                    "Windows Boot Manager",
                    "/EFI/Microsoft/Boot/bootmgfw.efi",
                )]
            } else {
                Vec::new()
            }
        } else {
            detect_efi_boot_entries(&self.target_root.join("boot"), true)
        };
        self.report.detected_os_entries = detected_entries.clone();

        let ucode_image = if hw_packages.iter().any(|p| p == "intel-ucode")
            && (self.dry_run || self.target_root.join("boot/intel-ucode.img").is_file())
        {
            Some("intel-ucode.img")
        } else if hw_packages.iter().any(|p| p == "amd-ucode")
            && (self.dry_run || self.target_root.join("boot/amd-ucode.img").is_file())
        {
            Some("amd-ucode.img")
        } else {
            None
        };

        let limine_conf = generate_limine_conf(
            &root_uuid,
            luks_uuid.as_deref(),
            ucode_image,
            &detected_entries,
            &[],
            None,
            4,
            self.effective_firmware,
        );
        self.report.limine_conf = limine_conf.clone();

        let boot_ready = if self.effective_firmware == Firmware::Bios {
            let target_share = self.target_root.join("usr/share/limine");
            let stage_src = if self.dry_run {
                target_share.join("limine-bios.sys")
            } else {
                find_limine_bios_stage_file(&self.limine_share_dir)
                    .or_else(|| find_limine_bios_stage_file(&target_share))
                    .ok_or_else(|| {
                        format!(
                            "Offline media is missing the Limine BIOS stage file (expected limine-bios.sys in {} or {}).",
                            self.limine_share_dir.display(),
                            target_share.display()
                        )
                    })?
            };
            let limine_dir = self.target_root.join("boot/limine");
            let limine_dir_s = limine_dir.to_string_lossy().to_string();
            let stage_name = stage_src
                .file_name()
                .unwrap_or_default()
                .to_string_lossy()
                .to_string();
            let stage_src_s = stage_src.to_string_lossy().to_string();
            let stage_dst_s = limine_dir.join(&stage_name).to_string_lossy().to_string();
            self.run_cmd(&["mkdir", "-p", &limine_dir_s], None, true)?;
            self.run_cmd(&["cp", &stage_src_s, &stage_dst_s], None, true)?;
            if !self.dry_run {
                fs::create_dir_all(&limine_dir).map_err(|e| format!("mkdir boot/limine: {e}"))?;
                fs::write(limine_dir.join("limine.conf"), &limine_conf)
                    .map_err(|e| format!("write limine.conf: {e}"))?;
            }
            if let Some(ref bios_boot) = self.plan.bios_boot_partition {
                let num_s = bios_boot.number.to_string();
                self.run_cmd(&["limine", "bios-install", &disk, &num_s], None, true)?;
            } else {
                self.run_cmd(&["limine", "bios-install", &disk], None, true)?;
            }
            true
        } else {
            self.install_uefi(&disk, esp.number, &limine_conf)?
        };
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(500));
        }
        let s7_msg = if self.report.boot_warning.is_empty() {
            format!("Limine installed ({} other OS entries detected)", detected_entries.len())
        } else {
            self.report.boot_warning.clone()
        };
        self.emit(
            7,
            if boot_ready { StepStatus::Done } else { StepStatus::Error },
            s7_msg,
        );

        // Stage 8: Clean unmount & sync.
        self.emit(8, StepStatus::Running, "Syncing disks and unmounting target");
        self.run_cmd(&["sync"], None, true)?;
        if self.run_cmd(&["umount", "-R", &target_s], None, true).is_err() {
            let _ = self.run_cmd(&["umount", "-Rl", &target_s], None, false);
        }
        self.target_mounted = false;
        if self.plan.luks_enabled {
            self.run_cmd(&["cryptsetup", "close", "cryptroot"], None, true)?;
            self.luks_opened = false;
        }
        self.report.ok = boot_ready;
        if self.dry_run {
            std::thread::sleep(std::time::Duration::from_millis(250));
        }
        let s8_msg = if self.report.boot_warning.is_empty() {
            "Kanso OS installation complete".to_string()
        } else {
            self.report.boot_warning.clone()
        };
        self.emit(
            8,
            if boot_ready { StepStatus::Done } else { StepStatus::Error },
            s8_msg,
        );
        self.log("All stages completed.");
        Ok(())
    }

    fn write_identity_files(
        &self,
        fstab_text: &str,
        kb: &crate::config::KeyboardLayout,
    ) -> Result<(), String> {
        let etc = self.target_root.join("etc");
        fs::write(etc.join("fstab"), fstab_text).map_err(|e| format!("write fstab: {e}"))?;
        fs::write(etc.join("hostname"), format!("{}\n", self.config.hostname))
            .map_err(|e| format!("write hostname: {e}"))?;
        fs::write(
            etc.join("hosts"),
            format!(
                "127.0.0.1 localhost\n::1       localhost\n127.0.1.1 {}.localdomain {}\n",
                self.config.hostname, self.config.hostname
            ),
        )
        .map_err(|e| format!("write hosts: {e}"))?;
        let mut vconsole = format!("KEYMAP={}\nXKBLAYOUT={}\n", kb.vconsole_keymap, kb.xkb_layout);
        if !kb.xkb_variant.is_empty() {
            vconsole.push_str(&format!("XKBVARIANT={}\n", kb.xkb_variant));
        }
        fs::write(etc.join("vconsole.conf"), vconsole)
            .map_err(|e| format!("write vconsole.conf: {e}"))?;
        fs::write(etc.join("locale.conf"), format!("LANG={}\n", self.config.locale))
            .map_err(|e| format!("write locale.conf: {e}"))?;

        let locale_gen = etc.join("locale.gen");
        if locale_gen.is_file() {
            let lg_text = fs::read_to_string(&locale_gen).unwrap_or_default();
            let target_line = format!("{} UTF-8", self.config.locale);
            let commented = format!("#{target_line}");
            let updated = if lg_text.contains(&commented) {
                lg_text.replacen(&commented, &target_line, 1)
            } else if !lg_text.contains(&target_line) {
                format!("{}\n{target_line}\n", lg_text.trim_end())
            } else {
                lg_text
            };
            let _ = fs::write(&locale_gen, updated);
        }

        let sudoers = etc.join("sudoers.d/10-kanso-wheel");
        if let Some(p) = sudoers.parent() {
            fs::create_dir_all(p).map_err(|e| format!("mkdir sudoers.d: {e}"))?;
        }
        fs::write(&sudoers, "%wheel ALL=(ALL:ALL) ALL\n")
            .map_err(|e| format!("write sudoers: {e}"))?;
        fs::set_permissions(&sudoers, fs::Permissions::from_mode(0o440))
            .map_err(|e| format!("chmod sudoers: {e}"))?;
        Ok(())
    }

    /// Seed default theme dynamically from `target_root/usr/share/kanso/settings/defaults.json`
    /// so this installer works identically for both `sea_glass` (0.1.2) and `y2k_air` (#49).
    fn seed_default_user_theme(&self, kb: &crate::config::KeyboardLayout) -> Result<(), String> {
        let user_home = self.target_root.join("home").join(&self.config.username);
        let user_state = user_home.join(".local/state/kanso");
        fs::create_dir_all(&user_state).map_err(|e| format!("mkdir user state: {e}"))?;

        let defaults_path = self.target_root.join("usr/share/kanso/settings/defaults.json");
        let mut prefs_data: serde_json::Value = if defaults_path.is_file() {
            fs::read_to_string(&defaults_path)
                .ok()
                .and_then(|s| serde_json::from_str(&s).ok())
                .unwrap_or_else(|| serde_json::json!({"hyprland": {}, "appearance": {}, "shell": {}}))
        } else {
            serde_json::json!({"hyprland": {}, "appearance": {}, "shell": {}})
        };

        let themes_root = self.target_root.join("usr/share/kanso/themes");
        let theme_id = prefs_data
            .get("appearance")
            .and_then(|a| a.get("theme"))
            .and_then(|t| t.as_str())
            .filter(|id| themes_root.join(id).is_dir())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| {
                if themes_root.join("y2k_air").is_dir() {
                    "y2k_air".to_string()
                } else {
                    "sea_glass".to_string()
                }
            });
        let mode = prefs_data
            .get("appearance")
            .and_then(|a| a.get("mode"))
            .and_then(|m| m.as_str())
            .filter(|m| *m == "dark" || *m == "light")
            .unwrap_or("dark")
            .to_string();

        let theme_src = themes_root.join(&theme_id);
        let _ = fs::write(user_state.join(".managed-by-kanso"), "This directory is managed by kanso.\n");
        let _ = fs::write(user_state.join("active-theme"), format!("{theme_id}\n"));
        let _ = fs::write(user_state.join("appearance-mode"), format!("{mode}\n"));
        let _ = fs::write(user_state.join("onboarding-pending"), "pending\n");

        let wp_candidates = [
            theme_src.join(if mode == "light" { "wp-light.png" } else { "wp-dark.png" }),
            theme_src.join("wp.png"),
            self.target_root.join("usr/share/kanso/wallpapers/y2k-orbital-dark.png"),
            self.target_root.join("usr/share/kanso/wallpapers/sea-glass-platform-dark.png"),
        ];
        for wp_src in &wp_candidates {
            if wp_src.is_file() {
                let _ = fs::copy(wp_src, user_state.join("current-wallpaper"));
                if let Ok(rel) = wp_src.strip_prefix(&self.target_root) {
                    let _ = fs::write(
                        user_state.join("wallpaper-source"),
                        format!("/{}\n", rel.to_string_lossy()),
                    );
                }
                break;
            }
        }
        for (src_name, dst_name) in [
            ("hyprland.lua", "hyprland-theme.lua"),
            ("kittycolors.conf", "kitty-theme.conf"),
        ] {
            let src = theme_src.join(src_name);
            if src.is_file() {
                let _ = fs::copy(src, user_state.join(dst_name));
            }
        }
        let gtk_json = user_state.join("gtk-apps-theme.json");
        let palette_file = theme_src.join(if mode == "light" {
            "palette-light.toml"
        } else {
            "palette.toml"
        });
        let palette_fallback = theme_src.join("palette.toml");
        let chosen_palette = if palette_file.is_file() {
            palette_file
        } else {
            palette_fallback
        };
        if let Ok(toml_raw) = fs::read_to_string(chosen_palette)
            && let Ok(toml_val) = toml_raw.parse::<toml::Value>()
            && let Some(tbl) = toml_val
                .get("styling")
                .and_then(|s| s.get("palette"))
                .and_then(|p| p.as_table())
        {
            let mut obj = serde_json::Map::new();
            for (k, v) in tbl {
                if let Some(s) = v.as_str() {
                    obj.insert(k.clone(), serde_json::Value::String(s.to_string()));
                }
            }
            obj.insert("surface_opacity".to_string(), serde_json::json!(0.7));
            obj.insert("theme".to_string(), serde_json::Value::String(theme_id.clone()));
            obj.insert("material".to_string(), serde_json::Value::String(theme_id.clone()));
            obj.insert("mode".to_string(), serde_json::Value::String(mode.clone()));
            if let Ok(serialized) = serde_json::to_string(&obj) {
                let _ = fs::write(gtk_json, format!("{serialized}\n"));
            }
        }
        for empty_lua in ["hyprland-settings.lua", "hyprland-motion.lua"] {
            let _ = OpenOptions::new()
                .create(true)
                .append(true)
                .open(user_state.join(empty_lua));
        }

        let user_prefs = user_home.join(".config/kanso/preferences.json");
        if let Some(p) = user_prefs.parent() {
            fs::create_dir_all(p).map_err(|e| format!("mkdir .config/kanso: {e}"))?;
        }
        if let Some(root_obj) = prefs_data.as_object_mut() {
            let hypr = root_obj
                .entry("hyprland")
                .or_insert_with(|| serde_json::json!({}));
            if let Some(h) = hypr.as_object_mut() {
                h.insert(
                    "input:kb_layout".to_string(),
                    serde_json::Value::String(kb.xkb_layout.to_string()),
                );
            }
            let app = root_obj
                .entry("appearance")
                .or_insert_with(|| serde_json::json!({}));
            if let Some(a) = app.as_object_mut() {
                a.insert("theme".to_string(), serde_json::Value::String(theme_id));
                a.insert("mode".to_string(), serde_json::Value::String(mode));
            }
            let shell = root_obj
                .entry("shell")
                .or_insert_with(|| serde_json::json!({}));
            if let Some(s) = shell.as_object_mut() {
                s.entry("style")
                    .or_insert_with(|| serde_json::Value::String("sea_glass".to_string()));
            }
        }
        if let Ok(pretty) = serde_json::to_string_pretty(&prefs_data) {
            let _ = fs::write(&user_prefs, format!("{pretty}\n"));
            let _ = fs::set_permissions(&user_prefs, fs::Permissions::from_mode(0o644));
        }

        let settings_lua = user_home.join(".config/hypr/kanso-settings.lua");
        if settings_lua.is_file()
            && let Ok(lua_text) = fs::read_to_string(&settings_lua)
        {
            let needle = "[\"input.kb_layout\"] = \"";
            if let Some(start) = lua_text.find(needle) {
                let rest_start = start + needle.len();
                if let Some(rel_end) = lua_text[rest_start..].find('"') {
                    let mut updated = String::with_capacity(lua_text.len() + 8);
                    updated.push_str(&lua_text[..rest_start]);
                    updated.push_str(kb.xkb_layout);
                    updated.push_str(&lua_text[rest_start + rel_end..]);
                    let _ = fs::write(&settings_lua, updated);
                }
            }
        }
        Ok(())
    }
}

fn which(bin: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let candidate = dir.join(bin);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

fn available_bytes(path: &Path) -> Result<u64, String> {
    let out = Command::new("df")
        .args(["--output=avail", "-B1", "--"])
        .arg(path)
        .output()
        .map_err(|e| format!("df failed: {e}"))?;
    if !out.status.success() {
        return Err("df returned non-zero".to_string());
    }
    let text = String::from_utf8_lossy(&out.stdout);
    text.lines()
        .last()
        .and_then(|s| s.trim().parse::<u64>().ok())
        .ok_or_else(|| "could not parse df output".to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::disks::{disk_fingerprint, dry_run_fixture_disks};
    use std::cell::RefCell;
    use std::rc::Rc;

    type RecordedCall = (Vec<String>, Option<String>);

    struct RecordingRunner {
        calls: Rc<RefCell<Vec<RecordedCall>>>,
        fail_on: Option<String>,
        sgdisk_guids: BTreeMap<String, String>,
    }

    impl CommandRunner for RecordingRunner {
        fn run(&mut self, argv: &[String], input_text: Option<&str>) -> Result<CommandOutput, String> {
            self.calls
                .borrow_mut()
                .push((argv.to_vec(), input_text.map(ToOwned::to_owned)));
            if let Some(ref fail) = self.fail_on
                && argv.iter().any(|a| a.contains(fail))
            {
                return Ok(CommandOutput {
                    status_code: 1,
                    stdout: String::new(),
                    stderr: format!("simulated failure on {fail}"),
                });
            }
            if argv.first().map(String::as_str) == Some("sgdisk")
                && let Some(arg) = argv.iter().find(|a| a.starts_with("-u"))
                && let Some((k, g)) = arg.split_once(':')
            {
                let num = k.trim_start_matches("-u").to_string();
                self.sgdisk_guids.insert(num, g.to_string());
            }
            if argv.first().map(String::as_str) == Some("sgdisk")
                && argv.get(1).map(String::as_str) == Some("-i")
                && let Some(num) = argv.get(2)
                && let Some(g) = self.sgdisk_guids.get(num)
            {
                return Ok(CommandOutput::ok(format!("Partition unique GUID: {g}\n")));
            }
            if argv.first().map(String::as_str) == Some("blockdev") {
                return Ok(CommandOutput::ok("512\n"));
            }
            if argv.first().map(String::as_str) == Some("blkid") {
                return Ok(CommandOutput::ok("1234-5678\n"));
            }
            Ok(CommandOutput::ok(""))
        }
    }

    fn valid_config_and_plan(mode: DiskMode, luks: bool, fw: Firmware) -> (InstallConfig, PartitionPlan) {
        let mut disk = dry_run_fixture_disks().remove(0);
        if fw == Firmware::Bios {
            disk = dry_run_fixture_disks().remove(1);
            disk.mbr_boot_code_present = Some(false);
        }
        let region = if mode == DiskMode::FreeSpace {
            disk.largest_free_region()
        } else {
            None
        };
        let plan = build_partition_plan(&disk, mode, luks, region, None, fw).expect("plan");
        let cfg = InstallConfig {
            keyboard_code: "us".to_string(),
            timezone: "UTC".to_string(),
            locale: "en_US.UTF-8".to_string(),
            full_name: "Alex".to_string(),
            username: "alex".to_string(),
            password: "my 'secret' $pass!".to_string(),
            hostname: "alex-kanso".to_string(),
            target_disk: disk.path.clone(),
            disk_mode: mode,
            free_space_start_mib: region.map(|r| r.start_mib),
            free_space_end_mib: region.map(|r| r.end_mib),
            reuse_esp_path: None,
            target_disk_fingerprint: disk_fingerprint(&disk),
            firmware: Some(fw),
            luks_enabled: luks,
            luks_passphrase: if luks { "correct horse battery staple".to_string() } else { String::new() },
            install_qemu_guest_agent: false,
            ssh_authorized_keys: Vec::new(),
            post_install_action: crate::config::PostInstallAction::Reboot,
        };
        (cfg, plan)
    }

    #[test]
    fn dry_run_uefi_and_bios_complete_all_8_stages() {
        for fw in [Firmware::Uefi, Firmware::Bios] {
            let (cfg, plan) = valid_config_and_plan(DiskMode::FullDisk, true, fw);
            let mut engine = InstallEngine::new(&cfg, &plan, true);
            let report = engine.run().expect("dry-run should succeed");
            assert!(report.ok);
            assert_eq!(report.steps_completed.len(), 8);
            assert_eq!(report.firmware, fw.as_str());
            if fw == Firmware::Bios {
                assert!(report.commands.iter().any(|c| c[0] == "limine" && c[1] == "bios-install"));
                assert!(!report.commands.iter().any(|c| c[0] == "efibootmgr"));
            } else {
                assert!(report.commands.iter().any(|c| c[0] == "efibootmgr"));
            }
        }
    }

    #[test]
    fn passwords_and_passphrases_go_via_stdin_never_argv() {
        let base = std::env::temp_dir().join(format!("kanso-stdin-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(base.join("payload")).expect("payload");
        fs::write(base.join("payload/kanso-root.sfs"), b"fake").expect("sfs");
        let calls = Rc::new(RefCell::new(Vec::new()));
        let runner = RecordingRunner {
            calls: Rc::clone(&calls),
            fail_on: None,
            sgdisk_guids: BTreeMap::new(),
        };
        let (cfg, plan) = valid_config_and_plan(DiskMode::FullDisk, true, Firmware::Uefi);
        let mut engine = InstallEngine::new(&cfg, &plan, false)
            .with_paths(
                base.join("payload"),
                base.join("target"),
                base.join("no-limine-share"),
            )
            .with_presets(Some(Vec::new()), Some(Vec::new()), true)
            .with_runner(runner);
        fs::create_dir_all(base.join("target/etc")).expect("etc");
        let _ = engine.run();

        let recorded = calls.borrow();
        for (argv, _stdin) in recorded.iter() {
            assert!(!argv.iter().any(|a| a.contains(&cfg.password)));
            assert!(!argv.iter().any(|a| a.contains(&cfg.luks_passphrase)));
        }
        assert!(recorded.iter().any(|(argv, stdin)| {
            argv.first().map(String::as_str) == Some("cryptsetup")
                && stdin.as_deref() == Some(cfg.luks_passphrase.as_str())
        }));
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn rollback_deletes_only_guid_verified_free_space_partitions() {
        let base = std::env::temp_dir().join(format!("kanso-rb-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(base.join("payload")).expect("payload");
        fs::write(base.join("payload/kanso-root.sfs"), b"fake").expect("sfs");
        let calls = Rc::new(RefCell::new(Vec::new()));
        let runner = RecordingRunner {
            calls: Rc::clone(&calls),
            fail_on: Some("mkfs.btrfs".to_string()),
            sgdisk_guids: BTreeMap::new(),
        };
        let (cfg, plan) = valid_config_and_plan(DiskMode::FreeSpace, false, Firmware::Uefi);
        let mut engine = InstallEngine::new(&cfg, &plan, false)
            .with_paths(
                base.join("payload"),
                base.join("target"),
                base.join("no-limine-share"),
            )
            .with_presets(Some(Vec::new()), Some(Vec::new()), true)
            .with_runner(runner);
        let err = engine.run().expect_err("should fail on mkfs.btrfs");
        assert!(err.contains("mkfs.btrfs"));
        assert!(!err.contains("Cleanup incomplete"));

        let recorded = calls.borrow();
        assert!(recorded.iter().any(|(a, _)| a.first().map(String::as_str) == Some("sgdisk") && a.get(1).map(String::as_str) == Some("-i")));
        assert!(recorded.iter().any(|(a, _)| a.first().map(String::as_str) == Some("sgdisk") && a.get(1).map(String::as_str) == Some("-d")));
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn hardware_package_partitioning_strict_core_optional_skip() {
        let req = vec!["mesa".to_string(), "intel-ucode".to_string(), "sof-firmware".to_string()];
        let installed = BTreeSet::from(["mesa".to_string()]);
        let avail = BTreeSet::from(["intel-ucode".to_string()]);
        let (inst, skipped) = partition_hardware_packages(&req, &avail, &installed).expect("ok");
        assert_eq!(inst, vec!["intel-ucode"]);
        assert_eq!(skipped, vec!["sof-firmware"]);

        let missing_core = BTreeSet::new();
        // Empty available set means mirror list unavailable -> keep all needed
        let (inst2, _) = partition_hardware_packages(&req, &missing_core, &installed).expect("ok");
        assert_eq!(inst2.len(), 2);

        let avail_no_ucode = BTreeSet::from(["sof-firmware".to_string()]);
        assert!(partition_hardware_packages(&req, &avail_no_ucode, &installed).is_err());
    }

    #[test]
    fn refuses_plan_and_config_mismatch() {
        let (mut cfg, plan) = valid_config_and_plan(DiskMode::FullDisk, false, Firmware::Uefi);
        cfg.target_disk = "/dev/sda".to_string();
        let mut engine = InstallEngine::new(&cfg, &plan, true);
        assert!(engine.run().is_err());
    }

    #[test]
    fn wipefs_never_touches_preserved_or_reused_partitions() {
        let base = std::env::temp_dir().join(format!("kanso-wipefs-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(base.join("payload")).expect("payload");
        fs::write(base.join("payload/kanso-root.sfs"), b"fake").expect("sfs");

        // 1. Full Disk mode wipes existing partitions and whole disk before sgdisk --zap-all.
        let full_calls = Rc::new(RefCell::new(Vec::new()));
        let (cfg_full, plan_full) = valid_config_and_plan(DiskMode::FullDisk, false, Firmware::Uefi);
        let mut eng_full = InstallEngine::new(&cfg_full, &plan_full, false)
            .with_paths(base.join("payload"), base.join("target"), base.join("no-limine"))
            .with_presets(Some(Vec::new()), Some(Vec::new()), true)
            .with_runner(RecordingRunner {
                calls: Rc::clone(&full_calls),
                fail_on: Some("unsquashfs".to_string()),
                sgdisk_guids: BTreeMap::new(),
            });
        let _ = eng_full.run();
        let fc = full_calls.borrow();
        let zap_pos = fc
            .iter()
            .position(|(a, _)| a.first().map(String::as_str) == Some("sgdisk") && a.get(1).map(String::as_str) == Some("--zap-all"))
            .expect("sgdisk --zap-all must run");
        let wipe_disk_pos = fc
            .iter()
            .position(|(a, _)| a.first().map(String::as_str) == Some("wipefs") && a.last().map(String::as_str) == Some("/dev/nvme0n1"))
            .expect("wipefs must run on whole disk");
        assert!(wipe_disk_pos < zap_pos, "wipefs must run before sgdisk --zap-all");
        assert!(fc.iter().any(|(a, _)| a.first().map(String::as_str) == Some("wipefs") && a.last().map(String::as_str) == Some("/dev/nvme0n1p2")));
        let settle_after_zap = fc
            .iter()
            .skip(zap_pos + 1)
            .position(|(a, _)| a.first().map(String::as_str) == Some("udevadm") && a.get(1).map(String::as_str) == Some("settle"))
            .expect("udevadm settle must run after sgdisk --zap-all");
        let first_new_part = fc
            .iter()
            .skip(zap_pos + 1)
            .position(|(a, _)| a.first().map(String::as_str) == Some("sgdisk"))
            .expect("new GPT partition creation must run");
        assert!(
            settle_after_zap < first_new_part,
            "udevadm settle must complete before creating new partitions"
        );

        // 2. Free Space mode with a 1024 MiB reused ESP must NEVER wipefs Windows or the reused ESP.
        let mut disk = dry_run_fixture_disks().remove(0);
        disk.partitions[0].end_mib = 1025;
        disk.partitions[0].size_mib = 1024;
        let region = disk.largest_free_region();
        let plan_fs = build_partition_plan(&disk, DiskMode::FreeSpace, false, region, None, Firmware::Uefi)
            .expect("plan_fs");
        assert!(!plan_fs.esp_partition.format_partition);
        let mut cfg_fs = cfg_full.clone();
        cfg_fs.disk_mode = DiskMode::FreeSpace;
        cfg_fs.free_space_start_mib = region.map(|r| r.start_mib);
        cfg_fs.free_space_end_mib = region.map(|r| r.end_mib);
        cfg_fs.target_disk_fingerprint = disk_fingerprint(&disk);
        let fs_calls = Rc::new(RefCell::new(Vec::new()));
        let mut eng_fs = InstallEngine::new(&cfg_fs, &plan_fs, false)
            .with_paths(base.join("payload"), base.join("target"), base.join("no-limine"))
            .with_presets(Some(Vec::new()), Some(Vec::new()), true)
            .with_runner(RecordingRunner {
                calls: Rc::clone(&fs_calls),
                fail_on: Some("unsquashfs".to_string()),
                sgdisk_guids: BTreeMap::new(),
            });
        let _ = eng_fs.run();
        let fsc = fs_calls.borrow();
        let wiped: Vec<String> = fsc
            .iter()
            .filter(|(a, _)| a.first().map(String::as_str) == Some("wipefs"))
            .filter_map(|(a, _)| a.last().cloned())
            .collect();
        assert_eq!(wiped, vec![plan_fs.root_partition.path.clone()]);
        assert!(!wiped.contains(&"/dev/nvme0n1".to_string()));
        assert!(!wiped.contains(&"/dev/nvme0n1p1".to_string()));
        assert!(!wiped.contains(&"/dev/nvme0n1p2".to_string()));
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn smooth_progress_is_monotonic() {
        let a = smooth_stage_fraction(4, StepStatus::Running, 0.5);
        let b = smooth_stage_fraction(4, StepStatus::Running, 10.0);
        let c = smooth_stage_fraction(4, StepStatus::Done, 20.0);
        assert!(a < b && b < c);
        assert!((c - 0.68).abs() < 1e-6);
    }
}
