//! Notification store, HTML plain-text sanitizer, and `org.freedesktop.Notifications` D-Bus daemon.

use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::fs;
use std::path::Path;
use std::rc::Rc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use glib::prelude::*;
use serde::Serialize;

use crate::platform::hyprland::{HyprClient, HyprlandClient, dispatcher_call};
use crate::state::switcher::selector;

pub const NOTIF_BUS_NAME: &str = "org.freedesktop.Notifications";
pub const NOTIF_OBJ_PATH: &str = "/org/freedesktop/Notifications";
pub const SHELL_BUS_NAME: &str = "org.kanso_os.Shell";
pub const SHELL_OBJ_PATH: &str = "/org/kanso_os/Shell";

pub const DEFAULT_DURATION_MS: u32 = 4500;
pub const MIN_DURATION_MS: u32 = 1000;
pub const MAX_DURATION_MS: u32 = 30000;
pub const MAX_EXPIRE_TIMEOUT_MS: i32 = 86_400_000;
pub const MAX_HISTORY: usize = 64;
pub const MAX_PLAIN_TEXT_CHARS: usize = 8192;
pub const MAX_ACTIONS: usize = 8;

/// Notification close reasons defined by the Desktop Notifications Specification.
pub const REASON_EXPIRED: u32 = 1;
pub const REASON_DISMISSED: u32 = 2;
pub const REASON_CLOSED: u32 = 3;

const NOTIF_XML: &str = r#"<node>
<interface name="org.freedesktop.Notifications">
 <method name="GetCapabilities"><arg type="as" direction="out"/></method>
 <method name="GetServerInformation"><arg type="s" direction="out"/><arg type="s" direction="out"/><arg type="s" direction="out"/><arg type="s" direction="out"/></method>
 <method name="Notify"><arg type="s" direction="in"/><arg type="u" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="as" direction="in"/><arg type="a{sv}" direction="in"/><arg type="i" direction="in"/><arg type="u" direction="out"/></method>
 <method name="CloseNotification"><arg type="u" direction="in"/></method>
 <signal name="NotificationClosed"><arg type="u"/><arg type="u"/></signal>
 <signal name="ActionInvoked"><arg type="u"/><arg type="s"/></signal>
</interface>
</node>"#;

const SHELL_XML: &str = r#"<node>
<interface name="org.kanso_os.Shell">
 <method name="GetState"><arg type="b" direction="out"/><arg type="u" direction="out"/></method>
 <method name="SetDnd"><arg type="b" direction="in"/></method>
 <method name="SetDuration"><arg type="u" direction="in"/></method>
 <method name="Inspect"><arg type="s" direction="out"/></method>
 <method name="ClearHistory"/>
</interface>
</node>"#;

/// Strips HTML markup and decodes character references into normalized plain text.
///
/// Limits input scanning to 8192 Unicode scalar values, treats `<br>`, `<p>`, and `<div>`
/// boundaries as newlines, flushes any trailing unterminated text at EOF, and collapses
/// intra-line whitespace runs.
pub fn plain_text(raw: &str) -> String {
    let limited: String = raw.chars().take(MAX_PLAIN_TEXT_CHARS).collect();
    let mut out = String::with_capacity(limited.len());
    let chars: Vec<char> = limited.chars().collect();
    let mut i = 0;

    while i < chars.len() {
        if chars[i] == '<' {
            if let Some(rel_end) = chars[i + 1..].iter().position(|&c| c == '>') {
                let tag_body: String = chars[i + 1..i + 1 + rel_end].iter().collect();
                let name = tag_body
                    .trim()
                    .trim_start_matches('/')
                    .split(|c: char| c.is_whitespace() || c == '/')
                    .next()
                    .unwrap_or("")
                    .to_ascii_lowercase();
                if matches!(name.as_str(), "br" | "p" | "div") {
                    out.push('\n');
                }
                i += rel_end + 2;
                continue;
            }
            // Unclosed '<': flush remaining text cleanly as plain text.
            out.extend(&chars[i..]);
            break;
        } else if chars[i] == '&'
            && let Some((decoded, consumed)) = decode_entity(&chars[i..])
        {
            out.push(decoded);
            i += consumed;
            continue;
        }
        out.push(chars[i]);
        i += 1;
    }

    let mut lines = Vec::new();
    for line in out.lines() {
        let collapsed: String = line.split_whitespace().collect::<Vec<_>>().join(" ");
        if !collapsed.is_empty() {
            lines.push(collapsed);
        }
    }
    lines.join("\n")
}

fn decode_entity(slice: &[char]) -> Option<(char, usize)> {
    let semi = slice[1..].iter().take(16).position(|&c| c == ';')?;
    let entity: String = slice[1..1 + semi].iter().collect();
    let consumed = semi + 2;

    if let Some(num) = entity.strip_prefix('#') {
        let code = if let Some(hex) = num.strip_prefix('x').or_else(|| num.strip_prefix('X')) {
            u32::from_str_radix(hex, 16).ok()?
        } else {
            num.parse::<u32>().ok()?
        };
        if code == 0 {
            return Some(('\u{FFFD}', consumed));
        }
        return char::from_u32(code).map(|c| (c, consumed));
    }

    let ch = match entity.as_str() {
        "amp" => '&',
        "lt" => '<',
        "gt" => '>',
        "quot" => '"',
        "apos" => '\'',
        "nbsp" => ' ',
        "ndash" => '\u{2013}',
        "mdash" => '\u{2014}',
        "hellip" => '\u{2026}',
        "lsquo" => '\u{2018}',
        "rsquo" => '\u{2019}',
        "ldquo" => '\u{201C}',
        "rdquo" => '\u{201D}',
        "bull" => '\u{2022}',
        "copy" => '\u{00A9}',
        "reg" => '\u{00AE}',
        "trade" => '\u{2122}',
        "times" => '\u{00D7}',
        "divide" => '\u{00F7}',
        "deg" => '\u{00B0}',
        "plusmn" => '\u{00B1}',
        _ => return None,
    };
    Some((ch, consumed))
}

fn truncate_chars(text: &str, max_chars: usize) -> String {
    text.chars().take(max_chars).collect()
}

/// Stored representation of a desktop notification.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct NotificationItem {
    pub id: u32,
    pub app: String,
    pub icon: String,
    pub summary: String,
    pub body: String,
    pub actions: Vec<(String, String)>,
    pub timeout: i32,
    pub urgent: bool,
    pub progress: Option<u8>,
    pub resident: bool,
    pub created_at_ms: u64,
    #[serde(skip)]
    pub sender: Option<String>,
}

/// Result returned by [`NotificationStore::add`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct AddResult {
    pub item: NotificationItem,
    pub replaced: bool,
    pub evicted_active: Vec<NotificationItem>,
}

/// In-memory notification state (`active` popups, bounded 64-entry `history`, DND, and duration).
#[derive(Debug)]
pub struct NotificationStore {
    pub duration: u32,
    pub dnd: bool,
    next_id: u32,
    pub active: HashMap<u32, NotificationItem>,
    pub history: VecDeque<NotificationItem>,
}

impl Default for NotificationStore {
    fn default() -> Self {
        Self::new(DEFAULT_DURATION_MS)
    }
}

impl NotificationStore {
    /// Creates a new notification store with `duration` ms default popup timeout.
    pub fn new(duration: u32) -> Self {
        Self {
            duration: duration.clamp(MIN_DURATION_MS, MAX_DURATION_MS),
            dnd: false,
            next_id: 1,
            active: HashMap::new(),
            history: VecDeque::with_capacity(MAX_HISTORY),
        }
    }

    fn alloc_id(&mut self) -> u32 {
        for _ in 0..u32::MAX {
            let candidate = self.next_id;
            self.next_id = if candidate == u32::MAX {
                1
            } else {
                candidate + 1
            };
            let in_history = self.history.iter().any(|item| item.id == candidate);
            if candidate != 0 && !self.active.contains_key(&candidate) && !in_history {
                return candidate;
            }
        }
        1
    }

    /// Inserts or replaces a notification and records it in bounded history.
    #[allow(clippy::too_many_arguments)]
    pub fn add(
        &mut self,
        app: &str,
        replaces_id: u32,
        icon: &str,
        summary: &str,
        body: &str,
        actions: &[String],
        urgency: u8,
        expire_timeout: i32,
        sender: Option<&str>,
    ) -> AddResult {
        self.add_with_hints(
            app,
            replaces_id,
            icon,
            summary,
            body,
            actions,
            urgency,
            expire_timeout,
            sender,
            None,
            false,
        )
    }

    /// Inserts or replaces a notification with optional freedesktop `value` (0–100) and `resident` hints.
    #[allow(clippy::too_many_arguments)]
    pub fn add_with_hints(
        &mut self,
        app: &str,
        replaces_id: u32,
        icon: &str,
        summary: &str,
        body: &str,
        actions: &[String],
        urgency: u8,
        expire_timeout: i32,
        sender: Option<&str>,
        progress: Option<u8>,
        resident: bool,
    ) -> AddResult {
        let urgent = urgency == 2;
        let timeout = if resident {
            0
        } else if expire_timeout == 0 {
            0
        } else if expire_timeout < 0 {
            if urgent { 0 } else { self.duration as i32 }
        } else {
            expire_timeout.min(MAX_EXPIRE_TIMEOUT_MS)
        };

        let mut parsed_actions = Vec::new();
        for pair in actions.chunks_exact(2).take(MAX_ACTIONS) {
            if !pair[0].is_empty() && (!pair[1].is_empty() || pair[0] == "default") {
                parsed_actions.push((
                    truncate_chars(&pair[0], 128),
                    truncate_chars(&pair[1], 128),
                ));
            }
        }

        let replaced = replaces_id != 0 && self.active.contains_key(&replaces_id);
        let id = if replaces_id != 0 {
            replaces_id
        } else {
            self.alloc_id()
        };

        let created_at_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);

        let item = NotificationItem {
            id,
            app: truncate_chars(app, 160),
            icon: truncate_chars(icon, 256),
            summary: truncate_chars(&plain_text(summary), 512),
            body: plain_text(body),
            actions: parsed_actions,
            timeout,
            urgent,
            progress: progress.map(|v| v.min(100)),
            resident,
            created_at_ms,
            sender: sender.map(str::to_owned),
        };

        self.active.insert(id, item.clone());
        self.history.retain(|existing| existing.id != id);
        let mut evicted_active = Vec::new();
        while self.history.len() >= MAX_HISTORY {
            if let Some(old) = self.history.pop_back()
                && let Some(active_item) = self.active.remove(&old.id)
            {
                evicted_active.push(active_item);
            }
        }
        self.history.push_front(item.clone());

        AddResult {
            item,
            replaced,
            evicted_active,
        }
    }

    /// Removes a notification from `active` (preserving history).
    pub fn close(&mut self, id: u32) -> Option<NotificationItem> {
        self.active.remove(&id)
    }

    /// Dismisses a notification from both `active` and `history`.
    pub fn dismiss(&mut self, id: u32) -> (Option<NotificationItem>, bool) {
        let was_active = self.active.remove(&id);
        let before = self.history.len();
        self.history.retain(|item| item.id != id);
        let removed_history = self.history.len() != before;
        (was_active, removed_history)
    }

    /// Clears non-active notifications from history while retaining active notifications.
    pub fn clear_history(&mut self) -> usize {
        let before = self.history.len();
        self.history
            .retain(|item| self.active.contains_key(&item.id));
        before.saturating_sub(self.history.len())
    }

    /// Validates and updates the default popup duration (`1000..=30000` ms).
    pub fn set_duration(&mut self, ms: u32) -> Result<(), &'static str> {
        if !(MIN_DURATION_MS..=MAX_DURATION_MS).contains(&ms) {
            return Err("Duration must be between 1000 and 30000 ms");
        }
        self.duration = ms;
        Ok(())
    }

    /// Serializes current notification store state as a JSON value.
    pub fn inspect_value(&self) -> serde_json::Value {
        #[derive(Serialize)]
        struct Inspect<'a> {
            dnd: bool,
            duration: u32,
            active_count: usize,
            history_count: usize,
            history: &'a VecDeque<NotificationItem>,
        }
        serde_json::to_value(Inspect {
            dnd: self.dnd,
            duration: self.duration,
            active_count: self.active.len(),
            history_count: self.history.len(),
            history: &self.history,
        })
        .unwrap_or_else(|_| serde_json::json!({}))
    }

    /// Serializes current daemon state for `org.kanso_os.Shell.Inspect`.
    pub fn inspect_json(&self) -> String {
        serde_json::to_string(&self.inspect_value()).unwrap_or_else(|_| "{}".to_string())
    }
}

/// Reads `shell.notification_duration` from Kanso `preferences.json`, defaulting to `4500`.
pub fn read_popup_duration_from(path: &Path) -> u32 {
    let Ok(content) = fs::read_to_string(path) else {
        return DEFAULT_DURATION_MS;
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&content) else {
        return DEFAULT_DURATION_MS;
    };
    val.get("shell")
        .and_then(|s| s.get("notification_duration"))
        .and_then(serde_json::Value::as_i64)
        .map(|n| (n.clamp(MIN_DURATION_MS as i64, MAX_DURATION_MS as i64)) as u32)
        .unwrap_or(DEFAULT_DURATION_MS)
}

/// Reads the user's configured default popup duration or `4500`.
pub fn read_popup_duration() -> u32 {
    let paths = crate::platform::paths::RepoPaths::resolve();
    read_popup_duration_from(&paths.preferences_file)
}

/// Callback invoked when a new or replaced notification arrives (`item`, `dnd`).
pub type NotifyCallback = Box<dyn Fn(&NotificationItem, bool)>;

/// Callback returning shell-wide diagnostics merged into `org.kanso_os.Shell.Inspect`.
pub type InspectProvider = Rc<dyn Fn() -> serde_json::Value>;

/// UI callbacks invoked by [`NotificationServer`] on incoming D-Bus notifications or state changes.
#[derive(Default)]
pub struct NotificationCallbacks {
    pub on_notify: Option<NotifyCallback>,
    pub on_close: Option<Box<dyn Fn(u32, u32)>>,
    pub on_clear: Option<Box<dyn Fn()>>,
    pub on_dnd_change: Option<Box<dyn Fn(bool)>>,
    pub on_duration_change: Option<Box<dyn Fn(u32)>>,
}

struct ServerInner {
    conn: gio::DBusConnection,
    store: NotificationStore,
    timers: HashMap<u32, glib::SourceId>,
    callbacks: NotificationCallbacks,
    inspect_provider: Option<InspectProvider>,
}

/// Active D-Bus notification daemon on the session bus.
pub struct NotificationServer {
    inner: Rc<RefCell<ServerInner>>,
    registrations: Vec<gio::RegistrationId>,
    owned_names: Vec<String>,
}

impl NotificationServer {
    /// Claims `org.freedesktop.Notifications` and `org.kanso_os.Shell` and registers both objects.
    pub fn start(
        conn: gio::DBusConnection,
        duration_ms: u32,
        callbacks: NotificationCallbacks,
    ) -> Result<Self, String> {
        let mut owned_names = Vec::new();
        for name in [NOTIF_BUS_NAME, SHELL_BUS_NAME] {
            match request_bus_name(&conn, name) {
                Ok(acquired) => {
                    if acquired {
                        owned_names.push(name.to_string());
                    }
                }
                Err(err) => {
                    for acquired in owned_names {
                        release_bus_name(&conn, &acquired);
                    }
                    return Err(err);
                }
            }
        }

        let inner = Rc::new(RefCell::new(ServerInner {
            conn: conn.clone(),
            store: NotificationStore::new(duration_ms),
            timers: HashMap::new(),
            callbacks,
            inspect_provider: None,
        }));

        let mut registrations = Vec::new();

        let notif_node = gio::DBusNodeInfo::for_xml(NOTIF_XML)
            .map_err(|e| format!("Invalid Notifications D-Bus XML: {e}"))?;
        let notif_iface = notif_node
            .lookup_interface(NOTIF_BUS_NAME)
            .ok_or_else(|| "Missing Notifications D-Bus interface".to_string())?;
        let inner_notif = Rc::clone(&inner);
        let notif_reg = conn
            .register_object(NOTIF_OBJ_PATH, &notif_iface)
            .method_call(move |_conn, _sender, _path, _iface, method, params, invocation| {
                handle_notif_method(&inner_notif, method, &params, invocation);
            })
            .build()
            .map_err(|e| format!("Failed to register {NOTIF_OBJ_PATH}: {e}"))?;
        registrations.push(notif_reg);

        let shell_node = gio::DBusNodeInfo::for_xml(SHELL_XML)
            .map_err(|e| format!("Invalid GlassShell D-Bus XML: {e}"))?;
        let shell_iface = shell_node
            .lookup_interface(SHELL_BUS_NAME)
            .ok_or_else(|| "Missing GlassShell D-Bus interface".to_string())?;
        let inner_shell = Rc::clone(&inner);
        let shell_reg = conn
            .register_object(SHELL_OBJ_PATH, &shell_iface)
            .method_call(move |_conn, _sender, _path, _iface, method, params, invocation| {
                handle_shell_method(&inner_shell, method, &params, invocation);
            })
            .build()
            .map_err(|e| format!("Failed to register {SHELL_OBJ_PATH}: {e}"))?;
        registrations.push(shell_reg);

        Ok(Self {
            inner,
            registrations,
            owned_names,
        })
    }

    /// Activate the app's default action or focus the notification sender's window.
    pub fn activate(self: &Rc<Self>, id: u32, prefer_default: bool, on_open: impl FnOnce() + 'static) {
        let (sender, default_action, conn) = {
            let st = self.inner.borrow();
            let Some(item) = st.store.history.iter().find(|item| item.id == id) else { return };
            (
                item.sender.clone(),
                st.store.active.contains_key(&id) && item.actions.iter().any(|(key, _)| key == "default"),
                st.conn.clone(),
            )
        };
        if prefer_default && default_action {
            on_open();
            self.invoke_action(id, "default");
        } else if let Some(sender) = sender {
            let server = Rc::downgrade(self);
            glib::spawn_future_local(async move {
                if matches!(gio::spawn_blocking(move || focus_sender_window(&conn, &sender)).await, Ok(true)) {
                    on_open();
                    if let Some(server) = server.upgrade() {
                        server.complete_action(id, None);
                    }
                }
            });
        }
    }

    pub fn check_sender_window(&self, id: u32, report: impl FnOnce(bool) + 'static) {
        let st = self.inner.borrow();
        let Some(sender) = st.store.history.iter().find(|item| item.id == id)
            .and_then(|item| item.sender.clone()) else {
            report(false);
            return;
        };
        let conn = st.conn.clone();
        glib::spawn_future_local(async move {
            let found = gio::spawn_blocking(move || resolve_sender_window(&conn, &sender).is_some()).await;
            report(matches!(found, Ok(true)));
        });
    }

    /// Invokes a notification action from the UI and closes the notification with `REASON_DISMISSED`.
    pub fn invoke_action(&self, id: u32, action_key: &str) {
        self.complete_action(id, Some(action_key));
    }

    fn complete_action(&self, id: u32, action_key: Option<&str>) {
        let (was_active, kept_resident, conn) = {
            let mut st = self.inner.borrow_mut();
            let is_resident = st.store.active.get(&id).is_some_and(|item| item.resident);
            if is_resident && action_key.is_some() {
                (false, true, st.conn.clone())
            } else {
                cancel_timer(&mut st, id);
                (st.store.close(id).is_some(), false, st.conn.clone())
            }
        };
        if let Some(key) = action_key {
            let _ = conn.emit_signal(
                None, NOTIF_OBJ_PATH, NOTIF_BUS_NAME, "ActionInvoked", Some(&(id, key).to_variant()),
            );
        }
        if !kept_resident && was_active {
            let _ = conn.emit_signal(
                None, NOTIF_OBJ_PATH, NOTIF_BUS_NAME, "NotificationClosed",
                Some(&(id, REASON_DISMISSED).to_variant()),
            );
            if let Some(cb) = &self.inner.borrow().callbacks.on_close {
                cb(id, REASON_DISMISSED);
            }
        }
    }

    /// Dismisses a notification from both active popups and history (ongoing resident items remain until closed by their sender).
    pub fn dismiss(&self, id: u32) {
        let (was_active, conn) = {
            let mut st = self.inner.borrow_mut();
            if st.store.active.get(&id).is_some_and(|item| item.resident) {
                return;
            }
            cancel_timer(&mut st, id);
            let (active, _) = st.store.dismiss(id);
            (active.is_some(), st.conn.clone())
        };
        if was_active {
            let _ = conn.emit_signal(
                None,
                NOTIF_OBJ_PATH,
                NOTIF_BUS_NAME,
                "NotificationClosed",
                Some(&(id, REASON_DISMISSED).to_variant()),
            );
            if let Some(cb) = &self.inner.borrow().callbacks.on_close {
                cb(id, REASON_DISMISSED);
            }
        }
    }

    /// Registers a shell diagnostics callback merged into `org.kanso_os.Shell.Inspect`.
    pub fn set_inspect_provider(&self, provider: InspectProvider) {
        self.inner.borrow_mut().inspect_provider = Some(provider);
    }

    /// Closes all active notifications (`NotificationClosed` with `REASON_DISMISSED`) and clears history.
    pub fn clear_history(&self) {
        clear_active_and_history(&self.inner);
    }

    /// Updates Do-Not-Disturb state.
    pub fn set_dnd(&self, dnd: bool) {
        self.inner.borrow_mut().store.dnd = dnd;
        if let Some(cb) = &self.inner.borrow().callbacks.on_dnd_change {
            cb(dnd);
        }
    }

    /// Returns `(dnd, duration_ms, history_snapshot)`.
    pub fn snapshot(&self) -> (bool, u32, Vec<NotificationItem>) {
        let st = self.inner.borrow();
        (
            st.store.dnd,
            st.store.duration,
            st.store.history.iter().cloned().collect(),
        )
    }

    /// Unregisters D-Bus objects, cancels active timers, and releases owned bus names.
    pub fn release(&mut self) {
        let conn = {
            let mut st = self.inner.borrow_mut();
            for (_, src) in st.timers.drain() {
                src.remove();
            }
            st.conn.clone()
        };
        for reg in self.registrations.drain(..) {
            let _ = conn.unregister_object(reg);
        }
        for name in self.owned_names.drain(..) {
            release_bus_name(&conn, &name);
        }
    }
}

impl Drop for NotificationServer {
    fn drop(&mut self) {
        self.release();
    }
}

fn request_bus_name(conn: &gio::DBusConnection, name: &str) -> Result<bool, String> {
    // DBUS_NAME_FLAG_DO_NOT_QUEUE = 4
    let reply = conn
        .call_sync(
            Some("org.freedesktop.DBus"),
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "RequestName",
            Some(&(name, 4u32).to_variant()),
            Some(glib::VariantTy::new("(u)").expect("valid type")),
            gio::DBusCallFlags::NONE,
            1500,
            gio::Cancellable::NONE,
        )
        .map_err(|e| format!("RequestName({name}) failed: {e}"))?;
    let code = reply.child_value(0).get::<u32>().unwrap_or(0);
    // 1 = PRIMARY_OWNER (acquired by us), 4 = ALREADY_OWNER (already owned by GApplication)
    match code {
        1 => Ok(true),
        4 => Ok(false),
        _ => Err(format!("Could not own {name} (RequestName code {code})")),
    }
}

fn release_bus_name(conn: &gio::DBusConnection, name: &str) {
    let _ = conn.call_sync(
        Some("org.freedesktop.DBus"),
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "ReleaseName",
        Some(&(name,).to_variant()),
        None,
        gio::DBusCallFlags::NONE,
        500,
        gio::Cancellable::NONE,
    );
}

fn cancel_timer(st: &mut ServerInner, id: u32) {
    if let Some(src) = st.timers.remove(&id) {
        src.remove();
    }
}

fn parse_urgency(hints: &HashMap<String, glib::Variant>) -> u8 {
    let Some(val) = hints.get("urgency") else {
        return 1;
    };
    if let Some(v) = val.get::<u8>() {
        return v;
    }
    if let Some(v) = val.get::<i32>() {
        return v.clamp(0, 2) as u8;
    }
    if let Some(v) = val.get::<u32>() {
        return v.min(2) as u8;
    }
    1
}

fn parse_progress(hints: &HashMap<String, glib::Variant>) -> Option<u8> {
    let val = hints.get("value")?;
    if let Some(v) = val.get::<i32>() {
        return Some(v.clamp(0, 100) as u8);
    }
    if let Some(v) = val.get::<u32>() {
        return Some(v.min(100) as u8);
    }
    if let Some(v) = val.get::<i64>() {
        return Some(v.clamp(0, 100) as u8);
    }
    if let Some(v) = val.get::<u64>() {
        return Some(v.min(100) as u8);
    }
    if let Some(v) = val.get::<u8>() {
        return Some(v.min(100));
    }
    if let Some(v) = val.get::<f64>() {
        if v.is_finite() {
            return Some(v.round().clamp(0.0, 100.0) as u8);
        }
    }
    None
}

fn parse_resident(hints: &HashMap<String, glib::Variant>) -> bool {
    hints
        .get("resident")
        .and_then(|val| val.get::<bool>())
        .unwrap_or(false)
}

fn sender_window(clients: &[HyprClient], pid: i32) -> Option<&HyprClient> {
    clients.iter()
        .filter(|client| client.pid == pid && client.mapped && !client.hidden)
        .min_by_key(|client| client.focus_history_id.filter(|&order| order >= 0).unwrap_or(i64::MAX))
}

fn resolve_sender_window(conn: &gio::DBusConnection, sender: &str) -> Option<(HyprlandClient, HyprClient)> {
    let reply = conn.call_sync(
        Some("org.freedesktop.DBus"), "/org/freedesktop/DBus", "org.freedesktop.DBus",
        "GetConnectionUnixProcessID", Some(&(sender,).to_variant()), None,
        gio::DBusCallFlags::NONE, 1000, gio::Cancellable::NONE,
    ).ok()?;
    let (pid,) = reply.get::<(u32,)>()?;
    let runtime_dir = std::env::var_os("XDG_RUNTIME_DIR")?;
    let hypr = HyprlandClient::from_env(Path::new(&runtime_dir));
    let clients = hypr.clients().ok()?;
    Some((hypr, sender_window(&clients, pid as i32)?.clone()))
}

fn focus_sender_window(conn: &gio::DBusConnection, sender: &str) -> bool {
    let Some((hypr, client)) = resolve_sender_window(conn, sender) else { return false };
    dispatcher_call("focus", Some(&serde_json::json!({"window": selector(&client)})))
        .and_then(|command| hypr.dispatch(&command)).is_ok()
}

fn handle_notif_method(
    inner: &Rc<RefCell<ServerInner>>,
    method: &str,
    params: &glib::Variant,
    invocation: gio::DBusMethodInvocation,
) {
    match method {
        "GetCapabilities" => {
            let caps = vec![
                "body".to_string(),
                "actions".to_string(),
                "x-canonical-private-synchronous".to_string(),
                "value".to_string(),
                "resident".to_string(),
            ];
            invocation.return_value(Some(&(caps,).to_variant()));
        }
        "GetServerInformation" => {
            invocation.return_value(Some(
                &("Desktop shell", "Kanso OS", "0.1", "1.2").to_variant(),
            ));
        }
        "Notify" => {
            let app = params.child_value(0).get::<String>().unwrap_or_default();
            let replaces_id = params.child_value(1).get::<u32>().unwrap_or(0);
            let icon = params.child_value(2).get::<String>().unwrap_or_default();
            let summary = params.child_value(3).get::<String>().unwrap_or_default();
            let body = params.child_value(4).get::<String>().unwrap_or_default();
            let actions = params
                .child_value(5)
                .get::<Vec<String>>()
                .unwrap_or_default();
            let hints = params
                .child_value(6)
                .get::<HashMap<String, glib::Variant>>()
                .unwrap_or_default();
            let expire_timeout = params.child_value(7).get::<i32>().unwrap_or(-1);
            let urgency = parse_urgency(&hints);
            let progress = parse_progress(&hints);
            let resident = parse_resident(&hints);
            let sender = invocation.sender();

            let (item, dnd, evicted_ids, conn) = {
                let mut st = inner.borrow_mut();
                let res = st.store.add_with_hints(
                    &app,
                    replaces_id,
                    &icon,
                    &summary,
                    &body,
                    &actions,
                    urgency,
                    expire_timeout,
                    sender.as_deref(),
                    progress,
                    resident,
                );
                let mut evicted_ids = Vec::with_capacity(res.evicted_active.len());
                for old in res.evicted_active {
                    cancel_timer(&mut st, old.id);
                    evicted_ids.push(old.id);
                }
                let id = res.item.id;
                cancel_timer(&mut st, id);
                if res.item.timeout > 0 {
                    let weak = Rc::downgrade(inner);
                    let ms = res.item.timeout as u64;
                    let src = glib::timeout_add_local_once(
                        Duration::from_millis(ms),
                        move || {
                            let Some(rc) = weak.upgrade() else {
                                return;
                            };
                            let (closed, conn) = {
                                let mut s = rc.borrow_mut();
                                s.timers.remove(&id);
                                (s.store.close(id).is_some(), s.conn.clone())
                            };
                            if closed {
                                let _ = conn.emit_signal(
                                    None,
                                    NOTIF_OBJ_PATH,
                                    NOTIF_BUS_NAME,
                                    "NotificationClosed",
                                    Some(&(id, REASON_EXPIRED).to_variant()),
                                );
                                if let Some(cb) = &rc.borrow().callbacks.on_close {
                                    cb(id, REASON_EXPIRED);
                                }
                            }
                        },
                    );
                    st.timers.insert(id, src);
                }
                (res.item, st.store.dnd, evicted_ids, st.conn.clone())
            };

            for old_id in evicted_ids {
                let _ = conn.emit_signal(
                    None,
                    NOTIF_OBJ_PATH,
                    NOTIF_BUS_NAME,
                    "NotificationClosed",
                    Some(&(old_id, REASON_DISMISSED).to_variant()),
                );
                if let Some(cb) = &inner.borrow().callbacks.on_close {
                    cb(old_id, REASON_DISMISSED);
                }
            }

            invocation.return_value(Some(&(item.id,).to_variant()));
            if let Some(cb) = &inner.borrow().callbacks.on_notify {
                cb(&item, dnd);
            }
        }
        "CloseNotification" => {
            let id = params.child_value(0).get::<u32>().unwrap_or(0);
            let (closed, conn) = {
                let mut st = inner.borrow_mut();
                cancel_timer(&mut st, id);
                (st.store.close(id).is_some(), st.conn.clone())
            };
            if !closed {
                invocation.return_dbus_error(
                    "org.freedesktop.Notifications.Error.InvalidArgument",
                    "Notification not found",
                );
                return;
            }
            invocation.return_value(None);
            let _ = conn.emit_signal(
                None,
                NOTIF_OBJ_PATH,
                NOTIF_BUS_NAME,
                "NotificationClosed",
                Some(&(id, REASON_CLOSED).to_variant()),
            );
            if let Some(cb) = &inner.borrow().callbacks.on_close {
                cb(id, REASON_CLOSED);
            }
        }
        _ => {
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                "Unknown method",
            );
        }
    }
}

fn clear_active_and_history(inner: &Rc<RefCell<ServerInner>>) {
    let (closed_ids, has_resident, conn) = {
        let mut st = inner.borrow_mut();
        let mut ids: Vec<u32> = st
            .store
            .active
            .iter()
            .filter(|(_, item)| !item.resident)
            .map(|(id, _)| *id)
            .collect();
        ids.sort_unstable();
        for &id in &ids {
            cancel_timer(&mut st, id);
            st.store.close(id);
        }
        st.store.clear_history();
        let has_resident = st.store.active.values().any(|item| item.resident);
        (ids, has_resident, st.conn.clone())
    };
    for id in closed_ids {
        let _ = conn.emit_signal(
            None,
            NOTIF_OBJ_PATH,
            NOTIF_BUS_NAME,
            "NotificationClosed",
            Some(&(id, REASON_DISMISSED).to_variant()),
        );
        if let Some(cb) = &inner.borrow().callbacks.on_close {
            cb(id, REASON_DISMISSED);
        }
    }
    if !has_resident
        && let Some(cb) = &inner.borrow().callbacks.on_clear
    {
        cb();
    }
}

fn build_inspect_json(inner: &Rc<RefCell<ServerInner>>) -> String {
    let (provider, store_val) = {
        let st = inner.borrow();
        (st.inspect_provider.clone(), st.store.inspect_value())
    };
    let Some(provider) = provider else {
        return serde_json::to_string(&store_val).unwrap_or_else(|_| "{}".to_string());
    };
    let mut shell_val = provider();
    if let (Some(dst), Some(src)) = (shell_val.as_object_mut(), store_val.as_object()) {
        for (k, v) in src {
            dst.entry(k.clone()).or_insert_with(|| v.clone());
        }
    }
    serde_json::to_string(&shell_val).unwrap_or_else(|_| "{}".to_string())
}

fn handle_shell_method(
    inner: &Rc<RefCell<ServerInner>>,
    method: &str,
    params: &glib::Variant,
    invocation: gio::DBusMethodInvocation,
) {
    match method {
        "GetState" => {
            let st = inner.borrow();
            invocation.return_value(Some(&(st.store.dnd, st.store.duration).to_variant()));
        }
        "SetDnd" => {
            let dnd = params.child_value(0).get::<bool>().unwrap_or(false);
            inner.borrow_mut().store.dnd = dnd;
            invocation.return_value(None);
            if let Some(cb) = &inner.borrow().callbacks.on_dnd_change {
                cb(dnd);
            }
        }
        "SetDuration" => {
            let ms = params.child_value(0).get::<u32>().unwrap_or(0);
            if let Err(msg) = inner.borrow_mut().store.set_duration(ms) {
                invocation.return_dbus_error(
                    "org.freedesktop.Notifications.Error.InvalidArgument",
                    msg,
                );
                return;
            }
            invocation.return_value(None);
            if let Some(cb) = &inner.borrow().callbacks.on_duration_change {
                cb(ms);
            }
        }
        "Inspect" => {
            let json = build_inspect_json(inner);
            invocation.return_value(Some(&(json,).to_variant()));
        }
        "ClearHistory" => {
            invocation.return_value(None);
            clear_active_and_history(inner);
        }
        _ => {
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                "Unknown method",
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn click_uses_the_most_recent_visible_window_of_the_dbus_sender() {
        let client = |pid, order, hidden| HyprClient {
            pid,
            mapped: true,
            hidden,
            focus_history_id: Some(order),
            ..Default::default()
        };
        let clients = [client(42, 3, false), client(42, 0, true), client(7, 0, false), client(42, 1, false)];
        assert_eq!(sender_window(&clients, 42), Some(&clients[3]));
        assert!(sender_window(&clients, 1).is_none());

        let mut store = NotificationStore::new(DEFAULT_DURATION_MS);
        let result = store.add("app", 0, "", "notice", "", &["default".into(), "".into()], 1, -1, Some(":1.42"));
        assert_eq!(result.item.actions, [("default".into(), "".into())]);
        assert_eq!(result.item.sender.as_deref(), Some(":1.42"));
    }

    #[test]
    fn plain_text_strips_tags_decodes_entities_and_flushes_eof() {
        let html = "<b>Hello</b> &amp; <i>world</i><br>Line   two&#x21;<p>End trailing";
        assert_eq!(plain_text(html), "Hello & world\nLine two!\nEnd trailing");
        assert_eq!(plain_text("Unclosed <tag trailing"), "Unclosed <tag trailing");
        assert_eq!(plain_text("&#0;"), "\u{FFFD}");
    }

    #[test]
    fn plain_text_respects_8192_char_limit() {
        let long = "a".repeat(9000);
        assert_eq!(plain_text(&long).len(), MAX_PLAIN_TEXT_CHARS);
    }

    #[test]
    fn store_wraps_id_at_u32_max_and_skips_zero() {
        let mut store = NotificationStore {
            next_id: u32::MAX,
            ..Default::default()
        };
        let first = store.add("app", 0, "", "last", "", &[], 1, -1, None);
        assert_eq!(first.item.id, u32::MAX);
        let second = store.add("app", 0, "", "wrapped", "", &[], 1, -1, None);
        assert_eq!(second.item.id, 1);
    }

    #[test]
    fn store_caps_history_at_64_and_clear_retains_active() {
        let mut store = NotificationStore::default();
        for i in 0..70 {
            let res = store.add("app", 0, "", &format!("n{i}"), "", &[], 1, -1, None);
            if i < 68 {
                store.close(res.item.id);
            }
        }
        assert_eq!(store.history.len(), MAX_HISTORY);
        assert_eq!(store.active.len(), 2);

        let cleared = store.clear_history();
        assert_eq!(cleared, 62);
        assert_eq!(store.history.len(), 2);
        assert_eq!(store.history[0].summary, "n69");
        assert_eq!(store.history[1].summary, "n68");
    }

    #[test]
    fn store_handles_replacement_urgency_and_duration_bounds() {
        let mut store = NotificationStore::new(4500);
        let actions = vec![
            "default".into(),
            "Open".into(),
            "".into(),
            "Ignored".into(),
            "reply".into(),
            "Reply".into(),
        ];
        let a = store.add("mail", 0, "mail", "Old", "b", &actions, 1, 999_999_999, None);
        assert_eq!(a.item.timeout, MAX_EXPIRE_TIMEOUT_MS);
        assert_eq!(
            a.item.actions,
            vec![
                ("default".into(), "Open".into()),
                ("reply".into(), "Reply".into()),
            ]
        );

        let b = store.add(
            "mail",
            a.item.id,
            "mail",
            "<b>New</b> &amp; clean",
            "updated",
            &[],
            2,
            5000,
            None,
        );
        assert!(b.replaced);
        assert_eq!(b.item.id, a.item.id);
        assert_eq!(b.item.summary, "New & clean");
        assert!(b.item.urgent);
        assert_eq!(b.item.timeout, 5000);
        assert_eq!(store.history.len(), 1);
        assert_eq!(store.history[0].summary, "New & clean");

        let c = store.add("mail", 0, "mail", "Sticky", "", &[], 2, -1, None);
        assert_eq!(c.item.timeout, 0);

        assert!(store.set_duration(999).is_err());
        assert!(store.set_duration(30001).is_err());
        assert!(store.set_duration(5000).is_ok());
    }

    #[test]
    fn store_history_overflow_evicts_active_and_alloc_skips_history() {
        let mut store = NotificationStore::default();
        let first = store.add("app", 0, "", "first", "", &[], 2, -1, None);
        let first_id = first.item.id;
        assert!(store.active.contains_key(&first_id));

        let mut evicted_total = Vec::new();
        for i in 1..70 {
            let res = store.add("app", 0, "", &format!("n{i}"), "", &[], 2, -1, None);
            evicted_total.extend(res.evicted_active);
        }
        assert!(evicted_total.iter().any(|item| item.id == first_id));
        assert!(!store.active.contains_key(&first_id));
        assert_eq!(store.history.len(), MAX_HISTORY);

        let mut wrapped = NotificationStore {
            next_id: 1,
            ..Default::default()
        };
        let one = wrapped.add("app", 0, "", "one", "", &[], 1, -1, None);
        wrapped.close(one.item.id);
        wrapped.next_id = 1;
        let two = wrapped.add("app", 0, "", "two", "", &[], 1, -1, None);
        assert_ne!(two.item.id, one.item.id);
    }

    #[test]
    fn closing_active_ids_then_clear_leaves_empty_store() {
        let mut store = NotificationStore::default();
        let a = store.add("app", 0, "", "Active 1", "", &[], 2, -1, None);
        let b = store.add("app", 0, "", "Active 2", "", &[], 1, 5000, None);
        assert_eq!(store.active.len(), 2);

        let mut ids: Vec<u32> = store.active.keys().copied().collect();
        ids.sort_unstable();
        assert_eq!(ids, vec![a.item.id, b.item.id]);
        for id in ids {
            assert!(store.close(id).is_some());
        }
        let cleared = store.clear_history();
        assert_eq!(cleared, 2);
        assert!(store.active.is_empty());
        assert!(store.history.is_empty());
    }

    #[test]
    fn progress_and_resident_hints_clamp_and_stay_sticky() {
        let mut hints = HashMap::new();
        hints.insert("value".to_string(), 142i32.to_variant());
        hints.insert("resident".to_string(), true.to_variant());
        assert_eq!(parse_progress(&hints), Some(100));
        assert!(parse_resident(&hints));

        hints.insert("value".to_string(), (-12i32).to_variant());
        assert_eq!(parse_progress(&hints), Some(0));

        hints.insert("value".to_string(), 42u32.to_variant());
        assert_eq!(parse_progress(&hints), Some(42));

        let mut store = NotificationStore::new(4500);
        let res = store.add_with_hints(
            "Kanso Store",
            0,
            "org.kanso_os.Store",
            "Updating OpenClaw",
            "Downloading…",
            &["cancel".into(), "Cancel".into()],
            1,
            5000,
            None,
            Some(42),
            true,
        );
        assert_eq!(res.item.progress, Some(42));
        assert!(res.item.resident);
        assert_eq!(res.item.timeout, 0, "Resident notifications must never auto-expire");
        assert_eq!(store.clear_history(), 0);
        assert!(store.active.contains_key(&res.item.id));
    }
}
