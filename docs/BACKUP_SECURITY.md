# Backup Security & Privacy Architecture

This document describes the security model, encryption mechanisms, privacy guarantees, and disaster recovery procedures implemented by the desktop Backup service.

## Full and Atomic backups

Open **Backup** from the app launcher. **Full backup** uses encrypted Restic
snapshots. **Atomic backups** copy the files and folders you select with their
ordinary names. The cloud provider and anyone with access to the destination
can read Atomic copies. The app confirms this before starting an Atomic upload.

New backups use `<folder you choose>/Full backup` and `<folder you choose>/Atomic backups`.
Backups written by earlier builds can still be opened from their `restic` subfolder.
On Google Drive, each backup page opens its own folder without changing the
folder’s sharing permissions. The folder button retries brief quota errors and
timeouts. Backup sends larger chunks to Drive, and Full backups store larger
encrypted packs with a 128 MiB target to reduce requests. Atomic and Home transfers
retry briefly after a quota refusal, and you can pause during the wait.

Atomic backups remember each successfully synced item on this computer and
check for local changes when you view the Atomic page. Removing an item from
**See uploads** leaves its cloud copy available.

The app saves the repository password in a
private file under `$XDG_STATE_HOME/kanso-backup/snapshots`; the cloud provider
receives encrypted data. Keep the password separately so you can restore after
losing the computer. **Check password** compares a saved copy locally.

Choose **Start backup** after signing in and choosing a scope. **Pause**
interrupts the active upload. **Resume backup** starts a new scan and reuses
indexed data from the previous attempt. A pause can leave recent uploads outside the last index. Restic may upload
those files again when you resume. A completed snapshot is required for restoration.
Transfers start on request and survive closing Backup. The app sends a desktop
notification when it is closed during a transfer and exposes a tray item while
the worker is running.
If this computer already has a supported local Google Drive backup setup, **Use
this backup** connects that repository in Settings. Backup imports its connection
and verifies the saved password before showing **Resume backup**.

On a fresh installation, connect the same cloud storage account, choose
**Unlock backup**, and supply the cloud folder name and password. Select a
version in **Recover** to restore into a new directory under `~/Restored files`.
Version history shows dates, the computer name, each backup’s scope, and size
information when the snapshot records it.

### Home + system

This scope saves `/`, separate Home storage, and mounted boot
partitions at `/boot`, `/boot/efi` or `/efi`. Original file paths and system file
metadata are recorded in the Restic snapshot. Virtual system trees, other
mounted filesystems, and Backup’s own connection files are excluded.
Switching from Home to Home + system in the same cloud backup location keeps
the previous versions and reuses their stored data. Restic still scans the
expanded scope to find new and changed files.

Polkit asks for permission on each start or resume. Restic runs as your user
with temporary permission to read protected files. The rclone process that
contacts the cloud runs without that permission. The snapshot contains encrypted
system data, including protected configuration files.

Recover downloads a snapshot into a new folder. Applying a whole system to a
replacement disk requires a recovery session and target-specific boot and mount
configuration. The snapshot is a file backup and does not contain the partition
table or firmware boot entries.

The remaining sections describe the earlier folder sync format. Existing
configured folder sync keeps its settings and that format.

## 1. Threat Model & Protection Goals

The Backup feature protects user files against hardware loss, device theft, accidental deletion, and cloud provider snooping.

| Threat Actor | What they can see (Unencrypted mode) | What they can see (End-to-end encrypted mode) |
| :--- | :--- | :--- |
| **Cloud storage provider** (Google, Microsoft, Dropbox, etc.) | File paths and unencrypted contents; metadata (size, modtime). | Ciphertext only (`RCLONE...`). Scrambled random directory and file names. Zero content or path visibility. |
| **Network eavesdropper / ISP** | Nothing (all transfers use TLS 1.3 encryption). | Nothing (TLS 1.3). |
| **Local unprivileged process** | Cannot read Backup configuration or keys (restricted `0700` / `0600` permissions). | Cannot read Backup configuration or keys. |
| **Compromised cloud account** | Attacker can read unencrypted backups. | Attacker cannot read or decrypt files without the Recovery Key. |

---

## 2. Secrets at Rest

1. **Dedicated Configuration File**:
   - The backup engine maintains its own configuration file at `~/.config/kanso-backup/rclone.conf` with file permissions `0600` located inside directory `~/.config/kanso-backup` (`0700`).
   - It is strictly separated from any general personal rclone configurations.

2. **Encrypted at Rest with System Keyring**:
   - `rclone.conf` is itself encrypted at rest using AES-256 via rclone's built-in configuration encryption.
   - The decryption key is generated locally with high entropy (`secrets.token_hex(24)`) and stored in the desktop Secret Service keyring (accessible via `secret-tool` / libsecret).
   - Rclone accesses this key via the `RCLONE_PASSWORD_COMMAND` environment mechanism. Passwords are never placed into command-line arguments (which would be visible in `ps` or `/proc`), environment variables containing raw tokens, or plain log files.

3. **Keyring Fallback**:
   - If no Secret Service daemon is available (such as in headless or minimal test environments), the key is stored in `~/.local/state/kanso-backup/config.key` with strict `0600` permissions in a `0700` state directory. A security warning is logged and surfaced in the Settings UI.

---

## 3. Principle of Least Privilege

1. **Restricted OAuth Scopes**:
   - For Google Drive, Backup requests only the `https://www.googleapis.com/auth/drive.file` scope.
   - This scope restricts the application to only viewing, reading, and modifying files and folders that the Backup application created itself. It **cannot** browse, access, or modify pre-existing files or documents in the user's Google Drive.
2. **Minimal Localhost Sign-in Callback**:
   - During OAuth sign-in, the temporary HTTP callback listener binds strictly to `127.0.0.1` on an ephemeral port.
   - The listener is active only for the duration of the authorization callback and shuts down immediately upon completion or cancellation.

---

## 4. Automatic Sensitive File Exclusions

Backup enforces a two-layer filter to ensure private credentials and certificates are never synced to the cloud, even if the user enables "App settings" (`~/.config`) or custom directories:

### Hard Security Exclusions (Non-bypassable)
The following paths and patterns are hard-excluded from all sync runs:
- The backup service's own credentials and state: `**/.config/kanso-backup/**`, `**/.local/state/kanso-backup/**`, `**/rclone.conf*`
- System keyrings: `**/.local/share/keyrings/**`
- GPG private key material: `**/.gnupg/private-keys-v1.d/**`, `**/secring.*`
- Browser secrets and session databases: `**/Cookies*`, `**/Login Data*`, `**/key4.db*`, `**/logins.json*`, `**/Network/Cookies*`
- Environment files containing API keys: `**/.env`, `**/.env.*`
- Private key files: `**/*.key`, `**/*.pem`, `**/*_rsa`, `**/*_ed25519`

### SSH Keys Policy
- Backing up `~/.ssh` is disabled by default.
- If enabled, the user interface **forces end-to-end encryption to remain enabled** for that folder. SSH private keys are never transmitted unencrypted.

### Developer & Build Exclusions (Smart Exclusions)
When "Smart developer exclusions" is enabled (default), non-source reproducible build artifacts are excluded:
- `node_modules/**`, `target/**`, `.venv/**`, `venv/**`, `env/**`
- `__pycache__/**`, `*.pyc`, `.pytest_cache/**`, `.tox/**`, `.mypy_cache/**`
- `build/**`, `dist/**`, `.gradle/**`, `.cargo/registry/**`, `.cargo/git/**`, `.rustup/**`, `.npm/**`
- `.cache/**`, `*.cache`, `*.tmp`, `*.temp`, `*~`, `*.swp`, `*.bak`
- Trash directories: `.Trash/**`, `Trash/**`, `.local/share/Trash/**`
- Virtual machine and disk images: `*.iso`, `*.qcow2`, `*.vdi`, `*.vmdk`

---

## 5. End-to-End Encryption (E2EE)

1. **Crypt Remote Layer**:
   - Folders configured with encryption enabled are wrapped by an rclone `crypt` remote (`<remote>-crypt`).
   - File contents and folder names are encrypted using XSalsa20 and Poly1305 (NaCl SecretBox authenticated symmetric encryption).
   - Filenames are obfuscated using standard standard base32768 or base32 encoding (`filename_encryption = standard`).
2. **Previous Versions & Snapshots**:
   - Encrypted folders store their previous version snapshots inside the encrypted remote wrapper: `<remote>-crypt:(previous versions)/<YYYY-MM-DD>/<subfolder>`.
   - Previous versions remain fully encrypted on the cloud provider.
3. **Recovery Key & Kit**:
   - During encryption initialization, a high-entropy passphrase / recovery key is generated.
   - The user can export a Recovery Kit document containing the key, backup metadata, and restore instructions to be saved in an external password manager or secure offline drive.

---

## 6. Pre-flight Safety Checks

1. **Accidental Deletion Prevention**:
   - Before syncing, the backup runner inspects the local source folder. If the local directory is missing or completely empty while the cloud destination already contains data, the sync is immediately stopped with a safety error. This prevents accidental cloud wipeouts if a local drive is unmounted or emptied.
2. **Locking**:
   - An advisory file lock (`fcntl.flock(LOCK_EX | LOCK_NB)`) on `~/.local/state/kanso-backup/backup.lock` ensures scheduled background runs and manual user backups never run concurrently.
3. **Storage Quota Verification**:
   - Pre-flight checks inspect available free space on the destination provider before large sync operations.

---

## 7. Revocation & Disconnection

1. **Local Disconnect**:
   - Clicking "Disconnect" deletes the remote entry from `rclone.conf` and deletes the encrypted crypt remote.
2. **Account Revocation**:
   - The UI directly links to provider permission management pages:
     - Google: `https://myaccount.google.com/permissions`
     - Microsoft: `https://account.live.com/consent/Manage`
     - Dropbox: `https://www.dropbox.com/account/connected_apps`
     - Box: `https://app.box.com/account`
     - pCloud: `https://my.pcloud.com/#page=settings&tab=security`

---

## 8. Disaster Recovery on a New Machine

To recover backed up files on a new computer without access to the original installation:
1. Open **Settings → Backup** (or install rclone).
2. Connect your storage provider account.
3. When prompted, enter your **Recovery Key**.
4. Choose **Restore files…**. Files are safely downloaded and decrypted into `~/Restored files/<timestamp>/` without overwriting existing local files.
