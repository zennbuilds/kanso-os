//! Direct loopback HTTP/1.1 + SSE streaming client for local headless OpenClaw Gateway,
//! session key persistence, deterministic `/` slash commands, and safe Markdown rendering.

use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

pub const DEFAULT_PORT: u16 = 18789;
pub const DEFAULT_CONTROL_BASE: &str = "/openclaw";
const CONNECT_TIMEOUT: Duration = Duration::from_secs(3);
const READ_POLL_TIMEOUT: Duration = Duration::from_millis(200);
const MAX_STREAM_BYTES: usize = 512 * 1024;
const MAX_ERROR_BODY_BYTES: usize = 8 * 1024;

/// Local loopback connection settings for the managed OpenClaw Gateway.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct OpenClawConfig {
    pub state_dir: PathBuf,
    pub install_root: PathBuf,
    pub port: u16,
    pub control_base: String,
    pub token: String,
    pub installed: bool,
}

impl OpenClawConfig {
    /// Load managed OpenClaw paths, port, token, and receipt presence from the user's home dir.
    pub fn load_default() -> Self {
        Self::load_from_home(&glib::home_dir())
    }

    pub fn load_from_home(home: &Path) -> Self {
        let state_dir = home.join(".local/state/kanso/openclaw");
        let install_root = home.join(".local/share/kanso/openclaw");
        let installed = install_root.join("receipt.json").is_file();
        let mut port = DEFAULT_PORT;
        let mut control_base = DEFAULT_CONTROL_BASE.to_owned();
        let mut token = fs::read_to_string(state_dir.join("gateway-token"))
            .ok()
            .map(|s| s.trim().to_owned())
            .unwrap_or_default();

        if let Ok(raw) = fs::read_to_string(state_dir.join("openclaw.json"))
            && let Ok(doc) = serde_json::from_str::<Value>(&raw)
            && let Some(gw) = doc.get("gateway")
        {
            if let Some(p) = gw.get("port").and_then(|v| v.as_u64())
                && (1024..=65535).contains(&p)
            {
                port = p as u16;
            }
            if let Some(base) = gw
                .get("controlUi")
                .and_then(|c| c.get("basePath"))
                .and_then(|v| v.as_str())
                && base.starts_with('/')
                && base.len() <= 64
            {
                control_base = base.to_owned();
            }
            if token.is_empty()
                && let Some(cfg_token) = gw
                    .get("auth")
                    .and_then(|a| a.get("token"))
                    .and_then(|v| v.as_str())
            {
                token = cfg_token.trim().to_owned();
            }
        }

        if token.is_empty()
            && let Ok(env_token) = std::env::var("OPENCLAW_GATEWAY_TOKEN")
        {
            token = env_token.trim().to_owned();
        }

        Self {
            state_dir,
            install_root,
            port,
            control_base,
            token,
            installed,
        }
    }

    pub fn control_ui_url(&self, session_key: &str) -> String {
        format!(
            "http://127.0.0.1:{}{}?session={}",
            self.port, self.control_base, session_key
        )
    }
}

/// Live local Gateway reachability status.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum GatewayHealth {
    NotInstalled,
    Stopped,
    Ready { port: u16 },
}

/// Fast loopback probe to determine whether the local Gateway is listening.
pub fn probe_health(cfg: &OpenClawConfig) -> GatewayHealth {
    let addr = SocketAddr::from(([127, 0, 0, 1], cfg.port));
    if TcpStream::connect_timeout(&addr, Duration::from_millis(600)).is_ok() {
        return GatewayHealth::Ready { port: cfg.port };
    }
    if !cfg.installed {
        GatewayHealth::NotInstalled
    } else {
        GatewayHealth::Stopped
    }
}

#[derive(Serialize, Deserialize)]
struct SessionFile {
    session_key: String,
    created_at: u64,
}

/// Validate an OpenClaw session key (`agent:main:<safe-id>`, rejecting reserved internal namespaces).
pub fn is_valid_session_key(key: &str) -> bool {
    let Some(tail) = key.strip_prefix("agent:main:") else {
        return false;
    };
    if tail.is_empty() || tail.len() > 96 {
        return false;
    }
    if tail.starts_with("subagent:") || tail.starts_with("cron:") || tail.starts_with("acp:") {
        return false;
    }
    tail.chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.'))
}

fn generate_session_key() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let pid = std::process::id();
    let mix = nanos ^ ((pid as u128) << 24);
    format!("agent:main:co-{:06x}", (mix & 0xff_ffff))
}

fn write_session_file(state_dir: &Path, key: &str) {
    let _ = fs::create_dir_all(state_dir);
    let path = state_dir.join("companion-session.json");
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let payload = SessionFile {
        session_key: key.to_owned(),
        created_at: now,
    };
    if let Ok(text) = serde_json::to_string_pretty(&payload)
        && let Ok(mut file) = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .mode(0o600)
            .open(path)
    {
        let _ = file.write_all(text.as_bytes());
        let _ = file.write_all(b"\n");
    }
}

/// Load the persistent companion session key (or create a fresh one).
pub fn load_or_create_session(state_dir: &Path) -> String {
    let path = state_dir.join("companion-session.json");
    if let Ok(raw) = fs::read_to_string(&path)
        && let Ok(parsed) = serde_json::from_str::<SessionFile>(&raw)
        && is_valid_session_key(&parsed.session_key)
    {
        return parsed.session_key;
    }
    reset_session(state_dir)
}

/// Create and persist a brand-new OpenClaw session key.
pub fn reset_session(state_dir: &Path) -> String {
    let key = generate_session_key();
    write_session_file(state_dir, &key);
    key
}

/// Short readable label for a session key (e.g. `co-a1b2c3` or legacy `zen-companion-a1b2c3...` -> `a1b2c3`).
pub fn session_short_id(key: &str) -> String {
    let tail = key.rsplit(':').next().unwrap_or(key);
    let suffix = tail
        .strip_prefix("co-")
        .or_else(|| tail.strip_prefix("zen-companion-"))
        .unwrap_or(tail);
    suffix.chars().take(6).collect()
}

/// Derive a compact 3-word chat title from the agent's first reply (or fallback text).
pub fn derive_session_label(text: &str) -> Option<String> {
    let mut words: Vec<String> = Vec::new();
    let mut in_fence = false;
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with("```") {
            in_fence = !in_fence;
            continue;
        }
        if in_fence || trimmed.is_empty() {
            continue;
        }
        let cleaned_line = trimmed
            .trim_start_matches(['#', '-', '*', '>', '•', ' '])
            .trim();
        for token in cleaned_line.split_whitespace() {
            if token.starts_with("http://")
                || token.starts_with("https://")
                || token.starts_with("<http")
            {
                continue;
            }
            let word: String = token
                .trim_matches(|c: char| !c.is_alphanumeric() && c != '\'' && c != '-')
                .chars()
                .take(24)
                .collect();
            if word.is_empty() {
                continue;
            }
            words.push(word);
            if words.len() >= 3 {
                break;
            }
        }
        if words.len() >= 3 {
            break;
        }
    }
    if words.is_empty() {
        return None;
    }
    let joined = words.join(" ");
    Some(joined.chars().take(48).collect())
}

/// Pending OpenClaw `exec` approval waiting for human Allow/Deny in Companion.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PendingExecApproval {
    pub id: String,
    pub command: String,
    pub cwd: String,
}

/// Cheap modification fingerprint of OpenClaw's `state/openclaw.sqlite` (+ WAL) so polling
/// spawns zero subprocesses unless the database actually changed.
pub fn approval_db_stamp(state_dir: &Path) -> Option<(u128, u64)> {
    let db = state_dir.join("state/openclaw.sqlite");
    let wal = state_dir.join("state/openclaw.sqlite-wal");
    let mut newest_ns = 0u128;
    let mut total_len = 0u64;
    let mut found = false;
    for path in [&db, &wal] {
        if let Ok(meta) = fs::metadata(path) {
            found = true;
            total_len = total_len.saturating_add(meta.len());
            if let Ok(mod_time) = meta.modified()
                && let Ok(dur) = mod_time.duration_since(UNIX_EPOCH)
            {
                newest_ns = newest_ns.max(dur.as_nanos());
            }
        }
    }
    found.then_some((newest_ns, total_len))
}

/// Read currently pending `exec` approvals for `session_key` from OpenClaw's SQLite state DB (read-only).
pub fn read_pending_exec_approvals(
    state_dir: &Path,
    session_key: &str,
) -> Vec<PendingExecApproval> {
    if !is_valid_session_key(session_key) {
        return Vec::new();
    }
    let db_path = state_dir.join("state/openclaw.sqlite");
    if db_path.is_symlink() || !db_path.is_file() {
        return Vec::new();
    }
    const QUERY_PY: &str = r#"import json, sqlite3, sys, time, urllib.parse
db_path, skey = sys.argv[1], sys.argv[2]
now_ms = int(time.time() * 1000)
conn = sqlite3.connect('file:' + urllib.parse.quote(db_path) + '?mode=ro', uri=True, timeout=0.8)
out = []
try:
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT approval_id, presentation_json, source_session_key FROM operator_approvals "
        "WHERE kind = 'exec' AND status = 'pending' AND expires_at_ms > ? "
        "ORDER BY created_at_ms ASC LIMIT 8",
        (now_ms,),
    ).fetchall()
    for aid, pjson, src in rows:
        if src and src != skey:
            continue
        try:
            pres = json.loads(pjson or '{}')
        except ValueError:
            pres = {}
        cmd = str(pres.get('commandText') or pres.get('commandPreview') or pres.get('command') or '').strip()
        cwd = str(pres.get('cwd') or '').strip()
        if aid and cmd:
            out.append({'id': str(aid), 'command': cmd[:600], 'cwd': cwd[:240]})
except sqlite3.Error:
    pass
finally:
    conn.close()
sys.stdout.write(json.dumps(out, ensure_ascii=False))
"#;
    let Some(db_str) = db_path.to_str() else {
        return Vec::new();
    };
    let Ok(output) = std::process::Command::new("python3")
        .args(["-c", QUERY_PY, db_str, session_key])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .output()
    else {
        return Vec::new();
    };
    if !output.status.success() {
        return Vec::new();
    }
    let Ok(Value::Array(items)) = serde_json::from_slice::<Value>(&output.stdout) else {
        return Vec::new();
    };
    items
        .into_iter()
        .filter_map(|item| {
            let id = item.get("id")?.as_str()?.trim().to_owned();
            let command = item.get("command")?.as_str()?.trim().to_owned();
            let cwd = item
                .get("cwd")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_owned();
            (!id.is_empty() && !command.is_empty()).then_some(PendingExecApproval {
                id,
                command,
                cwd,
            })
        })
        .collect()
}

/// Deterministic leading-`/` client commands. Ordinary natural language is never matched here.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum SlashCommand {
    OpenTui,
    OpenControlUi,
    NewSession,
    Stop,
    Help,
    Unknown(String),
}

pub fn parse_slash_command(input: &str) -> Option<SlashCommand> {
    let trimmed = input.trim();
    if !trimmed.starts_with('/') {
        return None;
    }
    let cmd = trimmed
        .split_whitespace()
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    Some(match cmd.as_str() {
        "/openclaw" | "/ui" | "/web" => SlashCommand::OpenControlUi,
        "/tui" => SlashCommand::OpenTui,
        "/new" | "/reset" => SlashCommand::NewSession,
        "/stop" | "/cancel" => SlashCommand::Stop,
        "/help" | "/?" => SlashCommand::Help,
        _ => SlashCommand::Unknown(cmd),
    })
}

/// Incremental streaming events emitted while talking to the OpenClaw Gateway.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StreamEvent {
    Delta(String),
    Replace(String),
    ToolStatus(String),
    Done { model: Option<String> },
    Error(String),
}

pub fn is_append_only_stream_error(message: &str) -> bool {
    message
        .to_ascii_lowercase()
        .contains("append-only response stream")
}

/// Recover the final committed assistant text from OpenClaw's local SQLite transcript store
/// when the OpenAI-compatible SSE adapter aborts with `REPLACEMENT_ERROR` after a mid-turn retry.
pub fn recover_last_assistant_reply(
    state_dir: &Path,
    session_key: &str,
    min_timestamp_ms: u64,
) -> Option<String> {
    if !is_valid_session_key(session_key) {
        return None;
    }
    let db_path = state_dir.join("agents/main/agent/openclaw-agent.sqlite");
    if db_path.is_symlink() || !db_path.is_file() {
        return None;
    }
    const QUERY_PY: &str = r#"import json, sqlite3, sys, urllib.parse
db_path, skey, min_ts = sys.argv[1], sys.argv[2], int(sys.argv[3])
conn = sqlite3.connect('file:' + urllib.parse.quote(db_path) + '?mode=ro', uri=True, timeout=1.0)
try:
    cur = conn.cursor()
    row = cur.execute('SELECT current_session_id FROM session_nodes WHERE session_key = ?', (skey,)).fetchone()
    if not row or not row[0]:
        sys.exit(0)
    rows = cur.execute(
        "SELECT event_json FROM transcript_events WHERE session_id = ? AND message_role = 'assistant' AND created_at >= ? ORDER BY seq DESC LIMIT 12",
        (str(row[0]), max(0, min_ts)),
    ).fetchall()
finally:
    conn.close()
for (raw,) in rows:
    if not raw:
        continue
    try:
        ev = json.loads(raw)
    except ValueError:
        continue
    msg = ev.get('message') if isinstance(ev, dict) and ev.get('type') == 'message' else None
    if not isinstance(msg, dict) or msg.get('role') != 'assistant':
        continue
    content = msg.get('content')
    parts = []
    if isinstance(content, str) and content.strip():
        parts.append(content.strip())
    elif isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get('type') == 'text':
                t = str(blk.get('text') or '').strip()
                if t:
                    parts.append(t)
    joined = '\n\n'.join(parts).strip()
    if joined:
        sys.stdout.write(joined)
        break
"#;
    let db_str = db_path.to_str()?;
    let min_str = min_timestamp_ms.to_string();
    for attempt in 0..3 {
        if attempt > 0 {
            std::thread::sleep(Duration::from_millis(150));
        }
        let out = std::process::Command::new("python3")
            .args(["-c", QUERY_PY, db_str, session_key, &min_str])
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::null())
            .output();
        if let Ok(output) = out
            && output.status.success()
        {
            let text = String::from_utf8_lossy(&output.stdout).trim().to_owned();
            if !text.is_empty() {
                return Some(text);
            }
        }
    }
    None
}

/// Parse a single SSE `data: ...` JSON payload from OpenAI-compatible `/v1/chat/completions`.
pub fn parse_sse_data(raw: &str, seen_model: &mut Option<String>) -> Option<StreamEvent> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    if trimmed == "[DONE]" {
        return Some(StreamEvent::Done {
            model: seen_model.clone(),
        });
    }
    let val: Value = serde_json::from_str(trimmed).ok()?;
    if let Some(err_msg) = val
        .get("error")
        .and_then(|e| e.get("message").and_then(|m| m.as_str()).or_else(|| e.as_str()))
    {
        return Some(StreamEvent::Error(err_msg.chars().take(300).collect()));
    }
    if let Some(m) = val.get("model").and_then(|v| v.as_str())
        && !m.is_empty()
    {
        *seen_model = Some(m.to_owned());
    }
    let choice = val.get("choices")?.get(0)?;
    if let Some(delta) = choice.get("delta") {
        if let Some(tool_calls) = delta.get("tool_calls").and_then(|t| t.as_array())
            && let Some(first_name) = tool_calls.iter().find_map(|tc| {
                tc.get("function")
                    .and_then(|f| f.get("name"))
                    .and_then(|n| n.as_str())
                    .filter(|s| !s.is_empty())
            })
        {
            return Some(StreamEvent::ToolStatus(format!("Using {first_name}…")));
        }
        if let Some(content) = delta.get("content").and_then(|c| c.as_str())
            && !content.is_empty()
        {
            return Some(StreamEvent::Delta(content.to_owned()));
        }
    }
    // Non-streaming fallback shape (`choices[0].message.content`)
    if let Some(content) = choice
        .get("message")
        .and_then(|m| m.get("content"))
        .and_then(|c| c.as_str())
        && !content.is_empty()
    {
        return Some(StreamEvent::Delta(content.to_owned()));
    }
    None
}

fn read_line_cancellable<R: BufRead>(
    reader: &mut R,
    buf: &mut Vec<u8>,
    cancel: &AtomicBool,
) -> Result<usize, String> {
    buf.clear();
    loop {
        if cancel.load(Ordering::Relaxed) {
            return Err("Cancelled.".to_owned());
        }
        match reader.read_until(b'\n', buf) {
            Ok(n) => return Ok(n),
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                ) =>
            {
                continue;
            }
            Err(e) => return Err(format!("Gateway connection interrupted: {e}")),
        }
    }
}

fn read_exact_cancellable<R: Read>(
    reader: &mut R,
    out: &mut [u8],
    cancel: &AtomicBool,
) -> Result<(), String> {
    let mut filled = 0;
    while filled < out.len() {
        if cancel.load(Ordering::Relaxed) {
            return Err("Cancelled.".to_owned());
        }
        match reader.read(&mut out[filled..]) {
            Ok(0) => return Err("Unexpected end of Gateway stream.".to_owned()),
            Ok(n) => filled += n,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                ) =>
            {
                continue;
            }
            Err(e) => return Err(format!("Gateway stream error: {e}")),
        }
    }
    Ok(())
}

/// Process incremental UTF-8 SSE bytes across arbitrary chunk boundaries.
struct SseLineParser {
    pending: Vec<u8>,
    seen_model: Option<String>,
    finished: bool,
}

impl SseLineParser {
    fn new() -> Self {
        Self {
            pending: Vec::new(),
            seen_model: None,
            finished: false,
        }
    }

    fn push<F: FnMut(StreamEvent)>(&mut self, bytes: &[u8], emit: &mut F) {
        self.pending.extend_from_slice(bytes);
        while let Some(pos) = self.pending.iter().position(|&b| b == b'\n') {
            let line_bytes: Vec<u8> = self.pending.drain(..=pos).collect();
            let line = String::from_utf8_lossy(&line_bytes);
            let trimmed = line.trim_end_matches(['\r', '\n']);
            if let Some(rest) = trimmed.strip_prefix("data:")
                && let Some(ev) = parse_sse_data(rest, &mut self.seen_model)
            {
                if matches!(ev, StreamEvent::Done { .. }) {
                    self.finished = true;
                }
                emit(ev);
            }
        }
    }

    fn finish<F: FnMut(StreamEvent)>(&mut self, emit: &mut F) {
        if !self.pending.is_empty() {
            let tail = String::from_utf8_lossy(&self.pending).into_owned();
            self.pending.clear();
            let trimmed = tail.trim();
            if let Some(rest) = trimmed.strip_prefix("data:") {
                if let Some(ev) = parse_sse_data(rest, &mut self.seen_model) {
                    if matches!(ev, StreamEvent::Done { .. }) {
                        self.finished = true;
                    }
                    emit(ev);
                }
            } else if trimmed.starts_with('{')
                && let Some(ev) = parse_sse_data(trimmed, &mut self.seen_model)
            {
                emit(ev);
            }
        }
        if !self.finished {
            self.finished = true;
            emit(StreamEvent::Done {
                model: self.seen_model.clone(),
            });
        }
    }
}

/// Stream a user message to the local loopback OpenClaw Gateway (`POST /v1/chat/completions`).
pub fn stream_chat<F: FnMut(StreamEvent)>(
    cfg: &OpenClawConfig,
    session_key: &str,
    user_text: &str,
    active_window: Option<&(String, String)>,
    cancel: Arc<AtomicBool>,
    mut on_event: F,
) {
    let addr = SocketAddr::from(([127, 0, 0, 1], cfg.port));
    let mut stream = match TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT) {
        Ok(s) => s,
        Err(_) => {
            let msg = if !cfg.installed {
                "OpenClaw is not installed yet. Open Settings → Companion to install it."
            } else {
                "OpenClaw Gateway is not running. Start it in Settings → Companion."
            };
            on_event(StreamEvent::Error(msg.to_owned()));
            return;
        }
    };
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(READ_POLL_TIMEOUT));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));

    let content = if let Some((app, title)) = active_window {
        format!("[Active window: {app} — {title}]\n\n{user_text}")
    } else {
        user_text.to_owned()
    };

    let body = json!({
        "model": "openclaw:main",
        "stream": true,
        "messages": [
            { "role": "user", "content": content }
        ]
    });
    let body_bytes = match serde_json::to_vec(&body) {
        Ok(b) => b,
        Err(e) => {
            on_event(StreamEvent::Error(format!("Failed to encode request: {e}")));
            return;
        }
    };

    let mut req = format!(
        "POST /v1/chat/completions HTTP/1.1\r\n\
         Host: 127.0.0.1:{}\r\n\
         Content-Type: application/json\r\n\
         Accept: text/event-stream\r\n\
         Connection: close\r\n\
         x-openclaw-session-key: {}\r\n\
         Content-Length: {}\r\n",
        cfg.port,
        session_key,
        body_bytes.len()
    );
    if !cfg.token.is_empty() {
        req.push_str(&format!("Authorization: Bearer {}\r\n", cfg.token));
    }
    req.push_str("\r\n");

    let mut wire = req.into_bytes();
    wire.extend_from_slice(&body_bytes);
    if let Err(e) = stream.write_all(&wire) {
        on_event(StreamEvent::Error(format!("Could not send message to Gateway: {e}")));
        return;
    }

    let mut reader = BufReader::new(stream);
    let mut line = Vec::new();
    let status_code = match read_line_cancellable(&mut reader, &mut line, &cancel) {
        Ok(0) => {
            on_event(StreamEvent::Error("OpenClaw Gateway closed the connection.".to_owned()));
            return;
        }
        Ok(_) => {
            let status_line = String::from_utf8_lossy(&line);
            status_line
                .split_whitespace()
                .nth(1)
                .and_then(|s| s.parse::<u16>().ok())
                .unwrap_or(0)
        }
        Err(err) => {
            on_event(StreamEvent::Error(err));
            return;
        }
    };

    let mut chunked = false;
    loop {
        match read_line_cancellable(&mut reader, &mut line, &cancel) {
            Ok(0) => break,
            Ok(_) => {
                if line == b"\r\n" || line == b"\n" {
                    break;
                }
                let header = String::from_utf8_lossy(&line);
                if let Some((name, val)) = header.split_once(':')
                    && name.trim().eq_ignore_ascii_case("transfer-encoding")
                    && val.to_ascii_lowercase().contains("chunked")
                {
                    chunked = true;
                }
            }
            Err(err) => {
                on_event(StreamEvent::Error(err));
                return;
            }
        }
    }

    if status_code != 200 {
        let mut err_buf = vec![0u8; MAX_ERROR_BODY_BYTES];
        let n = reader.read(&mut err_buf).unwrap_or(0);
        let snippet = String::from_utf8_lossy(&err_buf[..n]);
        let extracted = serde_json::from_str::<Value>(&snippet)
            .ok()
            .and_then(|v| {
                v.get("error")
                    .and_then(|e| e.get("message").and_then(|m| m.as_str()).or_else(|| e.as_str()))
                    .map(ToOwned::to_owned)
            });
        let friendly = match status_code {
            401 | 403 => "OpenClaw Gateway rejected authentication. Restart Gateway in Settings → Companion.".to_owned(),
            404 => "Chat completions endpoint is disabled on this Gateway. Sync OpenClaw in Settings → Companion.".to_owned(),
            _ => extracted.unwrap_or_else(|| {
                format!(
                    "OpenClaw Gateway returned HTTP {status_code}. Check model sign-in in Settings → Companion."
                )
            }),
        };
        on_event(StreamEvent::Error(friendly.chars().take(320).collect()));
        return;
    }

    let started_at_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
        .saturating_sub(1_000);

    let mut parser = SseLineParser::new();
    let mut total_bytes = 0usize;
    let mut seen_any_delta = false;
    let mut replacement_error_hit = false;

    if chunked {
        loop {
            match read_line_cancellable(&mut reader, &mut line, &cancel) {
                Ok(0) => break,
                Ok(_) => {
                    let size_str = String::from_utf8_lossy(&line);
                    let hex = size_str.split(';').next().unwrap_or("").trim();
                    if hex.is_empty() {
                        continue;
                    }
                    let Ok(chunk_len) = usize::from_str_radix(hex, 16) else {
                        on_event(StreamEvent::Error("Invalid chunked stream from Gateway.".to_owned()));
                        return;
                    };
                    if chunk_len == 0 {
                        break;
                    }
                    if total_bytes.saturating_add(chunk_len) > MAX_STREAM_BYTES {
                        on_event(StreamEvent::Error("Gateway response exceeded size limit.".to_owned()));
                        return;
                    }
                    let mut chunk = vec![0u8; chunk_len];
                    if let Err(err) = read_exact_cancellable(&mut reader, &mut chunk, &cancel) {
                        on_event(StreamEvent::Error(err));
                        return;
                    }
                    total_bytes += chunk_len;
                    parser.push(&chunk, &mut |ev| {
                        if replacement_error_hit {
                            return;
                        }
                        match ev {
                            StreamEvent::Error(ref msg) if is_append_only_stream_error(msg) => {
                                replacement_error_hit = true;
                            }
                            StreamEvent::Delta(piece) => {
                                seen_any_delta = true;
                                on_event(StreamEvent::Delta(piece));
                            }
                            other => on_event(other),
                        }
                    });
                    // Consume trailing CRLF after chunk payload
                    let _ = read_line_cancellable(&mut reader, &mut line, &cancel);
                    if replacement_error_hit {
                        break;
                    }
                    if parser.finished {
                        return;
                    }
                }
                Err(err) => {
                    on_event(StreamEvent::Error(err));
                    return;
                }
            }
        }
    } else {
        let mut buf = [0u8; 4096];
        loop {
            if cancel.load(Ordering::Relaxed) {
                on_event(StreamEvent::Error("Cancelled.".to_owned()));
                return;
            }
            match reader.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    total_bytes = total_bytes.saturating_add(n);
                    if total_bytes > MAX_STREAM_BYTES {
                        on_event(StreamEvent::Error("Gateway response exceeded size limit.".to_owned()));
                        return;
                    }
                    parser.push(&buf[..n], &mut |ev| {
                        if replacement_error_hit {
                            return;
                        }
                        match ev {
                            StreamEvent::Error(ref msg) if is_append_only_stream_error(msg) => {
                                replacement_error_hit = true;
                            }
                            StreamEvent::Delta(piece) => {
                                seen_any_delta = true;
                                on_event(StreamEvent::Delta(piece));
                            }
                            other => on_event(other),
                        }
                    });
                    if replacement_error_hit {
                        break;
                    }
                    if parser.finished {
                        return;
                    }
                }
                Err(e)
                    if matches!(
                        e.kind(),
                        std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                    ) =>
                {
                    continue;
                }
                Err(e) => {
                    on_event(StreamEvent::Error(format!("Gateway stream error: {e}")));
                    return;
                }
            }
        }
    }

    if !replacement_error_hit {
        parser.finish(&mut |ev| {
            if replacement_error_hit {
                return;
            }
            match ev {
                StreamEvent::Error(ref msg) if is_append_only_stream_error(msg) => {
                    replacement_error_hit = true;
                }
                StreamEvent::Delta(piece) => {
                    seen_any_delta = true;
                    on_event(StreamEvent::Delta(piece));
                }
                other => on_event(other),
            }
        });
    }

    if replacement_error_hit {
        if let Some(recovered) =
            recover_last_assistant_reply(&cfg.state_dir, session_key, started_at_ms)
        {
            on_event(StreamEvent::Replace(recovered));
            on_event(StreamEvent::Done {
                model: parser.seen_model.clone(),
            });
        } else if seen_any_delta {
            on_event(StreamEvent::Done {
                model: parser.seen_model.clone(),
            });
        } else {
            on_event(StreamEvent::Error(
                "The assistant restarted its reply mid-stream. Please try again.".to_owned(),
            ));
        }
    }
}

/// Convert a safe Markdown subset to valid Pango markup (XML-escaped, supporting nested
/// bold/italic/inline-code, clickable `<a href="...">` links, and breathable list/paragraph spacing).
pub fn markdown_to_pango(input: &str) -> String {
    let mut out = String::with_capacity(input.len() + 64);
    let mut in_fence = false;
    let lines: Vec<&str> = input.lines().collect();
    let mut prev_blank = false;
    let mut prev_list_item = false;

    for raw in &lines {
        let trimmed = raw.trim();
        if trimmed.starts_with("```") {
            in_fence = !in_fence;
            continue;
        }
        if !in_fence && trimmed.is_empty() {
            if !out.is_empty() && !prev_blank {
                out.push_str("\n<span size=\"5500\"> </span>\n");
                prev_blank = true;
                prev_list_item = false;
            }
            continue;
        }
        let is_list = !in_fence && (strip_bullet(raw).is_some() || is_numbered_item(raw));
        if !out.is_empty() && !prev_blank {
            if is_list || prev_list_item {
                out.push_str("\n<span size=\"4000\"> </span>\n");
            } else {
                out.push('\n');
            }
        }
        prev_blank = false;
        prev_list_item = is_list;

        if in_fence {
            out.push_str("<tt>");
            out.push_str(&glib::markup_escape_text(raw));
            out.push_str("</tt>");
            continue;
        }
        if let Some(heading) = strip_heading(raw) {
            out.push_str("<b>");
            out.push_str(&render_inline_pango(heading));
            out.push_str("</b>");
        } else if let Some((prefix, body)) = strip_bullet(raw) {
            out.push_str(&glib::markup_escape_text(prefix));
            out.push_str(&render_inline_pango(body));
        } else {
            out.push_str(&render_inline_pango(raw));
        }
    }
    out
}

fn is_numbered_item(line: &str) -> bool {
    let trimmed = line.trim_start();
    let digits = trimmed.bytes().take_while(|b| b.is_ascii_digit()).count();
    digits > 0 && digits <= 3 && trimmed[digits..].starts_with(". ")
}

fn strip_heading(line: &str) -> Option<&str> {
    let trimmed = line.trim_start();
    let hashes = trimmed.bytes().take_while(|&b| b == b'#').count();
    if (1..=3).contains(&hashes) {
        let rest = &trimmed[hashes..];
        if let Some(title) = rest.strip_prefix(' ') {
            let t = title.trim();
            if !t.is_empty() {
                return Some(t);
            }
        }
    }
    None
}

fn strip_bullet(line: &str) -> Option<(&'static str, &str)> {
    let trimmed = line.trim_start();
    for marker in ["- ", "* ", "+ "] {
        if let Some(body) = trimmed.strip_prefix(marker) {
            return Some(("  • ", body));
        }
    }
    None
}

fn is_safe_http_url(url: &str) -> bool {
    (url.starts_with("https://") || url.starts_with("http://"))
        && url.len() > 10
        && !url.chars().any(|c| c.is_whitespace() || c.is_control())
}

fn find_closing_single_star(chars: &[char], start: usize) -> Option<usize> {
    let len = chars.len();
    let mut j = start;
    while j < len {
        if chars[j] == '`' {
            if let Some(end) = ((j + 1)..len).find(|&k| chars[k] == '`') {
                j = end + 1;
                continue;
            }
        }
        if chars[j] == '*' {
            // Skip `**` bold delimiters inside an italic span so `*(foo **bar** baz).*` parses cleanly.
            if j + 1 < len && chars[j + 1] == '*' {
                j += 2;
                continue;
            }
            if j > start && chars[j - 1] != ' ' {
                return Some(j);
            }
        }
        j += 1;
    }
    None
}

fn find_closing_double_star(chars: &[char], start: usize) -> Option<usize> {
    let len = chars.len();
    let mut j = start;
    while j + 1 < len {
        if chars[j] == '`' {
            if let Some(end) = ((j + 1)..len).find(|&k| chars[k] == '`') {
                j = end + 1;
                continue;
            }
        }
        if chars[j] == '*' && chars[j + 1] == '*' {
            return Some(j);
        }
        j += 1;
    }
    None
}

fn render_inline_pango(text: &str) -> String {
    render_inline_pango_depth(text, 0)
}

fn render_inline_pango_depth(text: &str, depth: u8) -> String {
    if depth >= 4 {
        return glib::markup_escape_text(text).into();
    }
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut i = 0;
    let mut out = String::with_capacity(text.len() + 24);

    while i < len {
        // Inline code: `...`
        if chars[i] == '`'
            && let Some(end) = ((i + 1)..len).find(|&j| chars[j] == '`')
            && end > i + 1
        {
            let slice: String = chars[(i + 1)..end].iter().collect();
            out.push_str("<tt>");
            out.push_str(&glib::markup_escape_text(&slice));
            out.push_str("</tt>");
            i = end + 1;
            continue;
        }

        // Markdown link: [label](https://...)
        if chars[i] == '['
            && let Some(close_br) = ((i + 1)..len).find(|&j| chars[j] == ']')
            && close_br > i + 1
            && close_br + 1 < len
            && chars[close_br + 1] == '('
            && let Some(close_par) = ((close_br + 2)..len).find(|&j| chars[j] == ')')
        {
            let label: String = chars[(i + 1)..close_br].iter().collect();
            let url: String = chars[(close_br + 2)..close_par].iter().collect();
            let trimmed_url = url.trim();
            if is_safe_http_url(trimmed_url) {
                out.push_str("<a href=\"");
                out.push_str(&glib::markup_escape_text(trimmed_url));
                out.push_str("\">");
                out.push_str(&render_inline_pango_depth(&label, depth + 1));
                out.push_str("</a>");
                i = close_par + 1;
                continue;
            }
        }

        // Angle-bracket autolink: <https://...>
        if chars[i] == '<'
            && let Some(close_ang) = ((i + 1)..len).find(|&j| chars[j] == '>')
            && close_ang > i + 8
        {
            let candidate: String = chars[(i + 1)..close_ang].iter().collect();
            if is_safe_http_url(&candidate) {
                let esc = glib::markup_escape_text(&candidate);
                out.push_str("<a href=\"");
                out.push_str(&esc);
                out.push_str("\">");
                out.push_str(&esc);
                out.push_str("</a>");
                i = close_ang + 1;
                continue;
            }
        }

        // Bare URL: https://... or http://...
        if chars[i] == 'h' && (i == 0 || !chars[i - 1].is_alphanumeric()) {
            let mut end = i;
            while end < len
                && !chars[end].is_whitespace()
                && !matches!(chars[end], '<' | '>' | '"' | '\'')
            {
                end += 1;
            }
            while end > i
                && matches!(
                    chars[end - 1],
                    '.' | ',' | ';' | ':' | '!' | '?' | ')' | ']' | '}'
                )
            {
                end -= 1;
            }
            if end > i + 10 {
                let candidate: String = chars[i..end].iter().collect();
                if is_safe_http_url(&candidate) {
                    let esc = glib::markup_escape_text(&candidate);
                    out.push_str("<a href=\"");
                    out.push_str(&esc);
                    out.push_str("\">");
                    out.push_str(&esc);
                    out.push_str("</a>");
                    i = end;
                    continue;
                }
            }
        }

        // Bold + Italic: ***...***
        if i + 2 < len
            && chars[i] == '*'
            && chars[i + 1] == '*'
            && chars[i + 2] == '*'
            && let Some(end) = ((i + 3)..len.saturating_sub(2))
                .find(|&j| chars[j] == '*' && chars[j + 1] == '*' && chars[j + 2] == '*')
            && end > i + 3
        {
            let slice: String = chars[(i + 3)..end].iter().collect();
            out.push_str("<b><i>");
            out.push_str(&render_inline_pango_depth(&slice, depth + 1));
            out.push_str("</i></b>");
            i = end + 3;
            continue;
        }

        // Bold: **...**
        if i + 1 < len
            && chars[i] == '*'
            && chars[i + 1] == '*'
            && let Some(end) = find_closing_double_star(&chars, i + 2)
            && end > i + 2
        {
            let slice: String = chars[(i + 2)..end].iter().collect();
            out.push_str("<b>");
            out.push_str(&render_inline_pango_depth(&slice, depth + 1));
            out.push_str("</b>");
            i = end + 2;
            continue;
        }

        // Italic: *...*
        if chars[i] == '*'
            && (i + 1 < len && chars[i + 1] != '*' && chars[i + 1] != ' ')
            && let Some(end) = find_closing_single_star(&chars, i + 1)
            && end > i + 1
        {
            let slice: String = chars[(i + 1)..end].iter().collect();
            out.push_str("<i>");
            out.push_str(&render_inline_pango_depth(&slice, depth + 1));
            out.push_str("</i>");
            i = end + 1;
            continue;
        }

        let mut buf = [0u8; 4];
        let s = chars[i].encode_utf8(&mut buf);
        out.push_str(&glib::markup_escape_text(s));
        i += 1;
    }
    out
}

/// Structured segment of an assistant reply so fenced code blocks can render with inline copy buttons.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum MessageBlock {
    Prose(String),
    Code { lang: String, code: String },
}

/// Split an assistant reply into alternating prose and fenced code blocks.
pub fn parse_message_blocks(text: &str) -> Vec<MessageBlock> {
    let mut blocks = Vec::new();
    let mut prose_lines: Vec<&str> = Vec::new();
    let mut in_code = false;
    let mut code_lang = String::new();
    let mut code_lines: Vec<&str> = Vec::new();

    for line in text.lines() {
        let trimmed = line.trim_start();
        if let Some(rest) = trimmed.strip_prefix("```") {
            if in_code {
                blocks.push(MessageBlock::Code {
                    lang: std::mem::take(&mut code_lang),
                    code: code_lines.join("\n"),
                });
                code_lines.clear();
                in_code = false;
            } else {
                let prose = prose_lines.join("\n").trim().to_owned();
                if !prose.is_empty() {
                    blocks.push(MessageBlock::Prose(prose));
                }
                prose_lines.clear();
                code_lang = rest.trim().to_owned();
                in_code = true;
            }
            continue;
        }
        if in_code {
            code_lines.push(line);
        } else {
            prose_lines.push(line);
        }
    }

    if in_code && !code_lines.is_empty() {
        blocks.push(MessageBlock::Code {
            lang: code_lang,
            code: code_lines.join("\n"),
        });
    } else {
        let prose = prose_lines.join("\n").trim().to_owned();
        if !prose.is_empty() {
            blocks.push(MessageBlock::Prose(prose));
        }
    }
    blocks
}

/// Extract clean `http://` / `https://` URLs from a prose segment (deduplicated, order-preserving).
pub fn extract_urls(text: &str) -> Vec<String> {
    let mut urls = Vec::new();
    for raw in text.split_whitespace() {
        // Strip leading markdown link/quote punctuation such as `(`, `[`, `<`, `"`, `'`, `` ` ``
        let cleaned_start = raw.trim_start_matches(['(', '[', '<', '"', '\'', '`']);
        // Handle markdown `[label](https://...)` inline links
        let candidate = if let Some(idx) = cleaned_start.find("https://") {
            &cleaned_start[idx..]
        } else if let Some(idx) = cleaned_start.find("http://") {
            &cleaned_start[idx..]
        } else {
            continue;
        };
        let url = candidate
            .split(['"', '\'', '>', '`'])
            .next()
            .unwrap_or(candidate)
            .trim_end_matches(['.', ',', ';', ':', '!', '?', ')', ']', '}']);
        if (url.starts_with("https://") || url.starts_with("http://"))
            && url.len() > 10
            && !urls.iter().any(|u| u == url)
        {
            urls.push(url.to_owned());
        }
    }
    urls
}

/// Extract multi-word or flag-bearing inline backtick commands (e.g. `` `systemctl --user restart foo` ``)
/// from prose so users can copy inline shell commands with one click even when the model skips code fences.
pub fn extract_inline_commands(text: &str) -> Vec<String> {
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut i = 0;
    let mut items = Vec::new();
    while i < len {
        if chars[i] == '`'
            && let Some(end) = ((i + 1)..len).find(|&j| chars[j] == '`')
            && end > i + 1
        {
            let slice: String = chars[(i + 1)..end].iter().collect();
            let trimmed = slice.trim();
            let looks_copyable = trimmed.len() >= 8
                && (trimmed.contains(' ')
                    || trimmed.starts_with("http://")
                    || trimmed.starts_with("https://")
                    || trimmed.starts_with("~/")
                    || trimmed.starts_with('/'));
            if looks_copyable && !items.iter().any(|s| s == trimmed) {
                items.push(trimmed.to_owned());
            }
            i = end + 1;
            continue;
        }
        i += 1;
    }
    items
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slash_commands_are_strictly_leading_slash_never_natural_language() {
        assert_eq!(parse_slash_command("/openclaw"), Some(SlashCommand::OpenControlUi));
        assert_eq!(parse_slash_command("  /TUI "), Some(SlashCommand::OpenTui));
        assert_eq!(parse_slash_command("/ui"), Some(SlashCommand::OpenControlUi));
        assert_eq!(parse_slash_command("/new"), Some(SlashCommand::NewSession));
        assert_eq!(parse_slash_command("/stop"), Some(SlashCommand::Stop));
        assert_eq!(parse_slash_command("/help"), Some(SlashCommand::Help));
        assert_eq!(
            parse_slash_command("/mystery"),
            Some(SlashCommand::Unknown("/mystery".into()))
        );
        // Natural language must NEVER be intercepted!
        assert_eq!(parse_slash_command("remember I like tea"), None);
        assert_eq!(parse_slash_command("open Spotify"), None);
        assert_eq!(parse_slash_command("less jokes"), None);
        assert_eq!(parse_slash_command("please open /etc/hosts"), None);
    }

    #[test]
    fn session_key_validation_rejects_reserved_namespaces() {
        assert!(is_valid_session_key("agent:main:zen-companion-1234567890"));
        assert!(!is_valid_session_key("agent:main:subagent:foo"));
        assert!(!is_valid_session_key("agent:main:cron:daily"));
        assert!(!is_valid_session_key("agent:main:acp:1"));
        assert!(!is_valid_session_key("other:main:foo"));
        assert!(!is_valid_session_key("agent:main:bad space"));
        assert_eq!(
            session_short_id("agent:main:zen-companion-abcdef1234"),
            "abcdef"
        );
    }

    #[test]
    fn sse_parser_handles_split_chunks_deltas_tools_and_done() {
        let mut parser = SseLineParser::new();
        let mut events = Vec::new();
        let part1 = b"data: {\"model\":\"gpt-5\",\"choices\":[{\"delta\":{\"tool_calls\":[{\"function\":{\"name\":\"set_output_volume\"}}]}}]}\n\ndata: {\"model\":\"gpt-5\",\"choices\":[{\"delta\":{\"con";
        let part2 = b"tent\":\"30%. Indoor voice.\"}}]}\n\ndata: [DONE]\n\n";
        parser.push(part1, &mut |e| events.push(e));
        parser.push(part2, &mut |e| events.push(e));
        parser.finish(&mut |e| events.push(e));

        assert_eq!(
            events,
            vec![
                StreamEvent::ToolStatus("Using set_output_volume…".into()),
                StreamEvent::Delta("30%. Indoor voice.".into()),
                StreamEvent::Done {
                    model: Some("gpt-5".into())
                },
            ]
        );
    }

    #[test]
    fn markdown_to_pango_escapes_xml_and_formats_subset() {
        let md = "# Title\n- Use **bold**, *italic*, and `a < b & c`\n```\nx < y\n```";
        let markup = markdown_to_pango(md);
        assert!(markup.contains("<b>Title</b>"));
        assert!(markup.contains("  • Use <b>bold</b>, <i>italic</i>, and <tt>a &lt; b &amp; c</tt>"));
        assert!(markup.contains("<tt>x &lt; y</tt>"));
        // Verify Pango actually parses our output without error.
        pango::parse_markup(&markup, '\0').expect("valid Pango markup");
    }

    #[test]
    fn parse_message_blocks_and_extract_copyables() {
        let reply = "Check https://archlinux.org/packages/ or run `sudo pacman -Syu`.\n\n```bash\nsystemctl --user restart kanso-shell\n```\nDone.";
        let blocks = parse_message_blocks(reply);
        assert_eq!(
            blocks,
            vec![
                MessageBlock::Prose("Check https://archlinux.org/packages/ or run `sudo pacman -Syu`.".into()),
                MessageBlock::Code {
                    lang: "bash".into(),
                    code: "systemctl --user restart kanso-shell".into(),
                },
                MessageBlock::Prose("Done.".into()),
            ]
        );
        assert_eq!(
            extract_urls("See [docs](https://docs.openclaw.ai/guide) and https://example.com/a."),
            vec![
                "https://docs.openclaw.ai/guide".to_owned(),
                "https://example.com/a".to_owned()
            ]
        );
        assert_eq!(
            extract_inline_commands("Run `sudo pacman -Syu` or edit `/etc/fstab`, not `foo`."),
            vec!["sudo pacman -Syu".to_owned(), "/etc/fstab".to_owned()]
        );
    }

    #[test]
    fn config_reads_loopback_port_and_token_from_state_dir() {
        let tmp = std::env::temp_dir().join(format!("kanso-oc-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let state = tmp.join(".local/state/kanso/openclaw");
        let install = tmp.join(".local/share/kanso/openclaw");
        fs::create_dir_all(&state).expect("state");
        fs::create_dir_all(&install).expect("install");
        fs::write(
            state.join("openclaw.json"),
            r#"{"gateway":{"port":19999,"controlUi":{"basePath":"/claw"}}}"#,
        )
        .expect("cfg");
        fs::write(state.join("gateway-token"), "secret-token-value\n").expect("tok");
        fs::write(install.join("receipt.json"), "{}").expect("receipt");

        let cfg = OpenClawConfig::load_from_home(&tmp);
        assert_eq!(cfg.port, 19999);
        assert_eq!(cfg.control_base, "/claw");
        assert_eq!(cfg.token, "secret-token-value");
        assert!(cfg.installed);
        assert_eq!(
            cfg.control_ui_url("agent:main:zen-companion-abc"),
            "http://127.0.0.1:19999/claw?session=agent:main:zen-companion-abc"
        );

        let key = load_or_create_session(&state);
        assert!(is_valid_session_key(&key));
        assert_eq!(load_or_create_session(&state), key);

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn stream_chat_sends_session_and_auth_headers_and_decodes_chunked_sse() {
        use std::net::TcpListener;

        let listener = TcpListener::bind(("127.0.0.1", 0)).expect("bind loopback");
        let port = listener.local_addr().expect("addr").port();

        let server = std::thread::spawn(move || {
            let (mut sock, _) = listener.accept().expect("accept");
            let mut req_bytes = Vec::new();
            let mut buf = [0u8; 4096];
            loop {
                let n = sock.read(&mut buf).expect("read req");
                if n == 0 {
                    break;
                }
                req_bytes.extend_from_slice(&buf[..n]);
                if let Some(hdr_end) = req_bytes.windows(4).position(|w| w == b"\r\n\r\n") {
                    let hdr = String::from_utf8_lossy(&req_bytes[..hdr_end]);
                    let expected = hdr
                        .lines()
                        .find_map(|l| {
                            let (k, v) = l.split_once(':')?;
                            k.trim()
                                .eq_ignore_ascii_case("content-length")
                                .then(|| v.trim().parse::<usize>().ok())
                                .flatten()
                        })
                        .unwrap_or(0);
                    if req_bytes.len() >= hdr_end + 4 + expected {
                        break;
                    }
                }
            }
            let req_text = String::from_utf8_lossy(&req_bytes).into_owned();
            let sse = "data: {\"model\":\"openclaw-test\",\"choices\":[{\"delta\":{\"content\":\"Hello \"}}]}\n\n\
                       data: {\"model\":\"openclaw-test\",\"choices\":[{\"delta\":{\"content\":\"Zen!\"}}]}\n\n\
                       data: [DONE]\n\n";
            let chunk_header = format!("{:x}\r\n", sse.len());
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n\
                 {chunk_header}{sse}\r\n0\r\n\r\n"
            );
            sock.write_all(resp.as_bytes()).expect("write resp");
            req_text
        });

        let cfg = OpenClawConfig {
            state_dir: PathBuf::from("/tmp"),
            install_root: PathBuf::from("/tmp"),
            port,
            control_base: DEFAULT_CONTROL_BASE.into(),
            token: "tok-123".into(),
            installed: true,
        };
        let cancel = Arc::new(AtomicBool::new(false));
        let mut events = Vec::new();
        stream_chat(
            &cfg,
            "agent:main:zen-companion-test1",
            "Hi there",
            Some(&("kitty".into(), "Terminal".into())),
            cancel,
            |ev| events.push(ev),
        );

        let req_text = server.join().expect("server join");
        assert!(req_text.contains("POST /v1/chat/completions HTTP/1.1"));
        assert!(req_text.contains("x-openclaw-session-key: agent:main:zen-companion-test1"));
        assert!(req_text.contains("Authorization: Bearer tok-123"));
        assert!(req_text.contains("[Active window: kitty — Terminal]"));
        assert_eq!(
            events,
            vec![
                StreamEvent::Delta("Hello ".into()),
                StreamEvent::Delta("Zen!".into()),
                StreamEvent::Done {
                    model: Some("openclaw-test".into())
                }
            ]
        );
    }

    #[test]
    fn stream_chat_recovers_final_reply_on_append_only_replacement_error() {
        use std::net::TcpListener;

        let tmp = std::env::temp_dir().join(format!("kanso-oc-recover-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let db_dir = tmp.join("agents/main/agent");
        fs::create_dir_all(&db_dir).expect("db dir");
        let db_path = db_dir.join("openclaw-agent.sqlite");

        let now_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("time")
            .as_millis() as u64;
        let setup_py = r#"import json, sqlite3, sys
db_path, now_ms = sys.argv[1], int(sys.argv[2])
conn = sqlite3.connect(db_path)
conn.execute('CREATE TABLE session_nodes (session_key TEXT PRIMARY KEY, current_session_id TEXT NOT NULL)')
conn.execute('CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL, event_json TEXT, created_at INTEGER NOT NULL, message_role TEXT)')
conn.execute('INSERT INTO session_nodes VALUES (?, ?)', ('agent:main:zen-companion-rec1', 'sid-1'))
ev = {'type': 'message', 'message': {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': 'internal'}, {'type': 'text', 'text': 'Volume set to 35%.'}]}}
conn.execute('INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?)', ('sid-1', 5, json.dumps(ev), now_ms + 50, 'assistant'))
conn.commit()
conn.close()
"#;
        let status = std::process::Command::new("python3")
            .args([
                "-c",
                setup_py,
                db_path.to_str().expect("db str"),
                &now_ms.to_string(),
            ])
            .status()
            .expect("create sqlite fixture");
        assert!(status.success());

        let listener = TcpListener::bind(("127.0.0.1", 0)).expect("bind loopback");
        let port = listener.local_addr().expect("addr").port();
        let server = std::thread::spawn(move || {
            let (mut sock, _) = listener.accept().expect("accept");
            let mut buf = [0u8; 4096];
            let _ = sock.read(&mut buf);
            let sse = "data: {\"model\":\"openclaw-test\",\"choices\":[{\"delta\":{\"content\":\"Partial \"}}]}\n\n\
                       data: {\"error\":{\"message\":\"Assistant output cannot be represented as an append-only response stream.\",\"type\":\"api_error\"}}\n\n\
                       data: [DONE]\n\n";
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\n\r\n{sse}",
                sse.len()
            );
            sock.write_all(resp.as_bytes()).expect("write resp");
        });

        let cfg = OpenClawConfig {
            state_dir: tmp.clone(),
            install_root: tmp.clone(),
            port,
            control_base: DEFAULT_CONTROL_BASE.into(),
            token: String::new(),
            installed: true,
        };
        let mut events = Vec::new();
        stream_chat(
            &cfg,
            "agent:main:zen-companion-rec1",
            "Set volume to 35%",
            None,
            Arc::new(AtomicBool::new(false)),
            |ev| events.push(ev),
        );
        server.join().expect("join");
        let _ = fs::remove_dir_all(&tmp);

        assert!(is_append_only_stream_error(
            "Assistant output cannot be represented as an append-only response stream."
        ));
        assert_eq!(
            events,
            vec![
                StreamEvent::Delta("Partial ".into()),
                StreamEvent::Replace("Volume set to 35%.".into()),
                StreamEvent::Done {
                    model: Some("openclaw-test".into())
                }
            ]
        );
    }

    #[test]
    fn markdown_handles_nested_styles_links_and_valid_pango_xml() {
        let md = "1. **QEMU VM (`qemu-system-x86_64`)**: Running.\n\
                  - **Arch Wiki**: <https://wiki.archlinux.org/title/Hyprland#Monitors>\n\
                  - See [Hyprland docs](https://wiki.hypr.land) or https://archlinux.org.\n\n\
                  *(Your current connected display is **eDP-1** running at 1920x1080@60Hz).*";
        let markup = markdown_to_pango(md);
        assert!(markup.contains("<b>QEMU VM (<tt>qemu-system-x86_64</tt>)</b>"));
        assert!(markup.contains(
            "<a href=\"https://wiki.archlinux.org/title/Hyprland#Monitors\">https://wiki.archlinux.org/title/Hyprland#Monitors</a>"
        ));
        assert!(markup.contains("<a href=\"https://wiki.hypr.land\">Hyprland docs</a>"));
        assert!(markup.contains("<a href=\"https://archlinux.org\">https://archlinux.org</a>."));
        assert!(markup.contains("<i>(Your current connected display is <b>eDP-1</b> running at 1920x1080@60Hz).</i>"));
        // GtkLabel strips `<a href="...">` / `</a>` before delegating to Pango; verify the remaining XML is valid Pango markup.
        let mut pango_only = markup.replace("</a>", "");
        while let Some(start) = pango_only.find("<a href=\"") {
            let end = pango_only[start..].find('>').expect("closing >") + start + 1;
            pango_only.replace_range(start..end, "");
        }
        assert!(pango::parse_markup(&pango_only, '\0').is_ok());
    }

    #[test]
    fn session_naming_and_pending_exec_approvals_reader() {
        assert_eq!(session_short_id("agent:main:co-a1b2c3"), "a1b2c3");
        assert_eq!(
            derive_session_label("Your fan is spinning loud because of QEMU."),
            Some("Your fan is".into())
        );
        assert_eq!(
            derive_session_label("```bash\nls -la\n```\nHere is your disk summary."),
            Some("Here is your".into())
        );

        let tmp = std::env::temp_dir().join(format!("kanso-oc-ap-{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let state_dir = tmp.join("state");
        fs::create_dir_all(&state_dir).expect("state dir");
        let db_path = state_dir.join("openclaw.sqlite");

        let now_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("time")
            .as_millis() as u64;
        let setup_py = r#"import json, sqlite3, sys
db_path, exp_ms = sys.argv[1], int(sys.argv[2])
conn = sqlite3.connect(db_path)
conn.execute('CREATE TABLE operator_approvals (approval_id TEXT PRIMARY KEY, kind TEXT, status TEXT, presentation_json TEXT, source_session_key TEXT, created_at_ms INTEGER, expires_at_ms INTEGER)')
conn.execute('INSERT INTO operator_approvals VALUES (?, ?, ?, ?, ?, ?, ?)', (
    'ap-1', 'exec', 'pending',
    json.dumps({'kind': 'exec', 'commandText': 'mv ~/Downloads/old.zip ~/Downloads/Archive/', 'cwd': '/tmp/test-cwd'}),
    'agent:main:co-a1b2c3', exp_ms - 60000, exp_ms + 60000
))
conn.commit()
conn.close()
"#;
        let st = std::process::Command::new("python3")
            .args([
                "-c",
                setup_py,
                db_path.to_str().expect("db str"),
                &now_ms.to_string(),
            ])
            .status()
            .expect("sqlite setup");
        assert!(st.success());

        assert!(approval_db_stamp(&tmp).is_some());
        let pending = read_pending_exec_approvals(&tmp, "agent:main:co-a1b2c3");
        assert_eq!(pending.len(), 1);
        assert_eq!(pending[0].id, "ap-1");
        assert_eq!(pending[0].command, "mv ~/Downloads/old.zip ~/Downloads/Archive/");
        assert_eq!(pending[0].cwd, "/tmp/test-cwd");
        assert!(read_pending_exec_approvals(&tmp, "agent:main:co-other1").is_empty());

        let _ = fs::remove_dir_all(&tmp);
    }
}
