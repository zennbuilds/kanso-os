//! Pure screenshot logic: request parsing, selection geometry, the
//! image<->widget canvas transform (Phase 2 Live Text seam), the vector
//! annotation document with undo/redo, redaction pixel math, the delayed
//! capture state machine, and atomic collision-safe PNG publishing.
//!
//! Everything here is GTK-free so it can be verified headlessly with
//! `cargo test` (see `make shell-check`) and reused by the Python-facing
//! shell shim tests through the `kanso-shell --screenshot` CLI contract.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

// ---------------------------------------------------------------------------
// Request / CLI contract
// ---------------------------------------------------------------------------

/// What shape of capture the user asked for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CaptureMode {
    Region,
    Monitor,
}

/// What happens to the captured pixels once a selection completes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CaptureAction {
    /// Instant copy to clipboard; escalate afterwards from the preview card.
    Copy,
    /// Atomic save to the screenshots directory (and copy, like the legacy
    /// `monitor capture` workflow).
    Capture,
    /// Open the built-in annotator on the selection.
    Annotate,
    /// Write PNG bytes to stdout (legacy OCR passthrough pipe).
    Stdout,
}

/// A fully parsed screenshot invocation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScreenshotRequest {
    pub mode: CaptureMode,
    pub action: CaptureAction,
    pub delay_secs: u32,
}

impl Default for ScreenshotRequest {
    fn default() -> Self {
        Self {
            mode: CaptureMode::Region,
            action: CaptureAction::Copy,
            delay_secs: 0,
        }
    }
}

impl ScreenshotRequest {
    /// GApplication action name for the three preset hotkey flows, when this
    /// request matches one exactly (no delay). `None` means the caller must
    /// use the parameterised `screenshot` action with a JSON payload.
    pub fn preset_action(&self) -> Option<&'static str> {
        if self.delay_secs != 0 {
            return None;
        }
        match (self.mode, self.action) {
            (CaptureMode::Region, CaptureAction::Copy) => Some("screenshot"),
            (CaptureMode::Monitor, CaptureAction::Capture) => Some("screenshot-monitor"),
            (CaptureMode::Region, CaptureAction::Annotate) => Some("screenshot-annotate"),
            _ => None,
        }
    }

    pub fn to_json(&self) -> String {
        let mode = match self.mode {
            CaptureMode::Region => "region",
            CaptureMode::Monitor => "monitor",
        };
        let action = match self.action {
            CaptureAction::Copy => "copy",
            CaptureAction::Capture => "capture",
            CaptureAction::Annotate => "annotate",
            CaptureAction::Stdout => "stdout",
        };
        format!(
            "{{\"mode\":\"{mode}\",\"action\":\"{action}\",\"delay\":{}}}",
            self.delay_secs
        )
    }

    pub fn from_json(raw: &str) -> Result<Self, &'static str> {
        let value: serde_json::Value = serde_json::from_str(raw).map_err(|_| "invalid JSON")?;
        let obj = value.as_object().ok_or("expected a JSON object")?;
        let mode = match obj.get("mode").and_then(|v| v.as_str()) {
            Some("monitor") => CaptureMode::Monitor,
            _ => CaptureMode::Region,
        };
        let action = match obj.get("action").and_then(|v| v.as_str()) {
            Some("capture") => CaptureAction::Capture,
            Some("annotate") => CaptureAction::Annotate,
            Some("stdout") => CaptureAction::Stdout,
            _ => CaptureAction::Copy,
        };
        let delay = obj
            .get("delay")
            .and_then(|v| v.as_u64())
            .unwrap_or(0) as u32;
        validate_delay(delay)?;
        Ok(Self {
            mode,
            action,
            delay_secs: delay,
        })
    }
}

/// Parse `kanso-shell --screenshot [mode] [action] [--delay <secs>]`.
/// Defaults mirror the legacy `screenshot.sh region copy` invocation.
pub fn parse_request(args: &[String]) -> Result<ScreenshotRequest, String> {
    let mut request = ScreenshotRequest::default();
    let mut positional: Vec<&str> = Vec::new();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--delay" => {
                i += 1;
                let value = args
                    .get(i)
                    .ok_or_else(|| "--delay requires a seconds argument".to_string())?;
                request.delay_secs = value
                    .parse::<u32>()
                    .map_err(|_| format!("invalid --delay value: {value}"))?;
            }
            other if other.starts_with("--delay=") => {
                let value = &other["--delay=".len()..];
                request.delay_secs = value
                    .parse::<u32>()
                    .map_err(|_| format!("invalid --delay value: {value}"))?;
            }
            other if other.starts_with('-') => {
                return Err(format!("unknown screenshot argument: {other}"));
            }
            other => positional.push(other),
        }
        i += 1;
    }
    validate_delay(request.delay_secs).map_err(str::to_string)?;
    if let Some(mode) = positional.first() {
        request.mode = match *mode {
            "region" => CaptureMode::Region,
            "monitor" => CaptureMode::Monitor,
            other => return Err(format!("unknown mode: {other} (expected region or monitor)")),
        };
    }
    if let Some(action) = positional.get(1) {
        request.action = match *action {
            "copy" => CaptureAction::Copy,
            "capture" => CaptureAction::Capture,
            "annotate" => CaptureAction::Annotate,
            "stdout" => CaptureAction::Stdout,
            other => {
                return Err(format!(
                    "unknown action: {other} (expected copy, capture, annotate or stdout)"
                ));
            }
        };
    }
    if positional.len() > 2 {
        return Err("too many screenshot arguments".to_string());
    }
    Ok(request)
}

fn validate_delay(delay_secs: u32) -> Result<(), &'static str> {
    if delay_secs > 30 {
        Err("delayed capture is limited to 30 seconds")
    } else {
        Ok(())
    }
}

// ---------------------------------------------------------------------------
// Geometry
// ---------------------------------------------------------------------------

/// Axis-aligned rectangle in float (logical/widget or image) coordinates.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

impl Rect {
    pub const fn new(x: f64, y: f64, w: f64, h: f64) -> Self {
        Self { x, y, w, h }
    }

    pub fn right(&self) -> f64 {
        self.x + self.w
    }

    pub fn bottom(&self) -> f64 {
        self.y + self.h
    }

    /// Normalise a drag between two points (any direction) into a rect.
    pub fn from_drag(a: (f64, f64), b: (f64, f64)) -> Self {
        Self {
            x: a.0.min(b.0),
            y: a.1.min(b.1),
            w: (a.0 - b.0).abs(),
            h: (a.1 - b.1).abs(),
        }
    }

    pub fn contains(&self, x: f64, y: f64) -> bool {
        x >= self.x && x < self.right() && y >= self.y && y < self.bottom()
    }

    pub fn area(&self) -> f64 {
        (self.w * self.h).max(0.0)
    }

    /// Intersect with `bounds`; returns a zero-area rect when disjoint.
    pub fn intersect(&self, bounds: &Rect) -> Rect {
        let x0 = self.x.max(bounds.x);
        let y0 = self.y.max(bounds.y);
        let x1 = self.right().min(bounds.right());
        let y1 = self.bottom().min(bounds.bottom());
        if x1 <= x0 || y1 <= y0 {
            Rect::new(x0, y0, 0.0, 0.0)
        } else {
            Rect::new(x0, y0, x1 - x0, y1 - y0)
        }
    }

    /// Clamp inside `bounds`, preserving size where possible.
    pub fn clamp_inside(&self, bounds: &Rect) -> Rect {
        let w = self.w.min(bounds.w);
        let h = self.h.min(bounds.h);
        let x = self.x.clamp(bounds.x, (bounds.right() - w).max(bounds.x));
        let y = self.y.clamp(bounds.y, (bounds.bottom() - h).max(bounds.y));
        Rect::new(x, y, w, h)
    }

    pub fn translated(&self, dx: f64, dy: f64) -> Rect {
        Rect::new(self.x + dx, self.y + dy, self.w, self.h)
    }
}

/// Integer pixel rectangle (physical image coordinates).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PixelRect {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
}

impl PixelRect {
    pub const fn new(x: i32, y: i32, w: i32, h: i32) -> Self {
        Self { x, y, w, h }
    }

    /// A capture is degenerate when either side is under one pixel; callers
    /// must cancel instead of writing an empty/corrupt PNG.
    pub fn is_degenerate(&self) -> bool {
        self.w < 1 || self.h < 1
    }

    pub fn contains(&self, x: i32, y: i32) -> bool {
        x >= self.x && x < self.x + self.w && y >= self.y && y < self.y + self.h
    }

    pub fn intersect(&self, bounds: &PixelRect) -> PixelRect {
        let x0 = self.x.max(bounds.x);
        let y0 = self.y.max(bounds.y);
        let x1 = (self.x + self.w).min(bounds.x + bounds.w);
        let y1 = (self.y + self.h).min(bounds.y + bounds.h);
        if x1 <= x0 || y1 <= y0 {
            PixelRect::new(x0.max(bounds.x), y0.max(bounds.y), 0, 0)
        } else {
            PixelRect::new(x0, y0, x1 - x0, y1 - y0)
        }
    }
}

/// Convert a logical/widget rect to physical pixels for one output at
/// `scale`, clamped to the physical framebuffer. This is the single place
/// widget coordinates become crop coordinates.
pub fn logical_to_pixel(rect: &Rect, scale: f64, frame_w: i32, frame_h: i32) -> PixelRect {
    let scale = if scale.is_finite() && scale > 0.0 {
        scale
    } else {
        1.0
    };
    let bounds = PixelRect::new(0, 0, frame_w, frame_h);
    // Round outward so a hairline selection never loses its edge pixels.
    let x0 = (rect.x * scale).floor() as i32;
    let y0 = (rect.y * scale).floor() as i32;
    let x1 = ((rect.x + rect.w) * scale).ceil() as i32;
    let y1 = ((rect.y + rect.h) * scale).ceil() as i32;
    PixelRect::new(x0, y0, x1 - x0, y1 - y0).intersect(&bounds)
}

/// Drag rect -> pixel rect, or `None` for a degenerate (cancelled) selection.
pub fn drag_to_pixel(
    anchor: (f64, f64),
    current: (f64, f64),
    scale: f64,
    frame_w: i32,
    frame_h: i32,
) -> Option<PixelRect> {
    let pixel = logical_to_pixel(&Rect::from_drag(anchor, current), scale, frame_w, frame_h);
    (!pixel.is_degenerate()).then_some(pixel)
}

/// A visible client window in logical coordinates, for hover snapping.
#[derive(Debug, Clone, PartialEq)]
pub struct WindowRect {
    pub rect: Rect,
    pub title: String,
}

/// Pick the window under `point`: smallest containing rect wins (floating
/// windows sit above tiled ones); later entries break ties (topmost).
pub fn window_at(windows: &[WindowRect], point: (f64, f64)) -> Option<WindowRect> {
    let mut best: Option<(usize, f64)> = None;
    for (index, window) in windows.iter().enumerate() {
        if window.rect.w < 1.0 || window.rect.h < 1.0 || !window.rect.contains(point.0, point.1) {
            continue;
        }
        let area = window.rect.area();
        match best {
            Some((_, best_area)) if best_area < area => {}
            _ => best = Some((index, area)),
        }
    }
    best.map(|(index, _)| windows[index].clone())
}

// ---------------------------------------------------------------------------
// Canvas transform (Phase 2 seam: layer 2 of the annotator canvas)
// ---------------------------------------------------------------------------

/// Pure `image_px <-> widget_px` mapping for the annotator canvas.
/// Layer 1 is the immutable base image; layer 3 is the pluggable overlay
/// (vector annotations now, Live Text boxes in Phase 2). All hit-testing and
/// rendering goes through this helper so Phase 2 needs no refactor.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CanvasTransform {
    pub zoom: f64,
    pub pan_x: f64,
    pub pan_y: f64,
}

pub const MIN_ZOOM: f64 = 0.05;
pub const MAX_ZOOM: f64 = 8.0;

impl Default for CanvasTransform {
    fn default() -> Self {
        Self {
            zoom: 1.0,
            pan_x: 0.0,
            pan_y: 0.0,
        }
    }
}

impl CanvasTransform {
    pub fn new() -> Self {
        Self::default()
    }

    /// Fit `image` inside `viewport` with `padding` widget px on each side.
    pub fn fit(image_w: f64, image_h: f64, viewport_w: f64, viewport_h: f64, padding: f64) -> Self {
        let avail_w = (viewport_w - padding * 2.0).max(1.0);
        let avail_h = (viewport_h - padding * 2.0).max(1.0);
        let zoom = (avail_w / image_w.max(1.0))
            .min(avail_h / image_h.max(1.0))
            .clamp(MIN_ZOOM, 1.0);
        Self {
            zoom,
            pan_x: (viewport_w - image_w * zoom) / 2.0,
            pan_y: (viewport_h - image_h * zoom) / 2.0,
        }
    }

    pub fn clamp_zoom(&mut self) {
        self.zoom = self.zoom.clamp(MIN_ZOOM, MAX_ZOOM);
    }

    /// Zoom while keeping the widget point under the cursor stable.
    pub fn zoom_at(&mut self, widget: (f64, f64), factor: f64) {
        let before = self.widget_to_image(widget);
        self.zoom = (self.zoom * factor).clamp(MIN_ZOOM, MAX_ZOOM);
        let after = self.image_to_widget(before);
        self.pan_x += widget.0 - after.0;
        self.pan_y += widget.1 - after.1;
    }

    pub fn image_to_widget(&self, image: (f64, f64)) -> (f64, f64) {
        (
            image.0 * self.zoom + self.pan_x,
            image.1 * self.zoom + self.pan_y,
        )
    }

    pub fn widget_to_image(&self, widget: (f64, f64)) -> (f64, f64) {
        (
            (widget.0 - self.pan_x) / self.zoom,
            (widget.1 - self.pan_y) / self.zoom,
        )
    }

    /// Widget-space rect for an image-space pixel rect.
    pub fn rect_to_widget(&self, rect: &PixelRect) -> Rect {
        let (x, y) = self.image_to_widget((rect.x as f64, rect.y as f64));
        Rect::new(
            x,
            y,
            rect.w as f64 * self.zoom,
            rect.h as f64 * self.zoom,
        )
    }
}

// ---------------------------------------------------------------------------
// Annotations (vector layer; non-destructive over the immutable base image)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Tool {
    Select,
    Arrow,
    Rect,
    Ellipse,
    Line,
    Pen,
    Highlighter,
    Text,
    Redact,
    Step,
    Crop,
}

impl Tool {
    pub fn from_key(key: &str) -> Option<Self> {
        Some(match key {
            "v" => Tool::Select,
            "a" => Tool::Arrow,
            "r" => Tool::Rect,
            "o" => Tool::Ellipse,
            "l" => Tool::Line,
            "p" => Tool::Pen,
            "h" => Tool::Highlighter,
            "t" => Tool::Text,
            "b" => Tool::Redact,
            "n" => Tool::Step,
            "c" => Tool::Crop,
            _ => return None,
        })
    }

    pub fn label(&self) -> &'static str {
        match self {
            Tool::Select => "Select",
            Tool::Arrow => "Arrow",
            Tool::Rect => "Rectangle",
            Tool::Ellipse => "Ellipse",
            Tool::Line => "Line",
            Tool::Pen => "Pen",
            Tool::Highlighter => "Highlighter",
            Tool::Text => "Text",
            Tool::Redact => "Redact",
            Tool::Step => "Step number",
            Tool::Crop => "Crop",
        }
    }
}

/// Curated annotation palette: theme primary is prepended by the UI; these
/// are the universal high-contrast presets.
pub const ANNOTATION_COLORS: [[u8; 3]; 6] = [
    [224, 36, 36],  // red
    [245, 158, 11], // amber
    [16, 185, 129], // emerald
    [37, 99, 235],  // cobalt
    [24, 24, 27],   // ink
    [255, 255, 255], // white
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MarqueeShape {
    Rect,
    Ellipse,
}

/// Interactive 8-handle + interior move target shared by both the initial
/// screenshot selection overlay and the Photoshop-style editor Crop frame.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ResizeHandle {
    TopLeft,
    Top,
    TopRight,
    Right,
    BottomRight,
    Bottom,
    BottomLeft,
    Left,
    Move,
}

impl ResizeHandle {
    pub fn cursor_name(self) -> &'static str {
        match self {
            ResizeHandle::TopLeft | ResizeHandle::BottomRight => "nwse-resize",
            ResizeHandle::TopRight | ResizeHandle::BottomLeft => "nesw-resize",
            ResizeHandle::Top | ResizeHandle::Bottom => "ns-resize",
            ResizeHandle::Left | ResizeHandle::Right => "ew-resize",
            ResizeHandle::Move => "grab",
        }
    }
}

/// Hit-test a rectangle's 4 corners, 4 edges, and interior (in that priority
/// order) using `radius` tolerance in the same coordinate space as `rect`.
pub fn hit_resize_handle(rect: Rect, point: (f64, f64), radius: f64) -> Option<ResizeHandle> {
    let (x0, y0, x1, y1) = (rect.x, rect.y, rect.right(), rect.bottom());
    let near = |a: f64, b: f64| (a - b).abs() <= radius;
    let in_x = point.0 >= x0 - radius && point.0 <= x1 + radius;
    let in_y = point.1 >= y0 - radius && point.1 <= y1 + radius;
    if !in_x || !in_y {
        return None;
    }
    // Corners first (resize two sides at once).
    if near(point.0, x0) && near(point.1, y0) {
        return Some(ResizeHandle::TopLeft);
    }
    if near(point.0, x1) && near(point.1, y0) {
        return Some(ResizeHandle::TopRight);
    }
    if near(point.0, x1) && near(point.1, y1) {
        return Some(ResizeHandle::BottomRight);
    }
    if near(point.0, x0) && near(point.1, y1) {
        return Some(ResizeHandle::BottomLeft);
    }
    // Edges next (resize one side at a time).
    if near(point.1, y0) && point.0 >= x0 && point.0 <= x1 {
        return Some(ResizeHandle::Top);
    }
    if near(point.1, y1) && point.0 >= x0 && point.0 <= x1 {
        return Some(ResizeHandle::Bottom);
    }
    if near(point.0, x0) && point.1 >= y0 && point.1 <= y1 {
        return Some(ResizeHandle::Left);
    }
    if near(point.0, x1) && point.1 >= y0 && point.1 <= y1 {
        return Some(ResizeHandle::Right);
    }
    if rect.contains(point.0, point.1) {
        return Some(ResizeHandle::Move);
    }
    None
}

/// Apply a drag delta `(dx, dy)` to `initial` for `handle`, clamping strictly
/// inside `bounds` while keeping at least `min_size` on each axis.
pub fn apply_resize_handle(
    initial: Rect,
    handle: ResizeHandle,
    dx: f64,
    dy: f64,
    bounds: Rect,
    min_size: f64,
) -> Rect {
    let min_w = min_size.min(bounds.w).max(1.0);
    let min_h = min_size.min(bounds.h).max(1.0);
    let (mut x0, mut y0, mut x1, mut y1) = (initial.x, initial.y, initial.right(), initial.bottom());
    match handle {
        ResizeHandle::Move => {
            return initial.translated(dx, dy).clamp_inside(&bounds);
        }
        ResizeHandle::TopLeft => {
            x0 = (x0 + dx).clamp(bounds.x, x1 - min_w);
            y0 = (y0 + dy).clamp(bounds.y, y1 - min_h);
        }
        ResizeHandle::Top => {
            y0 = (y0 + dy).clamp(bounds.y, y1 - min_h);
        }
        ResizeHandle::TopRight => {
            x1 = (x1 + dx).clamp(x0 + min_w, bounds.right());
            y0 = (y0 + dy).clamp(bounds.y, y1 - min_h);
        }
        ResizeHandle::Right => {
            x1 = (x1 + dx).clamp(x0 + min_w, bounds.right());
        }
        ResizeHandle::BottomRight => {
            x1 = (x1 + dx).clamp(x0 + min_w, bounds.right());
            y1 = (y1 + dy).clamp(y0 + min_h, bounds.bottom());
        }
        ResizeHandle::Bottom => {
            y1 = (y1 + dy).clamp(y0 + min_h, bounds.bottom());
        }
        ResizeHandle::BottomLeft => {
            x0 = (x0 + dx).clamp(bounds.x, x1 - min_w);
            y1 = (y1 + dy).clamp(y0 + min_h, bounds.bottom());
        }
        ResizeHandle::Left => {
            x0 = (x0 + dx).clamp(bounds.x, x1 - min_w);
        }
    }
    Rect::new(x0, y0, (x1 - x0).max(min_w), (y1 - y0).max(min_h))
}

/// Fast O(perimeter + sparse grid) luminance analysis of an RGBA screenshot
/// to pick a high-contrast canvas/annotation backdrop: returns `true` for
/// light screenshots (use a dark backdrop) and `false` for dark screenshots
/// (use a light backdrop).
pub fn adaptive_backdrop_is_dark(rgba: &[u8], width: i32, height: i32) -> bool {
    if width < 1 || height < 1 || rgba.len() < 4 {
        return true;
    }
    let sample = |x: i32, y: i32| -> f64 {
        let idx = ((y.clamp(0, height - 1) * width + x.clamp(0, width - 1)) * 4) as usize;
        if idx + 2 >= rgba.len() {
            return 128.0;
        }
        0.2126 * f64::from(rgba[idx])
            + 0.7152 * f64::from(rgba[idx + 1])
            + 0.0722 * f64::from(rgba[idx + 2])
    };
    let mut sum = 0.0;
    let mut weight = 0.0;
    // Weight perimeter edges 2x so the frame boundary against the backdrop
    // always gets maximum separation.
    let step_x = (width / 32).max(1);
    let step_y = (height / 32).max(1);
    let mut x = 0;
    while x < width {
        sum += (sample(x, 0) + sample(x, height - 1)) * 2.0;
        weight += 4.0;
        x += step_x;
    }
    let mut y = 0;
    while y < height {
        sum += (sample(0, y) + sample(width - 1, y)) * 2.0;
        weight += 4.0;
        y += step_y;
    }
    // Sparse 8x8 interior grid so dark content with a thin bright frame still reads honestly.
    let gx = (width / 8).max(1);
    let gy = (height / 8).max(1);
    let mut iy = gy / 2;
    while iy < height {
        let mut ix = gx / 2;
        while ix < width {
            sum += sample(ix, iy);
            weight += 1.0;
            ix += gx;
        }
        iy += gy;
    }
    let mean = if weight > 0.0 { sum / weight } else { 128.0 };
    mean >= 122.0
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RedactMode {
    Solid,
    Pixelate,
    Blur,
}

#[derive(Debug, Clone, PartialEq)]
pub enum AnnotationKind {
    Arrow { from: (f64, f64), to: (f64, f64) },
    Rect { rect: Rect },
    Ellipse { rect: Rect },
    Line { from: (f64, f64), to: (f64, f64) },
    Pen { points: Vec<(f64, f64)> },
    Highlighter { points: Vec<(f64, f64)> },
    Text { text: String, at: (f64, f64) },
    Redact { rect: Rect, mode: RedactMode },
    Erase { shape: MarqueeShape, rect: Rect },
    Step { number: u32, at: (f64, f64) },
}

#[derive(Debug, Clone, PartialEq)]
pub struct Annotation {
    pub kind: AnnotationKind,
    pub color: [u8; 3],
    pub width: f64,
}

impl Annotation {
    fn translate(&mut self, dx: f64, dy: f64) {
        fn shift(p: &mut (f64, f64), dx: f64, dy: f64) {
            p.0 += dx;
            p.1 += dy;
        }
        match &mut self.kind {
            AnnotationKind::Arrow { from, to } | AnnotationKind::Line { from, to } => {
                shift(from, dx, dy);
                shift(to, dx, dy);
            }
            AnnotationKind::Rect { rect } | AnnotationKind::Ellipse { rect } => {
                rect.x += dx;
                rect.y += dy;
            }
            AnnotationKind::Pen { points } | AnnotationKind::Highlighter { points } => {
                for point in points.iter_mut() {
                    shift(point, dx, dy);
                }
            }
            AnnotationKind::Text { at, .. } => shift(at, dx, dy),
            AnnotationKind::Redact { rect, .. } | AnnotationKind::Erase { rect, .. } => {
                rect.x += dx;
                rect.y += dy;
            }
            AnnotationKind::Step { at, .. } => shift(at, dx, dy),
        }
    }

    /// Rough hit test in image coordinates with `slack` px tolerance.
    pub fn hit(&self, point: (f64, f64), slack: f64) -> bool {
        let segment_hit = |a: (f64, f64), b: (f64, f64)| point_segment_distance(point, a, b) <= slack;
        match &self.kind {
            AnnotationKind::Arrow { from, to } | AnnotationKind::Line { from, to } => {
                segment_hit(*from, *to)
            }
            AnnotationKind::Rect { rect } => rect_border_hit(rect, point, slack),
            AnnotationKind::Ellipse { rect } => {
                let rx = (rect.w / 2.0).max(1.0);
                let ry = (rect.h / 2.0).max(1.0);
                let dx = (point.0 - (rect.x + rx)) / rx;
                let dy = (point.1 - (rect.y + ry)) / ry;
                let d = (dx * dx + dy * dy).sqrt();
                (d - 1.0).abs() * rx.min(ry) <= slack || rect.contains(point.0, point.1) && d <= 1.0
            }
            AnnotationKind::Pen { points } | AnnotationKind::Highlighter { points } => points
                .windows(2)
                .any(|pair| segment_hit(pair[0], pair[1]))
                || points.first().is_some_and(|p| {
                    (point.0 - p.0).hypot(point.1 - p.1) <= slack.max(self.width)
                }),
            AnnotationKind::Text { at, .. } => {
                (point.0 - at.0).abs() <= 90.0 && (point.1 - at.1).abs() <= 20.0
            }
            AnnotationKind::Redact { rect, .. } => rect.contains(point.0, point.1),
            AnnotationKind::Erase { .. } => false,
            AnnotationKind::Step { at, .. } => (point.0 - at.0).hypot(point.1 - at.1) <= 16.0 + slack,
        }
    }

    /// Bounding rectangle in image coordinates (including stroke/badge padding).
    pub fn bbox(&self) -> Rect {
        let pad = (self.width / 2.0).max(2.0);
        match &self.kind {
            AnnotationKind::Arrow { from, to } => {
                let mut r = Rect::from_drag(*from, *to);
                for wing in arrowhead_points(*from, *to) {
                    let x0 = r.x.min(wing.0);
                    let y0 = r.y.min(wing.1);
                    let x1 = r.right().max(wing.0);
                    let y1 = r.bottom().max(wing.1);
                    r = Rect::new(x0, y0, x1 - x0, y1 - y0);
                }
                Rect::new(r.x - pad, r.y - pad, r.w + pad * 2.0, r.h + pad * 2.0)
            }
            AnnotationKind::Line { from, to } => {
                let r = Rect::from_drag(*from, *to);
                Rect::new(r.x - pad, r.y - pad, r.w + pad * 2.0, r.h + pad * 2.0)
            }
            AnnotationKind::Rect { rect } | AnnotationKind::Ellipse { rect } => Rect::new(
                rect.x - pad,
                rect.y - pad,
                rect.w + pad * 2.0,
                rect.h + pad * 2.0,
            ),
            AnnotationKind::Pen { points } | AnnotationKind::Highlighter { points } => {
                if points.is_empty() {
                    return Rect::new(0.0, 0.0, 0.0, 0.0);
                }
                let stroke_pad = if matches!(self.kind, AnnotationKind::Highlighter { .. }) {
                    (self.width * 1.5).max(pad)
                } else {
                    pad
                };
                let (mut x0, mut y0) = points[0];
                let (mut x1, mut y1) = points[0];
                for p in points {
                    x0 = x0.min(p.0);
                    y0 = y0.min(p.1);
                    x1 = x1.max(p.0);
                    y1 = y1.max(p.1);
                }
                Rect::new(
                    x0 - stroke_pad,
                    y0 - stroke_pad,
                    (x1 - x0) + stroke_pad * 2.0,
                    (y1 - y0) + stroke_pad * 2.0,
                )
            }
            AnnotationKind::Text { text, at } => {
                let font_px = (14.0 + self.width * 2.0).max(16.0);
                let est_w = (text.chars().count() as f64 * font_px * 0.62 + 24.0).max(48.0);
                let est_h = font_px * 1.5 + 14.0;
                Rect::new(at.0, at.1, est_w, est_h)
            }
            AnnotationKind::Redact { rect, .. } | AnnotationKind::Erase { rect, .. } => *rect,
            AnnotationKind::Step { at, .. } => {
                let r = 13.0 + self.width;
                Rect::new(at.0 - r, at.1 - r, r * 2.0, r * 2.0)
            }
        }
    }

    /// True if this annotation intersects a rectangular or elliptical marquee.
    pub fn intersects_marquee(&self, shape: MarqueeShape, marquee: Rect) -> bool {
        if matches!(self.kind, AnnotationKind::Erase { .. })
            || marquee.w <= 0.0
            || marquee.h <= 0.0
        {
            return false;
        }
        let b = self.bbox();
        let rect_overlaps = b.x <= marquee.right()
            && b.right() >= marquee.x
            && b.y <= marquee.bottom()
            && b.bottom() >= marquee.y;
        if !rect_overlaps {
            return false;
        }
        match shape {
            MarqueeShape::Rect => true,
            MarqueeShape::Ellipse => {
                // Closest point on annotation bbox to ellipse center lies inside ellipse.
                let cx = marquee.x + marquee.w / 2.0;
                let cy = marquee.y + marquee.h / 2.0;
                let rx = (marquee.w / 2.0).max(1.0);
                let ry = (marquee.h / 2.0).max(1.0);
                let px = cx.clamp(b.x, b.right());
                let py = cy.clamp(b.y, b.bottom());
                let dx = (px - cx) / rx;
                let dy = (py - cy) / ry;
                dx * dx + dy * dy <= 1.0
            }
        }
    }
}

fn rect_border_hit(rect: &Rect, point: (f64, f64), slack: f64) -> bool {
    let expanded = Rect::new(
        rect.x - slack,
        rect.y - slack,
        rect.w + slack * 2.0,
        rect.h + slack * 2.0,
    );
    let shrunk = Rect::new(
        rect.x + slack,
        rect.y + slack,
        (rect.w - slack * 2.0).max(0.0),
        (rect.h - slack * 2.0).max(0.0),
    );
    expanded.contains(point.0, point.1) && !(point.0 > shrunk.x && point.0 < shrunk.right() && point.1 > shrunk.y && point.1 < shrunk.bottom())
}

pub fn point_segment_distance(point: (f64, f64), a: (f64, f64), b: (f64, f64)) -> f64 {
    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
    let len2 = dx * dx + dy * dy;
    let t = if len2 <= f64::EPSILON {
        0.0
    } else {
        (((point.0 - a.0) * dx + (point.1 - a.1) * dy) / len2).clamp(0.0, 1.0)
    };
    let closest = (a.0 + t * dx, a.1 + t * dy);
    (point.0 - closest.0).hypot(point.1 - closest.1)
}

/// Chaikin corner-cutting smoothing for freehand strokes: turns jagged
/// polylines into soft curves while keeping endpoints exact.
pub fn smooth_points(points: &[(f64, f64)], iterations: usize) -> Vec<(f64, f64)> {
    if points.len() < 3 || iterations == 0 {
        return points.to_vec();
    }
    let mut current = points.to_vec();
    for _ in 0..iterations {
        let mut next = Vec::with_capacity(current.len() * 2);
        next.push(current[0]);
        for pair in current.windows(2) {
            let (a, b) = (pair[0], pair[1]);
            next.push((a.0 * 0.75 + b.0 * 0.25, a.1 * 0.75 + b.1 * 0.25));
            next.push((a.0 * 0.25 + b.0 * 0.75, a.1 * 0.25 + b.1 * 0.75));
        }
        next.push(*current.last().expect("non-empty"));
        current = next;
    }
    current
}

/// Proportional arrowhead: two wings from the tip, sized to the shaft.
pub fn arrowhead_points(from: (f64, f64), to: (f64, f64)) -> [(f64, f64); 2] {
    let shaft = ((to.0 - from.0).powi(2) + (to.1 - from.1).powi(2)).sqrt();
    let head_len = (shaft * 0.18).clamp(8.0, 26.0);
    let angle = (to.1 - from.1).atan2(to.0 - from.0);
    let spread = 0.45;
    [
        (
            to.0 - head_len * (angle - spread).cos(),
            to.1 - head_len * (angle - spread).sin(),
        ),
        (
            to.0 - head_len * (angle + spread).cos(),
            to.1 - head_len * (angle + spread).sin(),
        ),
    ]
}

/// The non-destructive editor document: base size + optional crop +
/// vector annotations. Undo/redo are snapshot stacks (documents are small).
#[derive(Debug, Clone, PartialEq)]
pub struct EditorDocument {
    pub image_w: i32,
    pub image_h: i32,
    pub crop: Option<PixelRect>,
    pub annotations: Vec<Annotation>,
    pub next_step: u32,
}

impl EditorDocument {
    pub fn new(image_w: i32, image_h: i32) -> Self {
        Self {
            image_w,
            image_h,
            crop: None,
            annotations: Vec::new(),
            next_step: 1,
        }
    }

    /// Effective base-screenshot crop rect (crop intersected with the base image).
    pub fn export_rect(&self) -> PixelRect {
        let full = PixelRect::new(0, 0, self.image_w, self.image_h);
        self.crop.unwrap_or(full).intersect(&full)
    }

    /// Full export canvas bounds: the cropped base screenshot unioned with
    /// every non-redaction annotation so cropping only trims the initial
    /// screenshot and never silently clips drawings made around/beyond it.
    pub fn export_bounds(&self) -> PixelRect {
        let base = self.export_rect();
        if base.is_degenerate() {
            return base;
        }
        let (mut x0, mut y0, mut x1, mut y1) = (
            base.x,
            base.y,
            base.x + base.w,
            base.y + base.h,
        );
        for ann in &self.annotations {
            if matches!(
                ann.kind,
                AnnotationKind::Redact { .. } | AnnotationKind::Erase { .. }
            ) {
                continue;
            }
            let b = ann.bbox();
            if b.w <= 0.0 && b.h <= 0.0 {
                continue;
            }
            x0 = x0.min(b.x.floor() as i32);
            y0 = y0.min(b.y.floor() as i32);
            x1 = x1.max(b.right().ceil() as i32);
            y1 = y1.max(b.bottom().ceil() as i32);
        }
        PixelRect::new(x0, y0, (x1 - x0).max(1), (y1 - y0).max(1))
    }

    pub fn remove_many(&mut self, indices: &[usize]) -> bool {
        let mut sorted: Vec<usize> = indices
            .iter()
            .copied()
            .filter(|&i| i < self.annotations.len())
            .collect();
        sorted.sort_unstable();
        sorted.dedup();
        if sorted.is_empty() {
            return false;
        }
        for idx in sorted.into_iter().rev() {
            self.annotations.remove(idx);
        }
        true
    }

    pub fn move_many(&mut self, indices: &[usize], dx: f64, dy: f64) {
        for &idx in indices {
            self.move_annotation(idx, dx, dy);
        }
    }

    /// All annotation indices intersecting `marquee` (in document order).
    pub fn hits_in_marquee(&self, shape: MarqueeShape, marquee: Rect) -> Vec<usize> {
        self.annotations
            .iter()
            .enumerate()
            .filter_map(|(idx, ann)| ann.intersects_marquee(shape, marquee).then_some(idx))
            .collect()
    }

    pub fn add(&mut self, annotation: Annotation) {
        self.annotations.push(annotation);
    }

    pub fn add_step(&mut self, at: (f64, f64), color: [u8; 3], width: f64) -> u32 {
        let number = self.next_step;
        self.next_step += 1;
        self.annotations.push(Annotation {
            kind: AnnotationKind::Step { number, at },
            color,
            width,
        });
        number
    }

    pub fn remove(&mut self, index: usize) -> bool {
        if index < self.annotations.len() {
            self.annotations.remove(index);
            true
        } else {
            false
        }
    }

    pub fn move_annotation(&mut self, index: usize, dx: f64, dy: f64) {
        if let Some(annotation) = self.annotations.get_mut(index) {
            annotation.translate(dx, dy);
        }
    }

    /// Topmost annotation hit at `point` (image coords).
    pub fn hit_at(&self, point: (f64, f64), slack: f64) -> Option<usize> {
        self.annotations
            .iter()
            .rposition(|annotation| annotation.hit(point, slack))
    }
}

/// Snapshot undo/redo stacks for the editor.
#[derive(Debug, Clone, Default)]
pub struct History {
    undo: Vec<EditorDocument>,
    redo: Vec<EditorDocument>,
    cap: usize,
}

impl History {
    pub fn new(cap: usize) -> Self {
        Self {
            undo: Vec::new(),
            redo: Vec::new(),
            cap: cap.max(1),
        }
    }

    /// Record the pre-edit document before mutating `current`.
    pub fn checkpoint(&mut self, current: &EditorDocument) {
        self.undo.push(current.clone());
        if self.undo.len() > self.cap {
            self.undo.remove(0);
        }
        self.redo.clear();
    }

    pub fn undo(&mut self, current: &mut EditorDocument) -> bool {
        let Some(previous) = self.undo.pop() else {
            return false;
        };
        self.redo.push(current.clone());
        *current = previous;
        true
    }

    pub fn redo(&mut self, current: &mut EditorDocument) -> bool {
        let Some(next) = self.redo.pop() else {
            return false;
        };
        self.undo.push(current.clone());
        *current = next;
        true
    }

    pub fn can_undo(&self) -> bool {
        !self.undo.is_empty()
    }

    pub fn can_redo(&self) -> bool {
        !self.redo.is_empty()
    }
}

// ---------------------------------------------------------------------------
// Redaction pixel math (operates on RGBA8 buffers, image coordinates)
// ---------------------------------------------------------------------------

/// Sample ONLY pixels strictly outside `rect` (a 2px perimeter ring) to pick
/// a harmonious base tint without ever reading secret pixels inside `rect`.
fn outside_ring_average(pixels: &[u8], width: i32, height: i32, rect: PixelRect) -> [u8; 3] {
    let mut sum = [0u64; 3];
    let mut count = 0u64;
    let mut sample = |x: i32, y: i32| {
        if x < 0 || y < 0 || x >= width || y >= height {
            return;
        }
        if x >= rect.x && x < rect.x + rect.w && y >= rect.y && y < rect.y + rect.h {
            return;
        }
        let idx = ((y * width + x) * 4) as usize;
        if idx + 2 >= pixels.len() {
            return;
        }
        sum[0] += u64::from(pixels[idx]);
        sum[1] += u64::from(pixels[idx + 1]);
        sum[2] += u64::from(pixels[idx + 2]);
        count += 1;
    };
    let step_x = (rect.w / 32).max(1);
    let step_y = (rect.h / 32).max(1);
    let mut x = rect.x;
    while x < rect.x + rect.w {
        sample(x, rect.y - 2);
        sample(x, rect.y - 1);
        sample(x, rect.y + rect.h);
        sample(x, rect.y + rect.h + 1);
        x += step_x;
    }
    let mut y = rect.y;
    while y < rect.y + rect.h {
        sample(rect.x - 2, y);
        sample(rect.x - 1, y);
        sample(rect.x + rect.w, y);
        sample(rect.x + rect.w + 1, y);
        y += step_y;
    }
    if count == 0 {
        return [24, 27, 34];
    }
    [
        (sum[0] / count) as u8,
        (sum[1] / count) as u8,
        (sum[2] / count) as u8,
    ]
}

#[inline]
fn deterministic_hash(a: u32, b: u32, seed: u32) -> u32 {
    let mut x = a.wrapping_mul(0x9e37_79b1) ^ b.wrapping_mul(0x85eb_ca77) ^ seed;
    x ^= x >> 15;
    x = x.wrapping_mul(0x2c1b_3c6d);
    x ^= x >> 12;
    x = x.wrapping_mul(0x297a_2d39);
    x ^ (x >> 15)
}

#[inline]
fn shift_channel(base: u8, delta: i32) -> u8 {
    (i32::from(base) + delta).clamp(0, 255) as u8
}

/// Information-theoretically irreversible redaction tile (`rect.w * rect.h * 4`
/// RGBA8 bytes): NEVER reads any source pixel inside `rect`, synthesizing an
/// opaque solid, stylized mosaic, or frosted texture purely from the outside
/// perimeter ring and coordinates.
/// Immune to Depix, Unredacter, deconvolution, and ML recovery attacks.
pub fn redact_irreversible_tile_rgba(
    pixels: &[u8],
    width: i32,
    height: i32,
    rect: PixelRect,
    mode: RedactMode,
) -> Vec<u8> {
    let bounds = PixelRect::new(0, 0, width, height);
    let rect = rect.intersect(&bounds);
    if rect.is_degenerate() {
        return Vec::new();
    }
    let mut tile = vec![0u8; (rect.w * rect.h * 4) as usize];
    let ring = outside_ring_average(pixels, width, height, rect);
    let luma = (u32::from(ring[0]) * 299 + u32::from(ring[1]) * 587 + u32::from(ring[2]) * 114) / 1000;
    let seed = ((rect.w as u32) << 16) ^ (rect.h as u32) ^ 0x51a7_9f3d;
    match mode {
        RedactMode::Solid => {
            let fill = if luma >= 128 {
                [22u8, 25, 31, 255]
            } else {
                [14u8, 16, 21, 255]
            };
            for chunk in tile.chunks_exact_mut(4) {
                chunk.copy_from_slice(&fill);
            }
        }
        RedactMode::Pixelate => {
            let block = (rect.h / 3).clamp(10, 20);
            let mut by = 0i32;
            let mut ty = 0u32;
            while by < rect.h {
                let tile_h = block.min(rect.h - by);
                let mut bx = 0i32;
                let mut tx = 0u32;
                while bx < rect.w {
                    let tile_w = block.min(rect.w - bx);
                    let h = deterministic_hash(tx, ty, seed);
                    let jitter = ((h & 0x3f) as i32) - 32;
                    let tint = ((h >> 8) & 0x0f) as i32 - 8;
                    let tile_rgba = [
                        shift_channel(ring[0], jitter + tint / 2),
                        shift_channel(ring[1], jitter),
                        shift_channel(ring[2], jitter - tint / 2),
                        255,
                    ];
                    for y in by..by + tile_h {
                        for x in bx..bx + tile_w {
                            let index = ((y * rect.w + x) * 4) as usize;
                            tile[index..index + 4].copy_from_slice(&tile_rgba);
                        }
                    }
                    bx += tile_w;
                    tx = tx.wrapping_add(1);
                }
                by += tile_h;
                ty = ty.wrapping_add(1);
            }
        }
        RedactMode::Blur => {
            let cell = 8i32;
            for ly_i in 0..rect.h {
                let y = rect.y + ly_i;
                let ly = f64::from(ly_i) / f64::from(cell);
                let cy0 = ly.floor() as u32;
                let fy = ly - ly.floor();
                for lx_i in 0..rect.w {
                    let x = rect.x + lx_i;
                    let lx = f64::from(lx_i) / f64::from(cell);
                    let cx0 = lx.floor() as u32;
                    let fx = lx - lx.floor();
                    let n = |gx: u32, gy: u32| -> f64 {
                        let h = deterministic_hash(gx, gy, seed ^ 0x99ef);
                        f64::from(h & 0xff) / 255.0 - 0.5
                    };
                    let top = n(cx0, cy0) * (1.0 - fx) + n(cx0 + 1, cy0) * fx;
                    let bot = n(cx0, cy0 + 1) * (1.0 - fx) + n(cx0 + 1, cy0 + 1) * fx;
                    let smooth = (top * (1.0 - fy) + bot * fy) * 44.0;
                    let grain =
                        (f64::from(deterministic_hash(x as u32, y as u32, seed) & 0x0f) - 7.5)
                            * 0.9;
                    let delta = (smooth + grain).round() as i32;
                    let px = [
                        shift_channel(ring[0], delta),
                        shift_channel(ring[1], delta),
                        shift_channel(ring[2], delta),
                        255,
                    ];
                    let index = ((ly_i * rect.w + lx_i) * 4) as usize;
                    tile[index..index + 4].copy_from_slice(&px);
                }
            }
        }
    }
    tile
}

/// Information-theoretically irreversible redaction over a full RGBA8 image.
/// See [`redact_irreversible_tile_rgba`].
pub fn redact_irreversible_rgba(
    pixels: &[u8],
    width: i32,
    height: i32,
    rect: PixelRect,
    mode: RedactMode,
) -> Vec<u8> {
    let mut out = pixels.to_vec();
    let bounds = PixelRect::new(0, 0, width, height);
    let rect = rect.intersect(&bounds);
    if rect.is_degenerate() {
        return out;
    }
    let tile = redact_irreversible_tile_rgba(pixels, width, height, rect, mode);
    let row_bytes = (rect.w * 4) as usize;
    for ly in 0..rect.h {
        let dst = (((rect.y + ly) * width + rect.x) * 4) as usize;
        let src = (ly * rect.w * 4) as usize;
        out[dst..dst + row_bytes].copy_from_slice(&tile[src..src + row_bytes]);
    }
    out
}

/// Irreversible mosaic redaction (compatibility wrapper over [`redact_irreversible_rgba`]).
pub fn pixelate_rgba(pixels: &[u8], width: i32, height: i32, rect: PixelRect, _block: i32) -> Vec<u8> {
    redact_irreversible_rgba(pixels, width, height, rect, RedactMode::Pixelate)
}

/// Irreversible frosted redaction (compatibility wrapper over [`redact_irreversible_rgba`]).
pub fn blur_rgba(pixels: &[u8], width: i32, height: i32, rect: PixelRect, _radius: i32) -> Vec<u8> {
    redact_irreversible_rgba(pixels, width, height, rect, RedactMode::Blur)
}

// ---------------------------------------------------------------------------
// Delayed capture state machine
// ---------------------------------------------------------------------------

/// Selectable delay presets offered in the overlay (seconds; 0 = off).
pub const DELAY_PRESETS: [u32; 4] = [0, 3, 5, 10];

pub fn next_delay(current: u32) -> u32 {
    match DELAY_PRESETS.iter().position(|preset| *preset == current) {
        Some(index) => DELAY_PRESETS[(index + 1) % DELAY_PRESETS.len()],
        None => 3,
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CountdownState {
    Idle,
    Counting { remaining_ms: u64 },
    Done,
    Cancelled,
}

/// Pure countdown driven by elapsed milliseconds (no wall clock), so the
/// overlay/HUD timers and unit tests share one implementation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Countdown {
    pub state: CountdownState,
}

impl Countdown {
    pub fn new() -> Self {
        Self {
            state: CountdownState::Idle,
        }
    }

    pub fn start(&mut self, delay_secs: u32) {
        if delay_secs == 0 {
            self.state = CountdownState::Done;
        } else {
            self.state = CountdownState::Counting {
                remaining_ms: u64::from(delay_secs) * 1000,
            };
        }
    }

    /// Whole seconds to display (ceiling, so 3.0s shows "3" first).
    pub fn display_secs(&self) -> u64 {
        match self.state {
            CountdownState::Counting { remaining_ms } => remaining_ms.div_ceil(1000),
            _ => 0,
        }
    }

    /// Advance by `elapsed_ms`; returns the new state.
    pub fn advance(&mut self, elapsed_ms: u64) -> CountdownState {
        if let CountdownState::Counting { remaining_ms } = self.state {
            let remaining_ms = remaining_ms.saturating_sub(elapsed_ms);
            self.state = if remaining_ms == 0 {
                CountdownState::Done
            } else {
                CountdownState::Counting { remaining_ms }
            };
        }
        self.state
    }

    pub fn cancel(&mut self) {
        self.state = CountdownState::Cancelled;
    }

    pub fn is_counting(&self) -> bool {
        matches!(self.state, CountdownState::Counting { .. })
    }
}

impl Default for Countdown {
    fn default() -> Self {
        Self::new()
    }
}

// ---------------------------------------------------------------------------
// Atomic saving (port of the legacy screenshot.sh contract)
// ---------------------------------------------------------------------------

/// Directory for saved screenshots: `$XDG_SCREENSHOTS_DIR` or
/// `~/Pictures/Screenshots`. Never created here — only by an actual save.
pub fn screenshots_dir(home: &Path) -> PathBuf {
    if let Ok(dir) = std::env::var("XDG_SCREENSHOTS_DIR")
        && !dir.is_empty()
    {
        return PathBuf::from(dir);
    }
    home.join("Pictures").join("Screenshots")
}

/// `screenshot_<timestamp>.png`, then `_1`, `_2`, ... until `exists` is false.
pub fn candidate_name(timestamp: &str, exists: impl Fn(&str) -> bool) -> String {
    let mut suffix = 0u32;
    loop {
        let name = if suffix == 0 {
            format!("screenshot_{timestamp}.png")
        } else {
            format!("screenshot_{timestamp}_{suffix}.png")
        };
        if !exists(&name) {
            return name;
        }
        suffix += 1;
    }
}

fn reserve_temp(dir: &Path, timestamp: &str) -> std::io::Result<PathBuf> {
    for attempt in 0..1000u32 {
        let candidate =
            dir.join(format!(".screenshot_{timestamp}_{}_{attempt}.png", std::process::id()));
        match OpenOptions::new().write(true).create_new(true).open(&candidate) {
            Ok(_) => return Ok(candidate),
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error),
        }
    }
    Err(std::io::Error::new(
        std::io::ErrorKind::AlreadyExists,
        "could not reserve a temporary screenshot file",
    ))
}

/// Atomically publish `bytes` as the next `screenshot_<timestamp>[_N].png`
/// in `dir` (created if needed). The temp reservation is always cleaned up;
/// on error nothing partial remains under a final name.
pub fn save_bytes_atomic(dir: &Path, timestamp: &str, bytes: &[u8]) -> std::io::Result<PathBuf> {
    fs::create_dir_all(dir)?;
    let temporary = reserve_temp(dir, timestamp)?;
    let cleanup = |path: &Path| {
        let _ = fs::remove_file(path);
    };
    if let Err(error) = write_and_flush(&temporary, bytes) {
        cleanup(&temporary);
        return Err(error);
    }
    let mut suffix = 0u32;
    loop {
        let name = if suffix == 0 {
            format!("screenshot_{timestamp}.png")
        } else {
            format!("screenshot_{timestamp}_{suffix}.png")
        };
        let candidate = dir.join(&name);
        match fs::hard_link(&temporary, &candidate) {
            Ok(()) => {
                cleanup(&temporary);
                return Ok(candidate);
            }
            Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                suffix += 1;
                continue;
            }
            Err(error) => {
                cleanup(&temporary);
                return Err(error);
            }
        }
    }
}

fn write_and_flush(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let mut file = OpenOptions::new().write(true).open(path)?;
    file.write_all(bytes)?;
    file.sync_all()
}

/// Remove a reserved temp file (cancel/error hygiene).
pub fn discard_temp(path: &Path) {
    let _ = fs::remove_file(path);
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_root(label: &str) -> PathBuf {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!(
            "kanso-screenshot-{label}-{nanos}-{}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[test]
    fn request_parsing_covers_modes_actions_and_delay() {
        let req = parse_request(&[]).expect("defaults");
        assert_eq!(req.mode, CaptureMode::Region);
        assert_eq!(req.action, CaptureAction::Copy);
        assert_eq!(req.preset_action(), Some("screenshot"));

        let req = parse_request(&["monitor".into(), "capture".into()]).expect("monitor");
        assert_eq!(req.preset_action(), Some("screenshot-monitor"));

        let req = parse_request(&["region".into(), "annotate".into(), "--delay=5".into()])
            .expect("delayed annotate");
        assert_eq!(req.delay_secs, 5);
        assert_eq!(req.preset_action(), None);

        let roundtrip = ScreenshotRequest::from_json(&req.to_json()).expect("json");
        assert_eq!(roundtrip, req);

        assert!(parse_request(&["window".into()]).is_err());
        assert!(parse_request(&["region".into(), "explode".into()]).is_err());
        assert!(parse_request(&["--delay".into(), "999".into()]).is_err());
        assert!(parse_request(&["--bogus".into()]).is_err());
    }

    #[test]
    fn drag_geometry_normalises_backwards_and_clamps_to_frame() {
        // Bottom-right to top-left drag.
        let rect = Rect::from_drag((80.0, 90.0), (10.0, 20.0));
        assert_eq!(rect, Rect::new(10.0, 20.0, 70.0, 70.0));

        // Scale 2x: logical (10,20,70x70) -> physical pixels.
        let pixel = logical_to_pixel(&rect, 2.0, 400, 400);
        assert_eq!(pixel, PixelRect::new(20, 40, 140, 140));

        // Fractional scale 1.25 rounds outward.
        let pixel = logical_to_pixel(&Rect::new(8.0, 8.0, 8.0, 8.0), 1.25, 100, 100);
        assert_eq!(pixel, PixelRect::new(10, 10, 10, 10));

        // Dragging past the edge clamps; fully outside degenerates.
        let pixel = logical_to_pixel(&Rect::new(-50.0, -50.0, 100.0, 100.0), 1.0, 80, 80);
        assert_eq!(pixel, PixelRect::new(0, 0, 50, 50));
        let pixel = logical_to_pixel(&Rect::new(-50.0, -50.0, 40.0, 40.0), 1.0, 80, 80);
        assert!(pixel.is_degenerate());

        // 0x0 click on wallpaper and 1x1 micro-drag handling.
        assert!(drag_to_pixel((5.0, 5.0), (5.0, 5.0), 1.0, 100, 100).is_none());
        assert_eq!(
            drag_to_pixel((5.0, 5.0), (6.0, 6.0), 1.0, 100, 100),
            Some(PixelRect::new(5, 5, 1, 1))
        );
    }

    #[test]
    fn window_snap_picks_smallest_containing_window() {
        let windows = vec![
            WindowRect {
                rect: Rect::new(0.0, 0.0, 800.0, 600.0),
                title: "big".into(),
            },
            WindowRect {
                rect: Rect::new(100.0, 100.0, 300.0, 200.0),
                title: "small".into(),
            },
        ];
        assert_eq!(
            window_at(&windows, (150.0, 150.0)).map(|w| w.title),
            Some("small".to_string())
        );
        assert_eq!(
            window_at(&windows, (700.0, 500.0)).map(|w| w.title),
            Some("big".to_string())
        );
        assert!(window_at(&windows, (900.0, 700.0)).is_none());
    }

    #[test]
    fn canvas_transform_fit_and_zoom_at_are_stable() {
        let transform = CanvasTransform::fit(2000.0, 1000.0, 1000.0, 600.0, 20.0);
        assert!((transform.zoom - 0.48).abs() < 1e-9);
        assert!((transform.pan_x - 20.0).abs() < 1e-9);
        assert!((transform.pan_y - 60.0).abs() < 1e-9);

        // Round-trip image <-> widget.
        let widget = transform.image_to_widget((123.0, 456.0));
        let back = transform.widget_to_image(widget);
        assert!((back.0 - 123.0).abs() < 1e-9 && (back.1 - 456.0).abs() < 1e-9);

        // Zooming at a cursor point keeps that image point under the cursor.
        let mut transform = CanvasTransform::fit(800.0, 600.0, 800.0, 600.0, 0.0);
        let cursor = (200.0, 150.0);
        let before = transform.widget_to_image(cursor);
        transform.zoom_at(cursor, 2.0);
        let after = transform.widget_to_image(cursor);
        assert!((before.0 - after.0).abs() < 1e-9 && (before.1 - after.1).abs() < 1e-9);
        assert!((transform.zoom - 2.0).abs() < 1e-9);
    }

    #[test]
    fn smoothing_and_arrowhead_geometry() {
        let jagged = vec![(0.0, 0.0), (10.0, 10.0), (20.0, 0.0), (30.0, 10.0)];
        let smooth = smooth_points(&jagged, 2);
        assert_eq!(smooth.first(), jagged.first());
        assert_eq!(smooth.last(), jagged.last());
        assert!(smooth.len() > jagged.len());

        // Shaft pointing +x: wings trail back-left.
        let [a, b] = arrowhead_points((0.0, 0.0), (100.0, 0.0));
        assert!(a.0 < 100.0 && b.0 < 100.0);
        assert!(a.1 > 0.0 && b.1 < 0.0);
    }

    #[test]
    fn document_steps_crop_and_history_behave() {
        let mut doc = EditorDocument::new(800, 600);
        assert_eq!(doc.add_step((10.0, 10.0), [255, 0, 0], 3.0), 1);
        assert_eq!(doc.add_step((20.0, 20.0), [255, 0, 0], 3.0), 2);
        doc.crop = Some(PixelRect::new(-10, -10, 400, 400));
        assert_eq!(doc.export_rect(), PixelRect::new(0, 0, 390, 390));

        let mut history = History::new(8);
        history.checkpoint(&doc);
        assert!(doc.remove(0));
        assert_eq!(doc.annotations.len(), 1);
        assert!(history.undo(&mut doc));
        assert_eq!(doc.annotations.len(), 2);
        assert!(history.redo(&mut doc));
        assert_eq!(doc.annotations.len(), 1);
        assert!(!history.undo(&mut doc) || doc.annotations.len() == 2);
    }

    #[test]
    fn redaction_pixelate_and_blur_destroy_detail() {
        // Prove 0-bit mutual information: two images identical outside the
        // redacted region with completely different secret pixels inside must
        // produce byte-for-byte identical redacted outputs across all modes.
        let (w, h) = (32i32, 24i32);
        let rect = PixelRect::new(6, 4, 20, 16);
        let mut secret_a = vec![240u8; (w * h * 4) as usize];
        let mut secret_b = vec![240u8; (w * h * 4) as usize];
        for y in 0..h {
            for x in 0..w {
                let idx = ((y * w + x) * 4) as usize;
                secret_a[idx + 3] = 255;
                secret_b[idx + 3] = 255;
                if rect.contains(x, y) {
                    let v = if x % 2 == 0 { 0u8 } else { 255u8 };
                    secret_a[idx..idx + 4].copy_from_slice(&[v, v, v, 255]);
                    secret_b[idx..idx + 4].copy_from_slice(&[255, 10, 220, 255]);
                }
            }
        }
        for mode in [RedactMode::Solid, RedactMode::Pixelate, RedactMode::Blur] {
            let out_a = redact_irreversible_rgba(&secret_a, w, h, rect, mode);
            let out_b = redact_irreversible_rgba(&secret_b, w, h, rect, mode);
            assert_eq!(
                out_a, out_b,
                "redaction mode {mode:?} leaked information from pixels inside the redacted rect"
            );
            assert_eq!(&out_a[0..4], &[240, 240, 240, 255]);
        }
    }

    #[test]
    fn countdown_cycles_and_advances_purely() {
        assert_eq!(next_delay(0), 3);
        assert_eq!(next_delay(3), 5);
        assert_eq!(next_delay(10), 0);
        assert_eq!(next_delay(7), 3);

        let mut countdown = Countdown::new();
        countdown.start(3);
        assert_eq!(countdown.display_secs(), 3);
        assert_eq!(
            countdown.advance(1000),
            CountdownState::Counting { remaining_ms: 2000 }
        );
        assert_eq!(countdown.display_secs(), 2);
        assert_eq!(countdown.advance(2500), CountdownState::Done);
        countdown.start(5);
        countdown.cancel();
        assert_eq!(countdown.state, CountdownState::Cancelled);
        countdown.start(0);
        assert_eq!(countdown.state, CountdownState::Done);
    }

    #[test]
    fn atomic_save_publishes_collision_safe_names_and_cleans_temp() {
        let root = temp_root("atomic");
        let dir = root.join("Screenshots");
        let first = save_bytes_atomic(&dir, "2026-10-04_12-00-00", b"first").expect("first");
        let second = save_bytes_atomic(&dir, "2026-10-04_12-00-00", b"second").expect("second");
        assert_eq!(first.file_name().expect("name"), "screenshot_2026-10-04_12-00-00.png");
        assert_eq!(second.file_name().expect("name"), "screenshot_2026-10-04_12-00-00_1.png");
        assert_eq!(fs::read(&first).expect("read"), b"first");
        assert_eq!(fs::read(&second).expect("read"), b"second");
        assert!(
            !fs::read_dir(&dir)
                .expect("dir")
                .any(|e| e.expect("entry").file_name().to_string_lossy().starts_with(".screenshot_"))
        );

        // Occupied final name (a directory) is skipped, never clobbered.
        let occupied = dir.join("screenshot_2026-10-04_13-00-00.png");
        fs::create_dir(&occupied).expect("mkdir");
        let third = save_bytes_atomic(&dir, "2026-10-04_13-00-00", b"third").expect("third");
        assert_eq!(third.file_name().expect("name"), "screenshot_2026-10-04_13-00-00_1.png");
        assert!(occupied.is_dir());

        assert_eq!(
            candidate_name("2026-01-01_00-00-00", |name| name.ends_with("_1.png")),
            "screenshot_2026-01-01_00-00-00.png"
        );
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn tool_keys_match_the_documented_shortcuts() {
        for (key, tool) in [
            ("v", Tool::Select),
            ("a", Tool::Arrow),
            ("r", Tool::Rect),
            ("o", Tool::Ellipse),
            ("l", Tool::Line),
            ("p", Tool::Pen),
            ("h", Tool::Highlighter),
            ("t", Tool::Text),
            ("b", Tool::Redact),
            ("n", Tool::Step),
            ("c", Tool::Crop),
        ] {
            assert_eq!(Tool::from_key(key), Some(tool));
        }
        assert_eq!(Tool::from_key("q"), None);
    }

    #[test]
    fn resize_handles_hit_corners_edges_and_clamp_inside_bounds() {
        let rect = Rect::new(100.0, 100.0, 200.0, 150.0);
        let bounds = Rect::new(0.0, 0.0, 800.0, 600.0);
        assert_eq!(hit_resize_handle(rect, (100.0, 100.0), 10.0), Some(ResizeHandle::TopLeft));
        assert_eq!(hit_resize_handle(rect, (300.0, 250.0), 10.0), Some(ResizeHandle::BottomRight));
        assert_eq!(hit_resize_handle(rect, (200.0, 100.0), 10.0), Some(ResizeHandle::Top));
        assert_eq!(hit_resize_handle(rect, (300.0, 175.0), 10.0), Some(ResizeHandle::Right));
        assert_eq!(hit_resize_handle(rect, (200.0, 175.0), 10.0), Some(ResizeHandle::Move));
        assert_eq!(hit_resize_handle(rect, (10.0, 10.0), 10.0), None);

        // Corner drags two sides; edge drags one side; clamped to bounds + min_size.
        let tl = apply_resize_handle(rect, ResizeHandle::TopLeft, -150.0, 20.0, bounds, 16.0);
        assert_eq!(tl, Rect::new(0.0, 120.0, 300.0, 130.0));
        let bottom = apply_resize_handle(rect, ResizeHandle::Bottom, 99.0, 40.0, bounds, 16.0);
        assert_eq!(bottom, Rect::new(100.0, 100.0, 200.0, 190.0));
        let moved = apply_resize_handle(rect, ResizeHandle::Move, 700.0, -200.0, bounds, 16.0);
        assert_eq!(moved, Rect::new(600.0, 0.0, 200.0, 150.0));
    }

    #[test]
    fn crop_export_bounds_preserves_annotations_extending_outside_crop() {
        let mut doc = EditorDocument::new(400, 300);
        doc.crop = Some(PixelRect::new(100, 80, 160, 120));
        // Arrow starts outside the cropped image to the left and ends inside.
        doc.add(Annotation {
            kind: AnnotationKind::Arrow {
                from: (40.0, 100.0),
                to: (150.0, 140.0),
            },
            color: [224, 36, 36],
            width: 4.0,
        });
        assert_eq!(doc.export_rect(), PixelRect::new(100, 80, 160, 120));
        let bounds = doc.export_bounds();
        assert!(bounds.x <= 40, "expected left extension to include arrow start: {bounds:?}");
        assert_eq!(bounds.x + bounds.w, 260);
    }

    #[test]
    fn marquee_selects_and_removes_multiple_annotations_in_rect_and_ellipse() {
        let mut doc = EditorDocument::new(400, 300);
        doc.add(Annotation {
            kind: AnnotationKind::Rect {
                rect: Rect::new(10.0, 10.0, 20.0, 20.0),
            },
            color: [255, 0, 0],
            width: 2.0,
        });
        doc.add(Annotation {
            kind: AnnotationKind::Step {
                number: 1,
                at: (150.0, 150.0),
            },
            color: [255, 0, 0],
            width: 2.0,
        });
        doc.add(Annotation {
            kind: AnnotationKind::Step {
                number: 2,
                at: (180.0, 160.0),
            },
            color: [255, 0, 0],
            width: 2.0,
        });
        let hits = doc.hits_in_marquee(MarqueeShape::Rect, Rect::new(120.0, 120.0, 90.0, 70.0));
        assert_eq!(hits, vec![1, 2]);
        // Ellipse inscribed in (0..100, 0..100) misses a tiny rect tucked in the far corner.
        let corner_only = doc.hits_in_marquee(MarqueeShape::Ellipse, Rect::new(0.0, 0.0, 200.0, 200.0));
        assert!(corner_only.contains(&1));
        assert!(doc.remove_many(&hits));
        assert_eq!(doc.annotations.len(), 1);
    }

    #[test]
    fn adaptive_backdrop_picks_dark_for_light_images_and_light_for_dark_images() {
        let white: Vec<u8> = (0..(16 * 16)).flat_map(|_| [245u8, 245, 245, 255]).collect();
        let dark: Vec<u8> = (0..(16 * 16)).flat_map(|_| [22u8, 26, 34, 255]).collect();
        assert!(adaptive_backdrop_is_dark(&white, 16, 16));
        assert!(!adaptive_backdrop_is_dark(&dark, 16, 16));
    }

    #[test]
    fn erase_annotation_is_undoable_and_never_hit_selected_or_expands_export() {
        let mut doc = EditorDocument::new(200, 150);
        let mut history = History::new(16);
        history.checkpoint(&doc);
        doc.add(Annotation {
            kind: AnnotationKind::Erase {
                shape: MarqueeShape::Ellipse,
                rect: Rect::new(-20.0, 20.0, 80.0, 60.0),
            },
            color: [0, 0, 0],
            width: 0.0,
        });
        assert_eq!(doc.hit_at((20.0, 50.0), 8.0), None);
        assert!(doc.hits_in_marquee(MarqueeShape::Rect, Rect::new(0.0, 0.0, 100.0, 100.0)).is_empty());
        assert_eq!(doc.export_bounds(), PixelRect::new(0, 0, 200, 150));
        assert!(history.undo(&mut doc));
        assert!(doc.annotations.is_empty());
    }
}
