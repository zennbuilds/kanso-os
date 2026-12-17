//! Keep-awake service status via `org.freedesktop.systemd1` D-Bus and async toggle helpers.

use std::path::PathBuf;
use std::process::Command;
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use glib::prelude::*;

pub const UNIT_NAME: &str = "kanso-keep-awake.service";
const SYSTEMD_BUS: &str = "org.freedesktop.systemd1";
const SYSTEMD_PATH: &str = "/org/freedesktop/systemd1";
const SYSTEMD_MGR_IFACE: &str = "org.freedesktop.systemd1.Manager";
const SYSTEMD_UNIT_IFACE: &str = "org.freedesktop.systemd1.Unit";
const DBUS_PROPS_IFACE: &str = "org.freedesktop.DBus.Properties";
const DBUS_TIMEOUT_MS: i32 = 1500;
const TRANSITION_WAIT: Duration = Duration::from_millis(1200);
const POLL_STEP: Duration = Duration::from_millis(20);

static TOGGLE_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

/// Extracts the `ActiveState` string from a D-Bus `Properties.Get` `(v)` reply and checks `"active"`.
pub fn is_active_state_variant(reply: &glib::Variant) -> bool {
    let first = if reply.is_container() && reply.n_children() > 0 {
        reply.child_value(0)
    } else {
        reply.clone()
    };
    if first.is_type(glib::VariantTy::VARIANT)
        && let Some(boxed) = first.get::<glib::Variant>()
        && let Some(state) = boxed.get::<String>()
    {
        return state == "active";
    }
    first
        .get::<String>()
        .map(|s| s == "active")
        .unwrap_or(false)
}

/// Queries whether `kanso-keep-awake.service` is active using an existing session D-Bus connection.
pub fn status_dbus(conn: &gio::DBusConnection) -> Option<bool> {
    let unit_reply = conn
        .call_sync(
            Some(SYSTEMD_BUS),
            SYSTEMD_PATH,
            SYSTEMD_MGR_IFACE,
            "GetUnit",
            Some(&(UNIT_NAME,).to_variant()),
            Some(glib::VariantTy::new("(o)").expect("valid variant type")),
            gio::DBusCallFlags::NONE,
            DBUS_TIMEOUT_MS,
            gio::Cancellable::NONE,
        )
        .ok()?;
    let unit_path = unit_reply.child_value(0).get::<String>()?;

    let state_reply = conn
        .call_sync(
            Some(SYSTEMD_BUS),
            &unit_path,
            DBUS_PROPS_IFACE,
            "Get",
            Some(&(SYSTEMD_UNIT_IFACE, "ActiveState").to_variant()),
            Some(glib::VariantTy::new("(v)").expect("valid variant type")),
            gio::DBusCallFlags::NONE,
            DBUS_TIMEOUT_MS,
            gio::Cancellable::NONE,
        )
        .ok()?;
    Some(is_active_state_variant(&state_reply))
}

/// Queries whether `kanso-keep-awake.service` is active via session D-Bus, falling back to `systemctl --user`.
pub fn status() -> bool {
    if let Ok(conn) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE)
        && let Some(active) = status_dbus(&conn)
    {
        return active;
    }
    Command::new("systemctl")
        .args(["--user", "is-active", "--quiet", UNIT_NAME])
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// Refreshes keep-awake status asynchronously off the GTK main loop, invoking `on_done` on the main loop.
pub fn status_async<F>(on_done: F)
where
    F: FnOnce(bool) + 'static,
{
    glib::spawn_future_local(async move {
        let active = gio::spawn_blocking(status).await.unwrap_or(false);
        on_done(active);
    });
}

fn call_unit_op(conn: &gio::DBusConnection, method: &str, mode: Option<&str>) -> bool {
    let args = match mode {
        Some(m) => (UNIT_NAME, m).to_variant(),
        None => (UNIT_NAME,).to_variant(),
    };
    let reply_ty = mode.map(|_| glib::VariantTy::new("(o)").expect("valid variant type"));
    conn.call_sync(
        Some(SYSTEMD_BUS),
        SYSTEMD_PATH,
        SYSTEMD_MGR_IFACE,
        method,
        Some(&args),
        reply_ty,
        gio::DBusCallFlags::NONE,
        DBUS_TIMEOUT_MS,
        gio::Cancellable::NONE,
    )
    .is_ok()
}

fn toggle_sync() -> bool {
    let _guard = TOGGLE_LOCK.get_or_init(|| Mutex::new(())).lock();
    let Ok(conn) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) else {
        return status();
    };
    let was_active = status_dbus(&conn).unwrap_or_else(status);
    let target = !was_active;
    if was_active {
        let _ = call_unit_op(&conn, "StopUnit", Some("replace"));
    } else {
        let _ = call_unit_op(&conn, "ResetFailedUnit", None);
        let _ = call_unit_op(&conn, "StartUnit", Some("replace"));
    }

    let deadline = Instant::now() + TRANSITION_WAIT;
    while Instant::now() < deadline {
        if let Some(current) = status_dbus(&conn)
            && current == target
        {
            return current;
        }
        std::thread::sleep(POLL_STEP);
    }
    status_dbus(&conn).unwrap_or(was_active)
}

/// Toggles keep-awake off the GTK main thread via `org.freedesktop.systemd1` D-Bus, then invokes `on_done` on the main loop.
pub fn toggle_async<F>(_scripts_dir: PathBuf, on_done: F)
where
    F: FnOnce(bool) + 'static,
{
    glib::spawn_future_local(async move {
        let active = gio::spawn_blocking(toggle_sync).await.unwrap_or(false);
        on_done(active);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_boxed_and_unboxed_active_state_variants() {
        let active_tuple = ("active".to_variant(),).to_variant();
        assert!(is_active_state_variant(&active_tuple));

        let inactive_tuple = ("inactive".to_variant(),).to_variant();
        assert!(!is_active_state_variant(&inactive_tuple));

        let failed_direct = "failed".to_variant();
        assert!(!is_active_state_variant(&failed_direct));
    }
}
