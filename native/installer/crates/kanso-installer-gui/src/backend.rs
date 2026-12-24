//! Non-blocking backend bridge for `kanso-installer-gui`.
//!
//! In `--dry-run` mode, runs `kanso-installer-core` directly on a background
//! thread with realistic simulated drives (zero sudo/pkexec needed). In live
//! mode, spawns `sudo -n /usr/local/bin/kanso-installer --rpc` (falling back
//! to `pkexec`) so the GTK4 UI stays unprivileged and never blocks the main loop.

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::mpsc::{self, Sender};
use std::thread;

use kanso_installer_core::config::InstallConfig;
use kanso_installer_core::disks::{DiskInfo, PartitionPlan, discover_disks, dry_run_fixture_disks};
use kanso_installer_core::engine::InstallEngine;
use kanso_installer_core::errors::friendly_install_error;
use kanso_installer_core::hardware::PreflightSummary;
use kanso_installer_core::rpc::{RpcMessage, RpcRequest};

#[derive(Clone)]
pub struct BackendHandle {
    dry_run: bool,
    backend_bin: PathBuf,
    req_tx: Sender<RpcRequest>,
    msg_tx: async_channel::Sender<RpcMessage>,
}

impl BackendHandle {
    pub fn spawn(dry_run: bool, backend_bin: PathBuf) -> (Self, async_channel::Receiver<RpcMessage>) {
        let (msg_tx, msg_rx) = async_channel::unbounded::<RpcMessage>();
        let (req_tx, req_rx) = mpsc::channel::<RpcRequest>();
        let bin_clone = backend_bin.clone();
        let tx_bg = msg_tx.clone();

        thread::spawn(move || {
            if dry_run {
                run_in_process_dry_run(req_rx, tx_bg);
            } else {
                run_privileged_rpc(bin_clone, req_rx, tx_bg);
            }
        });

        (
            Self {
                dry_run,
                backend_bin,
                req_tx,
                msg_tx,
            },
            msg_rx,
        )
    }

    pub fn is_dry_run(&self) -> bool {
        self.dry_run
    }

    #[allow(dead_code)]
    pub fn backend_bin(&self) -> &PathBuf {
        &self.backend_bin
    }

    pub fn send(&self, req: RpcRequest) {
        if self.req_tx.send(req).is_err() {
            let raw = "The privileged installer backend is not running. Retry authorization to continue."
                .to_string();
            let _ = self.msg_tx.send_blocking(RpcMessage::Error {
                error: friendly_install_error(&raw),
                raw,
            });
        }
    }

    pub fn unmount_disk(&self, disk: DiskInfo) {
        self.send(RpcRequest::UnmountDisk { disk });
    }

    pub fn request_preflight(&self) {
        self.send(RpcRequest::Preflight);
    }

    pub fn request_disks(&self) {
        self.send(RpcRequest::DiscoverDisks);
    }

    pub fn start_install(&self, config: InstallConfig, plan: PartitionPlan) {
        self.send(RpcRequest::StartInstall {
            config: Box::new(config),
            plan: Box::new(plan),
        });
    }

    pub fn reboot(&self) {
        self.send(RpcRequest::Reboot);
    }

    pub fn poweroff(&self) {
        self.send(RpcRequest::Poweroff);
    }
}

fn run_in_process_dry_run(req_rx: mpsc::Receiver<RpcRequest>, msg_tx: async_channel::Sender<RpcMessage>) {
    while let Ok(req) = req_rx.recv() {
        match req {
            RpcRequest::Preflight => {
                let summary = PreflightSummary::probe_default(true);
                let _ = msg_tx.send_blocking(RpcMessage::Preflight { summary });
            }
            RpcRequest::DiscoverDisks => {
                let disks = dry_run_fixture_disks();
                let _ = msg_tx.send_blocking(RpcMessage::Disks { disks });
            }
            RpcRequest::BuildPlan {
                disk,
                mode,
                luks_enabled,
                free_region,
                reuse_esp_path,
                firmware,
            } => {
                match kanso_installer_core::disks::build_partition_plan(
                    &disk,
                    mode,
                    luks_enabled,
                    free_region,
                    reuse_esp_path.as_deref(),
                    firmware,
                ) {
                    Ok(plan) => {
                        let _ = msg_tx.send_blocking(RpcMessage::Plan {
                            plan: Box::new(plan),
                        });
                    }
                    Err(raw) => {
                        let _ = msg_tx.send_blocking(RpcMessage::Error {
                            error: friendly_install_error(&raw),
                            raw,
                        });
                    }
                }
            }
            RpcRequest::UnmountDisk { disk } => {
                let mut fixtures = dry_run_fixture_disks();
                if let Some(target) = fixtures.iter_mut().find(|d| d.path == disk.path) {
                    for part in &mut target.partitions {
                        part.mountpoint.clear();
                    }
                }
                let _ = msg_tx.send_blocking(RpcMessage::Disks { disks: fixtures });
            }
            RpcRequest::StartInstall { config, plan } => {
                let tx_p = msg_tx.clone();
                let tx_l = msg_tx.clone();
                let mut engine = InstallEngine::new(&config, &plan, true)
                    .with_progress(move |progress| {
                        let _ = tx_p.send_blocking(RpcMessage::Progress { progress });
                    })
                    .with_log(move |line| {
                        let _ = tx_l.send_blocking(RpcMessage::Log {
                            line: line.to_string(),
                        });
                    });
                match engine.run() {
                    Ok(report) => {
                        let _ = msg_tx.send_blocking(RpcMessage::Finished { report });
                    }
                    Err(raw) => {
                        let _ = msg_tx.send_blocking(RpcMessage::Error {
                            error: friendly_install_error(&raw),
                            raw,
                        });
                    }
                }
            }
            RpcRequest::WriteErrorLog { .. } => {
                let _ = msg_tx.send_blocking(RpcMessage::ErrorLogSaved {
                    path: "/tmp/kanso-installer-dry-run.log".to_string(),
                });
            }
            RpcRequest::Reboot | RpcRequest::Poweroff => {
                let _ = msg_tx.send_blocking(RpcMessage::Ack);
            }
        }
    }
}

fn spawn_rpc_process(backend_bin: &PathBuf) -> Result<std::process::Child, String> {
    // Live mode runs as passwordless sudo for kanso-live; fall back to pkexec if needed.
    if let Ok(status) = Command::new("sudo")
        .args(["-n", "true"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        && status.success()
    {
        return Command::new("sudo")
            .args(["-n"])
            .arg(backend_bin)
            .arg("--rpc")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| format!("Failed launching privileged installer backend: {e}"));
    }
    Command::new("pkexec")
        .arg(backend_bin)
        .arg("--rpc")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Failed launching pkexec installer backend: {e}"))
}

fn run_privileged_rpc(
    backend_bin: PathBuf,
    req_rx: mpsc::Receiver<RpcRequest>,
    msg_tx: async_channel::Sender<RpcMessage>,
) {
    let mut child = match spawn_rpc_process(&backend_bin) {
        Ok(c) => c,
        Err(raw) => {
            // Even if elevation fails, still surface real preflight & read-only disk notice.
            let _ = msg_tx.send_blocking(RpcMessage::Preflight {
                summary: PreflightSummary::probe_default(false),
            });
            if let Ok(disks) = discover_disks() {
                let _ = msg_tx.send_blocking(RpcMessage::Disks { disks });
            }
            let _ = msg_tx.send_blocking(RpcMessage::Error {
                error: friendly_install_error(&raw),
                raw,
            });
            return;
        }
    };

    let Some(mut stdin) = child.stdin.take() else {
        return;
    };
    let Some(stdout) = child.stdout.take() else {
        return;
    };

    let tx_reader = msg_tx.clone();
    thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines().map_while(Result::ok) {
            if let Ok(msg) = serde_json::from_str::<RpcMessage>(&line) {
                let _ = tx_reader.send_blocking(msg);
            }
        }
    });

    while let Ok(req) = req_rx.recv() {
        let Ok(encoded) = serde_json::to_string(&req) else {
            continue;
        };
        if stdin.write_all(encoded.as_bytes()).is_err()
            || stdin.write_all(b"\n").is_err()
            || stdin.flush().is_err()
        {
            let raw = "Lost connection to privileged installer backend.".to_string();
            let _ = msg_tx.send_blocking(RpcMessage::Error {
                error: friendly_install_error(&raw),
                raw,
            });
            break;
        }
    }
    let _ = child.wait();
}
