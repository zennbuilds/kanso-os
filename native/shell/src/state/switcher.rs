//! Window ordering and selection for the keyboard switcher.

use crate::platform::hyprland::{HyprClient, HyprSnapshot};
use serde::Deserialize;
use std::cmp::Ordering;
use std::path::Path;

#[derive(Clone, Copy, Debug, Default, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum SwitcherLayout {
    #[default]
    Grid,
    Gallery,
}

impl SwitcherLayout {
    pub fn load(path: &Path) -> Self {
        #[derive(Deserialize, Default)]
        #[serde(default)]
        struct Preferences {
            switcher: SwitcherPreferences,
        }
        #[derive(Deserialize, Default)]
        #[serde(default)]
        struct SwitcherPreferences {
            layout: SwitcherLayout,
        }
        std::fs::read_to_string(path)
            .ok()
            .and_then(|value| serde_json::from_str::<Preferences>(&value).ok())
            .map(|preferences| preferences.switcher.layout)
            .unwrap_or_default()
    }
}

#[derive(Debug, Deserialize)]
#[serde(default)]
pub struct SwitcherConfig {
    pub modifier: String,
    pub kill_key: String,
}

impl Default for SwitcherConfig {
    fn default() -> Self {
        Self {
            modifier: "alt".to_owned(),
            kill_key: "q".to_owned(),
        }
    }
}

impl SwitcherConfig {
    pub fn load(path: &Path) -> Self {
        #[derive(Deserialize)]
        struct Config {
            windows: Windows,
        }
        #[derive(Deserialize)]
        struct Windows {
            switch: SwitcherConfig,
        }

        std::fs::read_to_string(path)
            .ok()
            .and_then(|value| toml::from_str::<Config>(&value).ok())
            .map(|config| config.windows.switch)
            .unwrap_or_default()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Direction {
    Forward,
    Backward,
}

pub fn ordered_clients(snapshot: &HyprSnapshot) -> Vec<HyprClient> {
    let active = snapshot
        .active_window
        .as_ref()
        .map(|window| &window.address);
    let mut clients: Vec<_> = snapshot
        .clients
        .iter()
        .filter(|window| {
            window.mapped && !window.hidden && capture_handle(&window.address).is_some()
        })
        .cloned()
        .collect();
    clients.sort_by(|a, b| {
        let rank = |window: &HyprClient| {
            (
                Some(&window.address) != active,
                window
                    .focus_history_id
                    .filter(|rank| *rank >= 0)
                    .unwrap_or(i64::MAX),
            )
        };
        rank(a)
            .cmp(&rank(b))
            .then_with(|| a.address.cmp(&b.address))
    });
    clients
}

fn compare_spatial(a: &HyprClient, b: &HyprClient) -> Ordering {
    let workspace_order = |window: &HyprClient| {
        let ws = &window.workspace;
        let number = ws.name.parse::<i64>().ok().or((ws.id > 0).then_some(ws.id));
        (
            if number.is_some() {
                0
            } else if ws.id < 0 || ws.name.starts_with("special") {
                2
            } else {
                1
            },
            number.unwrap_or(0),
        )
    };
    workspace_order(a)
        .cmp(&workspace_order(b))
        .then_with(|| a.workspace.name.cmp(&b.workspace.name))
        .then_with(|| a.monitor.cmp(&b.monitor))
        .then_with(|| a.position[1].cmp(&b.position[1]))
        .then_with(|| a.position[0].cmp(&b.position[0]))
        .then_with(|| a.address.cmp(&b.address))
}

/// The export protocol expects the low 32 bits of the Hyprland IPC address.
pub fn capture_handle(address: &str) -> Option<u32> {
    let hex = address.strip_prefix("0x")?;
    let value = u64::from_str_radix(hex, 16).ok()?;
    (value != 0).then_some(value as u32)
}

pub fn selector(client: &HyprClient) -> String {
    if !client.stable_id.is_empty()
        && client
            .stable_id
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit())
    {
        format!("stableid:{}", client.stable_id)
    } else {
        format!("address:{}", client.address)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Selection {
    pub windows: Vec<HyprClient>,
    pub index: usize,
}

impl Selection {
    pub fn begin(snapshot: &HyprSnapshot, direction: Direction) -> Option<Self> {
        let mut windows = ordered_clients(snapshot);
        if windows.is_empty() {
            return None;
        }
        let active = snapshot
            .active_window
            .as_ref()
            .map(|window| &window.address);
        let has_origin = active == Some(&windows[0].address);
        if windows.len() == 1 && has_origin {
            return None;
        }
        let mr_index = match direction {
            Direction::Forward => usize::from(has_origin),
            Direction::Backward => windows.len() - 1,
        };
        // The tap target still comes from focus history. Keep every card
        // in desktop order so cycling does not move the window you left.
        let target = windows[mr_index].address.clone();
        windows.sort_by(compare_spatial);
        let index = windows.iter().position(|window| window.address == target)?;
        Some(Self { windows, index })
    }

    pub fn step(&mut self, direction: Direction) {
        let step = match direction {
            Direction::Forward => 1,
            Direction::Backward => self.windows.len() - 1,
        };
        self.index = (self.index + step) % self.windows.len();
    }

    pub fn selected(&self) -> &HyprClient {
        &self.windows[self.index]
    }

    /// Keep the gesture's order while updating titles and dropping windows that closed.
    pub fn reconcile(&mut self, snapshot: &HyprSnapshot) {
        let selected = self.selected().address.clone();
        self.windows.retain_mut(|window| {
            if let Some(updated) = snapshot.clients.iter().find(|client| {
                client.address == window.address
                    && client.stable_id == window.stable_id
                    && client.mapped
                    && !client.hidden
            }) {
                *window = updated.clone();
                true
            } else {
                false
            }
        });
        self.index = self
            .windows
            .iter()
            .position(|window| window.address == selected)
            .unwrap_or_else(|| self.index.min(self.windows.len().saturating_sub(1)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::platform::hyprland::{HyprActiveWindow, WorkspaceRef};

    fn client(address: &str, history: i64) -> HyprClient {
        HyprClient {
            address: address.to_owned(),
            mapped: true,
            focus_history_id: Some(history),
            ..HyprClient::default()
        }
    }

    fn snapshot() -> HyprSnapshot {
        HyprSnapshot {
            active_window: Some(HyprActiveWindow {
                address: "0xa".into(),
                ..Default::default()
            }),
            clients: vec![
                client("0xc", 2),
                client("0xd", -1),
                client("0xb", 1),
                client("0xa", 0),
            ],
            ..Default::default()
        }
    }

    #[test]
    fn cycle_starts_after_origin_and_wraps_both_ways() {
        let mut snapshot = snapshot();
        snapshot.clients.push(HyprClient {
            hidden: true,
            ..client("0xe", 1)
        });
        let mut forward = Selection::begin(&snapshot, Direction::Forward).expect("forward");
        assert_eq!(forward.selected().address, "0xb");
        forward.step(Direction::Backward);
        assert_eq!(forward.selected().address, "0xa");
        forward.step(Direction::Backward);
        assert_eq!(forward.selected().address, "0xd");
        let backward = Selection::begin(&snapshot, Direction::Backward).expect("backward");
        assert_eq!(backward.selected().address, "0xd");
    }

    #[test]
    fn workspace_and_position_order_survives_a_focus_change() {
        let mut snapshot = snapshot();
        for (window, (id, x)) in
            snapshot
                .clients
                .iter_mut()
                .zip([(1, 10), (2, 0), (1, 360), (3, 0)])
        {
            window.workspace = WorkspaceRef {
                id,
                name: id.to_string(),
            };
            window.position = [x, 0];
        }
        let mut selection = Selection::begin(&snapshot, Direction::Forward).expect("switcher");
        let order = |selection: &Selection| {
            selection
                .windows
                .iter()
                .map(|window| window.address.clone())
                .collect::<Vec<_>>()
        };
        assert_eq!(order(&selection), ["0xc", "0xb", "0xd", "0xa"]);
        assert_eq!(selection.selected().address, "0xb"); // MRU tap target
        selection.step(Direction::Forward);
        assert_eq!(selection.selected().address, "0xd"); // spatial neighbor
        snapshot.active_window.as_mut().expect("origin").address = "0xb".into();
        let next = Selection::begin(&snapshot, Direction::Forward).expect("switcher after focus");
        assert_eq!(order(&next), order(&selection));
        assert_eq!(next.selected().address, "0xa");
    }

    #[test]
    fn closing_selected_window_keeps_order_and_selects_a_live_neighbor() {
        let mut snapshot = snapshot();
        let mut cycle = Selection::begin(&snapshot, Direction::Forward).expect("cycle");
        snapshot.clients.retain(|window| window.address != "0xb");
        snapshot.clients.push(client("0xe", 0));
        snapshot.clients.reverse();
        cycle.reconcile(&snapshot);
        assert_eq!(cycle.selected().address, "0xc");
        assert_eq!(cycle.windows.len(), 3);
    }

    #[test]
    fn a_single_window_is_selectable_from_an_empty_workspace() {
        let mut snapshot = snapshot();
        snapshot.clients.retain(|window| window.address == "0xa");
        assert!(Selection::begin(&snapshot, Direction::Forward).is_none());
        snapshot.active_window = None;
        assert_eq!(
            Selection::begin(&snapshot, Direction::Forward)
                .expect("enter window")
                .index,
            0
        );
    }

    #[test]
    fn capture_handle_uses_lower_address_bits_and_rejects_invalid_addresses() {
        assert_eq!(capture_handle("0x11120345678"), Some(0x20345678));
        assert_eq!(capture_handle("0x0"), None);
        assert_eq!(capture_handle("address:0xab"), None);
    }
}
