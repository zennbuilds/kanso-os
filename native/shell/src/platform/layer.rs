//! GTK4 layer-shell surface setup, monitor resolution, and popup positioning.

use crate::config::preferences::{BarPosition, Margins};
use crate::platform::hyprland::{CursorPos, HyprMonitor, HyprlandClient};
use gdk4::prelude::*;
use gtk4::prelude::*;
use gtk4_layer_shell::{Edge, KeyboardMode, Layer, LayerShell};

pub const PREVIEW_TOP_OFFSET: i32 = 62;

/// Anchored edges for a layer-shell surface.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct EdgeAnchors {
    pub top: bool,
    pub right: bool,
    pub bottom: bool,
    pub left: bool,
}

/// Edge margins (`top`, `right`, `bottom`, `left`) in logical pixels.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct EdgeMargins {
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
    pub left: i32,
}

impl EdgeMargins {
    pub fn at(edge: BarPosition, distance: i32) -> Self {
        let mut result = Self::default();
        match edge {
            BarPosition::Top => result.top = distance,
            BarPosition::Left => result.left = distance,
            BarPosition::Bottom => result.bottom = distance,
            BarPosition::Right => result.right = distance,
        }
        result
    }

    /// Margins follow the bar around the display, keeping start and end in reading order.
    pub fn bar(edge: BarPosition, margins: &Margins, preview: bool) -> Self {
        let mut result = Self::at(
            edge,
            margins.top + if preview { PREVIEW_TOP_OFFSET } else { 0 },
        );
        if edge.is_vertical() {
            result.top = margins.left;
            result.bottom = margins.right;
        } else {
            result.left = margins.left;
            result.right = margins.right;
        }
        result
    }

    pub fn apply(self, window: &impl IsA<gtk4::Window>) {
        set_margins(window, self.top, self.right, self.bottom, self.left);
    }
}

/// Bar layer origin in monitor-local coordinates.
pub fn bar_origin(
    edge: BarPosition,
    margins: EdgeMargins,
    monitor: (i32, i32),
    size: (i32, i32),
) -> (i32, i32) {
    let x = if edge == BarPosition::Right {
        monitor.0 - margins.right - size.0
    } else {
        margins.left
    };
    let y = if edge == BarPosition::Bottom {
        monitor.1 - margins.bottom - size.1
    } else {
        margins.top
    };
    (x, y)
}

/// Complete declarative configuration for a layer-shell window.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LayerConfig {
    pub namespace: String,
    pub layer: Layer,
    pub anchors: EdgeAnchors,
    pub margins: EdgeMargins,
    pub keyboard_mode: KeyboardMode,
    pub exclusive_zone: i32,
}

impl LayerConfig {
    /// Docked desktop bar spanning the selected monitor edge.
    pub fn bar(
        namespace: impl Into<String>,
        position: BarPosition,
        margins: &Margins,
        exclusive_zone: i32,
        preview: bool,
    ) -> Self {
        let vertical = position.is_vertical();
        Self {
            namespace: namespace.into(),
            layer: Layer::Top,
            anchors: EdgeAnchors {
                top: vertical || position == BarPosition::Top,
                right: !vertical || position == BarPosition::Right,
                bottom: vertical || position == BarPosition::Bottom,
                left: !vertical || position == BarPosition::Left,
            },
            margins: EdgeMargins::bar(position, margins, preview),
            keyboard_mode: KeyboardMode::None,
            exclusive_zone: if preview { -1 } else { exclusive_zone },
        }
    }

    pub fn bar_drag() -> Self {
        let mut config = Self::backdrop_below_bar(0);
        config.namespace = "kanso-bar-drag".to_owned();
        config.layer = Layer::Overlay;
        config
    }

    /// Bar popup (`glass-sound`, `glass-calendar`, `glass-companion`, etc.).
    pub fn popup(
        namespace: impl Into<String>,
        anchored_left: bool,
        top_margin: i32,
        preview: bool,
    ) -> Self {
        Self {
            namespace: namespace.into(),
            layer: Layer::Top,
            anchors: EdgeAnchors {
                top: true,
                right: !anchored_left,
                bottom: false,
                left: anchored_left,
            },
            margins: EdgeMargins {
                top: top_margin + if preview { PREVIEW_TOP_OFFSET } else { 0 },
                right: 12,
                bottom: 0,
                left: 12,
            },
            keyboard_mode: KeyboardMode::OnDemand,
            exclusive_zone: -1,
        }
    }

    /// Fullscreen click-away backdrop paired with an open popup (`glass-popup-backdrop`).
    pub fn backdrop() -> Self {
        Self::backdrop_below_bar(52)
    }

    /// Click-away backdrop starting below the bar (`top_margin`) so bar buttons remain single-click interactive.
    pub fn backdrop_below_bar(top_margin: i32) -> Self {
        Self::popup_backdrop(EdgeMargins::at(BarPosition::Top, top_margin.max(0)))
    }

    pub fn popup_backdrop(margins: EdgeMargins) -> Self {
        Self {
            namespace: "glass-popup-backdrop".to_string(),
            layer: Layer::Top,
            anchors: EdgeAnchors {
                top: true,
                right: true,
                bottom: true,
                left: true,
            },
            margins,
            keyboard_mode: KeyboardMode::None,
            exclusive_zone: -1,
        }
    }

    /// Top-right notification toast (`glass-notification`).
    pub fn notification(top_margin: i32, preview: bool) -> Self {
        Self {
            namespace: "glass-notification".to_string(),
            layer: Layer::Top,
            anchors: EdgeAnchors {
                top: true,
                right: true,
                bottom: false,
                left: false,
            },
            margins: EdgeMargins {
                top: top_margin + if preview { PREVIEW_TOP_OFFSET } else { 0 },
                right: 12,
                bottom: 0,
                left: 12,
            },
            keyboard_mode: KeyboardMode::None,
            exclusive_zone: -1,
        }
    }

    /// Bottom-centered non-interactive OSD (`glass-feedback`).
    pub fn feedback() -> Self {
        Self {
            namespace: "glass-feedback".to_string(),
            layer: Layer::Overlay,
            anchors: EdgeAnchors {
                top: false,
                right: false,
                bottom: true,
                left: false,
            },
            margins: EdgeMargins {
                top: 0,
                right: 0,
                bottom: 96,
                left: 0,
            },
            keyboard_mode: KeyboardMode::None,
            exclusive_zone: -1,
        }
    }

    /// Fullscreen frozen-frame screenshot selection surface (`kanso-screenshot`).
    pub fn screenshot_overlay(exclusive: bool) -> Self {
        Self {
            namespace: "kanso-screenshot".to_string(),
            layer: Layer::Overlay,
            anchors: EdgeAnchors {
                top: true,
                right: true,
                bottom: true,
                left: true,
            },
            margins: EdgeMargins::default(),
            keyboard_mode: if exclusive {
                KeyboardMode::Exclusive
            } else {
                KeyboardMode::OnDemand
            },
            exclusive_zone: -1,
        }
    }

    /// Floating post-capture preview card (`kanso-screenshot-card`).
    pub fn screenshot_card() -> Self {
        Self {
            namespace: "kanso-screenshot-card".to_string(),
            layer: Layer::Top,
            anchors: EdgeAnchors {
                top: false,
                right: true,
                bottom: true,
                left: false,
            },
            margins: EdgeMargins {
                top: 0,
                right: 16,
                bottom: 16,
                left: 0,
            },
            keyboard_mode: KeyboardMode::OnDemand,
            exclusive_zone: -1,
        }
    }

    /// Click-through delayed-capture countdown HUD (`kanso-screenshot-countdown`).
    pub fn screenshot_countdown() -> Self {
        Self {
            namespace: "kanso-screenshot-countdown".to_string(),
            layer: Layer::Overlay,
            anchors: EdgeAnchors {
                top: true,
                right: true,
                bottom: false,
                left: false,
            },
            // Below the bar pill (top ~72px) so the HUD never hides behind it.
            margins: EdgeMargins {
                top: 84,
                right: 16,
                bottom: 0,
                left: 0,
            },
            keyboard_mode: KeyboardMode::None,
            exclusive_zone: -1,
        }
    }

    /// Centered native annotator surface (`kanso-screenshot-editor`).
    pub fn screenshot_editor() -> Self {
        Self {
            namespace: "kanso-screenshot-editor".to_string(),
            layer: Layer::Overlay,
            anchors: EdgeAnchors::default(),
            margins: EdgeMargins::default(),
            keyboard_mode: KeyboardMode::Exclusive,
            exclusive_zone: 0,
        }
    }

    /// Modal overlay dialog for BlueZ pairing (`glass-bluetooth-pairing`).
    pub fn pairing_dialog() -> Self {
        Self {
            namespace: "glass-bluetooth-pairing".to_string(),
            layer: Layer::Overlay,
            anchors: EdgeAnchors::default(),
            margins: EdgeMargins::default(),
            keyboard_mode: KeyboardMode::Exclusive,
            exclusive_zone: 0,
        }
    }
}

/// Initialize a `gtk4::Window` as a layer-shell surface with the given `LayerConfig`.
/// Must be called before the window is realized.
pub fn init_layer_window(
    window: &impl IsA<gtk4::Window>,
    monitor: Option<&gdk4::Monitor>,
    config: &LayerConfig,
) {
    window.init_layer_shell();
    window.set_namespace(Some(&config.namespace));
    window.set_monitor(monitor);
    window.set_layer(config.layer);
    window.set_anchor(Edge::Top, config.anchors.top);
    window.set_anchor(Edge::Right, config.anchors.right);
    window.set_anchor(Edge::Bottom, config.anchors.bottom);
    window.set_anchor(Edge::Left, config.anchors.left);
    set_margins(
        window,
        config.margins.top,
        config.margins.right,
        config.margins.bottom,
        config.margins.left,
    );
    window.set_keyboard_mode(config.keyboard_mode);
    window.set_exclusive_zone(config.exclusive_zone);
}

pub fn set_margins(
    window: &impl IsA<gtk4::Window>,
    top: i32,
    right: i32,
    bottom: i32,
    left: i32,
) {
    window.set_margin(Edge::Top, top);
    window.set_margin(Edge::Right, right);
    window.set_margin(Edge::Bottom, bottom);
    window.set_margin(Edge::Left, left);
}

pub fn set_exclusive_zone(window: &impl IsA<gtk4::Window>, zone: i32) {
    window.set_exclusive_zone(zone);
}

/// Make a layer surface click-through by clearing its Wayland input region.
pub fn clear_input_region(window: &impl IsA<gtk4::Window>) {
    if let Some(surface) = window.as_ref().surface() {
        let region = cairo::Region::create();
        surface.set_input_region(Some(&region));
    }
}

/// Select the Hyprland monitor containing `cursor`, respecting scale and rotation,
/// falling back to the focused monitor (matching `shell_placement.py::pointer_monitor`).
pub fn pointer_monitor<'a>(
    monitors: &'a [HyprMonitor],
    cursor: &CursorPos,
) -> Option<&'a HyprMonitor> {
    for monitor in monitors {
        if monitor.disabled {
            continue;
        }
        let (width, height) = if monitor.transform.rem_euclid(2) != 0 {
            (monitor.height as f64, monitor.width as f64)
        } else {
            (monitor.width as f64, monitor.height as f64)
        };
        let scale = if monitor.scale > 0.0 {
            monitor.scale
        } else {
            1.0
        };
        let x0 = monitor.x as f64;
        let y0 = monitor.y as f64;
        if cursor.x >= x0
            && cursor.x < x0 + width / scale
            && cursor.y >= y0
            && cursor.y < y0 + height / scale
        {
            return Some(monitor);
        }
    }
    monitors.iter().find(|m| m.focused && !m.disabled)
}

/// Find the `gdk4::Monitor` matching a Hyprland connector name (e.g. `eDP-1`).
pub fn find_gdk_monitor(display: &gdk4::Display, connector: &str) -> Option<gdk4::Monitor> {
    let list = display.monitors();
    for idx in 0..list.n_items() {
        if let Some(obj) = list.item(idx)
            && let Ok(mon) = obj.downcast::<gdk4::Monitor>()
            && mon.connector().as_deref() == Some(connector)
        {
            return Some(mon);
        }
    }
    None
}

/// Resolve the `gdk4::Monitor` under the pointer via Hyprland IPC, falling back to monitor 0.
pub fn resolve_pointer_gdk_monitor(
    display: &gdk4::Display,
    hypr: Option<&HyprlandClient>,
) -> Option<gdk4::Monitor> {
    if let Some(client) = hypr
        && let (Ok(monitors), Ok(cursor)) = (client.monitors(), client.cursor_pos())
        && let Some(target) = pointer_monitor(&monitors, &cursor)
        && let Some(gdk_mon) = find_gdk_monitor(display, &target.name)
    {
        return Some(gdk_mon);
    }
    display
        .monitors()
        .item(0)
        .and_then(|obj| obj.downcast::<gdk4::Monitor>().ok())
}

/// Computed layer coordinates for an anchored bar popup.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PopupPlacement {
    pub left_margin: i32,
    pub top_margin: i32,
    pub backdrop_top_margin: i32,
    pub anchor_x: f64,
    pub pill_span: Option<(f64, f64)>,
}

/// Compute anchored popup horizontal/vertical placement and `PopupMorph` neck coordinates.
#[allow(clippy::too_many_arguments)]
pub fn compute_popup_placement(
    monitor_width: i32,
    root_width: i32,
    root_left_anchored: bool,
    root_left_margin: i32,
    root_top_margin: i32,
    root_height: i32,
    anchor_bounds: (f64, f64),         // (x, width) in root coordinates
    pill_bounds: Option<(f64, f64, f64)>, // (x, y, width, height) reduced to (x, y+height, width)
    card_width: i32,
    shadow_pad_x: f64,
) -> PopupPlacement {
    let total_w = card_width as f64 + shadow_pad_x * 2.0;
    let geom_w = monitor_width.max(1) as f64;
    let root_x = if root_left_anchored {
        root_left_margin as f64
    } else {
        (geom_w - root_width as f64) / 2.0
    };
    let (anchor_local_x, anchor_w) = anchor_bounds;
    let center_screen_x = root_x + anchor_local_x + anchor_w / 2.0;
    let desired_left = center_screen_x - total_w / 2.0;
    let max_left = (geom_w - total_w - 4.0).max(4.0);
    let win_left = desired_left.clamp(4.0, max_left).round();
    let min_ax = shadow_pad_x + 28.0;
    let max_ax = (total_w - shadow_pad_x - 28.0).max(min_ax);
    let anchor_x = (center_screen_x - win_left).clamp(min_ax, max_ax);

    let (bar_bottom, pill_span) = match pill_bounds {
        Some((px, p_bottom, pw)) => {
            let pill_left = root_x + px - win_left;
            let pill_right = pill_left + pw;
            (
                root_top_margin + p_bottom.round() as i32,
                Some((pill_left, pill_right)),
            )
        }
        None => (root_top_margin + (root_height - 10).max(0), None),
    };
    let top_margin = (bar_bottom - 1).max(0);
    // Keep the click-away backdrop below the entire bar window (including outer shadows/padding)
    // so clicks anywhere along the top bar reach sibling bar buttons directly in one click.
    let backdrop_top_margin = (root_top_margin + root_height).max(bar_bottom).max(0);

    PopupPlacement {
        left_margin: win_left as i32,
        // 1px overlap into `.bar-row`'s bottom border keeps PopupMorph `y = 0.0` flush without a seam.
        top_margin,
        backdrop_top_margin,
        anchor_x,
        pill_span,
    }
}

/// Position a popup on the desktop side of its bar button.
pub fn position_popup(
    window: &impl IsA<gtk4::Window>,
    monitor: &gdk4::Monitor,
    anchor: &gtk4::Widget,
    position: BarPosition,
    card_width: i32,
    shadow_pad_x: f64,
) -> Option<(PopupPlacement, EdgeMargins)> {
    let root_widget = anchor.root()?;
    let root_window = root_widget.clone().downcast::<gtk4::Window>().ok()?;
    let bounds = anchor.compute_bounds(&root_widget)?;
    let pill = find_ancestor_with_css_class(anchor, "bar-row")
        .and_then(|pill| pill.compute_bounds(&root_widget));
    let geom = monitor.geometry();

    match position {
        BarPosition::Top | BarPosition::Bottom => {
            let bottom = position == BarPosition::Bottom;
            let edge = if bottom { Edge::Bottom } else { Edge::Top };
            let pill_bounds = pill.map(|rect| {
                let near = if bottom {
                    root_widget.height() as f32 - rect.y()
                } else {
                    rect.y() + rect.height()
                };
                (
                    f64::from(rect.x()),
                    f64::from(near),
                    f64::from(rect.width()),
                )
            });
            let placement = compute_popup_placement(
                geom.width(),
                root_widget.width(),
                root_window.is_anchor(Edge::Left),
                root_window.margin(Edge::Left),
                root_window.margin(edge),
                root_widget.height(),
                (f64::from(bounds.x()), f64::from(bounds.width())),
                pill_bounds,
                card_width,
                shadow_pad_x,
            );
            window.set_anchor(Edge::Right, false);
            window.set_anchor(Edge::Left, true);
            window.set_anchor(Edge::Top, !bottom);
            window.set_anchor(Edge::Bottom, bottom);
            let mut margins = EdgeMargins::at(position, placement.top_margin);
            margins.left = placement.left_margin;
            margins.apply(window);
            Some((
                placement,
                EdgeMargins::at(position, placement.backdrop_top_margin),
            ))
        }
        BarPosition::Left | BarPosition::Right => {
            let right = position == BarPosition::Right;
            let edge = if right { Edge::Right } else { Edge::Left };
            let bar_edge = root_window.margin(edge) + root_widget.width();
            let pill_edge = pill.map_or(bar_edge, |rect| {
                let extent = if right {
                    f64::from(root_widget.width()) - f64::from(rect.x())
                } else {
                    f64::from(rect.x() + rect.width())
                };
                root_window.margin(edge) + extent.round() as i32
            });
            let total_width = card_width + (shadow_pad_x * 2.0) as i32;
            let popup_height = window.as_ref().child().map_or(0, |child| {
                child.measure(gtk4::Orientation::Vertical, total_width).1
            });
            let button_y = f64::from(root_window.margin(Edge::Top))
                + f64::from(bounds.y() + bounds.height() / 2.0);
            let top = ((button_y - f64::from(popup_height) / 2.0).round() as i32)
                .clamp(4, (geom.height() - popup_height - 4).max(4));
            let mut margins = EdgeMargins::at(
                position,
                (pill_edge - shadow_pad_x as i32 + 12).max(bar_edge),
            );
            margins.top = top;
            window.set_anchor(Edge::Top, true);
            window.set_anchor(Edge::Bottom, false);
            window.set_anchor(Edge::Left, !right);
            window.set_anchor(Edge::Right, right);
            margins.apply(window);
            let placement = PopupPlacement {
                left_margin: margins.left,
                top_margin: top,
                backdrop_top_margin: 0,
                anchor_x: f64::from(total_width) / 2.0,
                pill_span: None,
            };
            Some((placement, EdgeMargins::at(position, bar_edge)))
        }
    }
}

fn find_ancestor_with_css_class(widget: &gtk4::Widget, class_name: &str) -> Option<gtk4::Widget> {
    let mut current = Some(widget.clone());
    while let Some(w) = current {
        if w.has_css_class(class_name) {
            return Some(w);
        }
        current = w.parent();
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::platform::hyprland::WorkspaceRef;

    fn sample_monitor(name: &str, x: i32, y: i32, width: i32, height: i32) -> HyprMonitor {
        HyprMonitor {
            id: 0,
            name: name.to_string(),
            width,
            height,
            x,
            y,
            scale: 1.0,
            transform: 0,
            focused: false,
            disabled: false,
            reserved: [0; 4],
            active_workspace: WorkspaceRef {
                id: 1,
                name: "1".to_string(),
            },
        }
    }

    #[test]
    fn pointer_monitor_handles_scale_and_90_deg_rotation() {
        let mut rotated = sample_monitor("DP-1", 1000, 0, 1080, 1920);
        rotated.scale = 1.5;
        rotated.transform = 1; // swaps width/height -> logical 1280 x 720

        let monitors = vec![rotated];
        let inside = pointer_monitor(&monitors, &CursorPos { x: 1300.0, y: 700.0 });
        assert_eq!(inside.map(|m| m.name.as_str()), Some("DP-1"));

        let outside = pointer_monitor(&monitors, &CursorPos { x: 1600.0, y: 750.0 });
        assert!(outside.is_none());
    }

    #[test]
    fn pointer_monitor_falls_back_to_focused_when_outside_all() {
        let mut m1 = sample_monitor("eDP-1", 0, 0, 1920, 1080);
        m1.focused = true;
        let m2 = sample_monitor("HDMI-A-1", 1920, 0, 1920, 1080);

        let monitors = [m1, m2];
        let found = pointer_monitor(&monitors, &CursorPos { x: -50.0, y: -50.0 });
        assert_eq!(found.map(|m| m.name.as_str()), Some("eDP-1"));
    }

    #[test]
    fn popup_placement_clamps_to_screen_edges() {
        // Anchor near right edge of a 1920px monitor.
        let right_edge = compute_popup_placement(
            1920,
            1896,
            true,
            12,
            10,
            48,
            (1840.0, 40.0),
            Some((1500.0, 44.0, 390.0)),
            360,
            24.0,
        );
        // total_w = 408; max left = 1920 - 408 - 4 = 1508.
        assert_eq!(right_edge.left_margin, 1508);
        assert_eq!(right_edge.top_margin, 53); // 10 + 44 - 1 (1px border overlap)
        assert_eq!(right_edge.backdrop_top_margin, 58); // 10 + 48 full bar bottom
        assert!(right_edge.anchor_x <= 408.0 - 24.0 - 28.0);
        assert!(right_edge.pill_span.is_some());

        // Anchor near left edge.
        let left_edge = compute_popup_placement(
            1920,
            1896,
            true,
            12,
            10,
            48,
            (8.0, 36.0),
            None,
            360,
            24.0,
        );
        assert_eq!(left_edge.left_margin, 4);
        assert_eq!(left_edge.top_margin, 47); // 10 + (48 - 10) - 1
        assert!(left_edge.anchor_x >= 24.0 + 28.0);
    }

    #[test]
    fn popup_placement_stays_flush_across_pills_continuous_preview_and_slim_bars() {
        // Continuous bar layout (`bar-row` spans whole root) in preview mode (`top = 10 + 62 = 72`).
        let continuous_preview = compute_popup_placement(
            1920,
            1896,
            true,
            12,
            10 + PREVIEW_TOP_OFFSET,
            60,
            (920.0, 120.0),
            Some((6.0, 48.0, 1884.0)),
            360,
            24.0,
        );
        assert_eq!(continuous_preview.top_margin, 72 + 48 - 1);
        // root_x(12) + center(920 + 60) = 992 -> win_left = 992 - 204 = 788; pill_left = 12 + 6 - 788 = -770.
        assert_eq!(continuous_preview.pill_span, Some((-770.0, -770.0 + 1884.0)));

        // Slim top-edge pill bar (`margins.top = 0`, `p_bottom = 26`) must not be pushed down to 28.
        let slim = compute_popup_placement(
            1920,
            1896,
            true,
            12,
            0,
            38,
            (1700.0, 32.0),
            Some((1500.0, 26.0, 390.0)),
            360,
            24.0,
        );
        assert_eq!(slim.top_margin, 25);
        assert!(slim.left_margin >= 4 && slim.left_margin <= 1920 - 408 - 4);
    }

    #[test]
    fn bar_docks_and_reserves_space_on_one_edge() {
        let margins = Margins {
            top: 8,
            right: 14,
            bottom: 9,
            left: 10,
        };
        let expected = [
            (BarPosition::Top, (true, true, false, true), (10, 8)),
            (BarPosition::Bottom, (false, true, true, true), (10, 532)),
            (BarPosition::Left, (true, false, true, true), (8, 10)),
            (BarPosition::Right, (true, true, true, false), (732, 10)),
        ];
        for (edge, anchors, origin) in expected {
            let config = LayerConfig::bar("test-bar", edge, &margins, 69, false);
            let sides = config.anchors;
            let size = if edge.is_vertical() {
                (60, 576)
            } else {
                (776, 60)
            };
            assert_eq!((sides.top, sides.right, sides.bottom, sides.left), anchors);
            assert_eq!(bar_origin(edge, config.margins, (800, 600), size), origin);
            assert_eq!(config.exclusive_zone, 69);
        }
    }

    #[test]
    fn layer_configs_match_shell_contract() {
        let preview_bar = LayerConfig::bar(
            "glass-bar-pills",
            BarPosition::Top,
            &Margins::default(),
            58,
            true,
        );
        assert_eq!(preview_bar.exclusive_zone, -1);
        assert_eq!(preview_bar.margins.top, 72);
        assert_eq!(preview_bar.keyboard_mode, KeyboardMode::None);

        let live_bar = LayerConfig::bar(
            "glass-bar-continuous",
            BarPosition::Top,
            &Margins::default(),
            58,
            false,
        );
        assert_eq!(live_bar.exclusive_zone, 58);
        assert_eq!(live_bar.margins.top, 10);

        let fb = LayerConfig::feedback();
        assert_eq!(fb.layer, Layer::Overlay);
        assert!(fb.anchors.bottom && !fb.anchors.top);
        assert_eq!(fb.margins.bottom, 96);

        let bd = LayerConfig::backdrop_below_bar(53);
        assert_eq!(bd.namespace, "glass-popup-backdrop");
        assert_eq!(bd.margins.top, 53);
        assert_eq!(bd.exclusive_zone, -1);
    }
}
