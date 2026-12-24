//! Page 6 — Live Installation Progress with side-by-side Discover Showcase
//! (bespoke 116×86px Cairo micro-illustrations), nested Technical Installation Log,
//! joyful Complete celebration medallion & grounded actions, and Error Recovery.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Instant;

use gtk4::prelude::*;
use gtk4::{
    Align, Box as GtkBox, Button, DrawingArea, Expander, Image, Label, Orientation, ProgressBar,
    ScrolledWindow, Stack, StackTransitionType, TextView,
};

use kanso_installer_core::engine::{
    InstallReport, STAGE_FRIENDLY_CAPTIONS, STAGE_NAMES, StepProgress, StepStatus,
    smooth_stage_fraction,
};
use kanso_installer_core::errors::FriendlyError;
use kanso_installer_core::theme::ThemePalette;

use crate::style::CraftPalette;
use crate::widgets::artwork::{build_celebration_medallion, build_feature_illustration};
use crate::widgets::step_rail::build_crisp_check;

const DISCOVER_CARDS: &[(&str, &str)] = &[
    (
        "Instant Rollback Built In",
        "Rewind in seconds if an update ever feels off — straight from your startup menu.",
    ),
    (
        "Private & Offline by Design",
        "Every app and driver installs right from this drive. No accounts, no tracking, no background surprises.",
    ),
    (
        "Calm Keyboard Shortcuts",
        "Press Super for the Launcher, Super+T for Terminal, and Super+, for Settings. Themes switch live across every app.",
    ),
    (
        "Worry-Free Updates",
        "Update anytime from Kanso Store. A safety copy is always saved first so you can step back effortlessly.",
    ),
];

#[derive(Clone)]
pub struct InstallPage {
    pub root: GtkBox,
    mode_stack: Stack,
    progress_bar: ProgressBar,
    pct_label: Label,
    caption_label: Label,
    step_count_label: Label,
    stage_marks: Vec<(Label, DrawingArea, DrawingArea, Label)>,
    spin_angle: Rc<Cell<f64>>,
    log_view: TextView,
    err_log_view: TextView,
    err_log_path_label: Label,
    copy_status_label: Label,
    tip_art: DrawingArea,
    tip_title: Label,
    tip_body: Label,
    tip_dots: Vec<GtkBox>,
    tip_idx: Rc<Cell<usize>>,
    // Runtime progress smoothing
    started: Rc<RefCell<Option<Instant>>>,
    stage_started: Rc<RefCell<Option<Instant>>>,
    active_stage: Rc<Cell<usize>>,
    active_status: Rc<Cell<StepStatus>>,
    max_frac: Rc<Cell<f64>>,
    done: Rc<Cell<bool>>,
    timer_gen: Rc<Cell<u64>>,
    // Complete view
    done_subtitle: Label,
    done_dualboot_note: Label,
    done_warning_box: GtkBox,
    done_warning_label: Label,
    // Error view
    err_title: Label,
    err_hint: Label,
    err_summary: Label,
}

impl InstallPage {
    pub fn new(
        palette: &ThemePalette,
        on_reboot: Rc<dyn Fn()>,
        on_poweroff: Rc<dyn Fn()>,
        on_close: Rc<dyn Fn()>,
        on_retry_storage: Rc<dyn Fn()>,
    ) -> Self {
        let cp = CraftPalette::from_theme(palette);
        let root = GtkBox::new(Orientation::Vertical, 0);
        root.add_css_class("page-container");
        root.set_vexpand(true);

        let mode_stack = Stack::new();
        mode_stack.set_transition_type(StackTransitionType::Crossfade);
        mode_stack.set_transition_duration(240);
        mode_stack.set_vexpand(true);

        // --- View A: Installing ---
        let installing_box = GtkBox::new(Orientation::Vertical, 16);
        installing_box.set_valign(Align::Center);
        installing_box.set_vexpand(true);
        installing_box.set_halign(Align::Center);
        installing_box.set_margin_bottom(14);

        // Nested progress card: main body + hairline + Technical Installation Log footer
        let top_card = GtkBox::new(Orientation::Vertical, 0);
        top_card.add_css_class("card-nested");
        top_card.set_width_request(760);

        let card_body = GtkBox::new(Orientation::Vertical, 14);
        card_body.add_css_class("card-body");

        let top_row = GtkBox::new(Orientation::Horizontal, 16);
        let left_t = GtkBox::new(Orientation::Vertical, 3);
        left_t.set_hexpand(true);
        left_t.set_valign(Align::Center);
        let heading = Label::new(Some("Installing Kanso OS"));
        heading.add_css_class("page-title");
        heading.set_halign(Align::Start);
        let caption_label = Label::new(Some("Preparing your system · Usually takes 2–4 minutes"));
        caption_label.add_css_class("page-subtitle");
        caption_label.set_halign(Align::Start);
        left_t.append(&heading);
        left_t.append(&caption_label);

        let right_t = GtkBox::new(Orientation::Vertical, 1);
        right_t.set_halign(Align::End);
        right_t.set_valign(Align::Center);
        let pct_label = Label::new(Some("0%"));
        pct_label.add_css_class("progress-pct");
        pct_label.set_halign(Align::End);
        let step_count_label = Label::new(Some("Step 1 of 8"));
        step_count_label.add_css_class("field-hint");
        step_count_label.set_halign(Align::End);
        right_t.append(&pct_label);
        right_t.append(&step_count_label);

        top_row.append(&left_t);
        top_row.append(&right_t);
        card_body.append(&top_row);

        let progress_bar = ProgressBar::new();
        progress_bar.add_css_class("install-progress");
        progress_bar.set_fraction(0.02);
        card_body.append(&progress_bar);

        // 8-stage compact 2-column checklist with crisp vector checkmarks
        let spin_angle = Rc::new(Cell::new(0.0f64));
        let (pr, pg, pb) = cp.accent_rgb();
        let sage_rgb = cp.sage_rgb();
        let stages_grid = GtkBox::new(Orientation::Horizontal, 24);
        stages_grid.set_homogeneous(true);
        stages_grid.set_margin_top(4);
        let col_left = GtkBox::new(Orientation::Vertical, 8);
        let col_right = GtkBox::new(Orientation::Vertical, 8);
        let mut stage_marks = Vec::with_capacity(STAGE_NAMES.len());
        for (i, caption) in STAGE_FRIENDLY_CAPTIONS.iter().enumerate() {
            let row = GtkBox::new(Orientation::Horizontal, 9);
            row.set_valign(Align::Center);
            let dot = Label::new(Some("·"));
            dot.set_width_chars(2);
            dot.set_halign(Align::Center);
            dot.add_css_class("stage-row-label");
            let check = build_crisp_check(12, 1.9, sage_rgb);
            check.set_margin_start(2);
            check.set_margin_end(2);
            check.set_visible(false);
            let spin = DrawingArea::new();
            spin.set_content_width(14);
            spin.set_content_height(14);
            spin.set_margin_start(1);
            spin.set_margin_end(1);
            spin.set_valign(Align::Center);
            spin.set_visible(false);
            let ang_ref = Rc::clone(&spin_angle);
            spin.set_draw_func(move |_w, cr, w, h| {
                let cx = w as f64 * 0.5;
                let cy = h as f64 * 0.5;
                let r = (w.min(h) as f64 * 0.5) - 1.5;
                cr.set_line_width(1.8);
                cr.set_line_cap(cairo::LineCap::Round);
                cr.set_source_rgba(pr, pg, pb, 0.22);
                cr.arc(cx, cy, r, 0.0, std::f64::consts::TAU);
                let _ = cr.stroke();
                let a = ang_ref.get();
                cr.set_source_rgba(pr, pg, pb, 1.0);
                cr.arc(cx, cy, r, a, a + std::f64::consts::FRAC_PI_2 * 1.45);
                let _ = cr.stroke();
            });
            let lbl = Label::new(Some(&caption.replace('…', "")));
            lbl.add_css_class("stage-row-label");
            lbl.set_halign(Align::Start);
            lbl.set_ellipsize(gtk4::pango::EllipsizeMode::End);
            row.append(&dot);
            row.append(&check);
            row.append(&spin);
            row.append(&lbl);
            if i < 4 {
                col_left.append(&row);
            } else {
                col_right.append(&row);
            }
            stage_marks.push((dot, check, spin, lbl));
        }
        stages_grid.append(&col_left);
        stages_grid.append(&col_right);
        card_body.append(&stages_grid);

        let hair = GtkBox::new(Orientation::Horizontal, 0);
        hair.add_css_class("hairline-h");

        let log_band = GtkBox::new(Orientation::Vertical, 0);
        log_band.add_css_class("card-footer-band");
        let log_exp = Expander::new(Some("Technical Installation Log"));
        log_exp.add_css_class("nested-expander");
        let log_scroll = ScrolledWindow::new();
        log_scroll.set_min_content_height(104);
        let log_view = TextView::new();
        log_view.set_editable(false);
        log_view.set_cursor_visible(false);
        log_view.set_monospace(true);
        log_view.add_css_class("log-view");
        log_scroll.set_child(Some(&log_view));
        log_scroll.set_margin_top(8);
        log_exp.set_child(Some(&log_scroll));
        log_band.append(&log_exp);

        top_card.append(&card_body);
        top_card.append(&hair);
        top_card.append(&log_band);
        installing_box.append(&top_card);

        // Side-by-side Discover Kanso OS showcase with bespoke 116×86px Cairo art tile
        let tip_idx = Rc::new(Cell::new(0usize));
        let tip_card = GtkBox::new(Orientation::Horizontal, 18);
        tip_card.add_css_class("tip-footnote");
        tip_card.set_width_request(760);
        tip_card.set_valign(Align::Center);

        let tip_art = build_feature_illustration(palette, Rc::clone(&tip_idx));
        tip_card.append(&tip_art);

        let tip_right = GtkBox::new(Orientation::Vertical, 6);
        tip_right.set_hexpand(true);
        tip_right.set_valign(Align::Center);

        let tip_top = GtkBox::new(Orientation::Horizontal, 6);
        tip_top.set_valign(Align::Center);
        let tip_badge = Label::new(Some("DISCOVER KANSO OS"));
        tip_badge.add_css_class("section-heading");
        tip_badge.set_hexpand(true);
        tip_badge.set_halign(Align::Start);

        let dots_row = GtkBox::new(Orientation::Horizontal, 5);
        dots_row.set_valign(Align::Center);
        dots_row.set_margin_end(6);
        let mut tip_dots = Vec::new();
        for i in 0..DISCOVER_CARDS.len() {
            let dot = GtkBox::new(Orientation::Horizontal, 0);
            dot.add_css_class("tip-dot");
            if i == 0 {
                dot.add_css_class("active");
            }
            dots_row.append(&dot);
            tip_dots.push(dot);
        }

        let prev_tip = Button::with_label("‹");
        prev_tip.add_css_class("window-btn");
        let next_tip = Button::with_label("›");
        next_tip.add_css_class("window-btn");
        tip_top.append(&tip_badge);
        tip_top.append(&dots_row);
        tip_top.append(&prev_tip);
        tip_top.append(&next_tip);

        let tip_title = Label::new(Some(DISCOVER_CARDS[0].0));
        tip_title.add_css_class("card-title");
        tip_title.set_halign(Align::Start);
        let tip_body = Label::new(Some(DISCOVER_CARDS[0].1));
        tip_body.add_css_class("card-detail");
        tip_body.set_wrap(true);
        tip_body.set_halign(Align::Start);
        tip_body.set_xalign(0.0);

        tip_right.append(&tip_top);
        tip_right.append(&tip_title);
        tip_right.append(&tip_body);
        tip_card.append(&tip_right);
        installing_box.append(&tip_card);

        mode_stack.add_named(&installing_box, Some("installing"));

        // --- View B: Joyful Complete Arrival Celebration ---
        let done_box = GtkBox::new(Orientation::Vertical, 18);
        done_box.set_valign(Align::Center);
        done_box.set_halign(Align::Center);
        done_box.set_vexpand(true);
        done_box.set_width_request(640);

        done_box.append(&build_celebration_medallion(palette, 132));

        let done_titles = GtkBox::new(Orientation::Vertical, 9);
        done_titles.set_halign(Align::Center);
        let done_title = Label::new(Some("Kanso OS is ready"));
        done_title.add_css_class("hero-title");
        done_title.set_halign(Align::Center);
        let done_subtitle = Label::new(Some(
            "Restart and remove your USB drive to begin.",
        ));
        done_subtitle.add_css_class("hero-subtitle");
        done_subtitle.set_justify(gtk4::Justification::Center);
        done_subtitle.set_wrap(true);
        done_subtitle.set_max_width_chars(54);
        done_titles.append(&done_title);
        done_titles.append(&done_subtitle);
        done_box.append(&done_titles);

        let done_dualboot_note = Label::new(None);
        done_dualboot_note.add_css_class("field-hint");
        done_dualboot_note.set_justify(gtk4::Justification::Center);
        done_dualboot_note.set_wrap(true);
        done_dualboot_note.set_max_width_chars(54);
        done_dualboot_note.set_visible(false);
        done_box.append(&done_dualboot_note);

        let done_warning_box = GtkBox::new(Orientation::Horizontal, 10);
        done_warning_box.add_css_class("strip-warn");
        done_warning_box.set_halign(Align::Center);
        done_warning_box.set_visible(false);
        let warn_icon = Image::from_icon_name("dialog-warning-symbolic");
        warn_icon.set_valign(Align::Center);
        let done_warning_label = Label::new(None);
        done_warning_label.set_wrap(true);
        done_warning_label.set_max_width_chars(52);
        done_warning_box.append(&warn_icon);
        done_warning_box.append(&done_warning_label);
        done_box.append(&done_warning_box);

        let done_actions = GtkBox::new(Orientation::Vertical, 12);
        done_actions.set_halign(Align::Center);
        done_actions.set_margin_top(6);

        let reboot_btn = Button::with_label("Restart into Kanso OS");
        reboot_btn.add_css_class("cta-primary");
        reboot_btn.add_css_class("cta-hero");
        reboot_btn.set_halign(Align::Center);
        reboot_btn.set_width_request(236);
        reboot_btn.connect_clicked(move |_| on_reboot());

        let secondary_row = GtkBox::new(Orientation::Horizontal, 10);
        secondary_row.set_halign(Align::Center);

        let stay_btn = Button::with_label("Stay in Live Desktop");
        stay_btn.add_css_class("btn-ghost-nav");
        stay_btn.connect_clicked(move |_| on_close());

        let power_btn = Button::new();
        power_btn.add_css_class("btn-ghost-nav");
        power_btn.add_css_class("btn-ghost-danger");
        let power_content = GtkBox::new(Orientation::Horizontal, 6);
        power_content.set_valign(Align::Center);
        let power_icon = Image::from_icon_name("system-shutdown-symbolic");
        power_icon.set_pixel_size(14);
        power_content.append(&power_icon);
        power_content.append(&Label::new(Some("Power Off")));
        power_btn.set_child(Some(&power_content));
        power_btn.connect_clicked(move |_| on_poweroff());

        secondary_row.append(&stay_btn);
        secondary_row.append(&power_btn);

        done_actions.append(&reboot_btn);
        done_actions.append(&secondary_row);
        done_box.append(&done_actions);
        mode_stack.add_named(&done_box, Some("done"));

        // --- View C: Error Recovery ---
        let err_box = GtkBox::new(Orientation::Vertical, 14);
        err_box.set_valign(Align::Center);
        err_box.set_halign(Align::Center);
        let err_card = GtkBox::new(Orientation::Vertical, 14);
        err_card.add_css_class("card");
        err_card.set_width_request(640);

        let err_title = Label::new(Some("Installation stopped"));
        err_title.add_css_class("page-title");
        err_title.set_halign(Align::Start);
        err_title.set_wrap(true);
        let err_hint = Label::new(None);
        err_hint.add_css_class("page-subtitle");
        err_hint.set_halign(Align::Start);
        err_hint.set_xalign(0.0);
        err_hint.set_wrap(true);
        let err_summary = Label::new(None);
        err_summary.add_css_class("log-view");
        err_summary.set_selectable(true);
        err_summary.set_wrap(true);
        err_summary.set_halign(Align::Fill);

        let err_log_path_label =
            Label::new(Some("Saved log: /run/kanso-installer/install-error.log"));
        err_log_path_label.add_css_class("field-hint");
        err_log_path_label.set_halign(Align::Start);
        err_log_path_label.set_selectable(true);

        let err_log_exp = Expander::new(Some("Technical Log Details"));
        err_log_exp.add_css_class("nested-expander");
        let err_log_scroll = ScrolledWindow::new();
        err_log_scroll.set_min_content_height(130);
        let err_log_view = TextView::new();
        err_log_view.set_editable(false);
        err_log_view.set_cursor_visible(false);
        err_log_view.set_monospace(true);
        err_log_view.add_css_class("log-view");
        err_log_scroll.set_child(Some(&err_log_view));
        err_log_exp.set_child(Some(&err_log_scroll));

        let err_btns = GtkBox::new(Orientation::Horizontal, 10);
        let copy_status_label = Label::new(None);
        copy_status_label.add_css_class("field-ok");
        copy_status_label.set_halign(Align::Start);
        copy_status_label.set_hexpand(true);
        let copy_btn = Button::with_label("Copy Error Details");
        copy_btn.add_css_class("btn-secondary");
        let retry_btn = Button::with_label("← Back to Storage Selection");
        retry_btn.add_css_class("cta-primary");
        retry_btn.connect_clicked(move |_| on_retry_storage());
        err_btns.append(&copy_status_label);
        err_btns.append(&copy_btn);
        err_btns.append(&retry_btn);

        err_card.append(&err_title);
        err_card.append(&err_hint);
        err_card.append(&err_summary);
        err_card.append(&err_log_path_label);
        err_card.append(&err_log_exp);
        err_card.append(&err_btns);
        err_box.append(&err_card);
        mode_stack.add_named(&err_box, Some("error"));

        root.append(&mode_stack);

        let started = Rc::new(RefCell::new(None));
        let stage_started = Rc::new(RefCell::new(None));
        let active_stage = Rc::new(Cell::new(1usize));
        let active_status = Rc::new(Cell::new(StepStatus::Running));
        let max_frac = Rc::new(Cell::new(0.0f64));
        let done = Rc::new(Cell::new(false));
        let timer_gen = Rc::new(Cell::new(0u64));

        let page = Self {
            root,
            mode_stack,
            progress_bar,
            pct_label,
            caption_label,
            step_count_label,
            stage_marks,
            spin_angle,
            log_view,
            err_log_view,
            err_log_path_label,
            copy_status_label,
            tip_art,
            tip_title,
            tip_body,
            tip_dots,
            tip_idx,
            started,
            stage_started,
            active_stage,
            active_status,
            max_frac,
            done,
            timer_gen,
            done_subtitle,
            done_dualboot_note,
            done_warning_box,
            done_warning_label,
            err_title,
            err_hint,
            err_summary,
        };

        {
            let p = page.clone();
            prev_tip.connect_clicked(move |_| p.step_tip(-1));
        }
        {
            let p = page.clone();
            next_tip.connect_clicked(move |_| p.step_tip(1));
        }
        {
            let p = page.clone();
            copy_btn.connect_clicked(move |_| {
                let buf = p.err_log_view.buffer();
                let full_log = buf.text(&buf.start_iter(), &buf.end_iter(), false);
                let payload = format!(
                    "{}\n{}\n\n{}\n{}\n\n{}",
                    p.err_title.text(),
                    p.err_hint.text(),
                    p.err_summary.text(),
                    p.err_log_path_label.text(),
                    full_log
                );
                if let Some(display) = gdk4::Display::default() {
                    display.clipboard().set_text(&payload);
                    p.copy_status_label.set_text("Copied");
                }
            });
        }

        page
    }

    fn step_tip(&self, delta: isize) {
        let len = DISCOVER_CARDS.len() as isize;
        let next = ((self.tip_idx.get() as isize + delta).rem_euclid(len)) as usize;
        self.tip_idx.set(next);
        self.tip_art.queue_draw();
        self.tip_title.set_text(DISCOVER_CARDS[next].0);
        self.tip_body.set_text(DISCOVER_CARDS[next].1);
        for (i, dot) in self.tip_dots.iter().enumerate() {
            if i == next {
                dot.add_css_class("active");
            } else {
                dot.remove_css_class("active");
            }
        }
    }

    pub fn begin(&self) {
        let run_gen = self.timer_gen.get().wrapping_add(1);
        self.timer_gen.set(run_gen);
        *self.started.borrow_mut() = Some(Instant::now());
        *self.stage_started.borrow_mut() = Some(Instant::now());
        self.active_stage.set(1);
        self.active_status.set(StepStatus::Running);
        self.max_frac.set(0.02);
        self.done.set(false);
        self.progress_bar.set_fraction(0.02);
        self.pct_label.set_text("2%");
        self.step_count_label.set_text("Step 1 of 8");
        self.caption_label
            .set_text("Preparing your system · Usually takes 2–4 minutes");
        self.log_view.buffer().set_text("");
        self.err_log_view.buffer().set_text("");
        self.copy_status_label.set_text("");
        for (dot, check, spin, lbl) in &self.stage_marks {
            dot.set_visible(true);
            check.set_visible(false);
            spin.set_visible(false);
            lbl.remove_css_class("active");
            lbl.remove_css_class("done");
        }
        self.mode_stack.set_visible_child_name("installing");

        // Start timers only while an installation is active; both break automatically
        // once done or superseded by a new run.
        {
            let p = self.clone();
            glib::timeout_add_local(std::time::Duration::from_millis(90), move || {
                if p.done.get() || p.timer_gen.get() != run_gen {
                    return glib::ControlFlow::Break;
                }
                if p.started.borrow().is_some() {
                    let next_ang = (p.spin_angle.get() + 0.42) % std::f64::consts::TAU;
                    p.spin_angle.set(next_ang);
                    let active_idx = p.active_stage.get();
                    if let Some((_, _, spin, _)) = p.stage_marks.get(active_idx.saturating_sub(1)) {
                        spin.queue_draw();
                    }
                    let stage_el = p
                        .stage_started
                        .borrow()
                        .map(|t| t.elapsed().as_secs_f64())
                        .unwrap_or(0.0);
                    let target = smooth_stage_fraction(
                        p.active_stage.get(),
                        p.active_status.get(),
                        stage_el,
                    );
                    let cur = p.max_frac.get();
                    if target > cur {
                        p.max_frac.set(target);
                        p.progress_bar.set_fraction(target);
                        p.pct_label
                            .set_text(&format!("{:.0}%", (target * 100.0).round()));
                    }
                }
                glib::ControlFlow::Continue
            });
        }

        {
            let p = self.clone();
            glib::timeout_add_seconds_local(8, move || {
                if p.done.get() || p.timer_gen.get() != run_gen {
                    return glib::ControlFlow::Break;
                }
                p.step_tip(1);
                glib::ControlFlow::Continue
            });
        }
    }

    pub fn is_active(&self) -> bool {
        self.started.borrow().is_some() && !self.done.get()
    }

    pub fn on_progress(&self, prog: &StepProgress) {
        if self.active_stage.get() != prog.index {
            *self.stage_started.borrow_mut() = Some(Instant::now());
        }
        self.active_stage.set(prog.index);
        self.active_status.set(prog.status);
        let total = STAGE_NAMES.len();
        self.step_count_label
            .set_text(&format!("Step {} of {total}", prog.index.clamp(1, total)));
        let friendly = if prog.caption.trim().is_empty() {
            STAGE_FRIENDLY_CAPTIONS
                .get(prog.index.saturating_sub(1))
                .copied()
                .unwrap_or("Installing…")
        } else {
            prog.caption.as_str()
        };
        self.caption_label.set_text(friendly);
        if !prog.detail.trim().is_empty() {
            self.append_log(&format!("[{}] {}", prog.name, prog.detail));
        }

        for (i, (dot, check, spin, lbl)) in self.stage_marks.iter().enumerate() {
            let idx = i + 1;
            lbl.remove_css_class("active");
            lbl.remove_css_class("done");
            if idx < prog.index || (idx == prog.index && prog.status == StepStatus::Done) {
                dot.set_visible(false);
                spin.set_visible(false);
                check.set_visible(true);
                lbl.add_css_class("done");
            } else if idx == prog.index && prog.status == StepStatus::Running {
                dot.set_visible(false);
                check.set_visible(false);
                spin.set_visible(true);
                spin.queue_draw();
                lbl.add_css_class("active");
            } else {
                check.set_visible(false);
                spin.set_visible(false);
                dot.set_visible(true);
            }
        }
    }

    pub fn append_log(&self, line: &str) {
        let buf = self.log_view.buffer();
        let mut end = buf.end_iter();
        buf.insert(&mut end, &format!("{line}\n"));
        let mark = buf.create_mark(None, &buf.end_iter(), false);
        self.log_view.scroll_mark_onscreen(&mark);
        buf.delete_mark(&mark);
    }

    pub fn set_error_log_path(&self, path: &str) {
        self.err_log_path_label
            .set_text(&format!("Saved log: {path}"));
    }

    pub fn show_finished(&self, report: &InstallReport) {
        self.done.set(true);
        self.max_frac.set(1.0);
        self.progress_bar.set_fraction(1.0);
        self.pct_label.set_text("100%");
        self.step_count_label.set_text("All 8 steps complete");

        if !report.detected_os_entries.is_empty() {
            let first = &report.detected_os_entries[0].title;
            let short_os = if first.to_ascii_lowercase().contains("windows") {
                "Windows"
            } else {
                first.as_str()
            };
            self.done_dualboot_note.set_text(&format!(
                "Choose Kanso OS or {short_os} from the startup menu whenever your computer turns on."
            ));
            self.done_dualboot_note.set_visible(true);
        } else {
            self.done_dualboot_note.set_visible(false);
        }

        if report.boot_warning.is_empty() {
            self.done_warning_box.set_visible(false);
            self.done_subtitle
                .set_text("Restart and remove your USB drive to begin.");
        } else {
            self.done_warning_label.set_text(&report.boot_warning);
            self.done_warning_box.set_visible(true);
            self.done_subtitle
                .set_text("Installation files are complete. Please review the firmware note below.");
        }
        self.mode_stack.set_visible_child_name("done");
    }

    pub fn show_error(&self, err: &FriendlyError) {
        self.done.set(true);
        self.err_title.set_text(&err.title);
        self.err_hint.set_text(&err.hint);
        self.err_summary.set_text(&err.summary);
        self.copy_status_label.set_text("");
        let src = self.log_view.buffer();
        let text = src.text(&src.start_iter(), &src.end_iter(), false);
        self.err_log_view.buffer().set_text(&text);
        self.mode_stack.set_visible_child_name("error");
    }
}
