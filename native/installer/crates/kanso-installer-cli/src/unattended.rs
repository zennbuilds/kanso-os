//! Unattended NoCloud `cidata` installation runner.

use std::io::{self, Write};
use std::path::Path;

use kanso_installer_core::cidata::load_cidata_file;
use kanso_installer_core::config::{DiskMode, PostInstallAction};
use kanso_installer_core::disks::{DiskInfo, FreeRegion, build_partition_plan, discover_disks};
use kanso_installer_core::engine::InstallEngine;
use kanso_installer_core::firmware::{detect_firmware, resolve_firmware};
use kanso_installer_core::{EXIT_OK, EXIT_POWEROFF};

pub fn run_unattended(cidata_path: &Path, dry_run: bool) -> Result<i32, String> {
    let mut config = load_cidata_file(cidata_path)?;
    let detected = detect_firmware();
    let resolved = resolve_firmware(config.firmware, detected, !dry_run)?;
    config.firmware = Some(resolved);

    let disk = if dry_run {
        DiskInfo {
            path: config.target_disk.clone(),
            model: "Dry-Run Virtual Disk".to_string(),
            size_bytes: 40u64 * 1024 * 1024 * 1024,
            transport: "virtio".to_string(),
            removable: false,
            partitions: Vec::new(),
            free_regions: Vec::new(),
            is_boot_media: false,
            serial: String::new(),
            partition_table: "gpt".to_string(),
            mbr_boot_code_present: Some(false),
            active_holders: Vec::new(),
        }
    } else {
        let disks = discover_disks()?;
        disks
            .iter()
            .find(|d| d.path == config.target_disk)
            .cloned()
            .ok_or_else(|| {
                let paths: Vec<&str> = disks.iter().map(|d| d.path.as_str()).collect();
                let hint = if disks.is_empty() {
                    " (no disk met the minimum size for installation)"
                } else {
                    ""
                };
                format!(
                    "cidata target_disk {} not found among [{}]{hint}",
                    config.target_disk,
                    paths.join(", ")
                )
            })?
    };

    let region = match (
        config.disk_mode,
        config.free_space_start_mib,
        config.free_space_end_mib,
    ) {
        (DiskMode::FreeSpace, Some(start), Some(end)) => Some(FreeRegion {
            start_mib: start,
            end_mib: end,
        }),
        _ => None,
    };
    let plan = build_partition_plan(
        &disk,
        config.disk_mode,
        config.luks_enabled,
        region,
        config.reuse_esp_path.as_deref(),
        resolved,
    )?;

    let mut engine = InstallEngine::new(&config, &plan, dry_run).with_progress(|prog| {
        let status_label = match prog.status {
            kanso_installer_core::engine::StepStatus::Running => "running",
            kanso_installer_core::engine::StepStatus::Done => "done",
            kanso_installer_core::engine::StepStatus::Error => "error",
        };
        println!(
            "[{}/{}] ({status_label}) {}: {}",
            prog.index, prog.total, prog.name, prog.detail
        );
        let _ = io::stdout().flush();
    });

    let report = engine.run()?;
    if !report.ok {
        eprintln!("{}", report.boot_warning);
        return Ok(1);
    }
    Ok(if config.post_install_action == PostInstallAction::Poweroff {
        EXIT_POWEROFF
    } else {
        EXIT_OK
    })
}
