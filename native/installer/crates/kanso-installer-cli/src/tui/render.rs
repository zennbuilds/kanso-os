//! Rendering functions for all 7 Kanso OS TUI screens (80×24 safe + palette-aware).

use ratatui::Frame;
use ratatui::layout::{Alignment, Constraint, Direction, Layout, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Borders, BorderType, Clear, List, ListItem, Paragraph, Wrap};

use kanso_installer_core::config::{
    DiskMode, SUPPORTED_LOCALES, evaluate_password_strength, filter_keyboards, filter_timezones,
    format_timezone_display, local_time_preview, validate_full_name, validate_hostname,
    validate_password_pair, validate_username,
};
use kanso_installer_core::disks::{format_size_clean, validate_target_disk};
use kanso_installer_core::engine::{STAGE_FRIENDLY_CAPTIONS, STAGE_NAMES, StepStatus};
use kanso_installer_core::errors::friendly_install_error;
use kanso_installer_core::hardware::PowerStatus;

use super::widgets::{
    TerminalDiskBar, banner_lines, format_elapsed, progress_bar_line, rgb,
    step_rail_line_for_width, strength_line,
};
use super::{AccountField, DISCOVER_TIPS, LocaleFocus, SPINNER_FRAMES, SecurityFocus, TuiApp};

pub fn draw_app(f: &mut Frame<'_>, app: &TuiApp) {
    let area = f.area();
    let pal = &app.palette;
    let bg = rgb(&pal.bg);
    let surface = rgb(&pal.surface);
    let elevated = rgb(&pal.elevated);
    let fg = rgb(&pal.fg);
    let muted = rgb(&pal.fg_muted);
    let primary = rgb(&pal.primary);
    let on_primary = rgb(pal.ink_on(&pal.primary));
    let red = rgb(&pal.red);
    let yellow = rgb(&pal.yellow);
    let green = rgb(&pal.green);
    let border = rgb(&pal.elevated);

    f.render_widget(Block::default().style(Style::default().bg(bg).fg(fg)), area);

    if area.width < 76 || area.height < 22 {
        let box_w = area.width.saturating_sub(2).min(54);
        let box_h = area.height.saturating_sub(2).min(7);
        let bx = area.x + area.width.saturating_sub(box_w) / 2;
        let by = area.y + area.height.saturating_sub(box_h) / 2;
        let guard = Rect::new(bx, by, box_w, box_h);
        let msg = vec![
            Line::from(Span::styled(
                "Kanso OS Installer",
                Style::default().fg(primary).add_modifier(Modifier::BOLD),
            )),
            Line::from(Span::styled(
                format!("Terminal is too small ({}×{}).", area.width, area.height),
                Style::default().fg(fg).add_modifier(Modifier::BOLD),
            )),
            Line::from(Span::styled(
                "Resize to at least 76×22 (ideal: 96×28).",
                Style::default().fg(muted),
            )),
            Line::from(Span::styled(
                "Press q to quit",
                Style::default().fg(yellow),
            )),
        ];
        f.render_widget(
            Paragraph::new(msg)
                .alignment(Alignment::Center)
                .wrap(Wrap { trim: true })
                .block(
                    Block::default()
                        .borders(Borders::ALL)
                        .border_type(BorderType::Rounded)
                        .border_style(Style::default().fg(border))
                        .style(Style::default().bg(surface)),
                ),
            guard,
        );
        return;
    }

    let max_w = area.width.min(98);
    let max_h = area.height.min(28);
    let card_x = area.x + (area.width.saturating_sub(max_w)) / 2;
    let card_y = area.y + (area.height.saturating_sub(max_h)) / 2;
    let shell = Rect::new(card_x, card_y, max_w, max_h);
    let content_area = if area.width >= max_w + 4 && area.height >= max_h + 2 {
        let outer_block = Block::default()
            .borders(Borders::ALL)
            .border_type(BorderType::Rounded)
            .border_style(Style::default().fg(border))
            .style(Style::default().bg(bg));
        let inner = outer_block.inner(shell);
        f.render_widget(outer_block, shell);
        inner
    } else {
        shell
    };

    let sections = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(2),
            Constraint::Min(10),
            Constraint::Length(2),
        ])
        .split(content_area);

    // Top bar: brand + step rail
    let header_block = Block::default()
        .borders(Borders::BOTTOM)
        .border_style(Style::default().fg(border))
        .style(Style::default().bg(bg));
    let header_inner = header_block.inner(sections[0]);
    f.render_widget(header_block, sections[0]);
    let header_cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([
            Constraint::Length(10),
            Constraint::Min(10),
        ])
        .split(header_inner);
    f.render_widget(
        Paragraph::new(Line::from(Span::styled(
            "  Kanso OS",
            Style::default().fg(fg).add_modifier(Modifier::BOLD),
        ))),
        header_cols[0],
    );
    f.render_widget(
        Paragraph::new(step_rail_line_for_width(
            app.state.step,
            app.install_finished,
            header_cols[1].width,
            pal,
        ))
        .alignment(Alignment::Center),
        header_cols[1],
    );

    let body = sections[1];
    match app.state.step {
        0 => draw_welcome(f, app, body, surface, elevated, fg, muted, primary, green, yellow, border),
        1 => draw_locale(f, app, body, surface, elevated, fg, muted, primary, green, yellow, border),
        2 => draw_account(f, app, body, surface, fg, muted, primary, red, green, border),
        3 => draw_storage(f, app, body, surface, elevated, fg, muted, primary, on_primary, red, yellow, green, border),
        4 => draw_security(f, app, body, surface, elevated, fg, muted, primary, red, yellow, green, border),
        5 => draw_review(f, app, body, surface, fg, muted, primary, red, yellow, green, border),
        _ => draw_install(f, app, body, surface, fg, muted, primary, red, yellow, green, border),
    }

    // Bottom hint bar (or transient safety notice)
    let hint = if let Some(ref notice) = app.status_notice {
        notice.as_str()
    } else {
        match app.state.step {
            0 => "↑/↓ or j/k move · Enter choose · 1-3 quick select",
            1 => "Tab switch pane · Type to search · Enter select/continue · Esc back",
            2 => "Tab/↑/↓ next field · Ctrl+E show/hide password · Enter continue · Esc back",
            3 => "↑/↓ drive · m mode · f region · u unmount · r rescan · Enter continue · Esc back",
            4 => "↑/↓/Tab focus · Space toggle mode · Ctrl+U reuse login pw · Enter continue",
            5 => "Space confirm · 1-4 edit section · Enter install · Esc back",
            _ if app.install_error.is_some() => "l view log · ↑/↓ select action · Enter confirm",
            _ if app.install_finished => "l view log · ↑/↓ select · Enter confirm",
            _ => "l toggle technical log · Please keep power connected",
        }
    };
    let footer_block = Block::default()
        .borders(Borders::TOP)
        .border_style(Style::default().fg(border));
    let footer_inner = footer_block.inner(sections[2]);
    f.render_widget(footer_block, sections[2]);
    let hint_color = if app.status_notice.is_some() { yellow } else { muted };
    f.render_widget(
        Paragraph::new(Line::from(vec![
            Span::styled(hint, Style::default().fg(hint_color)),
            if app.dry_run {
                Span::styled(
                    "   [DRY RUN]",
                    Style::default().fg(yellow).add_modifier(Modifier::BOLD),
                )
            } else {
                Span::raw("")
            },
        ]))
        .alignment(Alignment::Center),
        footer_inner,
    );
}

#[allow(clippy::too_many_arguments)]
fn draw_welcome(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    elevated: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    green: Color,
    yellow: Color,
    border: Color,
) {
    let compact_margin = area.height < 22 || area.width < 88;
    let banner_h = 8;
    let warn_h = if app.preflight.warnings.is_empty() { 0 } else { 2 };
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact_margin { 0 } else { 1 })
        .constraints([
            Constraint::Length(banner_h),
            Constraint::Length(2),
            Constraint::Length(2),
            Constraint::Length(warn_h),
            Constraint::Min(5),
        ])
        .split(area);

    let b_lines = banner_lines(true, &app.palette.fg, &app.palette.primary, "#2E748A");
    f.render_widget(Paragraph::new(b_lines).alignment(Alignment::Center), chunks[0]);

    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled(
                "K A N S O   O S",
                Style::default().fg(fg).add_modifier(Modifier::BOLD),
            )),
            Line::from(Span::styled(
                "Fast, calm, offline Arch & Hyprland desktop — install in minutes.",
                Style::default().fg(muted),
            )),
        ])
        .alignment(Alignment::Center),
        chunks[1],
    );

    let pf = &app.preflight;
    let power_span = match pf.power {
        PowerStatus::OnAc => Span::styled(" ✓ AC Power ", Style::default().fg(green)),
        PowerStatus::OnBattery { percent } if percent < 30 => {
            Span::styled(format!(" ! Battery {percent}% "), Style::default().fg(yellow))
        }
        PowerStatus::OnBattery { percent } => {
            Span::styled(format!(" Battery {percent}% "), Style::default().fg(muted))
        }
        PowerStatus::Unknown => Span::styled(" Power OK ", Style::default().fg(muted)),
    };
    let pills = Line::from(vec![
        Span::styled(format!(" {} ", pf.firmware.display_label()), Style::default().fg(primary).bg(surface)),
        Span::raw(" "),
        Span::styled(
            format!(" {:.0} GiB RAM ", pf.ram_gib()),
            Style::default().fg(if pf.ram_ok { green } else { yellow }).bg(surface),
        ),
        Span::raw(" "),
        power_span,
        Span::raw(" "),
        Span::styled(format!(" {} ", pf.gpu_summary), Style::default().fg(fg).bg(surface)),
        Span::raw(" "),
        Span::styled(
            if pf.offline_media_ready { " ✓ Offline Ready " } else { " ! Media Missing " },
            Style::default()
                .fg(if pf.offline_media_ready { green } else { yellow })
                .bg(surface),
        ),
    ]);
    f.render_widget(Paragraph::new(pills).alignment(Alignment::Center), chunks[2]);

    if warn_h > 0 {
        f.render_widget(
            Paragraph::new(Line::from(Span::styled(
                format!("! {}", pf.warnings.join(" · ")),
                Style::default().fg(yellow),
            )))
            .alignment(Alignment::Center)
            .wrap(Wrap { trim: false }),
            chunks[3],
        );
    }

    let options = [
        ("Install Kanso OS", "Clean install or safe dual-boot alongside your existing OS"),
        ("Try Kanso Live", "Explore the full graphical desktop in RAM (zero disk writes)"),
        ("Drop to Rescue Shell", "Exit installer to a root command prompt"),
    ];
    let items: Vec<ListItem<'_>> = options
        .iter()
        .enumerate()
        .map(|(i, (title, desc))| {
            let selected = i == app.welcome_idx;
            ListItem::new(Line::from(vec![
                Span::styled(
                    if selected { "▸ " } else { "  " },
                    Style::default().fg(primary).add_modifier(Modifier::BOLD),
                ),
                Span::styled(
                    format!("{title:<21}"),
                    Style::default()
                        .fg(if selected { primary } else { fg })
                        .add_modifier(Modifier::BOLD),
                ),
                Span::styled(*desc, Style::default().fg(if selected { fg } else { muted })),
            ]))
            .style(Style::default().bg(if selected { elevated } else { surface }))
        })
        .collect();
    f.render_widget(
        List::new(items).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(border))
                .style(Style::default().bg(surface))
                .title(Span::styled(" Choose how to start ", Style::default().fg(muted))),
        ),
        chunks[4],
    );
}

#[allow(clippy::too_many_arguments)]
fn draw_locale(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    elevated: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    green: Color,
    yellow: Color,
    border: Color,
) {
    let compact = area.height < 22;
    let outer = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact { 0 } else { 1 })
        .constraints([Constraint::Length(2), Constraint::Min(10), Constraint::Length(3)])
        .split(area);

    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled("Region & Keyboard", Style::default().fg(fg).add_modifier(Modifier::BOLD))),
            Line::from(if app.state.keymap_reloaded {
                Span::styled(
                    format!("✓ Keyboard layout active: {}", app.state.config.keyboard().label),
                    Style::default().fg(green),
                )
            } else {
                Span::styled("Pick your keyboard layout, timezone, and system language.", Style::default().fg(muted))
            }),
        ]),
        outer[0],
    );

    let cols = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(50), Constraint::Percentage(50)])
        .split(outer[1]);

    // Keyboard layouts
    let kb_filtered = filter_keyboards(&app.kb_query);
    let kb_focused = app.locale_focus == LocaleFocus::Keyboard;
    let kb_view_h = (cols[0].height.saturating_sub(2) as usize).max(1);
    let kb_skip = app
        .kb_idx
        .saturating_sub(kb_view_h / 2)
        .min(kb_filtered.len().saturating_sub(kb_view_h));
    let kb_items: Vec<ListItem<'_>> = kb_filtered
        .iter()
        .enumerate()
        .skip(kb_skip)
        .take(kb_view_h)
        .map(|(idx, kb)| {
            let is_sel = idx == app.kb_idx;
            let is_cur = kb.code == app.state.config.keyboard_code;
            ListItem::new(Line::from(vec![
                Span::styled(if is_cur { "✓ " } else { "  " }, Style::default().fg(green)),
                Span::styled(
                    format!("{:<10}", kb.code),
                    Style::default().fg(if is_sel { primary } else { muted }),
                ),
                Span::styled(kb.label, Style::default().fg(fg)),
                Span::styled(format!(" [{}]", kb.group), Style::default().fg(muted)),
            ]))
            .style(Style::default().bg(if is_sel && kb_focused { elevated } else { surface }))
        })
        .collect();
    f.render_widget(
        List::new(kb_items).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(if kb_focused { primary } else { border }))
                .style(Style::default().bg(surface))
                .title(Span::styled(
                    format!(" Keyboard  /{} ", app.kb_query),
                    Style::default().fg(if kb_focused { primary } else { muted }),
                )),
        ),
        cols[0],
    );

    // Timezone + live preview of the HIGHLIGHTED city!
    let right_split = Layout::default()
        .direction(Direction::Vertical)
        .constraints([Constraint::Min(6), Constraint::Length(4)])
        .split(cols[1]);

    let tz_filtered = filter_timezones(&app.all_timezones, &app.tz_query);
    let preview_tz = tz_filtered
        .get(app.tz_idx)
        .copied()
        .unwrap_or(app.state.config.timezone.as_str());
    let tz_focused = app.locale_focus == LocaleFocus::Timezone;
    let clock = local_time_preview(preview_tz).unwrap_or_else(|| "UTC".to_string());
    let tz_view_h = (right_split[0].height.saturating_sub(2) as usize).max(1);
    let tz_skip = app
        .tz_idx
        .saturating_sub(tz_view_h / 2)
        .min(tz_filtered.len().saturating_sub(tz_view_h));
    let tz_items: Vec<ListItem<'_>> = tz_filtered
        .iter()
        .enumerate()
        .skip(tz_skip)
        .take(tz_view_h)
        .map(|(idx, tz)| {
            let is_sel = idx == app.tz_idx;
            let is_cur = *tz == app.state.config.timezone;
            ListItem::new(Line::from(vec![
                Span::styled(if is_cur { "✓ " } else { "  " }, Style::default().fg(green)),
                Span::styled(
                    format_timezone_display(tz),
                    Style::default().fg(if is_sel { primary } else { fg }),
                ),
            ]))
            .style(Style::default().bg(if is_sel && tz_focused { elevated } else { surface }))
        })
        .collect();
    f.render_widget(
        List::new(tz_items).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(if tz_focused { primary } else { border }))
                .style(Style::default().bg(surface))
                .title(Span::styled(
                    format!(" Timezone  /{} ", app.tz_query),
                    Style::default().fg(if tz_focused { primary } else { muted }),
                )),
        ),
        right_split[0],
    );

    let loc_focused = app.locale_focus == LocaleFocus::Locale;
    let loc_label = SUPPORTED_LOCALES
        .iter()
        .find(|l| l.code == app.state.config.locale)
        .map(|l| l.label)
        .unwrap_or(&app.state.config.locale);
    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled(
                format!("▸ {loc_label}"),
                Style::default().fg(fg).add_modifier(Modifier::BOLD),
            )),
            Line::from(Span::styled(format!("Local time: {clock}"), Style::default().fg(yellow))),
        ])
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(if loc_focused { primary } else { border }))
                .style(Style::default().bg(surface))
                .title(Span::styled(" System Language ", Style::default().fg(if loc_focused { primary } else { muted }))),
        ),
        right_split[1],
    );

    let test_focused = app.locale_focus == LocaleFocus::TestKey;
    f.render_widget(
        Paragraph::new(if app.kb_test_text.is_empty() {
            Line::from(Span::styled("Type characters here to verify your layout…", Style::default().fg(muted)))
        } else {
            Line::from(Span::styled(app.kb_test_text.clone(), Style::default().fg(fg)))
        })
        .block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(if test_focused { primary } else { border }))
                .style(Style::default().bg(surface))
                .title(Span::styled(" Test Your Keyboard (Tab here) ", Style::default().fg(muted))),
        ),
        outer[2],
    );
}

#[allow(clippy::too_many_arguments)]
fn draw_account(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    red: Color,
    green: Color,
    border: Color,
) {
    let cfg = &app.state.config;
    let compact = area.height < 22;
    let field_h = if compact { 2 } else { 3 };
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact { 0 } else { 1 })
        .constraints([
            Constraint::Length(2),
            Constraint::Length(field_h),
            Constraint::Length(field_h),
            Constraint::Length(field_h),
            Constraint::Length(field_h),
            Constraint::Length(field_h),
            Constraint::Min(2),
        ])
        .split(area);

    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled("Create Your Account", Style::default().fg(fg).add_modifier(Modifier::BOLD))),
            Line::from(Span::styled("Username and computer name suggest automatically.", Style::default().fg(muted))),
        ]),
        chunks[0],
    );

    let render_field = |f: &mut Frame<'_>, rect: Rect, label: &str, value: &str, active: bool, ok: Option<bool>, err_msg: Option<&str>| {
        let b_color = if active {
            primary
        } else if ok == Some(false) {
            red
        } else if ok == Some(true) {
            green
        } else {
            border
        };
        let suffix = match ok {
            Some(true) => Span::styled(" ✓", Style::default().fg(green)),
            Some(false) => Span::styled(" !", Style::default().fg(red)),
            None => Span::raw(""),
        };
        let title_line = if let Some(msg) = err_msg {
            Line::from(vec![
                Span::styled(format!(" {label} — "), Style::default().fg(fg)),
                Span::styled(msg.to_string(), Style::default().fg(red)),
                Span::raw(" "),
            ])
        } else {
            Line::from(vec![Span::styled(format!(" {label} "), Style::default().fg(if active { primary } else { muted })), suffix])
        };
        let borders = if rect.height <= 2 { Borders::BOTTOM } else { Borders::ALL };
        let block = Block::default()
            .borders(borders)
            .border_type(BorderType::Rounded)
            .border_style(Style::default().fg(b_color))
            .style(Style::default().bg(surface))
            .title(title_line);
        let display = if active { format!("{value}▌") } else { value.to_string() };
        f.render_widget(Paragraph::new(Span::styled(display, Style::default().fg(fg))).block(block), rect);
    };

    let fn_err = validate_full_name(&cfg.full_name);
    render_field(
        f,
        chunks[1],
        "Your Name",
        &cfg.full_name,
        app.account_field == AccountField::FullName,
        if cfg.full_name.is_empty() { None } else { Some(fn_err.is_none()) },
        fn_err.as_deref(),
    );
    let user_err = validate_username(&cfg.username);
    render_field(f, chunks[2], "Login Username", &cfg.username, app.account_field == AccountField::Username, Some(user_err.is_none()), user_err.as_deref());
    let host_ok = validate_hostname(&cfg.hostname);
    render_field(
        f,
        chunks[3],
        "Computer Name",
        &cfg.hostname,
        app.account_field == AccountField::Hostname,
        Some(host_ok),
        if host_ok { None } else { Some("lowercase letters, digits, hyphens") },
    );

    let pw_display = if app.show_password { cfg.password.clone() } else { "•".repeat(cfg.password.chars().count()) };
    let pw2_display = if app.show_password { app.password_confirm.clone() } else { "•".repeat(app.password_confirm.chars().count()) };
    let pw_ok = cfg.password.chars().count() >= 4;
    let pw2_ok = !app.password_confirm.is_empty() && cfg.password == app.password_confirm;

    render_field(
        f,
        chunks[4],
        if app.show_password { "Password (visible — Ctrl+E hide)" } else { "Password (Ctrl+E reveal)" },
        &pw_display,
        app.account_field == AccountField::Password,
        if cfg.password.is_empty() { None } else { Some(pw_ok) },
        None,
    );
    render_field(
        f,
        chunks[5],
        "Confirm Password",
        &pw2_display,
        app.account_field == AccountField::Confirm,
        if app.password_confirm.is_empty() { None } else { Some(pw2_ok) },
        if !app.password_confirm.is_empty() && !pw2_ok { Some("passwords do not match") } else { None },
    );

    let strength = evaluate_password_strength(&cfg.password, 4);
    let mut info = vec![strength_line(&strength, &app.palette)];
    let errs = validate_password_pair(&cfg.password, &app.password_confirm, 4, "Password");
    if let Some(ref e) = app.form_error {
        info.push(Line::from(Span::styled(format!("! {e}"), Style::default().fg(red).add_modifier(Modifier::BOLD))));
    } else if !cfg.password.is_empty() && !app.password_confirm.is_empty() && errs.is_empty() && fn_err.is_none() && user_err.is_none() && host_ok {
        info.push(Line::from(Span::styled("✓ Account ready — press Enter to choose a drive.", Style::default().fg(green))));
    }
    f.render_widget(Paragraph::new(info).wrap(Wrap { trim: false }), chunks[6]);
}

#[allow(clippy::too_many_arguments)]
fn draw_storage(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    elevated: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    on_primary: Color,
    red: Color,
    yellow: Color,
    green: Color,
    border: Color,
) {
    let compact = area.height < 23;
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact { 0 } else { 1 })
        .constraints([
            Constraint::Length(2),
            Constraint::Length(if compact { 5 } else { 7 }),
            Constraint::Length(if compact { 1 } else { 3 }),
            Constraint::Length(2),
            Constraint::Length(2),
            Constraint::Min(3),
        ])
        .split(area);

    let excluded: Vec<&str> = app.disks.iter().filter(|d| d.is_boot_media).map(|d| d.path.as_str()).collect();
    let sub = if excluded.is_empty() {
        format!("Firmware: {} · Press r to rescan.", app.firmware.display_label())
    } else {
        format!("Firmware: {} · Live USB ({}) hidden for safety.", app.firmware.display_label(), excluded.join(", "))
    };
    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled("Where should Kanso OS live?", Style::default().fg(fg).add_modifier(Modifier::BOLD))),
            Line::from(Span::styled(sub, Style::default().fg(muted))),
        ]),
        chunks[0],
    );

    let usable = app.usable_disks();
    let disk_items: Vec<ListItem<'_>> = usable
        .iter()
        .enumerate()
        .map(|(i, d)| {
            let sel = i == app.disk_idx;
            let os_list = d.detected_oses();
            let os_note = if os_list.is_empty() { "Empty".to_string() } else { os_list.join(", ") };
            let status = if !d.active_holders.is_empty() {
                Span::styled("  [In use (LVM/LUKS)]", Style::default().fg(red))
            } else if validate_target_disk(d).is_err() {
                Span::styled("  [Mounted — press u]", Style::default().fg(red))
            } else if let Some(fr) = d.largest_free_region() {
                Span::styled(format!("  {} free", format_size_clean(fr.size_mib())), Style::default().fg(green))
            } else {
                Span::styled("  No free space", Style::default().fg(yellow))
            };
            ListItem::new(Line::from(vec![
                Span::styled(if sel { "▸ " } else { "  " }, Style::default().fg(primary).add_modifier(Modifier::BOLD)),
                Span::styled(format!("[{}] ", d.transport_badge()), Style::default().fg(primary)),
                Span::styled(format!("{:<11} ", d.path), Style::default().fg(fg).add_modifier(Modifier::BOLD)),
                Span::styled(format!("{:>7} ", format_size_clean(d.size_mib())), Style::default().fg(fg)),
                Span::styled(format!("{} · {os_note}", d.model), Style::default().fg(muted)),
                status,
            ]))
            .style(Style::default().bg(if sel { elevated } else { surface }))
        })
        .collect();
    f.render_widget(
        List::new(disk_items).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(border))
                .style(Style::default().bg(surface))
                .title(Span::styled(" Drives ", Style::default().fg(muted))),
        ),
        chunks[1],
    );

    let full_active = app.state.config.disk_mode == DiskMode::FullDisk;
    let region_hint = usable
        .get(app.disk_idx)
        .filter(|d| !full_active && app.qualifying_regions(d).len() > 1)
        .map(|d| format!("  (f: region {}/{})", app.region_idx + 1, app.qualifying_regions(d).len()))
        .unwrap_or_default();
    let mode_line = Line::from(vec![
        Span::styled(" Mode (m): ", Style::default().fg(muted)),
        Span::styled(
            " Dual-Boot (Safe) ",
            if !full_active {
                Style::default().fg(on_primary).bg(green).add_modifier(Modifier::BOLD)
            } else {
                Style::default().fg(muted).bg(surface)
            },
        ),
        Span::raw("  "),
        Span::styled(
            " Erase Disk ",
            if full_active {
                Style::default().fg(on_primary).bg(red).add_modifier(Modifier::BOLD)
            } else {
                Style::default().fg(muted).bg(surface)
            },
        ),
        Span::styled(region_hint, Style::default().fg(primary)),
    ]);
    let mode_widget = if compact {
        Paragraph::new(mode_line)
    } else {
        Paragraph::new(mode_line).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(border))
                .style(Style::default().bg(surface)),
        )
    };
    f.render_widget(mode_widget, chunks[2]);

    if let Some(ref plan) = app.current_plan {
        let before = plan.before_segments();
        let after = plan.after_segments();
        f.render_widget(
            TerminalDiskBar {
                segments: &before,
                total_mib: plan.disk.size_mib(),
                caption: if plan.wipe_disk {
                    "Current (red partitions will be erased):"
                } else {
                    "Current (existing OS partitions preserved):"
                },
                palette: &app.palette,
            },
            chunks[3],
        );
        f.render_widget(
            TerminalDiskBar {
                segments: &after,
                total_mib: plan.disk.size_mib(),
                caption: "After installing Kanso OS:",
                palette: &app.palette,
            },
            chunks[4],
        );
        let note_lines: Vec<Line<'_>> = if plan.warnings.is_empty() {
            vec![Line::from(Span::styled(
                format!(
                    "✓ Ready: {} ({}) → {} {}",
                    plan.disk.model,
                    plan.disk.path,
                    format_size_clean(plan.root_partition.size_mib()),
                    if plan.luks_enabled { "encrypted" } else { "standard" }
                ),
                Style::default().fg(green),
            ))]
        } else {
            plan.warnings
                .iter()
                .map(|w| Line::from(Span::styled(format!("! {w}"), Style::default().fg(yellow))))
                .collect()
        };
        f.render_widget(Paragraph::new(note_lines).wrap(Wrap { trim: false }), chunks[5]);
    } else if let Some(ref err) = app.plan_error {
        f.render_widget(
            Paragraph::new(Line::from(Span::styled(format!("! {err}"), Style::default().fg(red))))
                .wrap(Wrap { trim: false }),
            chunks[3].union(chunks[5]),
        );
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_security(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    elevated: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    red: Color,
    yellow: Color,
    green: Color,
    border: Color,
) {
    let compact = area.height < 22;
    let field_h = if compact { 2 } else { 3 };
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact { 0 } else { 1 })
        .constraints([
            Constraint::Length(2),
            Constraint::Length(4),
            Constraint::Length(2),
            Constraint::Length(field_h),
            Constraint::Length(field_h),
            Constraint::Min(2),
        ])
        .split(area);

    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled("Security & Encryption", Style::default().fg(fg).add_modifier(Modifier::BOLD))),
            Line::from(Span::styled("Encrypting protects all files if your laptop is lost or stolen.", Style::default().fg(muted))),
        ]),
        chunks[0],
    );

    let luks = app.state.config.luks_enabled;
    let mode_focused = app.security_focus == SecurityFocus::ModeToggle;
    let items = vec![
        ListItem::new(Line::from(vec![
            Span::styled(if !luks { "▸ " } else { "  " }, Style::default().fg(primary).add_modifier(Modifier::BOLD)),
            Span::styled("No Encryption (Fast Boot)", Style::default().fg(if !luks { primary } else { fg }).add_modifier(Modifier::BOLD)),
            Span::styled(" — Straight to login screen (desktops & VMs)", Style::default().fg(muted)),
        ]))
        .style(Style::default().bg(if !luks && mode_focused { elevated } else { surface })),
        ListItem::new(Line::from(vec![
            Span::styled(if luks { "▸ " } else { "  " }, Style::default().fg(primary).add_modifier(Modifier::BOLD)),
            Span::styled("Encrypt Drive (LUKS2)", Style::default().fg(if luks { primary } else { fg }).add_modifier(Modifier::BOLD)),
            Span::styled(" — Passphrase required at boot (laptops)", Style::default().fg(muted)),
        ]))
        .style(Style::default().bg(if luks && mode_focused { elevated } else { surface })),
    ];
    f.render_widget(
        List::new(items).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(if mode_focused { primary } else { border }))
                .style(Style::default().bg(surface)),
        ),
        chunks[1],
    );

    if luks {
        f.render_widget(
            Paragraph::new(Line::from(Span::styled(
                "! Early-boot unlock runs before Bluetooth. Use a built-in, wired, or 2.4GHz USB keyboard.",
                Style::default().fg(yellow),
            )))
            .wrap(Wrap { trim: false }),
            chunks[2],
        );
        let p1 = if app.show_password { app.state.config.luks_passphrase.clone() } else { "•".repeat(app.state.config.luks_passphrase.chars().count()) };
        let p2 = if app.show_password { app.luks_confirm.clone() } else { "•".repeat(app.luks_confirm.chars().count()) };
        let f1 = app.security_focus == SecurityFocus::Passphrase;
        let f2 = app.security_focus == SecurityFocus::Confirm;
        let b1 = if compact { Borders::BOTTOM } else { Borders::ALL };
        f.render_widget(
            Paragraph::new(Span::styled(if f1 { format!("{p1}▌") } else { p1 }, Style::default().fg(fg))).block(
                Block::default()
                    .borders(b1)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(if f1 { primary } else { border }))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Passphrase (min 8 · Ctrl+U reuse login · Ctrl+E reveal) ", Style::default().fg(muted))),
            ),
            chunks[3],
        );
        f.render_widget(
            Paragraph::new(Span::styled(if f2 { format!("{p2}▌") } else { p2 }, Style::default().fg(fg))).block(
                Block::default()
                    .borders(b1)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(if f2 { primary } else { border }))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Confirm Passphrase ", Style::default().fg(muted))),
            ),
            chunks[4],
        );
        let strength = evaluate_password_strength(&app.state.config.luks_passphrase, 8);
        let mut lines = vec![strength_line(&strength, &app.palette)];
        if let Some(ref err) = app.form_error {
            lines.push(Line::from(Span::styled(format!("! {err}"), Style::default().fg(red).add_modifier(Modifier::BOLD))));
        }
        f.render_widget(Paragraph::new(lines).wrap(Wrap { trim: false }), chunks[5]);
    } else {
        f.render_widget(
            Paragraph::new(Line::from(Span::styled(
                "✓ Fast boot selected. Press Enter to review your installation.",
                Style::default().fg(green),
            ))),
            chunks[2],
        );
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_review(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    red: Color,
    yellow: Color,
    green: Color,
    border: Color,
) {
    let compact = area.height < 22;
    let bat_warn = matches!(app.preflight.power, PowerStatus::OnBattery { percent } if percent < 30);
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact { 0 } else { 1 })
        .constraints([
            Constraint::Length(1),
            Constraint::Length(if compact { 6 } else { 8 }),
            Constraint::Length(2),
            Constraint::Length(if bat_warn { 4 } else { 3 }),
            Constraint::Min(2),
        ])
        .split(area);

    f.render_widget(
        Paragraph::new(Line::from(Span::styled("Review & Confirm Installation", Style::default().fg(fg).add_modifier(Modifier::BOLD)))),
        chunks[0],
    );

    let cfg = &app.state.config;
    let drive_label = app
        .current_plan
        .as_ref()
        .map(|p| format!("{} ({} · {})", p.disk.model, p.disk.path, format_size_clean(p.disk.size_mib())))
        .unwrap_or_else(|| cfg.target_disk.clone());
    let summary_lines = vec![
        Line::from(vec![
            Span::styled(" [1] Region   : ", Style::default().fg(primary)),
            Span::styled(format!("{} · {}", cfg.keyboard().label, format_timezone_display(&cfg.timezone)), Style::default().fg(fg)),
        ]),
        Line::from(vec![
            Span::styled(" [2] Account  : ", Style::default().fg(primary)),
            Span::styled(
                if cfg.full_name.trim().is_empty() {
                    format!("@{} on {}", cfg.username, cfg.hostname)
                } else {
                    format!("{} (@{}) on {}", cfg.full_name.trim(), cfg.username, cfg.hostname)
                },
                Style::default().fg(fg),
            ),
        ]),
        Line::from(vec![
            Span::styled(" [3] Storage  : ", Style::default().fg(primary)),
            Span::styled(
                format!(
                    "{drive_label} · {}",
                    if cfg.disk_mode == DiskMode::FullDisk { "Erase & Clean Install" } else { "Dual-Boot (Keep OS)" }
                ),
                Style::default().fg(fg),
            ),
        ]),
        Line::from(vec![
            Span::styled(" [4] Security : ", Style::default().fg(primary)),
            Span::styled(
                if cfg.luks_enabled { "Encrypted (LUKS2)" } else { "No Encryption (Fast Boot)" },
                Style::default().fg(fg),
            ),
        ]),
    ];
    f.render_widget(
        Paragraph::new(summary_lines).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(border))
                .style(Style::default().bg(surface))
                .title(Span::styled(" Summary (1-4 to edit) ", Style::default().fg(muted))),
        ),
        chunks[1],
    );

    if let Some(ref plan) = app.current_plan {
        let after = plan.after_segments();
        f.render_widget(
            TerminalDiskBar {
                segments: &after,
                total_mib: plan.disk.size_mib(),
                caption: "Final partition layout:",
                palette: &app.palette,
            },
            chunks[2],
        );
    }

    let wipe = app.current_plan.as_ref().is_some_and(|p| p.wipe_disk);
    let box_color = if wipe { red } else { green };
    let check = if app.state.confirmed_destructive { "[✓]" } else { "[ ]" };
    let mut confirm_lines = vec![Line::from(Span::styled(
        if wipe {
            format!("{check} I understand ALL data on {drive_label} will be erased. (Space)")
        } else {
            format!("{check} Install Kanso OS safely alongside existing OS on {drive_label}. (Space)")
        },
        Style::default().fg(box_color).add_modifier(Modifier::BOLD),
    ))];
    if let PowerStatus::OnBattery { percent } = app.preflight.power
        && percent < 30
    {
        confirm_lines.push(Line::from(Span::styled(
            format!("! Battery is at {percent}% — plug in your charger before installing."),
            Style::default().fg(yellow),
        )));
    }
    f.render_widget(
        Paragraph::new(confirm_lines).wrap(Wrap { trim: false }).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(box_color))
                .style(Style::default().bg(surface)),
        ),
        chunks[3],
    );

    let cta_msg = if app.state.confirmed_destructive {
        Span::styled("Press Enter to continue to final confirmation.", Style::default().fg(primary).add_modifier(Modifier::BOLD))
    } else {
        Span::styled("Press Space to confirm before starting.", Style::default().fg(muted))
    };
    f.render_widget(Paragraph::new(cta_msg).alignment(Alignment::Center), chunks[4]);

    if app.confirm_modal_open {
        let mw = area.width.saturating_sub(8).clamp(46, 64);
        let mh = 9u16.min(area.height.saturating_sub(2));
        let mx = area.x + (area.width.saturating_sub(mw)) / 2;
        let my = area.y + (area.height.saturating_sub(mh)) / 2;
        let modal = Rect::new(mx, my, mw, mh);
        f.render_widget(Clear, modal);

        let accent = if wipe { red } else { primary };
        let heading = if wipe {
            "Erase drive and install Kanso OS?"
        } else {
            "Ready to start installing?"
        };
        let body = if wipe {
            format!(
                "All data on {drive_label} will be permanently erased. This cannot be undone."
            )
        } else {
            format!(
                "Kanso OS will install into free space on {drive_label}. Your existing files and partitions stay untouched."
            )
        };
        let confirm_label = if wipe {
            "Erase & Install"
        } else {
            "Start Installation"
        };
        let go_back_style = if !app.confirm_modal_yes {
            Style::default().fg(bg_for_active_button(surface)).bg(primary).add_modifier(Modifier::BOLD)
        } else {
            Style::default().fg(fg)
        };
        let yes_style = if app.confirm_modal_yes {
            Style::default().fg(bg_for_active_button(surface)).bg(accent).add_modifier(Modifier::BOLD)
        } else {
            Style::default().fg(muted)
        };
        let inner = Block::default()
            .borders(Borders::ALL)
            .border_type(BorderType::Rounded)
            .border_style(Style::default().fg(accent))
            .style(Style::default().bg(surface))
            .title(Span::styled(" Final Confirmation ", Style::default().fg(accent).add_modifier(Modifier::BOLD)));
        let content_area = inner.inner(modal);
        f.render_widget(inner, modal);

        let parts = Layout::default()
            .direction(Direction::Vertical)
            .margin(1)
            .constraints([
                Constraint::Length(1),
                Constraint::Min(2),
                Constraint::Length(1),
            ])
            .split(content_area);

        f.render_widget(
            Paragraph::new(Line::from(Span::styled(
                heading,
                Style::default().fg(fg).add_modifier(Modifier::BOLD),
            ))),
            parts[0],
        );
        f.render_widget(
            Paragraph::new(Span::styled(body, Style::default().fg(muted))).wrap(Wrap { trim: true }),
            parts[1],
        );
        f.render_widget(
            Paragraph::new(Line::from(vec![
                Span::styled("  Go Back  ", go_back_style),
                Span::raw("    "),
                Span::styled(format!("  {confirm_label}  "), yes_style),
            ]))
            .alignment(Alignment::Center),
            parts[2],
        );
    }
}

fn bg_for_active_button(surface: Color) -> Color {
    match surface {
        Color::Rgb(r, g, b) if (0.2126 * r as f32 + 0.7152 * g as f32 + 0.0722 * b as f32) > 140.0 => {
            Color::Rgb(255, 255, 255)
        }
        _ => Color::Rgb(10, 14, 20),
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_install(
    f: &mut Frame<'_>,
    app: &TuiApp,
    area: Rect,
    surface: Color,
    fg: Color,
    muted: Color,
    primary: Color,
    red: Color,
    yellow: Color,
    green: Color,
    border: Color,
) {
    let compact = area.height < 22;
    let chunks = Layout::default()
        .direction(Direction::Vertical)
        .margin(if compact { 0 } else { 1 })
        .constraints([
            Constraint::Length(3),
            Constraint::Length(if compact { 8 } else { 10 }),
            Constraint::Min(5),
        ])
        .split(area);

    let spinner = if app.install_error.is_some() {
        "!"
    } else if app.install_finished {
        "✓"
    } else {
        SPINNER_FRAMES[app.spinner_tick % SPINNER_FRAMES.len()]
    };
    let headline = if app.install_error.is_some() {
        "Installation Stopped"
    } else if app.install_finished {
        "Kanso OS is Installed!"
    } else {
        "Installing Kanso OS"
    };
    let caption = if let Some(ref p) = app.latest_progress {
        format!("{spinner} {}  ({})", p.caption, format_elapsed(app.install_elapsed_secs))
    } else {
        format!("{spinner} Preparing installation…")
    };
    f.render_widget(
        Paragraph::new(vec![
            Line::from(Span::styled(headline, Style::default().fg(fg).add_modifier(Modifier::BOLD))),
            progress_bar_line(app.display_fraction, chunks[0].width as usize, primary, border, fg),
            Line::from(Span::styled(caption, Style::default().fg(muted))),
        ]),
        chunks[0],
    );

    let stage_lines: Vec<Line<'_>> = STAGE_NAMES
        .iter()
        .enumerate()
        .map(|(i, _)| {
            let idx = i + 1;
            let name = STAGE_NAMES[i];
            let done = app.completed_stages.iter().any(|s| s == name);
            let active = app.latest_progress.as_ref().is_some_and(|p| p.index == idx && p.status == StepStatus::Running);
            let (mark, style) = if done {
                ("✓ ", Style::default().fg(green))
            } else if active {
                (spinner, Style::default().fg(primary).add_modifier(Modifier::BOLD))
            } else {
                ("· ", Style::default().fg(muted))
            };
            let label = STAGE_FRIENDLY_CAPTIONS[i].replace('…', "");
            Line::from(vec![Span::styled(format!("  {mark} "), style), Span::styled(label, style)])
        })
        .collect();
    f.render_widget(
        Paragraph::new(stage_lines).block(
            Block::default()
                .borders(Borders::ALL)
                .border_type(BorderType::Rounded)
                .border_style(Style::default().fg(border))
                .style(Style::default().bg(surface)),
        ),
        chunks[1],
    );

    if let Some(ref err) = app.install_error {
        let friendly = friendly_install_error(err);
        let summary_text = if area.height < 26 && friendly.summary.chars().count() > 110 {
            let truncated: String = friendly.summary.chars().take(109).collect();
            format!("{truncated}…")
        } else {
            friendly.summary
        };
        let mut lines = vec![
            Line::from(Span::styled(friendly.title, Style::default().fg(red).add_modifier(Modifier::BOLD))),
            Line::from(Span::styled(friendly.hint, Style::default().fg(fg))),
            Line::from(Span::styled(format!("Detail: {summary_text}"), Style::default().fg(muted))),
            Line::from(""),
        ];
        for (i, label) in ["Back to Storage Selection", "Drop to Rescue Shell"].iter().enumerate() {
            let sel = i == app.done_menu_idx;
            lines.push(Line::from(Span::styled(
                format!("{} {label}", if sel { "▸" } else { " " }),
                Style::default().fg(if sel { primary } else { fg }).add_modifier(if sel { Modifier::BOLD } else { Modifier::empty() }),
            )));
        }
        f.render_widget(
            Paragraph::new(lines).wrap(Wrap { trim: false }).block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(red))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Error Recovery (l for log) ", Style::default().fg(red))),
            ),
            chunks[2],
        );
    } else if app.install_finished {
        let msg = app
            .install_report
            .as_ref()
            .filter(|r| !r.boot_warning.is_empty())
            .map(|r| r.boot_warning.as_str())
            .unwrap_or("Restart and remove your USB drive to enjoy your new Kanso OS desktop.");
        let msg_color = if app.install_report.as_ref().is_some_and(|r| !r.boot_warning.is_empty()) {
            yellow
        } else {
            green
        };
        let mut lines = vec![
            Line::from(Span::styled(msg, Style::default().fg(msg_color).add_modifier(Modifier::BOLD))),
            Line::from(""),
        ];
        for (i, label) in ["Restart into Kanso OS", "Power Off", "Drop to Rescue Shell"].iter().enumerate() {
            let sel = i == app.done_menu_idx;
            lines.push(Line::from(Span::styled(
                format!("{} {label}", if sel { "▸" } else { " " }),
                Style::default().fg(if sel { primary } else { fg }).add_modifier(if sel { Modifier::BOLD } else { Modifier::empty() }),
            )));
        }
        f.render_widget(
            Paragraph::new(lines).wrap(Wrap { trim: false }).block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(green))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Ready ", Style::default().fg(green))),
            ),
            chunks[2],
        );
    } else if app.show_logs {
        let tail: Vec<Line<'_>> = app
            .log_lines
            .iter()
            .rev()
            .take(chunks[2].height.saturating_sub(2) as usize)
            .rev()
            .map(|l| Line::from(Span::styled(l.clone(), Style::default().fg(muted))))
            .collect();
        f.render_widget(
            Paragraph::new(tail).block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(border))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Live Installation Log (l to hide) ", Style::default().fg(muted))),
            ),
            chunks[2],
        );
    } else {
        let (title, body) = DISCOVER_TIPS[app.tip_idx % DISCOVER_TIPS.len()];
        f.render_widget(
            Paragraph::new(vec![
                Line::from(Span::styled(title, Style::default().fg(primary).add_modifier(Modifier::BOLD))),
                Line::from(""),
                Line::from(Span::styled(body, Style::default().fg(fg))),
            ])
            .wrap(Wrap { trim: false })
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(border))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Discover Kanso OS (l for log) ", Style::default().fg(muted))),
            ),
            chunks[2],
        );
    }

    if app.show_log_modal {
        let modal = Rect::new(
            area.x + 2,
            area.y + 2,
            area.width.saturating_sub(4),
            area.height.saturating_sub(4),
        );
        f.render_widget(Clear, modal);
        let tail: Vec<Line<'_>> = app
            .log_lines
            .iter()
            .rev()
            .take(modal.height.saturating_sub(3) as usize)
            .rev()
            .map(|l| Line::from(Span::styled(l.clone(), Style::default().fg(fg))))
            .collect();
        f.render_widget(
            Paragraph::new(tail).wrap(Wrap { trim: false }).block(
                Block::default()
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(primary))
                    .style(Style::default().bg(surface))
                    .title(Span::styled(" Installation Log (Esc/l to close) ", Style::default().fg(primary))),
            ),
            modal,
        );
    }
}
