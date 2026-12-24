//! Native GTK4 visual installer for Kanso OS (`org.kanso_os.Installer`).
//!
//! Zero terminal window, zero TUI remnants, zero Python runtime dependencies.
//! Shares 100% of storage discovery, safety checks, partition math, and the
//! 8-stage Btrfs/LUKS2/Limine engine with `kanso-installer` via `kanso-installer-core`.

mod backend;
mod pages;
mod style;
mod widgets;

use std::cell::{Cell, RefCell};
use std::path::PathBuf;
use std::rc::Rc;

use gdk4::Display;
use gtk4::prelude::*;
use gtk4::{
    Align, Application, ApplicationWindow, Box as GtkBox, Button, CenterBox, CssProvider, Image,
    Label, Orientation, ScrolledWindow, Stack, StackTransitionType,
};

use kanso_installer_core::config::{InstallConfig, detect_system_timezone};
use kanso_installer_core::firmware::Firmware;
use kanso_installer_core::hardware::PreflightSummary;
use kanso_installer_core::rpc::RpcMessage;
use kanso_installer_core::theme::ThemePalette;

use crate::backend::BackendHandle;
use crate::pages::account::AccountPage;
use crate::pages::install::InstallPage;
use crate::pages::locale::LocalePage;
use crate::pages::review::ReviewPage;
use crate::pages::security::SecurityPage;
use crate::pages::storage::{StoragePage, StorageSelection};
use crate::pages::welcome::WelcomePage;
use crate::widgets::logo::build_kanso_mark_bare;
use crate::widgets::step_rail::StepRail;

const APP_ID: &str = "org.kanso_os.Installer";

#[derive(Clone, Debug)]
struct GuiArgs {
    dry_run: bool,
    backend_bin: PathBuf,
    start_step: Option<u8>,
}

fn parse_args() -> GuiArgs {
    let mut args = GuiArgs {
        dry_run: false,
        backend_bin: PathBuf::from("/usr/local/bin/kanso-installer"),
        start_step: None,
    };
    let mut iter = std::env::args().skip(1);
    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--dry-run" => args.dry_run = true,
            "--backend-bin" => {
                if let Some(p) = iter.next() {
                    args.backend_bin = PathBuf::from(p);
                }
            }
            "--start-step" => {
                if let Some(s) = iter.next() {
                    args.start_step = match s.as_str() {
                        "welcome" | "0" => Some(0),
                        "locale" | "region" | "1" => Some(1),
                        "account" | "2" => Some(2),
                        "storage" | "disk" | "3" => Some(3),
                        "security" | "4" => Some(4),
                        "review" | "5" => Some(5),
                        "install" | "6" => Some(6),
                        _ => None,
                    };
                }
            }
            _ => {}
        }
    }
    args
}

type StepNavSlot = Rc<RefCell<Option<Rc<dyn Fn(u8)>>>>;

struct AppState {
    step: u8,
    config: InstallConfig,
    preflight: PreflightSummary,
    storage: Option<StorageSelection>,
    account_valid: bool,
    security_valid: bool,
}

fn build_ui(app: &Application, args: GuiArgs) {
    let palette = ThemePalette::load_active();
    let provider = CssProvider::new();
    if let Some(display) = Display::default() {
        provider.load_from_string(&style::build_css(&palette));
        gtk4::style_context_add_provider_for_display(
            &display,
            &provider,
            gtk4::STYLE_PROVIDER_PRIORITY_USER,
        );
    }

    let (backend_init, msg_rx_init) = BackendHandle::spawn(args.dry_run, args.backend_bin.clone());
    let backend_slot: Rc<RefCell<BackendHandle>> = Rc::new(RefCell::new(backend_init));

    let window = ApplicationWindow::builder()
        .application(app)
        .title("Install Kanso OS")
        .default_width(1020)
        .default_height(700)
        .decorated(false)
        .build();
    window.add_css_class("kanso-installer");
    window.set_size_request(860, 600);

    // Live theme reload when `~/.local/state/kanso/gtk-apps-theme.json` changes.
    if let Some(home) = std::env::var_os("HOME") {
        let theme_path = PathBuf::from(home).join(".local/state/kanso/gtk-apps-theme.json");
        let file = gio::File::for_path(&theme_path);
        if let Ok(monitor) = file.monitor_file(gio::FileMonitorFlags::NONE, gio::Cancellable::NONE) {
            let prov = provider.clone();
            monitor.connect_changed(move |_mon, _f, _other, event| {
                if matches!(
                    event,
                    gio::FileMonitorEvent::Changed
                        | gio::FileMonitorEvent::Created
                        | gio::FileMonitorEvent::ChangesDoneHint
                ) {
                    let next_palette = ThemePalette::load_active();
                    prov.load_from_string(&style::build_css(&next_palette));
                }
            });
            // Tie monitor lifetime directly to the window.
            let mon_keep = Rc::new(RefCell::new(Some(monitor)));
            window.connect_destroy(move |_| {
                mon_keep.borrow_mut().take();
            });
        }
    }

    let initial_tz = detect_system_timezone();
    let initial_config = InstallConfig {
        timezone: initial_tz.clone(),
        ..Default::default()
    };

    let state = Rc::new(RefCell::new(AppState {
        step: 0,
        config: initial_config,
        preflight: PreflightSummary::probe_default(args.dry_run),
        storage: None,
        account_valid: false,
        security_valid: true,
    }));

    let shell = GtkBox::new(Orientation::Vertical, 0);
    window.set_child(Some(&shell));

    // --- Custom Glass Header Bar (CenterBox keeps StepRail dead-center) ---
    let header_handle = gtk4::WindowHandle::new();
    let header = CenterBox::new();
    header.add_css_class("installer-header");

    let brand = GtkBox::new(Orientation::Horizontal, 8);
    brand.set_valign(Align::Center);
    brand.append(&build_kanso_mark_bare(&palette, 20, false));
    let brand_lbl = Label::new(Some("Kanso OS"));
    brand_lbl.add_css_class("brand-label");
    brand.append(&brand_lbl);
    if args.dry_run {
        let dry_box = GtkBox::new(Orientation::Horizontal, 5);
        dry_box.add_css_class("dry-run-badge");
        dry_box.set_valign(Align::Center);
        dry_box.set_margin_start(6);
        let dot = GtkBox::new(Orientation::Horizontal, 0);
        dot.add_css_class("dot-amber");
        dot.set_valign(Align::Center);
        let badge = Label::new(Some("Dry Run"));
        dry_box.append(&dot);
        dry_box.append(&badge);
        brand.append(&dry_box);
    }
    header.set_start_widget(Some(&brand));

    let nav_cb: StepNavSlot = Rc::new(RefCell::new(None));
    let step_rail = {
        let cb_slot = Rc::clone(&nav_cb);
        StepRail::new(
            &palette,
            Rc::new(move |s| {
                if let Some(ref f) = *cb_slot.borrow() {
                    f(s);
                }
            }),
        )
    };
    header.set_center_widget(Some(&step_rail.root));

    let win_controls = GtkBox::new(Orientation::Horizontal, 4);
    win_controls.set_valign(Align::Center);

    let min_win_btn = Button::new();
    let min_icon = Image::from_icon_name("window-minimize-symbolic");
    min_icon.set_pixel_size(14);
    min_win_btn.set_child(Some(&min_icon));
    min_win_btn.add_css_class("window-btn");
    min_win_btn.set_tooltip_text(Some("Minimize"));
    {
        let w = window.clone();
        min_win_btn.connect_clicked(move |_| w.minimize());
    }

    let close_win_btn = Button::new();
    let close_icon = Image::from_icon_name("window-close-symbolic");
    close_icon.set_pixel_size(14);
    close_win_btn.set_child(Some(&close_icon));
    close_win_btn.add_css_class("window-btn");
    close_win_btn.add_css_class("close");
    close_win_btn.set_tooltip_text(Some("Close Installer"));
    {
        let w = window.clone();
        close_win_btn.connect_clicked(move |_| w.close());
    }
    win_controls.append(&min_win_btn);
    win_controls.append(&close_win_btn);
    header.set_end_widget(Some(&win_controls));

    header_handle.set_child(Some(&header));
    shell.append(&header_handle);

    // --- Global Error Bar (surfaces RPC/auth errors on ANY step) ---
    let global_err_bar = GtkBox::new(Orientation::Horizontal, 10);
    global_err_bar.add_css_class("global-error-bar");
    global_err_bar.set_visible(false);
    let global_err_icon = Image::from_icon_name("dialog-error-symbolic");
    global_err_icon.set_valign(Align::Center);
    let global_err_label = Label::new(None);
    global_err_label.set_wrap(true);
    global_err_label.set_halign(Align::Start);
    global_err_label.set_hexpand(true);
    let global_err_retry = Button::with_label("Retry");
    global_err_retry.add_css_class("btn-secondary");
    global_err_retry.set_valign(Align::Center);
    let global_err_dismiss = Button::with_label("Dismiss");
    global_err_dismiss.add_css_class("btn-ghost");
    global_err_dismiss.set_valign(Align::Center);
    global_err_bar.append(&global_err_icon);
    global_err_bar.append(&global_err_label);
    global_err_bar.append(&global_err_retry);
    global_err_bar.append(&global_err_dismiss);
    shell.append(&global_err_bar);
    {
        let bar = global_err_bar.clone();
        global_err_dismiss.connect_clicked(move |_| bar.set_visible(false));
    }

    // --- Animated Main Stack ---
    let stack = Stack::new();
    stack.set_transition_type(StackTransitionType::SlideLeftRight);
    stack.set_transition_duration(230);
    stack.set_vexpand(true);
    stack.set_hexpand(true);

    // --- Bottom Footer Navigation Bar ---
    let footer = GtkBox::new(Orientation::Horizontal, 12);
    footer.add_css_class("installer-footer");
    let back_btn = Button::with_label("←  Back");
    back_btn.add_css_class("btn-ghost-nav");
    back_btn.set_valign(Align::Center);
    let footer_hint = Label::new(None);
    footer_hint.add_css_class("field-hint");
    footer_hint.set_hexpand(true);
    footer_hint.set_halign(Align::Center);
    footer_hint.set_valign(Align::Center);
    let next_btn = Button::with_label("Continue  →");
    next_btn.add_css_class("cta-primary");
    next_btn.set_valign(Align::Center);
    footer.append(&back_btn);
    footer.append(&footer_hint);
    footer.append(&next_btn);

    let update_footer = Rc::new({
        let st = Rc::clone(&state);
        let back = back_btn.clone();
        let next = next_btn.clone();
        let hint = footer_hint.clone();
        let ft = footer.clone();
        let rail = step_rail.clone();
        move |confirmed: bool| {
            let s = st.borrow();
            rail.set_active(s.step, s.step == 6);
            match s.step {
                0 | 6 => ft.set_visible(false),
                1 => {
                    ft.set_visible(true);
                    back.set_label("←  Welcome");
                    next.set_label("Continue  →");
                    next.remove_css_class("cta-danger");
                    next.add_css_class("cta-primary");
                    next.set_sensitive(true);
                    hint.set_text("");
                }
                2 => {
                    ft.set_visible(true);
                    back.set_label("←  Region");
                    next.set_label("Choose Drive  →");
                    next.remove_css_class("cta-danger");
                    next.add_css_class("cta-primary");
                    next.set_sensitive(s.account_valid);
                    hint.set_text(if s.account_valid {
                        ""
                    } else {
                        "Fill in your name and password to continue."
                    });
                }
                3 => {
                    ft.set_visible(true);
                    back.set_label("←  Account");
                    next.set_label("Security Options  →");
                    next.remove_css_class("cta-danger");
                    next.add_css_class("cta-primary");
                    next.set_sensitive(s.storage.is_some());
                    hint.set_text(if s.storage.is_some() {
                        ""
                    } else {
                        "Select a drive to continue."
                    });
                }
                4 => {
                    ft.set_visible(true);
                    back.set_label("←  Storage");
                    next.set_label("Review Plan  →");
                    next.remove_css_class("cta-danger");
                    next.add_css_class("cta-primary");
                    next.set_sensitive(s.security_valid && s.storage.is_some());
                    hint.set_text("");
                }
                5 => {
                    ft.set_visible(true);
                    back.set_label("←  Security");
                    let wipe = s.storage.as_ref().is_some_and(|st_sel| st_sel.plan.wipe_disk);
                    if wipe {
                        next.set_label("Erase & Install Kanso OS");
                        next.remove_css_class("cta-primary");
                        next.add_css_class("cta-danger");
                    } else {
                        next.set_label("Install Kanso OS Now");
                        next.remove_css_class("cta-danger");
                        next.add_css_class("cta-primary");
                    }
                    next.set_sensitive(confirmed);
                    hint.set_text("");
                }
                _ => {}
            }
        }
    });

    // --- Build Pages ---
    let go_to_ref: StepNavSlot = Rc::new(RefCell::new(None));

    let welcome_page = {
        let g = Rc::clone(&go_to_ref);
        let w = window.clone();
        WelcomePage::new(
            &palette,
            args.dry_run,
            Rc::new(move || {
                if let Some(ref f) = *g.borrow() {
                    f(1);
                }
            }),
            Rc::new(move || w.close()),
        )
    };
    welcome_page.update_preflight(&state.borrow().preflight);

    let locale_page = {
        let st = Rc::clone(&state);
        LocalePage::new(
            "us".to_string(),
            initial_tz,
            "en_US.UTF-8".to_string(),
            args.dry_run,
            Rc::new(move |kb, tz, loc| {
                let mut s = st.borrow_mut();
                s.config.keyboard_code = kb;
                s.config.timezone = tz;
                s.config.locale = loc;
            }),
        )
    };

    let review_confirmed = Rc::new(Cell::new(false));

    let account_page = {
        let st = Rc::clone(&state);
        let uf = Rc::clone(&update_footer);
        let rc = Rc::clone(&review_confirmed);
        let g = Rc::clone(&go_to_ref);
        AccountPage::new(
            Rc::new(move |vals| {
                {
                    let mut s = st.borrow_mut();
                    s.config.full_name = vals.full_name;
                    s.config.username = vals.username;
                    s.config.hostname = vals.hostname;
                    s.config.password = vals.password;
                    s.account_valid = vals.valid;
                }
                uf(rc.get());
            }),
            Rc::new(move || {
                if let Some(ref f) = *g.borrow() {
                    f(3);
                }
            }),
        )
    };

    let storage_page = {
        let be_rescan = Rc::clone(&backend_slot);
        let be_unmount = Rc::clone(&backend_slot);
        let st = Rc::clone(&state);
        let uf = Rc::clone(&update_footer);
        let rc = Rc::clone(&review_confirmed);
        StoragePage::new(
            &palette,
            Rc::new(move || be_rescan.borrow().request_disks()),
            Rc::new(move |disk| be_unmount.borrow().unmount_disk(disk)),
            Rc::new(move |sel| {
                {
                    let mut s = st.borrow_mut();
                    if let Some(ref chosen) = sel {
                        s.config.target_disk = chosen.plan.disk.path.clone();
                        s.config.target_disk_fingerprint = chosen.disk_fingerprint.clone();
                        s.config.disk_mode = chosen.plan.mode;
                        s.config.free_space_start_mib = chosen.free_region.map(|r| r.start_mib);
                        s.config.free_space_end_mib = chosen.free_region.map(|r| r.end_mib);
                        s.config.reuse_esp_path = chosen.reuse_esp_path.clone();
                        s.config.firmware = Some(chosen.plan.firmware);
                    }
                    s.storage = sel;
                }
                uf(rc.get());
            }),
        )
    };

    let security_page = {
        let st = Rc::clone(&state);
        let sp = storage_page.clone();
        let uf = Rc::clone(&update_footer);
        let rc = Rc::clone(&review_confirmed);
        let g = Rc::clone(&go_to_ref);
        SecurityPage::new(
            Rc::new(move |vals| {
                let changed_luks = {
                    let mut s = st.borrow_mut();
                    let diff = s.config.luks_enabled != vals.luks_enabled;
                    s.config.luks_enabled = vals.luks_enabled;
                    s.config.luks_passphrase = vals.passphrase;
                    s.security_valid = vals.valid;
                    diff
                };
                if changed_luks {
                    sp.set_luks_enabled(vals.luks_enabled);
                }
                uf(rc.get());
            }),
            Rc::new(move || {
                if let Some(ref f) = *g.borrow() {
                    f(5);
                }
            }),
        )
    };

    let review_page = {
        let g = Rc::clone(&go_to_ref);
        let rc = Rc::clone(&review_confirmed);
        let uf = Rc::clone(&update_footer);
        ReviewPage::new(
            &palette,
            Rc::new(move |target| {
                if let Some(ref f) = *g.borrow() {
                    f(target);
                }
            }),
            Rc::new(move |ok| {
                rc.set(ok);
                uf(ok);
            }),
        )
    };

    let install_page = {
        let be_r = Rc::clone(&backend_slot);
        let be_p = Rc::clone(&backend_slot);
        let w1 = window.clone();
        let w2 = window.clone();
        let w3 = window.clone();
        let g = Rc::clone(&go_to_ref);
        InstallPage::new(
            &palette,
            Rc::new(move || {
                let be = be_r.borrow();
                be.reboot();
                if be.is_dry_run() {
                    w1.close();
                }
            }),
            Rc::new(move || {
                let be = be_p.borrow();
                be.poweroff();
                if be.is_dry_run() {
                    w2.close();
                }
            }),
            Rc::new(move || w3.close()),
            Rc::new(move || {
                if let Some(ref f) = *g.borrow() {
                    f(3);
                }
            }),
        )
    };

    let wrap_scroll = |child: &GtkBox| -> ScrolledWindow {
        let sc = ScrolledWindow::new();
        sc.add_css_class("page-scroll");
        sc.set_policy(gtk4::PolicyType::Never, gtk4::PolicyType::Automatic);
        sc.set_vexpand(true);
        sc.set_child(Some(child));
        sc
    };

    stack.add_named(&welcome_page.root, Some("0"));
    stack.add_named(&wrap_scroll(&locale_page.root), Some("1"));
    stack.add_named(&wrap_scroll(&account_page.root), Some("2"));
    stack.add_named(&wrap_scroll(&storage_page.root), Some("3"));
    stack.add_named(&wrap_scroll(&security_page.root), Some("4"));
    stack.add_named(&wrap_scroll(&review_page.root), Some("5"));
    stack.add_named(&wrap_scroll(&install_page.root), Some("6"));

    shell.append(&stack);
    shell.append(&footer);

    // --- Navigation closure ---
    let go_to: Rc<dyn Fn(u8)> = {
        let st = Rc::clone(&state);
        let sk = stack.clone();
        let uf = Rc::clone(&update_footer);
        let loc_p = locale_page.clone();
        let acc_p = account_page.clone();
        let sec_p = security_page.clone();
        let rev_p = review_page.clone();
        let inst_p = install_page.clone();
        let be_slot = Rc::clone(&backend_slot);
        let rc = Rc::clone(&review_confirmed);
        Rc::new(move |target: u8| {
            // Sync page values into shared state before leaving / entering.
            {
                let (kb, tz, loc) = loc_p.values();
                let acc = acc_p.values();
                let sec = sec_p.values();
                let mut s = st.borrow_mut();
                s.config.keyboard_code = kb;
                s.config.timezone = tz;
                s.config.locale = loc;
                if acc.valid {
                    s.config.full_name = acc.full_name;
                    s.config.username = acc.username;
                    s.config.hostname = acc.hostname;
                    s.config.password = acc.password.clone();
                    s.account_valid = true;
                }
                s.config.luks_enabled = sec.luks_enabled;
                s.config.luks_passphrase = sec.passphrase;
                s.security_valid = sec.valid;
                s.step = target;
            }
            if target == 4 {
                let pw = st.borrow().config.password.clone();
                sec_p.set_login_password(pw);
            }
            if target == 5 {
                // Re-probe preflight (e.g. battery level) before showing Review.
                be_slot.borrow().request_preflight();
                let s = st.borrow();
                if let Some(ref sel) = s.storage {
                    rev_p.refresh(&s.config, &sel.plan, &s.preflight);
                    rc.set(rev_p.is_confirmed());
                }
            }
            if target == 6 {
                inst_p.begin();
                let s = st.borrow();
                if let Some(ref sel) = s.storage {
                    be_slot
                        .borrow()
                        .start_install(s.config.clone(), sel.plan.clone());
                }
            }
            sk.set_visible_child_name(&target.to_string());
            uf(rc.get());
            // Move keyboard focus smoothly into the new step's primary input.
            match target {
                1 => loc_p.focus_primary(),
                2 => acc_p.focus_primary(),
                4 => sec_p.focus_primary(),
                _ => {}
            }
        })
    };
    *go_to_ref.borrow_mut() = Some(Rc::clone(&go_to));
    *nav_cb.borrow_mut() = Some(Rc::clone(&go_to));

    {
        let st = Rc::clone(&state);
        let g = Rc::clone(&go_to);
        back_btn.connect_clicked(move |_| {
            let cur = st.borrow().step;
            if cur > 0 {
                g(cur - 1);
            }
        });
    }
    {
        let st = Rc::clone(&state);
        let g = Rc::clone(&go_to);
        let w = window.clone();
        let nb = next_btn.clone();
        let rc = Rc::clone(&review_confirmed);
        next_btn.connect_clicked(move |_| {
            let (cur, storage_opt) = {
                let s = st.borrow();
                (s.step, s.storage.clone())
            };
            if cur == 5 {
                let Some(sel) = storage_opt else {
                    return;
                };
                if !rc.get() {
                    return;
                }
                nb.set_sensitive(false);
                let plan = &sel.plan;
                let disk = &plan.disk;
                let drive_short = if disk.model.trim().is_empty() {
                    disk.path.clone()
                } else {
                    disk.model.trim().to_string()
                };
                let drive_label = if disk.model.trim().is_empty() {
                    disk.path.clone()
                } else {
                    format!("{} ({})", disk.model.trim(), disk.path)
                };
                let (message, detail, confirm_label) = if plan.wipe_disk {
                    let detected = disk.detected_oses();
                    let os_extra = if detected.is_empty() {
                        String::new()
                    } else {
                        format!(" (including {})", detected.join(", "))
                    };
                    (
                        format!("Erase {drive_short} and install Kanso OS?"),
                        format!(
                            "All existing partitions and data on {drive_label} ({}){os_extra} will be permanently erased.\n\nThis cannot be undone once installation begins.",
                            crate::style::format_size_human(disk.size_mib())
                        ),
                        "Erase & Install",
                    )
                } else {
                    (
                        "Ready to start installing?".to_string(),
                        format!(
                            "Kanso OS will install into {} of free space on {drive_label}.\nYour existing files and partitions will remain untouched.\n\nNo changes have been made to your drive yet.",
                            crate::style::format_size_human(plan.root_partition.size_mib())
                        ),
                        "Start Installation",
                    )
                };
                let dlg = gtk4::AlertDialog::builder()
                    .modal(true)
                    .message(message)
                    .detail(detail)
                    .buttons(["Go Back", confirm_label])
                    .default_button(0)
                    .cancel_button(0)
                    .build();
                let g2 = Rc::clone(&g);
                let nb2 = nb.clone();
                let rc2 = Rc::clone(&rc);
                dlg.choose(Some(&w), gtk4::gio::Cancellable::NONE, move |res| {
                    if let Ok(1) = res {
                        g2(6);
                    } else {
                        nb2.set_sensitive(rc2.get());
                    }
                });
                return;
            }
            if cur < 6 {
                g(cur + 1);
            }
        });
    }

    // --- Close-window safety guard while installation is running ---
    {
        let inst_p = install_page.clone();
        let w = window.clone();
        let allow_close = Rc::new(Cell::new(false));
        let ac = Rc::clone(&allow_close);
        window.connect_close_request(move |_| {
            if !ac.get() && inst_p.is_active() {
                let dlg = gtk4::AlertDialog::builder()
                    .modal(true)
                    .message("Installation is still in progress")
                    .detail("Closing Kanso OS Installer now could leave your drive unfinished. Wait for it to finish safely?")
                    .buttons(["Keep Installing", "Force Close"])
                    .default_button(0)
                    .cancel_button(0)
                    .build();
                let ac2 = Rc::clone(&ac);
                let w2 = w.clone();
                dlg.choose(Some(&w), gtk4::gio::Cancellable::NONE, move |res| {
                    if let Ok(1) = res {
                        ac2.set(true);
                        w2.close();
                    }
                });
                return glib::Propagation::Stop;
            }
            glib::Propagation::Proceed
        });
    }

    // --- Event-driven async channel receiver for backend messages ---
    let seeded_start = Rc::new(Cell::new(false));
    let spawn_msg_listener = {
        let st = Rc::clone(&state);
        let wp = welcome_page.clone();
        let ap = account_page.clone();
        let sp = storage_page.clone();
        let sec_p = security_page.clone();
        let rev_p = review_page.clone();
        let ip = install_page.clone();
        let rail = step_rail.clone();
        let err_bar = global_err_bar.clone();
        let err_lbl = global_err_label.clone();
        let g = Rc::clone(&go_to);
        let start_step = args.start_step;
        let is_dry_run = args.dry_run;
        let seeded = Rc::clone(&seeded_start);
        Rc::new(move |msg_rx: async_channel::Receiver<RpcMessage>| {
            let st = Rc::clone(&st);
            let wp = wp.clone();
            let ap = ap.clone();
            let sp = sp.clone();
            let sec_p = sec_p.clone();
            let rev_p = rev_p.clone();
            let ip = ip.clone();
            let rail = rail.clone();
            let err_bar = err_bar.clone();
            let err_lbl = err_lbl.clone();
            let g = Rc::clone(&g);
            let seeded = Rc::clone(&seeded);
            glib::MainContext::default().spawn_local(async move {
                while let Ok(msg) = msg_rx.recv().await {
                    match msg {
                        RpcMessage::Preflight { summary } => {
                            let fw: Firmware = summary.firmware;
                            let laptop = summary.is_laptop;
                            st.borrow_mut().config.firmware = Some(fw);
                            st.borrow_mut().preflight = summary.clone();
                            wp.update_preflight(&summary);
                            ap.set_is_laptop(laptop);
                            sp.set_firmware(fw);
                            if st.borrow().step == 5 {
                                rev_p.update_preflight(&summary);
                            }
                        }
                        RpcMessage::Disks { disks } => {
                            sp.set_disks(disks);
                            if !seeded.get()
                                && let Some(step) = start_step
                            {
                                seeded.set(true);
                                if is_dry_run && step >= 2 {
                                    ap.seed_demo();
                                }
                                if is_dry_run && step == 4 {
                                    sec_p.select_luks_demo();
                                }
                                g(step);
                                if is_dry_run && step == 5 {
                                    let s = st.borrow();
                                    if let Some(ref sel) = s.storage {
                                        rev_p.refresh(&s.config, &sel.plan, &s.preflight);
                                    }
                                }
                            }
                        }
                        RpcMessage::Progress { progress } => ip.on_progress(&progress),
                        RpcMessage::Log { line } => ip.append_log(&line),
                        RpcMessage::Finished { report } => {
                            rail.set_all_done();
                            ip.show_finished(&report);
                        }
                        RpcMessage::ErrorLogSaved { path } => {
                            ip.set_error_log_path(&path);
                        }
                        RpcMessage::Error { error, .. } => {
                            if st.borrow().step == 6 {
                                ip.show_error(&error);
                            } else {
                                err_lbl.set_text(&format!("{} — {}", error.title, error.hint));
                                err_bar.set_visible(true);
                            }
                        }
                        RpcMessage::Plan { .. } | RpcMessage::Ack => {}
                    }
                }
            });
        })
    };

    spawn_msg_listener(msg_rx_init);

    {
        let be_slot = Rc::clone(&backend_slot);
        let listen = Rc::clone(&spawn_msg_listener);
        let bar = global_err_bar.clone();
        let ip = install_page.clone();
        let dry_run = args.dry_run;
        let backend_bin = args.backend_bin.clone();
        global_err_retry.connect_clicked(move |_| {
            bar.set_visible(false);
            if ip.is_active() {
                return;
            }
            let (next_be, next_rx) = BackendHandle::spawn(dry_run, backend_bin.clone());
            next_be.request_preflight();
            next_be.request_disks();
            *be_slot.borrow_mut() = next_be;
            listen(next_rx);
        });
    }

    // Initial view + async hardware & disk discovery
    update_footer(false);
    {
        let be = backend_slot.borrow();
        be.request_preflight();
        be.request_disks();
    }
    window.present();
}

fn main() -> glib::ExitCode {
    let args = parse_args();
    let app = Application::builder()
        .application_id(APP_ID)
        .flags(gio::ApplicationFlags::NON_UNIQUE)
        .build();
    app.connect_activate(move |a| build_ui(a, args.clone()));
    // Prevent GTK from rejecting our custom CLI flags (--dry-run, --start-step, etc.)
    app.run_with_args::<&str>(&[])
}
