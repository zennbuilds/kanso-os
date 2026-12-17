//! Cairo-drawn inlaid battery icon and percentage typography widget.

use std::cell::RefCell;
use std::f64::consts::{FRAC_PI_2, PI};

use gdk4::RGBA;
use gtk4::prelude::*;
use gtk4::subclass::prelude::*;

use crate::state::status::{BatteryInfo, BatteryState, BatteryTone, battery_state};

const BATTERY_WIDTH: f64 = 50.0;
const BATTERY_HEIGHT: f64 = 24.0;
const WELL_WIDTH: f64 = 38.0;

#[derive(Debug, Clone, PartialEq)]
struct RenderState {
    battery: BatteryState,
    ink_override: Option<RGBA>,
    profile_fill: Option<RGBA>,
    inside: bool,
    dot_font: bool,
}

impl Default for RenderState {
    fn default() -> Self {
        Self {
            battery: BatteryState {
                capacity: 100,
                fraction: 1.0,
                charging: false,
                tone: BatteryTone::Normal,
            },
            ink_override: None,
            profile_fill: None,
            inside: false,
            dot_font: false,
        }
    }
}

/// Trace a rounded rectangle path onto `cr`.
pub fn rounded_rect(
    cr: &cairo::Context,
    x: f64,
    y: f64,
    width: f64,
    height: f64,
    radius: f64,
) {
    let r = radius.min(width / 2.0).min(height / 2.0).max(0.0);
    cr.new_sub_path();
    cr.arc(x + width - r, y + r, r, -FRAC_PI_2, 0.0);
    cr.arc(x + width - r, y + height - r, r, 0.0, FRAC_PI_2);
    cr.arc(x + r, y + height - r, r, FRAC_PI_2, PI);
    cr.arc(x + r, y + r, r, PI, PI + FRAC_PI_2);
    cr.close_path();
}

/// Shared colors for the battery fill and power profile dots.
pub fn power_profile_color(profile: &str) -> Option<RGBA> {
    match profile {
        "performance" => Some(RGBA::new(0.36, 0.67, 0.98, 1.0)),
        "power-saver" => Some(RGBA::new(0.32, 0.78, 0.59, 1.0)),
        "ultra-power-saver" => Some(RGBA::new(0.95, 0.68, 0.28, 1.0)),
        "balanced" => Some(RGBA::new(0.48, 0.53, 0.60, 1.0)),
        _ => None,
    }
}

/// Bold selected-profile tick; the themed select glyph renders thin at this size.
pub(super) fn draw_bold_check(
    widget: &gtk4::DrawingArea,
    cr: &cairo::Context,
    width: i32,
    height: i32,
) {
    let ink = widget.color();
    cr.set_source_rgba(
        ink.red().into(),
        ink.green().into(),
        ink.blue().into(),
        0.95,
    );
    cr.set_line_cap(cairo::LineCap::Round);
    cr.set_line_join(cairo::LineJoin::Round);
    cr.set_line_width(2.4);
    let (w, h) = (f64::from(width), f64::from(height));
    cr.move_to(w * 0.16, h * 0.54);
    cr.line_to(w * 0.42, h * 0.80);
    cr.line_to(w * 0.86, h * 0.26);
    let _ = cr.stroke();
}

pub(super) fn draw_power_profile_dot(
    widget: &gtk4::DrawingArea,
    cr: &cairo::Context,
    width: i32,
    height: i32,
    color: Option<RGBA>,
) {
    let ink = widget.color();
    let color = color.unwrap_or(ink);
    let radius = (f64::from(width.min(height)) / 2.0 - 0.5).clamp(0.0, 4.5);
    cr.arc(f64::from(width) / 2.0, f64::from(height) / 2.0, radius, 0.0, 2.0 * PI);
    cr.set_source_rgb(color.red().into(), color.green().into(), color.blue().into());
    let _ = cr.fill_preserve();
    cr.set_source_rgba(ink.red().into(), ink.green().into(), ink.blue().into(), 0.27);
    cr.set_line_width(1.0);
    let _ = cr.stroke();
}

/// Compute fill `RGBA` for a battery severity tone without `RGBA::parse(to_string())`.
pub fn fill_rgba_for_tone(tone: BatteryTone, ink: RGBA) -> RGBA {
    match tone {
        BatteryTone::Low => RGBA::new(240.0 / 255.0, 195.0 / 255.0, 66.0 / 255.0, 1.0),
        BatteryTone::Critical => RGBA::new(239.0 / 255.0, 83.0 / 255.0, 80.0 / 255.0, 1.0),
        BatteryTone::Normal => ink,
    }
}

/// Choose contrasting muted slate vs soft off-white ink RGB over the charge fill bar.
pub fn contrast_ink_rgb(fill: &RGBA) -> (f64, f64, f64) {
    let luminance = 0.2126 * f64::from(fill.red())
        + 0.7152 * f64::from(fill.green())
        + 0.0722 * f64::from(fill.blue());
    if luminance > 0.55 {
        (0.25, 0.31, 0.32)
    } else {
        (0.88, 0.92, 0.91)
    }
}

/// Charge bar pixel width inside the 38px well.
pub fn charge_bar_width(fraction: f64) -> f64 {
    WELL_WIDTH * fraction.clamp(0.0, 1.0)
}

fn set_source_rgba_scaled(cr: &cairo::Context, rgba: &RGBA, alpha_scale: f64) {
    cr.set_source_rgba(
        f64::from(rgba.red()),
        f64::from(rgba.green()),
        f64::from(rgba.blue()),
        f64::from(rgba.alpha()) * alpha_scale,
    );
}

fn number_layout(cr: &cairo::Context, capacity: u8, dot_font: bool) -> (pango::Layout, f64, f64) {
    let layout = pangocairo::functions::create_layout(cr);
    let mut description = if dot_font {
        let mut d = pango::FontDescription::from_string("Doto Black");
        d.set_weight(pango::Weight::Heavy);
        d
    } else {
        let mut d = pango::FontDescription::from_string("Adwaita Sans");
        d.set_weight(pango::Weight::Bold);
        d
    };
    description.set_absolute_size(20.0 * f64::from(pango::SCALE));
    layout.set_font_description(Some(&description));

    let attrs = pango::AttrList::new();
    attrs.insert(pango::AttrFontFeatures::new("tnum=1"));
    layout.set_attributes(Some(&attrs));
    layout.set_text(&capacity.to_string());

    let (ink, _) = layout.pixel_extents();
    let factor = (32.0 / f64::from(ink.width().max(1))).min(14.0 / f64::from(ink.height().max(1)));
    description.set_absolute_size((20.0 * factor * f64::from(pango::SCALE)).round());
    layout.set_font_description(Some(&description));
    let (ink, _) = layout.pixel_extents();

    let x = 22.0 - f64::from(ink.x()) - f64::from(ink.width()) / 2.0;
    let y = 12.0 - f64::from(ink.y()) - f64::from(ink.height()) / 2.0;
    (layout, x, y)
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct Battery {
        pub(super) state: RefCell<RenderState>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for Battery {
        const NAME: &'static str = "KansoShellBattery";
        type Type = super::Battery;
        type ParentType = gtk4::DrawingArea;
    }

    impl ObjectImpl for Battery {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            obj.set_content_width(BATTERY_WIDTH as i32);
            obj.set_content_height(BATTERY_HEIGHT as i32);
            obj.set_valign(gtk4::Align::Center);
            obj.set_draw_func(|area, cr, width, height| {
                if let Some(bat) = area.downcast_ref::<super::Battery>() {
                    bat.draw_cairo(cr, width, height);
                }
            });
        }
    }

    impl WidgetImpl for Battery {}
    impl DrawingAreaImpl for Battery {}
}

glib::wrapper! {
    /// Rounded, continuously filled battery widget with optional dual-pass inlaid percentage.
    pub struct Battery(ObjectSubclass<imp::Battery>)
        @extends gtk4::DrawingArea, gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl Battery {
    pub fn new(inside: bool) -> Self {
        let obj: Self = glib::Object::new();
        obj.imp().state.borrow_mut().inside = inside;
        obj
    }

    pub fn set_inside(&self, inside: bool) {
        let changed = {
            let mut state = self.imp().state.borrow_mut();
            let changed = state.inside != inside;
            state.inside = inside;
            changed
        };
        if changed {
            self.queue_draw();
        }
    }

    /// Update capacity/charging/tone directly from sysfs `BatteryInfo` items.
    pub fn update(&self, items: &[BatteryInfo], profile: &str) {
        let next = battery_state(items);
        let profile_fill = power_profile_color(profile);
        let changed = {
            let mut state = self.imp().state.borrow_mut();
            let changed = state.battery != next || state.profile_fill != profile_fill;
            state.battery = next;
            state.profile_fill = profile_fill;
            changed
        };
        if changed {
            self.queue_draw();
        }
    }

    /// Toggle Dot matrix inside-battery typography to match Dot bar telemetry.
    pub fn set_dot_font(&self, enabled: bool) {
        let changed = {
            let mut state = self.imp().state.borrow_mut();
            let changed = state.dot_font != enabled;
            state.dot_font = enabled;
            changed
        };
        if changed {
            self.queue_draw();
        }
    }

    /// Explicitly update rendered battery state and optional custom ink/inlay mode.
    pub fn set_state(
        &self,
        capacity: u8,
        charging: bool,
        tone: BatteryTone,
        ink: Option<RGBA>,
        inside: Option<bool>,
    ) {
        let clamped = capacity.min(100);
        let next_battery = BatteryState {
            capacity: clamped,
            fraction: f64::from(clamped) / 100.0,
            charging,
            tone,
        };
        let changed = {
            let mut state = self.imp().state.borrow_mut();
            let next_inside = inside.unwrap_or(state.inside);
            let changed =
                state.battery != next_battery || state.ink_override != ink || state.inside != next_inside;
            state.battery = next_battery;
            state.ink_override = ink;
            state.inside = next_inside;
            changed
        };
        if changed {
            self.queue_draw();
        }
    }

    fn draw_cairo(&self, cr: &cairo::Context, width: i32, height: i32) {
        let state = self.imp().state.borrow().clone();
        let ink = state.ink_override.unwrap_or_else(|| self.color());
        draw_battery_cairo(cr, width, height, &state, ink);
    }
}

fn draw_battery_cairo(
    cr: &cairo::Context,
    width: i32,
    height: i32,
    state: &RenderState,
    ink: RGBA,
) {
    let fill = fill_rgba_for_tone(state.battery.tone, state.profile_fill.unwrap_or(ink));
    // A nearly empty battery still needs a visible warning when the fill is only a few pixels.
    let warning = state.battery.tone != BatteryTone::Normal;
    let housing = if warning { fill } else { ink };
    let outline_alpha = if warning { 0.84 } else if state.battery.charging { 0.52 } else { 0.28 };

    cr.translate(
        (f64::from(width) - BATTERY_WIDTH) / 2.0,
        (f64::from(height) - BATTERY_HEIGHT) / 2.0,
    );

    // Outer housing outline
    rounded_rect(cr, 1.0, 1.0, 42.0, 22.0, 7.0);
    set_source_rgba_scaled(cr, &housing, outline_alpha);
    cr.set_line_width(1.5);
    let _ = cr.stroke();

    // Terminal nub
    rounded_rect(cr, 45.0, 8.0, 3.0, 8.0, 1.5);
    set_source_rgba_scaled(cr, &housing, if warning { 0.72 } else { 0.32 });
    let _ = cr.fill();

    // Inner well track
    rounded_rect(cr, 3.0, 3.0, WELL_WIDTH, 18.0, 5.0);
    set_source_rgba_scaled(cr, &ink, 0.10);
    let _ = cr.fill();

    // Clipped charge bar
    let charge_width = charge_bar_width(state.battery.fraction);
    let _ = cr.save();
    rounded_rect(cr, 3.0, 3.0, WELL_WIDTH, 18.0, 5.0);
    cr.clip();
    set_source_rgba_scaled(cr, &fill, 1.0);
    cr.rectangle(3.0, 3.0, charge_width, 18.0);
    let _ = cr.fill();
    let _ = cr.restore();

    if state.inside {
        let (layout, x, y) = number_layout(cr, state.battery.capacity, state.dot_font);
        set_source_rgba_scaled(cr, &ink, 1.0);
        cr.move_to(x, y);
        pangocairo::functions::show_layout(cr, &layout);

        // Second clipped pass over the charge bar using contrasting slate/off-white ink.
        let _ = cr.save();
        rounded_rect(cr, 3.0, 3.0, WELL_WIDTH, 18.0, 5.0);
        cr.clip();
        cr.rectangle(3.0, 3.0, charge_width, 18.0);
        cr.clip();
        let (r, g, b) = contrast_ink_rgb(&fill);
        cr.set_source_rgb(r, g, b);
        cr.move_to(x, y);
        pangocairo::functions::show_layout(cr, &layout);
        let _ = cr.restore();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fill_colors_and_charge_width_match_spec() {
        let ink = RGBA::new(0.8, 0.85, 0.9, 1.0);
        assert_eq!(fill_rgba_for_tone(BatteryTone::Normal, ink), ink);
        let low = fill_rgba_for_tone(BatteryTone::Low, ink);
        assert!((f64::from(low.red()) - 240.0 / 255.0).abs() < 1e-6);
        let crit = fill_rgba_for_tone(BatteryTone::Critical, ink);
        assert!((f64::from(crit.red()) - 239.0 / 255.0).abs() < 1e-6);

        assert_eq!(charge_bar_width(-0.5), 0.0);
        assert_eq!(charge_bar_width(0.5), 19.0);
        assert_eq!(charge_bar_width(1.5), 38.0);
    }

    #[test]
    fn contrast_ink_flips_at_luminance_threshold() {
        let bright = RGBA::new(0.95, 0.95, 0.95, 1.0);
        let dark = RGBA::new(0.10, 0.12, 0.16, 1.0);
        assert_eq!(contrast_ink_rgb(&bright), (0.25, 0.31, 0.32));
        assert_eq!(contrast_ink_rgb(&dark), (0.88, 0.92, 0.91));
    }

    #[test]
    fn full_range_of_numbers_fits_centered_inside_the_fill() {
        let surface =
            cairo::ImageSurface::create(cairo::Format::ARgb32, 50, 24).expect("image surface");
        let cr = cairo::Context::new(&surface).expect("cairo context");
        for capacity in 0..=100u8 {
            let (layout, x, y) = number_layout(&cr, capacity, false);
            let (ink, _) = layout.pixel_extents();
            assert!(ink.height() > 10, "capacity={capacity} height={}", ink.height());
            assert!(x + f64::from(ink.x()) >= 5.0);
            assert!(x + f64::from(ink.x() + ink.width()) <= 39.0);
            assert!(y + f64::from(ink.y()) >= 4.0);
            assert!(y + f64::from(ink.y() + ink.height()) <= 20.0);
            assert_eq!(layout.text().as_str(), capacity.to_string());
            let family = layout
                .font_description()
                .and_then(|d| d.family())
                .map(|f| f.to_string())
                .unwrap_or_default();
            assert!(!family.contains("Mono"));
        }
        // Verify Dot mode uses heavy Doto description and still fits cleanly inside the well.
        let (dot_layout, dx, dy) = number_layout(&cr, 49, true);
        let (dink, _) = dot_layout.pixel_extents();
        assert!(dx + f64::from(dink.x()) >= 4.5);
        assert!(dx + f64::from(dink.x() + dink.width()) <= 39.5);
        assert!(dy + f64::from(dink.y()) >= 3.5);
        assert!(dy + f64::from(dink.y() + dink.height()) <= 20.5);
    }

    #[test]
    fn charging_does_not_add_an_external_bolt_or_change_the_terminal() {
        let ink = RGBA::parse("#176b63").expect("valid RGBA");
        let draw_terminal = |charging: bool| -> Vec<u8> {
            let mut surface =
                cairo::ImageSurface::create(cairo::Format::ARgb32, 50, 24).expect("surface");
            {
                let cr = cairo::Context::new(&surface).expect("context");
                let state = RenderState {
                    battery: BatteryState {
                        capacity: 37,
                        fraction: 0.37,
                        charging,
                        tone: BatteryTone::Normal,
                    },
                    ink_override: Some(ink),
                    profile_fill: None,
                    inside: true,
                    dot_font: false,
                };
                draw_battery_cairo(&cr, 50, 24, &state, ink);
            }
            surface.flush();
            let stride = surface.stride() as usize;
            let data = surface.data().expect("surface pixel data");
            let mut slice = Vec::with_capacity(24 * 6 * 4);
            for row in 0..24 {
                let start = row * stride + 44 * 4;
                slice.extend_from_slice(&data[start..start + 6 * 4]);
            }
            slice
        };

        assert_eq!(draw_terminal(false), draw_terminal(true));
    }
}
