//! Plain-language error classification and redacted error-log persistence.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use serde::{Deserialize, Serialize};

/// Plain-language presentation of an installation failure.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FriendlyError {
    pub title: String,
    pub hint: String,
    pub summary: String,
}

/// Map a raw engine error message to a calm, actionable title and next step.
pub fn friendly_install_error(error_message: &str) -> FriendlyError {
    let lower = error_message.to_ascii_lowercase();
    let summary: String = error_message
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(240)
        .collect();

    let (title, hint) = if lower.contains("cleanup incomplete") {
        (
            "The installer could not finish cleanup.",
            "Review the drive layout and mounted volumes before retrying. Some changes may remain.",
        )
    } else if [
        "firmware",
        "bios boot",
        "mbr boot code",
        "partition table",
        "requires a gpt",
    ]
    .iter()
    .any(|tok| lower.contains(tok))
    {
        (
            "This firmware and disk layout combination is not supported.",
            "The drive was not changed. Boot the installer with the other firmware (UEFI or legacy BIOS), or choose Full Disk mode, then try again.",
        )
    } else if [
        "too small",
        "no unallocated",
        "overlaps",
        "free space",
        "live usb",
        "busy",
    ]
    .iter()
    .any(|tok| lower.contains(tok))
    {
        (
            "The chosen disk layout is not safe to use.",
            "Pick a larger internal drive, free up unallocated space, or unmount the drive's partitions before trying again.",
        )
    } else if [
        "target not found",
        "failed to commit",
        "pacman",
        "offline mirror",
    ]
    .iter()
    .any(|tok| lower.contains(tok))
    {
        (
            "A package is missing from the offline installer media.",
            "Check the error log below, then retry — or rebuild the ISO so the offline mirror includes every required driver.",
        )
    } else if [
        "sgdisk",
        "parted",
        "mkfs",
        "mount",
        "btrfs",
        "cryptsetup",
    ]
    .iter()
    .any(|tok| lower.contains(tok))
    {
        (
            "The disk could not be prepared.",
            "The drive may be busy or failing. Disconnect other storage, check the error log below, and retry with a different drive if the problem repeats.",
        )
    } else if [
        "no such file",
        "missing root image",
        "checksums",
        "sha-256",
    ]
    .iter()
    .any(|tok| lower.contains(tok))
    {
        (
            "The installer media looks incomplete or damaged.",
            "Re-create your USB drive from the official Kanso OS ISO, verify its SHA-256 checksum, and retry.",
        )
    } else {
        (
            "Installation stopped with an error.",
            "Changes may remain on the drive. Check the error log and review the disk layout before retrying.",
        )
    };

    FriendlyError {
        title: title.to_string(),
        hint: hint.to_string(),
        summary,
    }
}

/// Write a `0600` redacted error log containing the failure and attempted commands.
/// Secrets are never passed on argv, so command lists are safe to persist.
pub fn write_install_error_log(
    error_message: &str,
    commands: &[Vec<String>],
    log_path: &Path,
) -> std::io::Result<()> {
    if let Some(parent) = log_path.parent() {
        fs::create_dir_all(parent)?;
    }
    let mut lines = Vec::with_capacity(commands.len() + 4);
    lines.push(error_message.to_string());
    lines.push(String::new());
    lines.push("Commands attempted (secrets are never logged):".to_string());
    for cmd in commands {
        lines.push(format!("  {}", cmd.join(" ")));
    }
    let content = format!("{}\n", lines.join("\n"));

    let mut file = OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(log_path)?;
    file.write_all(content.as_bytes())?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn classifies_common_errors_without_jargon() {
        let fw = friendly_install_error("BIOS Free Space requires a GPT disk");
        assert!(fw.title.contains("firmware"));

        let disk = friendly_install_error("Selected drive is the live USB boot media");
        assert!(disk.title.contains("disk layout"));

        let pkg = friendly_install_error("Offline mirror is missing required hardware package");
        assert!(pkg.title.contains("package"));

        let media = friendly_install_error("SHA-256 mismatch for kanso-root.sfs");
        assert!(media.title.contains("media"));

        let cleanup = friendly_install_error("Cleanup incomplete. Review partitions.");
        assert!(cleanup.title.contains("cleanup"));
    }

    #[test]
    fn error_log_is_owner_only() {
        let dir = std::env::temp_dir().join(format!("kanso-errlog-{}", uuid::Uuid::new_v4()));
        let path = dir.join("install-error.log");
        let cmds = vec![vec!["sgdisk".to_string(), "--zap-all".to_string(), "/dev/vda".to_string()]];
        write_install_error_log("mkfs failed", &cmds, &path).expect("write log");
        let mode = fs::metadata(&path).expect("stat").permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
        let text = fs::read_to_string(&path).expect("read log");
        assert!(text.contains("mkfs failed"));
        assert!(text.contains("sgdisk --zap-all /dev/vda"));
        let _ = fs::remove_dir_all(&dir);
    }
}
