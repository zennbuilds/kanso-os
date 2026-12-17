//! Compact charging threshold rail using the same artwork as GTK Settings.

use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::sync::LazyLock;

use gtk4::glib;
use gtk4::prelude::*;
use serde::Deserialize;

use crate::ui::motion::MotionPolicy;

#[derive(Deserialize)]
struct Rail {
    height: i32,
    inset: f64,
    track: f64,
    track_alpha: f64,
    band_alpha: f64,
    divider: f64,
    divider_extent: f64,
    period_us: i64,
    fill_fraction: f64,
    shine_stops: Vec<(f64, f64)>,
}

static RAIL: LazyLock<Rail> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../charging-rail.json"))
        .expect("valid shared charging rail artwork")
});

pub(super) fn charge_range(
    start: u8,
    end: u8,
    charging: bool,
) -> (gtk4::DrawingArea, Option<MotionPolicy>) {
    let area = gtk4::DrawingArea::builder()
        .content_height(RAIL.height)
        .build();
    area.add_css_class("charge-range");
    let phase = Rc::new(Cell::new(None::<f64>));
    let draw_phase = Rc::clone(&phase);
    area.set_draw_func(move |widget, cr, width, height| {
        let accent = widget.color();
        let (r, g, b) = (
            accent.red().into(),
            accent.green().into(),
            accent.blue().into(),
        );
        let luma = r * 0.2126 + g * 0.7152 + b * 0.0722;
        let gray = 0.45 + 0.40 * luma;
        let divider_ink = if luma >= 0.54 { 0.10 } else { 0.93 };
        let y = f64::from(height) / 2.0;
        let left = RAIL.inset;
        let right = (f64::from(width) - RAIL.inset).max(left);
        let position = |percent| left + (right - left) * f64::from(percent) / 100.0;
        let (start, end) = (position(start), position(end));

        cr.set_line_width(RAIL.track);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_source_rgba(gray, gray, gray, RAIL.track_alpha);
        cr.move_to(left, y);
        cr.line_to(right, y);
        let _ = cr.stroke();

        let _ = cr.save();
        cr.rectangle(start, y - RAIL.track / 2.0, end - start, RAIL.track);
        cr.clip();
        cr.set_source_rgba(r, g, b, RAIL.band_alpha);
        let _ = cr.paint();
        if let Some(phase) = draw_phase.get()
            && phase > 0.0
            && end > start
        {
            // Expand the overlay from the start marker, then fade the full fill.
            let fraction = (phase / RAIL.fill_fraction).min(1.0);
            let front = start + (end - start) * fraction;
            let fade = ((1.0 - phase) / (1.0 - RAIL.fill_fraction)).min(1.0);
            let shine = cairo::LinearGradient::new(start, y, front, y);
            for &(offset, alpha) in &RAIL.shine_stops {
                shine.add_color_stop_rgba(offset, 1.0, 1.0, 1.0, alpha * fade);
            }
            let _ = cr.set_source(&shine);
            cr.rectangle(start, y - RAIL.track / 2.0, front - start, RAIL.track);
            let _ = cr.fill();
        }
        let _ = cr.restore();

        cr.set_line_cap(cairo::LineCap::Butt);
        cr.set_line_width(RAIL.divider);
        cr.set_source_rgba(divider_ink, divider_ink, divider_ink, 0.88);
        for x in [start, end] {
            cr.move_to(x, y - RAIL.divider_extent);
            cr.line_to(x, y + RAIL.divider_extent);
            let _ = cr.stroke();
        }
    });

    let policy = charging.then(|| {
        let tick = Rc::new(RefCell::new(None::<gtk4::TickCallbackId>));
        let unmap_tick = Rc::clone(&tick);
        let unmap_phase = Rc::clone(&phase);
        area.connect_unmap(move |_| {
            if let Some(id) = unmap_tick.borrow_mut().take() {
                id.remove();
            }
            unmap_phase.set(None);
        });
        let weak = area.downgrade();
        MotionPolicy::watch(&area, move |enabled| {
            let Some(area) = weak.upgrade() else { return };
            if !enabled {
                if let Some(id) = tick.borrow_mut().take() {
                    id.remove();
                }
                phase.set(None);
                area.queue_draw();
            } else if area.is_mapped() && tick.borrow().is_none() {
                let phase = Rc::clone(&phase);
                let origin = Cell::new(None);
                *tick.borrow_mut() = Some(area.add_tick_callback(move |area, clock| {
                    let now = clock.frame_time();
                    let start = origin.get().unwrap_or(now);
                    origin.set(Some(start));
                    phase.set(Some(
                        ((now - start) % RAIL.period_us) as f64 / RAIL.period_us as f64,
                    ));
                    area.queue_draw();
                    glib::ControlFlow::Continue
                }));
            }
        })
    });
    (area, policy)
}
