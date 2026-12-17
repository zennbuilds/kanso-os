# Core plugins & local community plugins (API 1)

`Settings → Plugins` manages two distinct extension layers:

## 1. Core plugins (shipped OS features)

Core plugins (`scripts/core_plugins.py`, tracked in `settings/preferences.json`
under `core_plugins`) are first-party desktop capabilities that can be toggled
cleanly on or off with zero background overhead when disabled:

| Core plugin | Default | Settings page | Off behavior |
| --- | --- | --- | --- |
| **Personal Companion** (`companion`) | Off | `Settings → Companion` | Bar orb hidden, `kanso-openclaw-gateway.service` stopped, sidebar entry hidden |
| **Agent Access (Cua)** (`agent_access`) | Off | `Settings → Agent access` | Active Cua grant revoked & `kanso-cua-driver.service` stopped, sidebar entry hidden |
| **Voice & Speech** (`speech`) | On | `Settings → Speech` | `kanso-speech.service` stopped, sidebar entry hidden |

Enabling a Core Plugin reveals its sidebar page and quick **Configure…** link in
`Settings → Plugins`. Enabling **Agent Access (Cua)** does not auto-grant
computer-use consent; installation and machine-local enablement remain explicit
on `Settings → Agent access`.

## 2. Community plugins (local API 1 packages)

`Settings → Plugins` and `python scripts/desktop_plugins.py` inspect, install,
enable, disable, list, run and remove local packages. This is the execution and
lifecycle foundation for community packages. There is no marketplace, download
service, publisher identity system, automatic update channel or bundled
third-party plugin.

A package is a folder containing `plugin.json` and optional regular files.
Manifest schema 1 requires:

| Field | Contract |
| --- | --- |
| schema | Integer 1 |
| id | 2–64 lowercase letters, numbers, dots or hyphens, letter first, no `..` |
| name, description, author, license | Nonempty human-readable strings |
| version | `MAJOR.MINOR.PATCH`, optional prerelease suffix |
| desktop_api | Integer 1; incompatible APIs are refused |
| permissions | Exactly `["launch"]` |
| actions | 1–20 objects with unique `id`, `name` and literal `argv` array |

Commands name a PATH executable or a package-relative `bin/` file. An argv array
is passed literally; interpolation and shell evaluation are not performed by the
desktop. A plugin can explicitly invoke an interpreter, and enabled code has the
user's permissions. This API is a trust boundary, not a sandbox.

Install copies at most 256 files / 32 MiB into private local storage under
`~/.local/share/kanso/plugins/ID`. It rejects symlinks, devices, special
permissions, invalid manifests, changing packages and duplicate installations.
A receipt records content hashes. Installation executes no scripts or hooks and
always leaves the package disabled. Enable requires explicit acceptance of code
execution after manifest review. Enabled actions appear in Applications and are
available through the `kanso-os` MCP (`list_plugins` / `run_plugin_action`).
Each launch revalidates the package and uses the same independent application
lifetime as ordinary apps.

Tampering removes actions from discovery and prevents launch/enablement. Disable
remains available for damaged packages. Removal requires a disabled package and
removes only its installed directory. Removing/disabling a package prevents new
actions; already launched applications keep their independent lifetime. Close
those applications normally. Files created by a plugin elsewhere remain its own
responsibility. Upgrades deliberately require disable/remove/reinstall rather
than silently replacing trusted code. Registry writes use an exclusive lock.

Use the CLI's `inspect DIRECTORY` before `install DIRECTORY`; inspect is read-only.
`enable ID --accept-code` is the explicit CLI trust action. No install-time root
access, autostart hook or arbitrary injection into GTK is supported. Future
extension types require a separately versioned permission/API contract.
