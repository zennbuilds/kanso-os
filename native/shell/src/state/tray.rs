//! Native `org.kde.StatusNotifierWatcher` host and StatusNotifierItem (SNI) client.
//!
//! Exposes `/StatusNotifierWatcher` on the session bus so Electron apps (Antigravity,
//! Discord, Steam, Slack, Obsidian), `nm-applet`, and Kanso OS indicators register
//! directly into the bar without any third-party tray daemon.

use std::cell::RefCell;
use std::collections::{BTreeMap, HashMap};
use std::rc::Rc;

use gio::prelude::*;

pub const WATCHER_BUS_NAME: &str = "org.kde.StatusNotifierWatcher";
pub const WATCHER_OBJ_PATH: &str = "/StatusNotifierWatcher";
pub const SNI_INTERFACE: &str = "org.kde.StatusNotifierItem";
pub const DBUSMENU_INTERFACE: &str = "com.canonical.dbusmenu";

const WATCHER_INTROSPECTION_XML: &str = r#"
<node>
  <interface name="org.kde.StatusNotifierWatcher">
    <method name="RegisterStatusNotifierItem">
      <arg name="service" type="s" direction="in"/>
    </method>
    <method name="RegisterStatusNotifierHost">
      <arg name="service" type="s" direction="in"/>
    </method>
    <property name="RegisteredStatusNotifierItems" type="as" access="read"/>
    <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
    <property name="ProtocolVersion" type="i" access="read"/>
    <signal name="StatusNotifierItemRegistered">
      <arg name="service" type="s"/>
    </signal>
    <signal name="StatusNotifierItemUnregistered">
      <arg name="service" type="s"/>
    </signal>
    <signal name="StatusNotifierHostRegistered"/>
  </interface>
</node>
"#;

/// ARGB32 pixel buffer converted to tightly packed RGBA8 bytes for `gdk4::MemoryTexture`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TrayPixmap {
    pub width: i32,
    pub height: i32,
    pub rgba: Vec<u8>,
}

/// Snapshot of a single StatusNotifierItem exposed to the bar UI.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TrayItem {
    /// Canonical registration key (`<bus_name><object_path>`).
    pub key: String,
    pub bus_name: String,
    pub object_path: String,
    pub id: String,
    pub title: String,
    pub tooltip: String,
    pub status: String,
    pub icon_name: String,
    pub icon_theme_path: String,
    pub pixmap: Option<TrayPixmap>,
    pub menu_path: Option<String>,
    pub item_is_menu: bool,
}

impl TrayItem {
    pub fn is_visible(&self) -> bool {
        !self.status.eq_ignore_ascii_case("Passive")
    }

    pub fn needs_attention(&self) -> bool {
        self.status.eq_ignore_ascii_case("NeedsAttention")
    }

    pub fn display_tooltip(&self) -> String {
        if !self.tooltip.trim().is_empty() {
            self.tooltip.clone()
        } else if !self.title.trim().is_empty() {
            self.title.clone()
        } else {
            self.id.clone()
        }
    }
}

/// Parsed menu node from `com.canonical.dbusmenu.GetLayout`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TrayMenuItem {
    pub id: i32,
    pub label: String,
    pub enabled: bool,
    pub visible: bool,
    pub is_separator: bool,
    pub toggle_type: String,
    pub toggle_state: i32,
    pub children: Vec<TrayMenuItem>,
}

/// Resolve `(bus_name, object_path)` from an SNI `RegisterStatusNotifierItem(service)` call.
pub fn parse_sni_target(sender: &str, service: &str) -> (String, String) {
    let trimmed = service.trim();
    if trimmed.starts_with('/') {
        (sender.to_owned(), trimmed.to_owned())
    } else if !trimmed.is_empty() {
        (trimmed.to_owned(), "/StatusNotifierItem".to_owned())
    } else {
        (sender.to_owned(), "/StatusNotifierItem".to_owned())
    }
}

/// Convert network-byte-order ARGB32 pixels (`a, r, g, b`) into RGBA8 (`r, g, b, a`).
pub fn argb_to_rgba(raw: &[u8]) -> Vec<u8> {
    let usable = raw.len() - (raw.len() % 4);
    let mut out = Vec::with_capacity(usable);
    for px in raw[..usable].chunks_exact(4) {
        out.push(px[1]);
        out.push(px[2]);
        out.push(px[3]);
        out.push(px[0]);
    }
    out
}

/// Pick the pixmap whose larger dimension best fits `target_px` (preferring crisp downscales).
pub fn pick_best_pixmap(candidates: &[(i32, i32, Vec<u8>)], target_px: i32) -> Option<TrayPixmap> {
    let mut best: Option<&(i32, i32, Vec<u8>)> = None;
    let mut best_score = i32::MAX;
    for cand in candidates {
        let (w, h, data) = cand;
        if *w <= 0 || *h <= 0 {
            continue;
        }
        let expected = (*w as usize).checked_mul(*h as usize)?.checked_mul(4)?;
        if data.len() < expected {
            continue;
        }
        let size = (*w).max(*h);
        let score = if size >= target_px {
            size - target_px
        } else {
            (target_px - size) * 2 + 100
        };
        if score < best_score {
            best_score = score;
            best = Some(cand);
        }
    }
    best.map(|(w, h, data)| {
        let expected = (*w as usize) * (*h as usize) * 4;
        TrayPixmap {
            width: *w,
            height: *h,
            rgba: argb_to_rgba(&data[..expected]),
        }
    })
}

/// Clean dbusmenu mnemonic underscores (`_Quit` -> `Quit`, `__` -> `_`).
pub fn clean_menu_label(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut chars = raw.chars();
    while let Some(ch) = chars.next() {
        if ch == '_' {
            if let Some(next) = chars.next() {
                out.push(next);
            }
        } else {
            out.push(ch);
        }
    }
    out
}

fn parse_pixmaps_variant(variant: &glib::Variant, target_px: i32) -> Option<TrayPixmap> {
    let list = variant.get::<Vec<(i32, i32, Vec<u8>)>>()?;
    pick_best_pixmap(&list, target_px)
}

fn parse_tooltip_variant(variant: &glib::Variant) -> String {
    // SNI ToolTip signature is (sa(iiay)ss) -> (icon_name, pixmap, title, description)
    if variant.n_children() >= 4 {
        let title = variant.child_value(2).get::<String>().unwrap_or_default();
        let desc = variant.child_value(3).get::<String>().unwrap_or_default();
        let t = title.trim();
        let d = desc.trim();
        if !t.is_empty() && !d.is_empty() && d != t {
            return format!("{t}\n{d}");
        }
        if !t.is_empty() {
            return t.to_owned();
        }
        if !d.is_empty() {
            return d.to_owned();
        }
    }
    String::new()
}

/// Parse a `com.canonical.dbusmenu.GetLayout` node `(ia{sv}av)` recursively.
pub fn parse_dbusmenu_node(node: &glib::Variant) -> Option<TrayMenuItem> {
    if node.n_children() < 3 {
        return None;
    }
    let id = node.child_value(0).get::<i32>()?;
    let props = node
        .child_value(1)
        .get::<HashMap<String, glib::Variant>>()
        .unwrap_or_default();
    let label = props
        .get("label")
        .and_then(|v| v.get::<String>())
        .map(|s| clean_menu_label(&s))
        .unwrap_or_default();
    let enabled = props
        .get("enabled")
        .and_then(|v| v.get::<bool>())
        .unwrap_or(true);
    let visible = props
        .get("visible")
        .and_then(|v| v.get::<bool>())
        .unwrap_or(true);
    let item_type = props
        .get("type")
        .and_then(|v| v.get::<String>())
        .unwrap_or_default();
    let toggle_type = props
        .get("toggle-type")
        .and_then(|v| v.get::<String>())
        .unwrap_or_default();
    let toggle_state = props
        .get("toggle-state")
        .and_then(|v| v.get::<i32>())
        .unwrap_or(-1);

    let children_var = node.child_value(2);
    let mut children = Vec::new();
    for i in 0..children_var.n_children() {
        let wrapped = children_var.child_value(i);
        let inner = wrapped.as_variant().unwrap_or(wrapped);
        if let Some(child) = parse_dbusmenu_node(&inner) {
            children.push(child);
        }
    }
    Some(TrayMenuItem {
        id,
        label,
        enabled,
        visible,
        is_separator: item_type == "separator",
        toggle_type,
        toggle_state,
        children,
    })
}

type OnTrayChange = Rc<dyn Fn(&[TrayItem])>;

struct TrayEntry {
    item: TrayItem,
    signal_sub: Option<gio::SignalSubscription>,
}

struct TrayInner {
    conn: gio::DBusConnection,
    owner_id: Option<gio::OwnerId>,
    reg_id: Option<gio::RegistrationId>,
    name_watch_sub: Option<gio::SignalSubscription>,
    target_icon_px: i32,
    hosts: Vec<String>,
    items: BTreeMap<String, TrayEntry>,
    on_change: Option<OnTrayChange>,
}

/// Shared handle to the shell's native StatusNotifierWatcher + SNI client.
#[derive(Clone)]
pub struct TrayService {
    inner: Rc<RefCell<TrayInner>>,
}

impl TrayService {
    /// Start hosting `org.kde.StatusNotifierWatcher` on the session bus.
    pub fn start(conn: gio::DBusConnection, target_icon_px: i32, on_change: OnTrayChange) -> Result<Self, String> {
        let node = gio::DBusNodeInfo::for_xml(WATCHER_INTROSPECTION_XML)
            .map_err(|e| format!("Invalid StatusNotifierWatcher introspection XML: {e}"))?;
        let iface = node
            .lookup_interface(WATCHER_BUS_NAME)
            .ok_or_else(|| "Missing StatusNotifierWatcher interface definition".to_owned())?;

        let inner = Rc::new(RefCell::new(TrayInner {
            conn: conn.clone(),
            owner_id: None,
            reg_id: None,
            name_watch_sub: None,
            target_icon_px: target_icon_px.max(16),
            hosts: vec!["org.kanso_os.Shell".to_owned()],
            items: BTreeMap::new(),
            on_change: Some(on_change),
        }));

        let inner_method = Rc::clone(&inner);
        let inner_prop = Rc::clone(&inner);
        let reg_id = conn
            .register_object(WATCHER_OBJ_PATH, &iface)
            .method_call(move |_conn, sender, _path, _iface, method, params, invocation| {
                handle_watcher_method(&inner_method, sender.unwrap_or_default(), method, &params, invocation);
            })
            .property(move |_conn, _sender, _path, _iface, prop| {
                read_watcher_property(&inner_prop, prop)
            })
            .build()
            .map_err(|e| format!("Could not register {WATCHER_OBJ_PATH}: {e}"))?;

        let inner_noc = Rc::clone(&inner);
        let noc_sub = conn.subscribe_to_signal(
            Some("org.freedesktop.DBus"),
            Some("org.freedesktop.DBus"),
            Some("NameOwnerChanged"),
            Some("/org/freedesktop/DBus"),
            None,
            gio::DBusSignalFlags::NONE,
            move |sig| {
                let Some(name) = sig.parameters.child_value(0).get::<String>() else {
                    return;
                };
                let new_owner = sig.parameters.child_value(2).get::<String>().unwrap_or_default();
                if new_owner.is_empty() {
                    remove_items_for_bus_name(&inner_noc, &name);
                }
            },
        );

        let owner_id = gio::bus_own_name_on_connection(
            &conn,
            WATCHER_BUS_NAME,
            gio::BusNameOwnerFlags::NONE,
            |_conn, _name| {},
            |_conn, _name| {},
        );

        {
            let mut st = inner.borrow_mut();
            st.reg_id = Some(reg_id);
            st.name_watch_sub = Some(noc_sub);
            st.owner_id = Some(owner_id);
        }

        // Notify any already-waiting clients that our host is live.
        let _ = conn.emit_signal(
            None,
            WATCHER_OBJ_PATH,
            WATCHER_BUS_NAME,
            "StatusNotifierHostRegistered",
            None,
        );

        Ok(Self { inner })
    }

    pub fn items(&self) -> Vec<TrayItem> {
        self.inner
            .borrow()
            .items
            .values()
            .map(|e| e.item.clone())
            .collect()
    }

    pub fn visible_count(&self) -> usize {
        self.inner
            .borrow()
            .items
            .values()
            .filter(|e| e.item.is_visible())
            .count()
    }

    pub fn set_icon_size(&self, px: i32) {
        self.inner.borrow_mut().target_icon_px = px.max(16);
    }

    pub fn activate(&self, key: &str, x: i32, y: i32) {
        call_sni_point_method(&self.inner, key, "Activate", x, y);
    }

    pub fn secondary_activate(&self, key: &str, x: i32, y: i32) {
        call_sni_point_method(&self.inner, key, "SecondaryActivate", x, y);
    }

    pub fn fetch_menu(&self, key: &str, on_ready: impl FnOnce(Option<TrayMenuItem>) + 'static) {
        let target = {
            let st = self.inner.borrow();
            let Some(entry) = st.items.get(key) else {
                on_ready(None);
                return;
            };
            let Some(menu_path) = entry.item.menu_path.clone() else {
                on_ready(None);
                return;
            };
            (st.conn.clone(), entry.item.bus_name.clone(), menu_path)
        };
        let props: Vec<String> = vec![
            "label".to_owned(),
            "enabled".to_owned(),
            "visible".to_owned(),
            "type".to_owned(),
            "toggle-type".to_owned(),
            "toggle-state".to_owned(),
        ];
        target.0.call(
            Some(&target.1),
            &target.2,
            DBUSMENU_INTERFACE,
            "GetLayout",
            Some(&(0i32, -1i32, props).to_variant()),
            Some(glib::VariantTy::new("(u(ia{sv}av))").expect("valid variant type")),
            gio::DBusCallFlags::NONE,
            1500,
            gio::Cancellable::NONE,
            move |res| {
                let parsed = res.ok().and_then(|v| {
                    let root = v.child_value(1);
                    parse_dbusmenu_node(&root)
                });
                on_ready(parsed);
            },
        );
    }

    pub fn menu_event(&self, key: &str, menu_item_id: i32) {
        let target = {
            let st = self.inner.borrow();
            let Some(entry) = st.items.get(key) else {
                return;
            };
            let Some(menu_path) = entry.item.menu_path.clone() else {
                return;
            };
            (st.conn.clone(), entry.item.bus_name.clone(), menu_path)
        };
        let ts = glib::monotonic_time().max(0) as u32;
        let data = 0i32.to_variant();
        target.0.call(
            Some(&target.1),
            &target.2,
            DBUSMENU_INTERFACE,
            "Event",
            Some(&(menu_item_id, "clicked", data, ts).to_variant()),
            None,
            gio::DBusCallFlags::NONE,
            1500,
            gio::Cancellable::NONE,
            |_| {},
        );
    }

    pub fn release(&self) {
        let mut st = self.inner.borrow_mut();
        st.on_change = None;
        for (_, entry) in std::mem::take(&mut st.items) {
            drop(entry.signal_sub);
        }
        drop(st.name_watch_sub.take());
        if let Some(reg) = st.reg_id.take() {
            let _ = st.conn.unregister_object(reg);
        }
        if let Some(owner) = st.owner_id.take() {
            gio::bus_unown_name(owner);
        }
    }
}

fn call_sni_point_method(inner: &Rc<RefCell<TrayInner>>, key: &str, method: &str, x: i32, y: i32) {
    let target = {
        let st = inner.borrow();
        st.items
            .get(key)
            .map(|e| (st.conn.clone(), e.item.bus_name.clone(), e.item.object_path.clone()))
    };
    let Some((conn, bus_name, obj_path)) = target else {
        return;
    };
    conn.call(
        Some(&bus_name),
        &obj_path,
        SNI_INTERFACE,
        method,
        Some(&(x, y).to_variant()),
        None,
        gio::DBusCallFlags::NONE,
        1500,
        gio::Cancellable::NONE,
        |_| {},
    );
}

fn read_watcher_property(inner: &Rc<RefCell<TrayInner>>, prop: &str) -> glib::Variant {
    let st = inner.borrow();
    match prop {
        "RegisteredStatusNotifierItems" => {
            let keys: Vec<String> = st.items.keys().cloned().collect();
            keys.to_variant()
        }
        "IsStatusNotifierHostRegistered" => (!st.hosts.is_empty()).to_variant(),
        "ProtocolVersion" => 0i32.to_variant(),
        _ => String::new().to_variant(),
    }
}

fn handle_watcher_method(
    inner: &Rc<RefCell<TrayInner>>,
    sender: &str,
    method: &str,
    params: &glib::Variant,
    invocation: gio::DBusMethodInvocation,
) {
    match method {
        "RegisterStatusNotifierItem" => {
            let service = params.child_value(0).get::<String>().unwrap_or_default();
            let (bus_name, obj_path) = parse_sni_target(sender, &service);
            let key = format!("{bus_name}{obj_path}");
            let conn = {
                let mut st = inner.borrow_mut();
                if !st.items.contains_key(&key) {
                    let item = TrayItem {
                        key: key.clone(),
                        bus_name: bus_name.clone(),
                        object_path: obj_path.clone(),
                        id: bus_name.clone(),
                        title: String::new(),
                        tooltip: String::new(),
                        status: "Active".to_owned(),
                        icon_name: String::new(),
                        icon_theme_path: String::new(),
                        pixmap: None,
                        menu_path: None,
                        item_is_menu: false,
                    };
                    let inner_sig = Rc::clone(inner);
                    let key_sig = key.clone();
                    let sig_sub = st.conn.subscribe_to_signal(
                        Some(&bus_name),
                        Some(SNI_INTERFACE),
                        None,
                        Some(&obj_path),
                        None,
                        gio::DBusSignalFlags::NONE,
                        move |sig| {
                            if matches!(
                                sig.signal_name,
                                "NewIcon" | "NewTitle" | "NewToolTip" | "NewStatus" | "NewAttentionIcon"
                            ) {
                                refresh_item(&inner_sig, &key_sig);
                            }
                        },
                    );
                    st.items.insert(
                        key.clone(),
                        TrayEntry {
                            item,
                            signal_sub: Some(sig_sub),
                        },
                    );
                }
                st.conn.clone()
            };
            invocation.return_value(None);
            let _ = conn.emit_signal(
                None,
                WATCHER_OBJ_PATH,
                WATCHER_BUS_NAME,
                "StatusNotifierItemRegistered",
                Some(&(key.as_str(),).to_variant()),
            );
            refresh_item(inner, &key);
        }
        "RegisterStatusNotifierHost" => {
            let service = params.child_value(0).get::<String>().unwrap_or_default();
            let conn = {
                let mut st = inner.borrow_mut();
                if !service.is_empty() && !st.hosts.contains(&service) {
                    st.hosts.push(service);
                }
                st.conn.clone()
            };
            invocation.return_value(None);
            let _ = conn.emit_signal(
                None,
                WATCHER_OBJ_PATH,
                WATCHER_BUS_NAME,
                "StatusNotifierHostRegistered",
                None,
            );
        }
        _ => {
            invocation.return_dbus_error(
                "org.freedesktop.DBus.Error.UnknownMethod",
                "Unknown method",
            );
        }
    }
}

fn remove_items_for_bus_name(inner: &Rc<RefCell<TrayInner>>, bus_name: &str) {
    let (removed_keys, conn) = {
        let mut st = inner.borrow_mut();
        let keys: Vec<String> = st
            .items
            .iter()
            .filter(|(_, e)| e.item.bus_name == bus_name)
            .map(|(k, _)| k.clone())
            .collect();
        for k in &keys {
            if let Some(entry) = st.items.remove(k) {
                drop(entry.signal_sub);
            }
        }
        (keys, st.conn.clone())
    };
    if removed_keys.is_empty() {
        return;
    }
    for k in removed_keys {
        let _ = conn.emit_signal(
            None,
            WATCHER_OBJ_PATH,
            WATCHER_BUS_NAME,
            "StatusNotifierItemUnregistered",
            Some(&(k.as_str(),).to_variant()),
        );
    }
    notify_change(inner);
}

fn refresh_item(inner: &Rc<RefCell<TrayInner>>, key: &str) {
    let (conn, bus_name, obj_path, target_px) = {
        let st = inner.borrow();
        let Some(entry) = st.items.get(key) else {
            return;
        };
        (
            st.conn.clone(),
            entry.item.bus_name.clone(),
            entry.item.object_path.clone(),
            st.target_icon_px,
        )
    };
    let inner_cb = Rc::clone(inner);
    let key_owned = key.to_owned();
    conn.call(
        Some(&bus_name),
        &obj_path,
        "org.freedesktop.DBus.Properties",
        "GetAll",
        Some(&(SNI_INTERFACE,).to_variant()),
        Some(glib::VariantTy::new("(a{sv})").expect("valid variant type")),
        gio::DBusCallFlags::NONE,
        1500,
        gio::Cancellable::NONE,
        move |res| {
            let Ok(reply) = res else {
                return;
            };
            let Some(props) = reply.child_value(0).get::<HashMap<String, glib::Variant>>() else {
                return;
            };
            let changed = {
                let mut st = inner_cb.borrow_mut();
                let Some(entry) = st.items.get_mut(&key_owned) else {
                    return;
                };
                let item = &mut entry.item;
                if let Some(v) = props.get("Id").and_then(|v| v.get::<String>())
                    && !v.is_empty()
                {
                    item.id = v;
                }
                if let Some(v) = props.get("Title").and_then(|v| v.get::<String>()) {
                    item.title = v;
                }
                if let Some(v) = props.get("Status").and_then(|v| v.get::<String>())
                    && !v.is_empty()
                {
                    item.status = v;
                }
                if let Some(v) = props.get("IconName").and_then(|v| v.get::<String>()) {
                    item.icon_name = v;
                }
                if let Some(v) = props.get("IconThemePath").and_then(|v| v.get::<String>()) {
                    item.icon_theme_path = v;
                }
                if let Some(v) = props.get("ToolTip") {
                    item.tooltip = parse_tooltip_variant(v);
                }
                if let Some(v) = props.get("Menu").and_then(|v| v.get::<String>()) {
                    item.menu_path = if v.starts_with('/') && v != "/NO_DBUSMENU" {
                        Some(v)
                    } else {
                        None
                    };
                }
                if let Some(v) = props.get("ItemIsMenu").and_then(|v| v.get::<bool>()) {
                    item.item_is_menu = v;
                }
                item.pixmap = props
                    .get("IconPixmap")
                    .and_then(|v| parse_pixmaps_variant(v, target_px));
                true
            };
            if changed {
                notify_change(&inner_cb);
            }
        },
    );
}

fn notify_change(inner: &Rc<RefCell<TrayInner>>) {
    let (cb, snapshot) = {
        let st = inner.borrow();
        let snapshot: Vec<TrayItem> = st.items.values().map(|e| e.item.clone()).collect();
        (st.on_change.clone(), snapshot)
    };
    if let Some(cb) = cb {
        cb(&snapshot);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_both_bus_name_and_object_path_sni_registrations() {
        assert_eq!(
            parse_sni_target(":1.42", "org.kde.StatusNotifierItem-900-1"),
            ("org.kde.StatusNotifierItem-900-1".to_owned(), "/StatusNotifierItem".to_owned())
        );
        assert_eq!(
            parse_sni_target(":1.42", "/org/ayatana/NotificationItem/antigravity"),
            (":1.42".to_owned(), "/org/ayatana/NotificationItem/antigravity".to_owned())
        );
        assert_eq!(
            parse_sni_target(":1.42", ""),
            (":1.42".to_owned(), "/StatusNotifierItem".to_owned())
        );
    }

    #[test]
    fn converts_argb_to_rgba_and_picks_best_pixmap_size() {
        // ARGB (0xFF, 0x11, 0x22, 0x33) -> RGBA (0x11, 0x22, 0x33, 0xFF)
        assert_eq!(argb_to_rgba(&[0xFF, 0x11, 0x22, 0x33]), vec![0x11, 0x22, 0x33, 0xFF]);

        let small = (16, 16, vec![0xFF; 16 * 16 * 4]);
        let medium = (24, 24, vec![0xAA; 24 * 24 * 4]);
        let large = (64, 64, vec![0x55; 64 * 64 * 4]);
        let chosen = pick_best_pixmap(&[small, large, medium], 22).expect("pixmap");
        assert_eq!((chosen.width, chosen.height), (24, 24));
    }

    #[test]
    fn cleans_dbusmenu_mnemonics() {
        assert_eq!(clean_menu_label("_Quit Antigravity"), "Quit Antigravity");
        assert_eq!(clean_menu_label("Keep__Alive"), "Keep_Alive");
    }
}
