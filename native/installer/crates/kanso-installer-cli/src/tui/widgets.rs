//! Shared Ratatui widgets for the Kanso OS TUI installer (light & dark palette-aware).

use ratatui::buffer::Buffer;
use ratatui::layout::Rect;
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::Widget;

use kanso_installer_core::config::PasswordStrength;
use kanso_installer_core::disks::{SegmentKind, VisualSegment, format_size_clean};
use kanso_installer_core::theme::{ThemePalette, parse_hex_rgb};

pub const STEP_LABELS: &[&str] = &[
    "Welcome",
    "Region",
    "Account",
    "Storage",
    "Security",
    "Review",
    "Install",
];

pub fn rgb(hex: &str) -> Color {
    let (r, g, b) = parse_hex_rgb(hex);
    Color::Rgb(r, g, b)
}

pub fn format_elapsed(secs: f64) -> String {
    let total = secs.max(0.0).floor() as u64;
    if total >= 60 {
        format!("{}m {:02}s", total / 60, total % 60)
    } else {
        format!("{total}s")
    }
}

/// Exact geometric Kanso K mark rasterized from `logo.rs` facets into uniform-width
/// Unicode half-block grids so `Alignment::Center` keeps the left pillar laser-straight.
pub const KANSO_MARK_FULL: &[&str] = &[
    "███████   ██████████████▀ ",
    "███████   ████████████▀   ",
    "███████   ██████████▀     ",
    "███████   ████████▀       ",
    "███████   ██████▀         ",
    "███████   ███▀  ▄▄        ",
    "███████   █▀  ▄████▄      ",
    "███████     ▄████████▄    ",
    "███████     ████████████▄ ",
    "███████      ▀████████████",
    "███████        ▀██████████",
    "███████          ▀████████",
];

pub const KANSO_MARK_COMPACT: &[&str] = &[
    "█████  █████████▀ ",
    "█████  ███████▀   ",
    "█████  █████▀     ",
    "█████  ██▀▀▄      ",
    "█████  ▀ ▄███▄▄   ",
    "█████   ████████▄ ",
    "█████    ▀████████",
    "█████      ▀▀█████",
];

pub fn banner_lines(compact: bool, fg_top: &str, accent: &str, deep: &str) -> Vec<Line<'static>> {
    let src = if compact {
        KANSO_MARK_COMPACT
    } else {
        KANSO_MARK_FULL
    };
    let (r0, g0, b0) = parse_hex_rgb(fg_top);
    let (r1, g1, b1) = parse_hex_rgb(accent);
    let (r2, g2, b2) = parse_hex_rgb(deep);
    let total = (src.len().saturating_sub(1)).max(1) as f64;
    src.iter()
        .enumerate()
        .map(|(i, row)| {
            let t = i as f64 / total;
            let (r, g, b) = if t < 0.55 {
                let u = t / 0.55;
                (
                    (r0 as f64 + (r1 as f64 - r0 as f64) * u) as u8,
                    (g0 as f64 + (g1 as f64 - g0 as f64) * u) as u8,
                    (b0 as f64 + (b1 as f64 - b0 as f64) * u) as u8,
                )
            } else {
                let u = (t - 0.55) / 0.45;
                (
                    (r1 as f64 + (r2 as f64 - r1 as f64) * u) as u8,
                    (g1 as f64 + (g2 as f64 - g1 as f64) * u) as u8,
                    (b1 as f64 + (b2 as f64 - b1 as f64) * u) as u8,
                )
            };
            Line::from(Span::styled(
                (*row).to_string(),
                Style::default()
                    .fg(Color::Rgb(r, g, b))
                    .add_modifier(if i < 2 { Modifier::BOLD } else { Modifier::empty() }),
            ))
        })
        .collect()
}

#[allow(dead_code)]
pub fn step_rail_line(
    active_step: u8,
    all_done: bool,
    palette: &ThemePalette,
) -> Line<'static> {
    step_rail_line_for_width(active_step, all_done, 80, palette)
}

pub fn step_rail_line_for_width(
    active_step: u8,
    all_done: bool,
    width: u16,
    palette: &ThemePalette,
) -> Line<'static> {
    let primary = rgb(&palette.primary);
    let on_primary = rgb(palette.ink_on(&palette.primary));
    let success = rgb(&palette.green);
    let muted = rgb(&palette.fg_muted);
    let border = rgb(&palette.elevated);

    let max_needed: usize = STEP_LABELS.iter().map(|l| l.len()).sum::<usize>()
        + (STEP_LABELS.len().saturating_sub(1) * 3)
        + 2
        + (active_step as usize * 2)
        + 4;
    if (width as usize) < max_needed {
        let total = STEP_LABELS.len();
        if all_done {
            return Line::from(Span::styled(
                "✓ Complete",
                Style::default().fg(success).add_modifier(Modifier::BOLD),
            ));
        }
        let step_idx = (active_step as usize).min(total.saturating_sub(1));
        let label = STEP_LABELS[step_idx];
        return Line::from(vec![
            Span::styled(
                format!("Step {}/{total} ", step_idx + 1),
                Style::default().fg(muted),
            ),
            Span::styled("· ", Style::default().fg(border)),
            Span::styled(
                format!(" {label} "),
                Style::default()
                    .fg(on_primary)
                    .bg(primary)
                    .add_modifier(Modifier::BOLD),
            ),
        ]);
    }

    let mut spans = Vec::new();
    for (idx, label) in STEP_LABELS.iter().enumerate() {
        if idx > 0 {
            spans.push(Span::styled(" › ", Style::default().fg(border)));
        }
        let step_num = idx as u8;
        if all_done || step_num < active_step {
            spans.push(Span::styled(
                format!("✓ {label}"),
                Style::default().fg(success),
            ));
        } else if step_num == active_step {
            spans.push(Span::styled(
                format!(" {label} "),
                Style::default()
                    .fg(on_primary)
                    .bg(primary)
                    .add_modifier(Modifier::BOLD),
            ));
        } else {
            spans.push(Span::styled(
                (*label).to_string(),
                Style::default().fg(muted),
            ));
        }
    }
    Line::from(spans)
}

pub fn segment_color(kind: SegmentKind, is_light: bool) -> Color {
    match kind {
        SegmentKind::Windows => Color::Rgb(84, 152, 240),
        SegmentKind::Linux => Color::Rgb(166, 130, 245),
        SegmentKind::MacOs => Color::Rgb(150, 165, 185),
        SegmentKind::Esp => Color::Rgb(245, 198, 102),
        SegmentKind::OtherOs => Color::Rgb(120, 135, 158),
        SegmentKind::FreeSpace if is_light => Color::Rgb(210, 224, 236),
        SegmentKind::FreeSpace => Color::Rgb(42, 62, 86),
        SegmentKind::Erased => Color::Rgb(235, 92, 112),
        SegmentKind::BiosBoot => Color::Rgb(200, 160, 88),
        SegmentKind::KansoBoot => Color::Rgb(92, 196, 224),
        SegmentKind::KansoRoot => Color::Rgb(98, 214, 245),
        SegmentKind::KansoLuksRoot => Color::Rgb(104, 211, 145),
    }
}

/// Proportional color-coded horizontal disk map for terminals (palette-aware).
pub struct TerminalDiskBar<'a> {
    pub segments: &'a [VisualSegment],
    pub total_mib: i64,
    pub caption: &'a str,
    pub palette: &'a ThemePalette,
}

impl Widget for TerminalDiskBar<'_> {
    fn render(self, area: Rect, buf: &mut Buffer) {
        if area.width < 12 || area.height < 2 {
            return;
        }
        let width = area.width as usize;
        let total = self.total_mib.max(1) as f64;
        let muted = rgb(&self.palette.fg_muted);
        let is_light = self.palette.is_light;

        // Line 0: caption
        let caption_style = Style::default().fg(muted).add_modifier(Modifier::BOLD);
        buf.set_stringn(area.x, area.y, self.caption, width, caption_style);

        // Line 1: solid proportional bar blocks
        let bar_y = area.y + 1;
        if self.segments.is_empty() {
            let empty_str = "░".repeat(width);
            buf.set_stringn(area.x, bar_y, empty_str, width, Style::default().fg(muted));
            return;
        }

        let mut widths: Vec<usize> = self
            .segments
            .iter()
            .map(|seg| ((seg.size_mib() as f64 / total) * width as f64).round() as usize)
            .map(|w| w.max(1))
            .collect();
        let sum: usize = widths.iter().sum();
        if sum > width {
            let mut excess = sum - width;
            while excess > 0 {
                if let Some((idx, _)) = widths.iter().enumerate().max_by_key(|&(_, w)| *w) {
                    if widths[idx] > 1 {
                        widths[idx] -= 1;
                        excess -= 1;
                    } else {
                        break;
                    }
                } else {
                    break;
                }
            }
        } else if sum < width
            && let Some((idx, _)) = widths.iter().enumerate().max_by_key(|&(_, w)| *w)
        {
            widths[idx] += width - sum;
        }

        let mut x = area.x;
        for (seg, seg_w) in self.segments.iter().zip(widths.iter().copied()) {
            if x >= area.x + area.width {
                break;
            }
            let bg = segment_color(seg.kind, is_light);
            let fg = match seg.kind {
                SegmentKind::FreeSpace if is_light => Color::Rgb(16, 38, 60),
                SegmentKind::FreeSpace => Color::Rgb(220, 236, 248),
                SegmentKind::Windows | SegmentKind::Linux | SegmentKind::Erased => {
                    Color::Rgb(250, 252, 255)
                }
                _ => Color::Rgb(8, 21, 35),
            };
            let fill_ch = if seg.kind == SegmentKind::FreeSpace { "░" } else { " " };
            let label = if seg_w >= 14 {
                let short = match seg.kind {
                    SegmentKind::KansoLuksRoot => "Kanso [Encrypted]",
                    SegmentKind::KansoRoot => "Kanso OS",
                    SegmentKind::Windows => "Windows",
                    SegmentKind::FreeSpace => "Free",
                    SegmentKind::Erased => "Erase",
                    SegmentKind::Esp => "EFI",
                    SegmentKind::KansoBoot => "Boot",
                    _ => seg.label.as_str(),
                };
                format!(" {short} {} ", format_size_clean(seg.size_mib()))
            } else if seg_w >= 7 {
                format!(" {}", format_size_clean(seg.size_mib()))
            } else {
                String::new()
            };
            let cell_style = Style::default().fg(fg).bg(bg).add_modifier(Modifier::BOLD);
            for col in 0..seg_w {
                let px = x + col as u16;
                if px >= area.x + area.width {
                    break;
                }
                if let Some(cell) = buf.cell_mut((px, bar_y)) {
                    cell.set_symbol(fill_ch);
                    cell.set_style(cell_style);
                }
            }
            if !label.is_empty() {
                buf.set_stringn(x, bar_y, &label, seg_w, cell_style);
            }
            x += seg_w as u16;
        }
    }
}

pub fn strength_line(strength: &PasswordStrength, palette: &ThemePalette) -> Line<'static> {
    let active_color = match strength.score {
        0 => rgb(&palette.fg_muted),
        1 => rgb(&palette.red),
        2 => rgb(&palette.yellow),
        3 => rgb(&palette.blue),
        _ => rgb(&palette.green),
    };
    let inactive_color = rgb(&palette.elevated);
    let mut spans = Vec::with_capacity(8);
    for i in 1..=4u8 {
        let color = if i <= strength.score {
            active_color
        } else {
            inactive_color
        };
        spans.push(Span::styled("━━━━ ", Style::default().fg(color)));
    }
    spans.push(Span::styled(
        format!("{} — ", strength.label),
        Style::default().fg(active_color).add_modifier(Modifier::BOLD),
    ));
    spans.push(Span::styled(
        strength.hint.to_string(),
        Style::default().fg(rgb(&palette.fg_muted)),
    ));
    Line::from(spans)
}

pub fn progress_bar_line(
    fraction: f64,
    width: usize,
    primary: Color,
    track: Color,
    fg: Color,
) -> Line<'static> {
    let clamped = fraction.clamp(0.0, 1.0);
    let pct = (clamped * 100.0).round() as u32;
    let bar_w = width.saturating_sub(7).max(8);
    let filled = (clamped * bar_w as f64).round() as usize;
    let empty = bar_w.saturating_sub(filled);
    Line::from(vec![
        Span::styled("█".repeat(filled), Style::default().fg(primary)),
        Span::styled("░".repeat(empty), Style::default().fg(track)),
        Span::styled(
            format!(" {pct:3}%"),
            Style::default().fg(fg).add_modifier(Modifier::BOLD),
        ),
    ])
}
