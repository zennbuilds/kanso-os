//! Newline-delimited JSON-RPC backend server for `kanso-installer-gui`.

use std::io::{self, BufRead, Write};
use std::path::Path;
use std::process::Command;

use kanso_installer_core::disks::{
    build_partition_plan, discover_disks, dry_run_fixture_disks, unmount_disk_partitions,
};
use kanso_installer_core::engine::InstallEngine;
use kanso_installer_core::errors::{friendly_install_error, write_install_error_log};
use kanso_installer_core::hardware::PreflightSummary;
use kanso_installer_core::rpc::{RpcMessage, RpcRequest};

fn send(msg: &RpcMessage) -> Result<(), String> {
    let line = serde_json::to_string(msg).map_err(|e| format!("JSON encode error: {e}"))?;
    let stdout = io::stdout();
    let mut out = stdout.lock();
    out.write_all(line.as_bytes())
        .and_then(|()| out.write_all(b"\n"))
        .and_then(|()| out.flush())
        .map_err(|e| format!("IPC write error: {e}"))
}

pub fn run_rpc_server(dry_run: bool, state_file: &Path) -> Result<(), String> {
    let stdin = io::stdin();
    let state_dir = state_file.parent().unwrap_or_else(|| Path::new("/run/kanso-installer"));

    for line_res in stdin.lock().lines() {
        let line = line_res.map_err(|e| format!("IPC read error: {e}"))?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let req: RpcRequest = match serde_json::from_str(trimmed) {
            Ok(r) => r,
            Err(e) => {
                let raw = format!("Malformed RPC request: {e}");
                send(&RpcMessage::Error {
                    error: friendly_install_error(&raw),
                    raw,
                })?;
                continue;
            }
        };

        match req {
            RpcRequest::Preflight => {
                let summary = PreflightSummary::probe_default(dry_run);
                send(&RpcMessage::Preflight { summary })?;
            }
            RpcRequest::DiscoverDisks => {
                let res = if dry_run {
                    Ok(dry_run_fixture_disks())
                } else {
                    discover_disks()
                };
                match res {
                    Ok(disks) => send(&RpcMessage::Disks { disks })?,
                    Err(raw) => send(&RpcMessage::Error {
                        error: friendly_install_error(&raw),
                        raw,
                    })?,
                }
            }
            RpcRequest::BuildPlan {
                disk,
                mode,
                luks_enabled,
                free_region,
                reuse_esp_path,
                firmware,
            } => {
                match build_partition_plan(
                    &disk,
                    mode,
                    luks_enabled,
                    free_region,
                    reuse_esp_path.as_deref(),
                    firmware,
                ) {
                    Ok(plan) => send(&RpcMessage::Plan {
                        plan: Box::new(plan),
                    })?,
                    Err(raw) => send(&RpcMessage::Error {
                        error: friendly_install_error(&raw),
                        raw,
                    })?,
                }
            }
            RpcRequest::UnmountDisk { disk } => {
                if dry_run {
                    let mut fixtures = dry_run_fixture_disks();
                    if let Some(target) = fixtures.iter_mut().find(|d| d.path == disk.path) {
                        for part in &mut target.partitions {
                            part.mountpoint.clear();
                        }
                    }
                    send(&RpcMessage::Disks { disks: fixtures })?;
                } else {
                    match unmount_disk_partitions(&disk).and_then(|()| discover_disks()) {
                        Ok(disks) => send(&RpcMessage::Disks { disks })?,
                        Err(raw) => send(&RpcMessage::Error {
                            error: friendly_install_error(&raw),
                            raw,
                        })?,
                    }
                }
            }
            RpcRequest::StartInstall { config, plan } => {
                let mut progress_err: Option<String> = None;
                let (result, commands) = {
                    let mut engine = InstallEngine::new(&config, &plan, dry_run)
                        .with_progress(|progress| {
                            if progress_err.is_none()
                                && let Err(e) = send(&RpcMessage::Progress { progress })
                            {
                                progress_err = Some(e);
                            }
                        })
                        .with_log(|line| {
                            let _ = send(&RpcMessage::Log {
                                line: line.to_string(),
                            });
                        });
                    let res = engine.run();
                    let cmds = engine.report.commands.clone();
                    (res, cmds)
                };
                if let Some(err) = progress_err {
                    return Err(err);
                }
                match result {
                    Ok(report) => send(&RpcMessage::Finished { report })?,
                    Err(raw) => {
                        let log_path = state_dir.join("install-error.log");
                        if write_install_error_log(&raw, &commands, &log_path).is_ok() {
                            send(&RpcMessage::ErrorLogSaved {
                                path: log_path.display().to_string(),
                            })?;
                        }
                        send(&RpcMessage::Error {
                            error: friendly_install_error(&raw),
                            raw,
                        })?;
                    }
                }
            }
            RpcRequest::WriteErrorLog {
                error_message,
                commands,
            } => {
                let log_path = state_dir.join("install-error.log");
                match write_install_error_log(&error_message, &commands, &log_path) {
                    Ok(()) => send(&RpcMessage::ErrorLogSaved {
                        path: log_path.display().to_string(),
                    })?,
                    Err(e) => {
                        let raw = format!("Could not save error log: {e}");
                        send(&RpcMessage::Error {
                            error: friendly_install_error(&raw),
                            raw,
                        })?;
                    }
                }
            }
            RpcRequest::Reboot => {
                if !dry_run {
                    let _ = Command::new("systemctl").args(["reboot", "--no-wall"]).spawn();
                }
                send(&RpcMessage::Ack)?;
            }
            RpcRequest::Poweroff => {
                if !dry_run {
                    let _ = Command::new("systemctl")
                        .args(["poweroff", "--no-wall"])
                        .spawn();
                }
                send(&RpcMessage::Ack)?;
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use kanso_installer_core::config::InstallConfig;

    #[test]
    fn rpc_protocol_round_trips_preflight_and_disks() {
        let req = RpcRequest::Preflight;
        let json = serde_json::to_string(&req).expect("serialize");
        let parsed: RpcRequest = serde_json::from_str(&json).expect("deserialize");
        assert!(matches!(parsed, RpcRequest::Preflight));

        let msg = RpcMessage::Disks {
            disks: dry_run_fixture_disks(),
        };
        let encoded = serde_json::to_string(&msg).expect("encode");
        assert!(encoded.contains("Samsung SSD 990 PRO"));

        let cfg = InstallConfig::default();
        let disk = dry_run_fixture_disks().remove(0);
        let plan = build_partition_plan(
            &disk,
            kanso_installer_core::config::DiskMode::FullDisk,
            false,
            None,
            None,
            kanso_installer_core::firmware::Firmware::Uefi,
        )
        .expect("plan");
        let req_install = RpcRequest::StartInstall {
            config: Box::new(cfg),
            plan: Box::new(plan),
        };
        let j = serde_json::to_string(&req_install).expect("enc");
        assert!(j.contains("start_install"));
    }
}
