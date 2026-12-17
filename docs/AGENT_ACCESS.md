# Agent access

Open Settings → Agent access, install Cua Driver, then enable **Allow agent
access**. Installation alone leaves access off. The live page shows service
health, offers a stop action, and keeps connection details and logs under
expanders. A failed start retracts the grant. Reopen an app if it has not
published its accessibility controls.

This integration uses the genuine [Cua Driver](https://github.com/trycua/cua)
CLI and standard stdio MCP server. It provides desktop tools to an existing
agent; it does not run a model loop, require a model account, or install Cua
Spaces. The selected component is MIT-licensed.

## Connect an existing agent

Enable access in the graphical session first. Add this server alongside the
agent's existing servers; do not replace its configuration. For Codex:

```sh
codex mcp add desktop-cua -- "$HOME/.local/bin/desktop-cua" mcp
```

This uses [Codex's stdio MCP connection](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).
Restart the agent session if it does not discover the new tools. A stopped
connection must reconnect after access is enabled again.

For a client using `mcpServers`, substitute your absolute home path:

```json
{
  "mcpServers": {
    "desktop-cua": {
      "command": "/absolute/user-directory/.local/bin/desktop-cua",
      "args": ["mcp"]
    }
  }
}
```

The Settings page supplies this JSON with your actual path and a copy button.
The upstream [connection guide](https://cua.ai/docs/cua-driver/guides/connect-your-agent)
describes other agents. These use the same managed command, not a separately
launched bare `cua-driver mcp` process.

For a CLI agent or a manual diagnostic:

```sh
desktop-cua status
desktop-cua describe get_window_state
desktop-cua call list_windows '{}'
```

Choose a discovered native window, capture it with `get_window_state`, and use
its fresh `element_token` for supported semantic actions. Tokens can become
stale. Dolphin in the lab can expose file lists from other tabs or windows in the
same process; verify the intended window capture, location and resulting app
state instead of choosing the first matching app-wide element. Observe the app
again after every change; a delivery acknowledgement
alone does not prove that an application consumed an action.

## What works on this desktop

| Operation | Current Hyprland integration |
| --- | --- |
| Discover native windows and their app identity | Available through Driver |
| Capture a visible native window and read its AT-SPI tree | Available where the app exposes accessibility; missing controls are an app limitation |
| Background semantic button actions | Available on supported GTK and Qt controls; native tests check both app state and unchanged focus/pointer |
| Editable text through accessibility | Available on controls exposing AT-SPI EditableText; inspect a fresh value afterward |
| Raw hotkeys, pointer coordinates, foreground typing | Unavailable without the compatible production Hyprland plugin; an explicit foreground request can also refuse |
| Isolated background keyboard/pointer input | Unavailable in this integration |
| Arbitrary Chromium/Electron canvases or XWayland apps | Not qualified by this integration |

Do not interpret upstream `background_unavailable` guidance as proof that
foreground delivery will work. This release can recommend foreground and then
refuse because the plugin is unavailable. No silent replay or focus-taking
fallback is added here. Native capture currently covers visible windows in the
lab; offscreen/minimized capture and physical multi-monitor behavior are not
qualified.

The experimental plugin is deliberately inactive. Release 0.33.3's standalone
build recipe requires Hyprland **0.56.2-1**, GCC **16.1.1 20260728**, matching
headers and identical shared C++ runtime bytes. The lab has Hyprland 0.56.2-4
and GCC 16.2.1. A version prefix or an Omarchy label is insufficient ABI proof.
Do not load an arbitrary prebuilt plugin or bypass its verifier. Supporting it
requires a separately validated exact native profile, explicit activation,
fresh compositor sessions for replacement/removal, and input proof. Its
published source manifest itself says `native_certified: false`.

## Install, update and remove

Install the pinned component without enabling it via Settings → Install Driver or:

```sh
desktop-cua install
```

If Settings says **Desktop setup needed**, the launcher or user service has not
been installed (for example, after a source upgrade without updating `kanso-settings`
or re-stowing `kanso`). Reinstall the `kanso-settings` package (or re-stow `kanso`),
then reopen Settings. Driver installation and enablement
remain unavailable until those desktop files exist. **Stop access** still
revokes local consent when the service has not been installed; service-manager
errors and failures to stop an existing service remain visible.

`packages/cua-driver.json` pins version 0.33.3,
source revision, artifact URL, SHA-256 and license notice. Only the CLI and
license are extracted. The archive's GNOME helper, SDK bindings and cursor
assets are not installed. The installer checks Arch x86_64 and declared native
packages and verifies both downloads before running the executable's version
check. It does not run upstream provisioning scripts or an unpinned updater.

Owned artifacts and a checksum receipt live under
`~/.local/share/kanso/cua-driver/`. Installation is staged privately and
published atomically. Repeat installation verifies the owned files and leaves
a live grant/service untouched. A future reviewed manifest update revokes the
old grant before installation; re-enable afterward. Older verified versions
remain receipt-owned for deliberate recovery. Roll back source and component
pins together, preserving preferences; do not overwrite a receipt or force an
unowned destination. A modified/missing owned file produces an actionable
refusal, preserving it for investigation.

Use **Remove Driver** or `desktop-cua remove`. Access is revoked first. Removal
checks ownership and integrity, then removes only receipt-owned CLI/license
files and empty version directories. Unknown files, local Driver state,
agent configuration and independent Cua installations remain. Reinstallation
is available from the same page.

## One private session lifecycle

Settings, `desktop-cua call` and `desktop-cua mcp` share
`kanso-cua-driver.service` and its private Unix socket. MCP is genuinely delegated
to the upstream binary with an explicit managed socket; the wrapper does not
implement Driver tools or fake protocol responses. Clients cannot automatically
start a runtime, switch sockets, or override its permission mode. The service
uses upstream standard permissions and no approval bypass. Ambient `CUA_*`
runtime/policy variables are cleared; Wayland is explicitly enabled and
telemetry disabled. No HTTP listener or history recorder is requested.

The private grant is `~/.local/state/kanso/agent-access.json` (0600), tied
to machine identity, user and a connection generation. It is separate from
tracked desktop preferences; copying source does not enable access elsewhere.
A remembered local grant resumes only from the real Hyprland login hook. The
launcher checks Wayland and compositor socket peer identities before importing
the actual session environment. The daemon exits when that session disappears.
There is no socket activation or automatic restart while off.

**Stop access** revokes the grant before stopping the service. Connected managed
CLI/MCP processes watch the grant and socket identity and terminate their
upstream child process groups on revocation or replacement. Fresh connections
refuse while off. This controls the managed integration; programs independently
launched as your desktop user retain their normal OS rights. It is not an OS
sandbox against that user.

No preference schema migration is required. On upgrade, reinstall Stow links
for the new wrapper/unit, reopen Settings, and use the normal next-login hook
(or enable explicitly in Settings). Machine-local consent is never inferred
from source, preferences, or another agent's configuration.

For native acceptance and retained evidence, see
the validation record and
[the lab guide](../scripts/vm/README.md).
