//! Compact inline System Tray widget rendering StatusNotifierItem icons right in the bar.
//!
//! Renders zero chrome and hides itself completely when no active tray items exist.

use std::path::Path;
use std::rc::Rc;

use gtk4::prelude::*;

use crate::state::tray::{TrayItem, TrayMenuItem, TrayService};

/// Populate a bar's tray container with aligned, clickable SNI icons.
///
/// The container automatically hides itself when there are zero visible tray items.
pub fn populate_tray_box(
    container: &gtk4::Box,
    items: &[TrayItem],
    icon_size: i32,
    service: Option<&Rc<TrayService>>,
) {
    while let Some(child) = container.first_child() {
        container.remove(&child);
    }

    let visible: Vec<&TrayItem> = items.iter().filter(|it| it.is_visible()).collect();
    container.set_visible(!visible.is_empty());
    if visible.is_empty() {
        return;
    }

    let target_px = icon_size.max(14);
    for item in visible {
        let btn = gtk4::Button::new();
        btn.add_css_class("bar-icon-btn");
        btn.add_css_class("tray-item-btn");
        btn.set_focusable(false);
        btn.set_valign(gtk4::Align::Center);
        btn.set_halign(gtk4::Align::Center);
        btn.set_cursor_from_name(Some("pointer"));
        if item.needs_attention() {
            btn.add_css_class("tray-attention");
        }
        let tip = item.display_tooltip();
        if !tip.is_empty() {
            btn.set_tooltip_text(Some(&tip));
            btn.update_property(&[gtk4::accessible::Property::Label(&tip)]);
        }

        let img = make_tray_image(item, target_px);
        btn.set_child(Some(&img));

        if let Some(svc) = service {
            let svc_left = Rc::clone(svc);
            let key_left = item.key.clone();
            let is_menu = item.item_is_menu;
            let btn_weak_left = btn.downgrade();
            btn.connect_clicked(move |_| {
                if is_menu {
                    if let Some(b) = btn_weak_left.upgrade() {
                        open_tray_menu(&b, &svc_left, &key_left);
                    }
                } else {
                    svc_left.activate(&key_left, 0, 0);
                }
            });

            // Right-click opens dbusmenu popover.
            let right_click = gtk4::GestureClick::builder().button(3).build();
            let svc_right = Rc::clone(svc);
            let key_right = item.key.clone();
            let btn_weak_right = btn.downgrade();
            right_click.connect_released(move |_, _, _, _| {
                if let Some(b) = btn_weak_right.upgrade() {
                    open_tray_menu(&b, &svc_right, &key_right);
                }
            });
            btn.add_controller(right_click);

            // Middle-click invokes SecondaryActivate.
            let mid_click = gtk4::GestureClick::builder().button(2).build();
            let svc_mid = Rc::clone(svc);
            let key_mid = item.key.clone();
            mid_click.connect_released(move |_, _, _, _| {
                svc_mid.secondary_activate(&key_mid, 0, 0);
            });
            btn.add_controller(mid_click);
        }

        container.append(&btn);
    }
}

fn make_tray_image(item: &TrayItem, pixel_size: i32) -> gtk4::Image {
    let img = if let Some(pixmap) = &item.pixmap {
        let bytes = glib::Bytes::from(&pixmap.rgba);
        let tex = gdk4::MemoryTexture::new(
            pixmap.width,
            pixmap.height,
            gdk4::MemoryFormat::R8g8b8a8,
            &bytes,
            (pixmap.width as usize) * 4,
        );
        gtk4::Image::from_paintable(Some(&tex))
    } else if !item.icon_name.is_empty() {
        if let Some(file) = resolve_icon_from_theme_path(&item.icon_name, &item.icon_theme_path) {
            gtk4::Image::from_file(file)
        } else {
            gtk4::Image::from_icon_name(&item.icon_name)
        }
    } else {
        gtk4::Image::from_icon_name("application-x-executable-symbolic")
    };
    img.set_pixel_size(pixel_size);
    img.add_css_class("tray-icon");
    img
}

fn resolve_icon_from_theme_path(icon_name: &str, theme_path: &str) -> Option<std::path::PathBuf> {
    if icon_name.is_empty() {
        return None;
    }
    let direct = Path::new(icon_name);
    if direct.is_absolute() && direct.is_file() {
        return Some(direct.to_path_buf());
    }
    if theme_path.is_empty() {
        return None;
    }
    let base = Path::new(theme_path);
    for ext in ["svg", "png", "xpm"] {
        let cand = base.join(format!("{icon_name}.{ext}"));
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

fn open_tray_menu(anchor: &gtk4::Button, service: &Rc<TrayService>, key: &str) {
    let svc_cb = Rc::clone(service);
    let key_owned = key.to_owned();
    let anchor_weak = anchor.downgrade();
    service.fetch_menu(key, move |root_opt| {
        let Some(anchor) = anchor_weak.upgrade() else {
            return;
        };
        let Some(root) = root_opt else {
            // App exposes no dbusmenu — fall back to Activate on click.
            svc_cb.activate(&key_owned, 0, 0);
            return;
        };
        let entries: Vec<TrayMenuItem> = root
            .children
            .into_iter()
            .filter(|c| c.visible)
            .collect();
        if entries.is_empty() {
            svc_cb.activate(&key_owned, 0, 0);
            return;
        }

        let pop = gtk4::Popover::new();
        pop.add_css_class("tray-menu-popover");
        pop.set_has_arrow(false);
        pop.set_parent(&anchor);
        pop.connect_closed(|p| {
            p.unparent();
        });

        let menu_box = gtk4::Box::new(gtk4::Orientation::Vertical, 2);
        menu_box.add_css_class("tray-menu-box");
        let pop_weak = pop.downgrade();
        append_menu_items(&menu_box, &entries, &svc_cb, &key_owned, &pop_weak);
        pop.set_child(Some(&menu_box));
        pop.popup();
    });
}

fn append_menu_items(
    menu_box: &gtk4::Box,
    items: &[TrayMenuItem],
    service: &Rc<TrayService>,
    key: &str,
    pop_weak: &glib::WeakRef<gtk4::Popover>,
) {
    for item in items {
        if !item.visible {
            continue;
        }
        if item.is_separator {
            let sep = gtk4::Separator::new(gtk4::Orientation::Horizontal);
            sep.add_css_class("tray-menu-sep");
            menu_box.append(&sep);
            continue;
        }
        let text = if item.toggle_type == "checkmark" && item.toggle_state == 1 {
            format!("✓  {}", item.label)
        } else if item.toggle_type == "radio" && item.toggle_state == 1 {
            format!("•  {}", item.label)
        } else {
            item.label.clone()
        };
        let btn = gtk4::Button::with_label(&text);
        btn.add_css_class("tray-menu-item");
        btn.set_sensitive(item.enabled);
        btn.set_focusable(false);
        if let Some(child) = btn.child().and_then(|c| c.downcast::<gtk4::Label>().ok()) {
            child.set_xalign(0.0);
        }
        let svc = Rc::clone(service);
        let key_owned = key.to_owned();
        let item_id = item.id;
        let pop_ref = pop_weak.clone();
        btn.connect_clicked(move |_| {
            if let Some(p) = pop_ref.upgrade() {
                p.popdown();
            }
            svc.menu_event(&key_owned, item_id);
        });
        menu_box.append(&btn);
    }
}
