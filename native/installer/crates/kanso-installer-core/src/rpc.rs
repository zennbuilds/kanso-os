//! Typed newline-delimited JSON-RPC protocol between `kanso-installer-gui`
//! (unprivileged) and `kanso-installer --rpc` (privileged backend).

use serde::{Deserialize, Serialize};

use crate::config::{DiskMode, InstallConfig};
use crate::disks::{DiskInfo, FreeRegion, PartitionPlan};
use crate::engine::{InstallReport, StepProgress};
use crate::errors::FriendlyError;
use crate::firmware::Firmware;
use crate::hardware::PreflightSummary;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "method", content = "params", rename_all = "snake_case")]
pub enum RpcRequest {
    Preflight,
    DiscoverDisks,
    BuildPlan {
        disk: DiskInfo,
        mode: DiskMode,
        luks_enabled: bool,
        free_region: Option<FreeRegion>,
        reuse_esp_path: Option<String>,
        firmware: Firmware,
    },
    UnmountDisk {
        disk: DiskInfo,
    },
    StartInstall {
        config: Box<InstallConfig>,
        plan: Box<PartitionPlan>,
    },
    WriteErrorLog {
        error_message: String,
        commands: Vec<Vec<String>>,
    },
    Reboot,
    Poweroff,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum RpcMessage {
    Preflight { summary: PreflightSummary },
    Disks { disks: Vec<DiskInfo> },
    Plan { plan: Box<PartitionPlan> },
    Progress { progress: StepProgress },
    Log { line: String },
    Finished { report: InstallReport },
    ErrorLogSaved { path: String },
    Ack,
    Error { error: FriendlyError, raw: String },
}
