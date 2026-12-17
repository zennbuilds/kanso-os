# Personal companion

Personal Companion is an optional **Core Plugin** (`Settings → Plugins`) backed
by a local, headless **OpenClaw Gateway** (`127.0.0.1:18789`). It stays **off and
zero-overhead by default**: no daemon runs, nothing appears in the bar, and
`Settings → Companion` remains hidden until enabled.

## Everyday use & live-session handoff

Enable **Personal Companion** in `Settings → Plugins`, then open
`Settings → Companion` and use **Get in Kanso Store…** (or Kanso Store →
AI & Agents → OpenClaw) to install OpenClaw, and configure a model account
(ChatGPT/Codex OAuth, API keys, or local Ollama via `kanso-openclaw onboard`).

- **Bar orb & overlay:** Native Rust `kanso-shell` (`native/shell/src/ui/companion.rs`)
  renders the animated orb beside the center bar area with pointer-gaze springs,
  expression states (`Idle`, `Listening`, `Thinking`, `Speaking`, `Pleased`, `Error`),
  and mouth-sync animation during spoken playback. `Super+J` opens chat;
  `Super+Shift+J` starts one voice recording.
- **Direct streaming:** `kanso-shell` (`native/shell/src/state/openclaw.rs`) streams
  directly over loopback HTTP/1.1 SSE (`POST /v1/chat/completions`,
  `Authorization: Bearer <token>`, `x-openclaw-session-key: agent:main:<id>`).
  Natural language goes straight to the model without regex/prefix interception.
- **Deterministic `/` commands:** Leading `/` is reserved strictly for client UI
  actions:
  - `/openclaw` (or `/tui`) — launches `kanso-openclaw tui --session <sessionKey>`
    in Kitty via `scripts/desktop_launch.py`, landing in the exact same live
    conversation.
  - `/ui` (or `/web`) — opens the local Gateway Control UI at
    `http://127.0.0.1:18789/openclaw?session=<sessionKey>`.
  - `/new` (or `/reset`) — starts a fresh OpenClaw session key and clears the
    overlay transcript.
  - `/stop` — cancels an active streamed reply or spoken playback.
  - `/help` — lists client `/` commands.

## Supply-chain-safe installation (Option A)

- **System dependencies:** Official Arch `extra` `nodejs` and `npm` via `pacman`
  (no AUR, no upstream `curl | bash` scripts).
- **Pinned artifact:** `packages/openclaw.json` pins release tag `v2026.11.6`,
  exact commit revision, tarball SHA-256 + byte size, and `LICENSE` SHA-256.
- **Verification & receipt:** `scripts/openclaw_install.py` stages into
  `~/.local/share/kanso/openclaw/`, verifies SHA-256 digests, installs with
  `npm install --omit=dev --ignore-scripts`, verifies `--version`, and records
  owned file hashes in `receipt.json`. Removal checks receipt integrity and
  preserves your Markdown workspace. Removal also deletes the user-local pin
  override (below) and any pre-rebrand duplicate runtime under
  `~/.local/share/zen-desktop/openclaw/` (legacy state/workspace is kept).
- **Install & uninstall in Kanso Store:** OpenClaw is the last entry in
  **Kanso Store → AI & Agents**. Its CLI/Desktop slots share the one managed
  runtime above; Get/Open/Uninstall in the Store calls the same installer
  and remover (never the generic unpinned npm harness installer).
  `Settings → Companion`'s download button deep-links straight to that Store
  entry. Optional CLI install: `python3 scripts/openclaw_runtime.py install`
  installs without enabling the Core Plugin or starting the Gateway.
- **Updates between OS releases:** the tracked pin in
  `packages/openclaw.json` is the default, but Store's update check compares
  the npm registry's latest OpenClaw. Applying an update downloads that exact
  tarball, verifies the registry sha512 integrity, records its SHA-256 in a
  user-local pin override (`~/.local/share/kanso/openclaw/pin.json`), and
  installs with the same receipt verification — no OS update required.
  Removing OpenClaw deletes the override and restores the tracked pin.

## Startup time

The Gateway itself binds its HTTP port roughly 7 seconds after Node starts
on the maintainer's machine (ready shortly after). Exec-policy seeding
(~45 cold Node CLI invocations) runs **at install time only** — it used to
run inside `serve()` before the Gateway launched and delayed first starts
by minutes; it now runs concurrently during install, and until it has run
OpenClaw simply asks before executing (its safe default). `Settings →
Companion` shows a greyed-out **Starting…** button (with Stop available)
while the Gateway process is up but not yet reachable.

## Transparent workspace, persona & OS tools

Managed OpenClaw state lives privately (`0700`) under
`~/.local/state/kanso/openclaw/`:

- `openclaw.json` (`0600`) — loopback Gateway config (`127.0.0.1:18789`) with
  `/v1/chat/completions`, `/v1/responses`, Control UI, and MCP servers wired
  automatically while preserving your models, auth, and channels.
- `gateway-token` (`0600`) — machine-local random bearer token.
- `workspace/SOUL.md`, `IDENTITY.md`, `USER.md`, `MEMORY.md` — transparent
  Markdown persona and memory editable anytime. `IDENTITY.md` syncs with
  Settings' name and style (`Playful`, `Calm`, `Concise`); user edits to
  `SOUL.md`, `USER.md`, and `MEMORY.md` are preserved.
- `workspace/skills/` — curated static skills synced read-only (`0444`) from
  `agent-skills/` (including `kanso-os`), leaving user-authored skills untouched.
- **`kanso-os` MCP (`scripts/kanso_desktop_mcp.py`):** Exposes verified OS
  controls to OpenClaw (`find_applications`, `open_application`, `open_settings`,
  `read_desktop_controls`, `set_output_volume`, `set_output_mute`,
  `set_brightness`, `set_do_not_disturb`, `set_theme_mode`, `list_plugins`,
  `run_plugin_action`, and `desktop_state`). Active window context (`desktop_state`)
  is strictly gated on **Share active window** (off by default).
- **`desktop-cua` MCP:** Automatically wired into `openclaw.json` whenever
  **Agent Access (Cua)** is enabled and granted in `Settings → Agent access`.

## Two-way voice

- **Voice input (STT):** Reuses `kanso-speech.service` (`Settings → Speech`, local
  Whisper or API) with request-owned companion recording that never touches the
  clipboard.
- **Voice output (TTS):** Supports pinned offline **Kokoro-82M** (`packages/kokoro.json`)
  and **Phonon** (`packages/phonon.json`) CPU runtimes plus optional OpenAI /
  Google 24-kHz PCM cloud TTS (`scripts/companion_voice.py`,
  `scripts/cloud_audio.py`, private `0600` config in
  `~/.config/kanso/companion-voice.json`).

See [plugins](PLUGINS.md), [agent access](AGENT_ACCESS.md), and
[portable skills](AGENT_SKILLS.md) for related extension contracts.
