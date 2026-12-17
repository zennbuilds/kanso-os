//! Wallpaper-sampled lighting/tinting inlay widgets (`Lighting`, `InlayLabel`, `InlayIcon`).

use std::cell::RefCell;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::UNIX_EPOCH;

use gdk4::RGBA;
use gio::prelude::*;
use gtk4::prelude::*;
use gtk4::subclass::prelude::*;
use gtk4::{graphene, gsk};

use crate::config::theme::Palette;

const DEFAULT_REFLECTION: (f64, f64, f64) = (0.36, 0.69, 0.83);
const THUMBNAIL_MAX: i32 = 192;
const BLUR_RADIUS: isize = 2;
/// Padding (logical px) added around rasterized `GskTextNode` bounds.
///
/// Workaround for GNOME/gtk#8340 in GTK 4's unified GPU renderer (`vulkan` and
/// `gl`/`ngl`): `GskTextNode` computes `node.bounds()` from unhinted glyph
/// extents while `GskGpuRenderer` rasterizes hinted glyphs and rounds baselines
/// in device pixels, letting top/side glyph ink paint 1–2 px outside
/// `node.bounds()`. Because `gsk_render_node_diff` builds partial-redraw damage
/// strictly from `node.bounds()`, moving or changing text leaves crisp
/// dash-shaped glyph top-row fragments baked into the persistent swapchain
/// target. Replacing `GskTextNode` leaves with padded `GskCairoNode`s guarantees
/// every rasterized pixel stays strictly inside the node's declared bounds while
/// keeping GPU wrappers (`GskShadowNode`, `GskOpacityNode`, `GskTransformNode`,
/// `GskMaskNode`) intact and cached across spring animation frames.
const GLYPH_BOUNDS_PAD: f32 = 4.0;

/// Replace every `GskTextNode` leaf in `node` with a `GskCairoNode` whose
/// integer-aligned bounds pad the text node's extents by `GLYPH_BOUNDS_PAD`.
pub(crate) fn replace_text_nodes_with_cairo(node: &gsk::RenderNode) -> gsk::RenderNode {
    if node.downcast_ref::<gsk::TextNode>().is_some() {
        let bounds = node.bounds();
        if bounds.width() <= 0.0
            || bounds.height() <= 0.0
            || !bounds.x().is_finite()
            || !bounds.y().is_finite()
            || !bounds.width().is_finite()
            || !bounds.height().is_finite()
        {
            return node.clone();
        }
        let x0 = (bounds.x() - GLYPH_BOUNDS_PAD).floor();
        let y0 = (bounds.y() - GLYPH_BOUNDS_PAD).floor();
        let x1 = (bounds.x() + bounds.width() + GLYPH_BOUNDS_PAD).ceil();
        let y1 = (bounds.y() + bounds.height() + GLYPH_BOUNDS_PAD).ceil();
        let padded = graphene::Rect::new(x0, y0, (x1 - x0).max(1.0), (y1 - y0).max(1.0));
        let snap = gtk4::Snapshot::new();
        let cr = snap.append_cairo(&padded);
        node.draw(&cr);
        return snap.to_node().unwrap_or_else(|| node.clone());
    }

    if let Some(container) = node.downcast_ref::<gsk::ContainerNode>() {
        let children: Vec<gsk::RenderNode> = container
            .children()
            .iter()
            .map(replace_text_nodes_with_cairo)
            .collect();
        return gsk::ContainerNode::new(&children).upcast();
    }

    if let Some(transform_node) = node.downcast_ref::<gsk::TransformNode>() {
        let child = replace_text_nodes_with_cairo(&transform_node.child());
        return gsk::TransformNode::new(&child, Some(&transform_node.transform())).upcast();
    }

    if let Some(shadow_node) = node.downcast_ref::<gsk::ShadowNode>() {
        let child = replace_text_nodes_with_cairo(&shadow_node.child());
        let shadows: Vec<gsk::Shadow> = (0..shadow_node.n_shadows())
            .map(|i| shadow_node.shadow(i))
            .collect();
        return gsk::ShadowNode::new(&child, &shadows).upcast();
    }

    if let Some(opacity_node) = node.downcast_ref::<gsk::OpacityNode>() {
        let child = replace_text_nodes_with_cairo(&opacity_node.child());
        return gsk::OpacityNode::new(&child, opacity_node.opacity()).upcast();
    }

    if let Some(clip_node) = node.downcast_ref::<gsk::ClipNode>() {
        let child = replace_text_nodes_with_cairo(&clip_node.child());
        return gsk::ClipNode::new(&child, &clip_node.clip()).upcast();
    }

    if let Some(rclip_node) = node.downcast_ref::<gsk::RoundedClipNode>() {
        let child = replace_text_nodes_with_cairo(&rclip_node.child());
        return gsk::RoundedClipNode::new(&child, &rclip_node.clip()).upcast();
    }

    if let Some(matrix_node) = node.downcast_ref::<gsk::ColorMatrixNode>() {
        let child = replace_text_nodes_with_cairo(&matrix_node.child());
        return gsk::ColorMatrixNode::new(
            &child,
            &matrix_node.color_matrix(),
            &matrix_node.color_offset(),
        )
        .upcast();
    }

    if let Some(blur_node) = node.downcast_ref::<gsk::BlurNode>() {
        let child = replace_text_nodes_with_cairo(&blur_node.child());
        return gsk::BlurNode::new(&child, blur_node.radius()).upcast();
    }

    if let Some(debug_node) = node.downcast_ref::<gsk::DebugNode>() {
        let child = replace_text_nodes_with_cairo(&debug_node.child());
        return gsk::DebugNode::new(&child, debug_node.message()).upcast();
    }

    if let Some(mask_node) = node.downcast_ref::<gsk::MaskNode>() {
        let source = replace_text_nodes_with_cairo(&mask_node.source());
        let mask = replace_text_nodes_with_cairo(&mask_node.mask());
        return gsk::MaskNode::new(&source, &mask, mask_node.mask_mode()).upcast();
    }

    if let Some(blend_node) = node.downcast_ref::<gsk::BlendNode>() {
        let bottom = replace_text_nodes_with_cairo(&blend_node.bottom_child());
        let top = replace_text_nodes_with_cairo(&blend_node.top_child());
        return gsk::BlendNode::new(&bottom, &top, blend_node.blend_mode()).upcast();
    }

    if let Some(fade_node) = node.downcast_ref::<gsk::CrossFadeNode>() {
        let start = replace_text_nodes_with_cairo(&fade_node.start_child());
        let end = replace_text_nodes_with_cairo(&fade_node.end_child());
        return gsk::CrossFadeNode::new(&start, &end, fade_node.progress()).upcast();
    }

    node.clone()
}

/// Snapshot `child` into `target` with every `GskTextNode` converted to a
/// padded `GskCairoNode` so GPU partial redraws cannot leave stale glyph ink.
pub(crate) fn snapshot_child_text_safe(
    parent: &gtk4::Widget,
    child: &impl IsA<gtk4::Widget>,
    target: &gtk4::Snapshot,
) {
    let tmp = gtk4::Snapshot::new();
    parent.snapshot_child(child, &tmp);
    if let Some(node) = tmp.to_node() {
        let safe = replace_text_nodes_with_cairo(&node);
        target.append_node(&safe);
    }
}

/// Map a screen coordinate through wallpaper cover-cropping, clamped to image bounds.
pub fn cover_point(
    image_size: (u32, u32),
    screen_size: (f64, f64),
    position: (f64, f64),
) -> (u32, u32) {
    let (iw, ih) = image_size;
    let (sw, sh) = screen_size;
    if iw == 0 || ih == 0 {
        return (0, 0);
    }
    let iw_f = f64::from(iw);
    let ih_f = f64::from(ih);
    let scale = (sw / iw_f).max(sh / ih_f);
    if !scale.is_finite() || scale <= 0.0 {
        return (0, 0);
    }
    let map_axis = |limit: u32, span: f64, value: f64| -> u32 {
        let mapped = ((value + (f64::from(limit) * scale - span) / 2.0) / scale).round();
        if !mapped.is_finite() {
            return 0;
        }
        mapped.clamp(0.0, f64::from(limit - 1)) as u32
    };
    (map_axis(iw, sw, position.0), map_axis(ih, sh, position.1))
}

/// Compute readable face and body ink tints blended with reflected wallpaper RGB.
pub fn ink_colors(
    reflection: (f64, f64, f64),
    light: bool,
    active: bool,
) -> ((f64, f64, f64), (f64, f64, f64)) {
    let lum = 0.2126 * reflection.0 + 0.7152 * reflection.1 + 0.0722 * reflection.2;
    let effective_light = light || (lum > 0.50);
    let (face_base, body_base) = if active {
        ((0.035, 0.16, 0.24), (0.05, 0.24, 0.32))
    } else if effective_light {
        ((0.035, 0.20, 0.32), (0.025, 0.12, 0.24))
    } else {
        ((0.92, 0.99, 1.0), (0.50, 0.86, 0.98))
    };
    let amount = if active {
        0.08
    } else if effective_light {
        0.12
    } else {
        0.22
    };
    let mix = |base: (f64, f64, f64)| -> (f64, f64, f64) {
        (
            (1.0 - amount) * base.0 + amount * reflection.0,
            (1.0 - amount) * base.1 + amount * reflection.1,
            (1.0 - amount) * base.2 + amount * reflection.2,
        )
    };
    (mix(face_base), mix(body_base))
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct WallpaperStamp {
    path: PathBuf,
    mtime_ns: i128,
    size: u64,
}

#[derive(Debug, Clone)]
struct BlurredImage {
    width: u32,
    height: u32,
    pixels: Vec<[u8; 3]>,
}

impl BlurredImage {
    fn from_pixbuf(pixbuf: &gdk_pixbuf::Pixbuf) -> Option<Self> {
        let width = usize::try_from(pixbuf.width()).ok()?;
        let height = usize::try_from(pixbuf.height()).ok()?;
        let channels = usize::try_from(pixbuf.n_channels()).ok()?;
        let rowstride = usize::try_from(pixbuf.rowstride()).ok()?;
        if width == 0 || height == 0 || channels < 3 || pixbuf.bits_per_sample() != 8 {
            return None;
        }
        let raw = pixbuf.read_pixel_bytes();
        let data = raw.as_ref();
        let mut pixels = vec![[0u8; 3]; width * height];
        for (y, row) in pixels.chunks_exact_mut(width).enumerate() {
            let src_start = y.checked_mul(rowstride)?;
            let src_end = src_start.checked_add(width * channels)?;
            if src_end > data.len() {
                return None;
            }
            let src_row = &data[src_start..src_end];
            for (x, dst) in row.iter_mut().enumerate() {
                let off = x * channels;
                *dst = [src_row[off], src_row[off + 1], src_row[off + 2]];
            }
        }
        blur_rgb_box_2pass(&mut pixels, width, height, BLUR_RADIUS);
        Some(Self {
            width: width as u32,
            height: height as u32,
            pixels,
        })
    }

    fn sample_rgb(&self, x: u32, y: u32) -> (f64, f64, f64) {
        if self.width == 0 || self.height == 0 || self.pixels.is_empty() {
            return DEFAULT_REFLECTION;
        }
        let cx = x.min(self.width - 1) as usize;
        let cy = y.min(self.height - 1) as usize;
        let rgb = self.pixels[cy * self.width as usize + cx];
        (
            f64::from(rgb[0]) / 255.0,
            f64::from(rgb[1]) / 255.0,
            f64::from(rgb[2]) / 255.0,
        )
    }
}

/// Pure-Rust 2-pass separable box blur (radius `r`), approximating a Gaussian blur.
fn blur_rgb_box_2pass(pixels: &mut [[u8; 3]], width: usize, height: usize, radius: isize) {
    if width == 0 || height == 0 || radius <= 0 || pixels.len() != width * height {
        return;
    }
    let mut temp = vec![[0u8; 3]; pixels.len()];
    let w_i = width as isize;
    let h_i = height as isize;
    let count = (2 * radius + 1) as u32;

    for _pass in 0..2 {
        // Horizontal pass: pixels -> temp
        for y in 0..height {
            let row_off = y * width;
            for x in 0..width {
                let mut sum = [0u32; 3];
                let xi = x as isize;
                for dx in -radius..=radius {
                    let sx = (xi + dx).clamp(0, w_i - 1) as usize;
                    let p = pixels[row_off + sx];
                    sum[0] += u32::from(p[0]);
                    sum[1] += u32::from(p[1]);
                    sum[2] += u32::from(p[2]);
                }
                temp[row_off + x] = [
                    (sum[0] / count) as u8,
                    (sum[1] / count) as u8,
                    (sum[2] / count) as u8,
                ];
            }
        }
        // Vertical pass: temp -> pixels
        for y in 0..height {
            let yi = y as isize;
            let row_off = y * width;
            for x in 0..width {
                let mut sum = [0u32; 3];
                for dy in -radius..=radius {
                    let sy = (yi + dy).clamp(0, h_i - 1) as usize;
                    let p = temp[sy * width + x];
                    sum[0] += u32::from(p[0]);
                    sum[1] += u32::from(p[1]);
                    sum[2] += u32::from(p[2]);
                }
                pixels[row_off + x] = [
                    (sum[0] / count) as u8,
                    (sum[1] / count) as u8,
                    (sum[2] / count) as u8,
                ];
            }
        }
    }
}

#[derive(Debug, Clone, Copy)]
struct ScreenGeometry {
    width: f64,
    height: f64,
    left: f64,
    top: f64,
}

struct LightingInner {
    palette: Palette,
    image: Option<BlurredImage>,
    stamp: Option<WallpaperStamp>,
    widgets: Vec<glib::WeakRef<gtk4::Widget>>,
    screens: Vec<(glib::WeakRef<gtk4::Widget>, ScreenGeometry)>,
}

/// Shared wallpaper lighting state for Y2K display text and icon inlay rendering.
pub struct Lighting {
    inner: RefCell<LightingInner>,
}

impl Default for Lighting {
    fn default() -> Self {
        Self::new()
    }
}

impl Lighting {
    pub fn new() -> Self {
        Self {
            inner: RefCell::new(LightingInner {
                palette: Palette::default(),
                image: None,
                stamp: None,
                widgets: Vec::new(),
                screens: Vec::new(),
            }),
        }
    }

    pub fn is_enabled(&self) -> bool {
        is_inlay_enabled(&self.inner.borrow().palette)
    }

    /// Record the monitor geometry backing a root bar/surface window for wallpaper sampling.
    pub fn set_screen_geometry(
        &self,
        root: &impl IsA<gtk4::Widget>,
        width: f64,
        height: f64,
        left: f64,
        top: f64,
    ) {
        let target: &gtk4::Widget = root.upcast_ref();
        let geom = ScreenGeometry {
            width: width.max(1.0),
            height: height.max(1.0),
            left,
            top,
        };
        let mut inner = self.inner.borrow_mut();
        inner.screens.retain(|(weak, _)| weak.upgrade().is_some());
        if let Some((_, existing)) = inner
            .screens
            .iter_mut()
            .find(|(weak, _)| weak.upgrade().as_ref() == Some(target))
        {
            *existing = geom;
        } else {
            let weak = glib::WeakRef::new();
            weak.set(Some(target));
            inner.screens.push((weak, geom));
        }
    }

    /// Update palette and wallpaper thumbnail cache, then queue redraws on live bound widgets.
    pub fn update(&self, palette: &Palette, wallpaper: Option<&Path>) {
        let resolved_path = wallpaper
            .map(PathBuf::from)
            .or_else(default_wallpaper_path);
        let new_stamp = resolved_path.as_deref().and_then(read_wallpaper_stamp);

        let to_redraw: Vec<gtk4::Widget> = {
            let mut inner = self.inner.borrow_mut();
            let changed_palette = &inner.palette != palette;
            let was_enabled = is_inlay_enabled(&inner.palette);
            let now_enabled = is_inlay_enabled(palette);
            inner.palette = palette.clone();

            if !changed_palette && inner.stamp == new_stamp {
                return;
            }
            if inner.stamp != new_stamp || was_enabled != now_enabled {
                inner.image = None;
                if now_enabled
                    && let Some(ref stamp) = new_stamp
                    && let Ok(pixbuf) = gdk_pixbuf::Pixbuf::from_file_at_scale(
                        &stamp.path,
                        THUMBNAIL_MAX,
                        THUMBNAIL_MAX,
                        false,
                    )
                {
                    inner.image = BlurredImage::from_pixbuf(&pixbuf);
                }
                inner.stamp = new_stamp;
            }

            let mut live = Vec::with_capacity(inner.widgets.len());
            inner.widgets.retain(|weak| {
                if let Some(widget) = weak.upgrade() {
                    live.push(widget);
                    true
                } else {
                    false
                }
            });
            live
        };

        for widget in to_redraw {
            widget.queue_draw();
        }
    }

    /// Register a widget to redraw whenever lighting or wallpaper state changes.
    ///
    /// Note: intentionally omits Python's global `EventControllerMotion` pointer hook,
    /// which triggered full bar redraws on every pixel of pointer movement without being read.
    pub fn bind(&self, widget: &impl IsA<gtk4::Widget>) {
        let target: &gtk4::Widget = widget.upcast_ref();
        let mut inner = self.inner.borrow_mut();
        inner.widgets.retain(|weak| weak.upgrade().is_some());
        if !inner
            .widgets
            .iter()
            .any(|weak| weak.upgrade().as_ref() == Some(target))
        {
            let weak = glib::WeakRef::new();
            weak.set(Some(target));
            inner.widgets.push(weak);
        }
    }

    fn screen_for_root(&self, root: &gtk4::Widget) -> ScreenGeometry {
        let mut inner = self.inner.borrow_mut();
        inner.screens.retain(|(weak, _)| weak.upgrade().is_some());
        for (weak, geom) in &inner.screens {
            if weak.upgrade().as_ref() == Some(root) {
                return *geom;
            }
        }
        ScreenGeometry {
            width: f64::from(root.width().max(1)),
            height: f64::from(root.height().max(1)),
            left: 0.0,
            top: 0.0,
        }
    }

    pub fn paint(
        &self,
        widget: &gtk4::Widget,
        snapshot: &gtk4::Snapshot,
        is_icon: bool,
        original: impl FnOnce(&gtk4::Snapshot),
    ) {
        let Some(root_obj) = widget.root() else {
            original(snapshot);
            return;
        };
        let root: gtk4::Widget = root_obj.upcast();
        let enabled = self.is_enabled();
        if !enabled || root.has_css_class("shell-minimal") {
            original(snapshot);
            return;
        }
        let width = widget.width();
        let height = widget.height();
        if width < 1 || height < 1 {
            return;
        }
        let Some(origin) = widget.compute_point(&root, &graphene::Point::new(0.0, 0.0)) else {
            original(snapshot);
            return;
        };

        let bar = root.has_css_class("bar-surface");
        let mut active = false;
        let mut is_workspace = false;
        let mut ancestor = widget.parent();
        while let Some(cur) = ancestor {
            if cur == root {
                break;
            }
            if cur.has_css_class("workspace") {
                is_workspace = true;
                if cur.has_css_class("active") {
                    active = true;
                }
            }
            ancestor = cur.parent();
        }

        let screen = self.screen_for_root(&root);
        let (palette, reflection) = {
            let inner = self.inner.borrow();
            let refl = if let Some(ref img) = inner.image {
                let pos = (
                    f64::from(origin.x()) + f64::from(width) / 2.0 + screen.left,
                    f64::from(origin.y()) + f64::from(height) / 2.0 + screen.top,
                );
                let (px, py) = cover_point((img.width, img.height), (screen.width, screen.height), pos);
                img.sample_rgb(px, py)
            } else {
                DEFAULT_REFLECTION
            };
            (inner.palette.clone(), refl)
        };

        let light = palette.is_light();
        let lum = 0.2126 * reflection.0 + 0.7152 * reflection.1 + 0.0722 * reflection.2;
        let effective_light = light || (lum > 0.50);
        let _ink = ink_colors(reflection, light, active);

        let parent = widget.parent();
        let is_clock = widget.has_css_class("clock-label")
            || parent
                .as_ref()
                .is_some_and(|p| p.has_css_class("clock-label"));
        let is_display_glyph = bar || is_icon || is_workspace || is_clock;

        if !is_display_glyph {
            let edge = if effective_light {
                gsk::Shadow::new(rgba(1.0, 1.0, 1.0, 0.85), 0.0, 0.8, 0.0)
            } else {
                gsk::Shadow::new(rgba(0.01, 0.04, 0.08, 0.75), 0.0, 0.8, 0.5)
            };
            snapshot.push_shadow(&[edge]);
            original(snapshot);
            snapshot.pop();
            return;
        }

        let (shadow, edge, glow) = if effective_light {
            (
                gsk::Shadow::new(rgba(0.02, 0.22, 0.45, 0.42), 0.0, 0.6, 0.9),
                gsk::Shadow::new(rgba(1.0, 1.0, 1.0, 0.95), 0.0, -0.5, 0.3),
                gsk::Shadow::new(rgba(0.20, 0.75, 1.0, 0.28), 0.0, 0.0, 2.6),
            )
        } else {
            (
                gsk::Shadow::new(rgba(0.01, 0.14, 0.36, 0.92), 0.0, 0.6, 1.0),
                gsk::Shadow::new(rgba(1.0, 1.0, 1.0, 0.88), 0.0, -0.5, 0.3),
                gsk::Shadow::new(rgba(0.36, 0.88, 1.0, 0.42), 0.0, 0.0, 3.0),
            )
        };

        snapshot.push_shadow(&[glow, shadow, edge]);
        snapshot.push_mask(gsk::MaskMode::Alpha);
        original(snapshot);
        snapshot.pop();

        let w_f = width as f32;
        let h_f = height as f32;
        let bounds = graphene::Rect::new(0.0, 0.0, w_f, h_f);
        let top = graphene::Point::new(0.0, 0.0);
        let bottom = graphene::Point::new(0.0, h_f);

        if active {
            if effective_light
                || (palette.theme == "y2k"
                    && matches!(palette.material.as_deref(), Some("y2k" | "y2k_v2")))
            {
                let stops = [
                    gsk::ColorStop::new(0.0, rgba(0.01, 0.12, 0.24, 1.0)),
                    gsk::ColorStop::new(0.48, rgba(0.03, 0.22, 0.38, 1.0)),
                    gsk::ColorStop::new(0.52, rgba(0.08, 0.38, 0.58, 1.0)),
                    gsk::ColorStop::new(1.0, rgba(0.02, 0.16, 0.28, 1.0)),
                ];
                snapshot.append_linear_gradient(&bounds, &top, &bottom, &stops);
            } else {
                let stops = [
                    gsk::ColorStop::new(0.00, rgba(1.00, 1.00, 1.00, 1.0)),
                    gsk::ColorStop::new(0.48, rgba(1.00, 1.00, 1.00, 1.0)),
                    gsk::ColorStop::new(0.52, rgba(0.94, 0.98, 1.00, 1.0)),
                    gsk::ColorStop::new(1.00, rgba(1.00, 1.00, 1.00, 1.0)),
                ];
                snapshot.append_linear_gradient(&bounds, &top, &bottom, &stops);
            }
        } else if effective_light {
            let stops = [
                gsk::ColorStop::new(0.0, rgba(0.02, 0.18, 0.34, 1.0)),
                gsk::ColorStop::new(0.46, rgba(0.06, 0.32, 0.54, 0.96)),
                gsk::ColorStop::new(0.52, rgba(0.01, 0.12, 0.24, 1.0)),
                gsk::ColorStop::new(1.0, rgba(0.08, 0.38, 0.62, 0.98)),
            ];
            snapshot.append_linear_gradient(&bounds, &top, &bottom, &stops);
        } else {
            let stops = [
                gsk::ColorStop::new(0.00, rgba(1.00, 1.00, 1.00, 1.0)),
                gsk::ColorStop::new(0.46, rgba(0.88, 0.98, 1.00, 0.98)),
                gsk::ColorStop::new(0.53, rgba(0.36, 0.80, 1.00, 0.96)),
                gsk::ColorStop::new(0.84, rgba(0.72, 0.95, 1.00, 0.98)),
                gsk::ColorStop::new(1.00, rgba(0.96, 1.00, 1.00, 1.0)),
            ];
            snapshot.append_linear_gradient(&bounds, &top, &bottom, &stops);
            if is_icon {
                let center = graphene::Point::new(w_f * 0.30, h_f * 0.25);
                let radial_stops = [
                    gsk::ColorStop::new(0.0, rgba(1.0, 1.0, 1.0, 0.82)),
                    gsk::ColorStop::new(0.4, rgba(0.90, 0.98, 1.0, 0.32)),
                    gsk::ColorStop::new(1.0, rgba(0.90, 0.98, 1.0, 0.0)),
                ];
                snapshot.append_radial_gradient(
                    &bounds,
                    &center,
                    w_f * 0.45,
                    0.0,
                    0.0,
                    1.0,
                    &radial_stops,
                );
            }
        }

        snapshot.pop();
        snapshot.pop();
    }
}

thread_local! {
    static SHARED_LIGHTING: Rc<Lighting> = Rc::new(Lighting::new());
}

/// Process-wide (GTK main-thread) shared lighting controller for bar inlay widgets.
pub fn shared_lighting() -> Rc<Lighting> {
    SHARED_LIGHTING.with(Rc::clone)
}

pub fn is_inlay_enabled(palette: &Palette) -> bool {
    if palette.is_y2k_air() {
        return false;
    }
    matches!(palette.theme.as_str(), "y2k" | "y2k_light")
        || matches!(
            palette.material.as_deref(),
            Some("y2k" | "y2k_v2" | "y2k_light")
        )
}

fn default_wallpaper_path() -> Option<PathBuf> {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .map(|h| h.join(".local/state/kanso/current-wallpaper"))
}

fn read_wallpaper_stamp(path: &Path) -> Option<WallpaperStamp> {
    let meta = std::fs::metadata(path).ok()?;
    let mtime_ns = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos() as i128)
        .unwrap_or(0);
    Some(WallpaperStamp {
        path: path.to_path_buf(),
        mtime_ns,
        size: meta.len(),
    })
}

fn rgba(r: f32, g: f32, b: f32, a: f32) -> RGBA {
    RGBA::new(r, g, b, a)
}

mod imp {
    use super::*;

    pub struct InlayLabel {
        pub(super) label: gtk4::Label,
        pub(super) lighting: RefCell<Rc<Lighting>>,
    }

    impl Default for InlayLabel {
        fn default() -> Self {
            Self {
                label: gtk4::Label::new(None),
                lighting: RefCell::new(shared_lighting()),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for InlayLabel {
        const NAME: &'static str = "KansoInlayLabel";
        type Type = super::InlayLabel;
        type ParentType = gtk4::Widget;

        fn class_init(klass: &mut Self::Class) {
            klass.set_layout_manager_type::<gtk4::BinLayout>();
        }
    }

    impl ObjectImpl for InlayLabel {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            self.label.set_parent(&*obj);
            self.lighting.borrow().bind(&*obj);
        }

        fn dispose(&self) {
            if self.label.parent().is_some() {
                self.label.unparent();
            }
        }
    }

    impl WidgetImpl for InlayLabel {
        fn snapshot(&self, snapshot: &gtk4::Snapshot) {
            let obj = self.obj();
            let lighting = Rc::clone(&self.lighting.borrow());
            lighting.paint(obj.upcast_ref(), snapshot, false, |target| {
                snapshot_child_text_safe(obj.upcast_ref(), &self.label, target);
            });
        }
    }

    pub struct InlayIcon {
        pub(super) image: gtk4::Image,
        pub(super) lighting: RefCell<Rc<Lighting>>,
    }

    impl Default for InlayIcon {
        fn default() -> Self {
            Self {
                image: gtk4::Image::new(),
                lighting: RefCell::new(shared_lighting()),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for InlayIcon {
        const NAME: &'static str = "KansoInlayIcon";
        type Type = super::InlayIcon;
        type ParentType = gtk4::Widget;

        fn class_init(klass: &mut Self::Class) {
            klass.set_layout_manager_type::<gtk4::BinLayout>();
        }
    }

    impl ObjectImpl for InlayIcon {
        fn constructed(&self) {
            self.parent_constructed();
            let obj = self.obj();
            self.image.set_parent(&*obj);
            self.lighting.borrow().bind(&*obj);
        }

        fn dispose(&self) {
            if self.image.parent().is_some() {
                self.image.unparent();
            }
        }
    }

    impl WidgetImpl for InlayIcon {
        fn snapshot(&self, snapshot: &gtk4::Snapshot) {
            let obj = self.obj();
            let lighting = Rc::clone(&self.lighting.borrow());
            lighting.paint(obj.upcast_ref(), snapshot, true, |target| {
                obj.snapshot_child(&self.image, target);
            });
        }
    }
}

glib::wrapper! {
    /// Wallpaper-tinted inlaid label widget for Y2K bar typography.
    pub struct InlayLabel(ObjectSubclass<imp::InlayLabel>)
        @extends gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl InlayLabel {
    pub fn new(text: Option<&str>) -> Self {
        let obj: Self = glib::Object::new();
        if let Some(label) = text {
            obj.imp().label.set_label(label);
        }
        obj
    }

    pub fn with_lighting(text: Option<&str>, lighting: Rc<Lighting>) -> Self {
        let obj: Self = glib::Object::new();
        *obj.imp().lighting.borrow_mut() = Rc::clone(&lighting);
        lighting.bind(&obj);
        if let Some(label) = text {
            obj.imp().label.set_label(label);
        }
        obj
    }

    pub fn inner(&self) -> &gtk4::Label {
        &self.imp().label
    }

    pub fn set_label(&self, text: &str) {
        self.imp().label.set_label(text);
    }

    pub fn label(&self) -> glib::GString {
        self.imp().label.label()
    }

    pub fn set_text(&self, text: &str) {
        self.imp().label.set_text(text);
    }

    pub fn text(&self) -> glib::GString {
        self.imp().label.text()
    }

    pub fn set_ellipsize(&self, mode: pango::EllipsizeMode) {
        self.imp().label.set_ellipsize(mode);
    }

    pub fn set_single_line_mode(&self, single_line_mode: bool) {
        self.imp().label.set_single_line_mode(single_line_mode);
    }

    pub fn set_xalign(&self, xalign: f32) {
        self.imp().label.set_xalign(xalign);
    }

    pub fn set_max_width_chars(&self, n_chars: i32) {
        self.imp().label.set_max_width_chars(n_chars);
    }

    pub fn set_width_chars(&self, n_chars: i32) {
        self.imp().label.set_width_chars(n_chars);
    }

    pub fn add_inner_css_class(&self, class_name: &str) {
        self.add_css_class(class_name);
        self.imp().label.add_css_class(class_name);
    }
}

glib::wrapper! {
    /// Wallpaper-tinted inlaid icon widget for Y2K bar icons.
    pub struct InlayIcon(ObjectSubclass<imp::InlayIcon>)
        @extends gtk4::Widget,
        @implements gtk4::Accessible, gtk4::Buildable, gtk4::ConstraintTarget;
}

impl InlayIcon {
    pub fn new() -> Self {
        glib::Object::new()
    }

    pub fn from_gicon(icon: &impl IsA<gio::Icon>) -> Self {
        let obj = Self::new();
        obj.imp().image.set_from_gicon(icon);
        obj
    }

    pub fn from_icon_name(icon_name: &str) -> Self {
        let obj = Self::new();
        obj.imp().image.set_icon_name(Some(icon_name));
        obj
    }

    pub fn with_lighting(lighting: Rc<Lighting>) -> Self {
        let obj: Self = glib::Object::new();
        *obj.imp().lighting.borrow_mut() = Rc::clone(&lighting);
        lighting.bind(&obj);
        obj
    }

    pub fn inner(&self) -> &gtk4::Image {
        &self.imp().image
    }

    pub fn set_from_gicon(&self, icon: &impl IsA<gio::Icon>) {
        self.imp().image.set_from_gicon(icon);
    }

    pub fn set_from_icon_name(&self, icon_name: Option<&str>) {
        self.imp().image.set_icon_name(icon_name);
    }

    pub fn set_pixel_size(&self, pixel_size: i32) {
        self.imp().image.set_pixel_size(pixel_size);
    }

    pub fn set_icon_size(&self, icon_size: gtk4::IconSize) {
        self.imp().image.set_icon_size(icon_size);
    }

    pub fn clear(&self) {
        self.imp().image.clear();
    }
}

impl Default for InlayIcon {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[test]
    fn cover_point_maps_center_and_clamps_edges() {
        // 192x192 image on 1920x1080 screen: scale = max(1920/192, 1080/192) = 10.0.
        // Vertical excess = (192*10 - 1080)/2 = 420 -> center y=540 maps to (540+420)/10 = 96.
        assert_eq!(
            cover_point((192, 192), (1920.0, 1080.0), (960.0, 540.0)),
            (96, 96)
        );
        // Out-of-bounds negative/oversized points clamp cleanly inside [0, limit - 1].
        assert_eq!(
            cover_point((192, 192), (1920.0, 1080.0), (-500.0, -500.0)),
            (0, 0)
        );
        assert_eq!(
            cover_point((192, 192), (1920.0, 1080.0), (5000.0, 5000.0)),
            (191, 191)
        );
        assert_eq!(cover_point((0, 10), (1920.0, 1080.0), (0.0, 0.0)), (0, 0));
    }

    #[test]
    fn y2k_inlay_enablement_and_palette_fg_safety() {
        let mut p = Palette::default();
        assert!(!is_inlay_enabled(&p));

        p.theme = "y2k".to_owned();
        assert!(is_inlay_enabled(&p));

        p.material = Some("y2k_air".to_owned());
        assert!(!is_inlay_enabled(&p));

        // Short/malformed fg never panics in light detection.
        p.fg = "#12".to_owned();
        assert!(!p.is_light());
    }

    #[test]
    fn ink_colors_switch_on_bright_reflection() {
        let (dark_face, _) = ink_colors((0.1, 0.1, 0.1), false, false);
        let (bright_face, _) = ink_colors((0.9, 0.9, 0.9), false, false);
        // Bright reflection triggers effective_light dark-ink branch.
        assert!(dark_face.0 > 0.7);
        assert!(bright_face.0 < 0.2);
    }

    #[test]
    fn box_blur_2pass_smooths_impulse_without_overflow() {
        let mut pixels = vec![[0u8, 0u8, 0u8]; 7 * 7];
        pixels[3 * 7 + 3] = [255, 128, 64];
        blur_rgb_box_2pass(&mut pixels, 7, 7, 2);
        assert!(pixels[3 * 7 + 3][0] < 255);
        assert!(pixels[3 * 7 + 3][0] > 0);
        assert!(pixels[3 * 7 + 2][0] > 0);
    }

    fn tree_has_text_node(node: &gsk::RenderNode) -> bool {
        if node.downcast_ref::<gsk::TextNode>().is_some() {
            return true;
        }
        if let Some(c) = node.downcast_ref::<gsk::ContainerNode>() {
            return c.children().iter().any(tree_has_text_node);
        }
        if let Some(t) = node.downcast_ref::<gsk::TransformNode>() {
            return tree_has_text_node(&t.child());
        }
        if let Some(s) = node.downcast_ref::<gsk::ShadowNode>() {
            return tree_has_text_node(&s.child());
        }
        if let Some(o) = node.downcast_ref::<gsk::OpacityNode>() {
            return tree_has_text_node(&o.child());
        }
        if let Some(c) = node.downcast_ref::<gsk::ClipNode>() {
            return tree_has_text_node(&c.child());
        }
        if let Some(c) = node.downcast_ref::<gsk::RoundedClipNode>() {
            return tree_has_text_node(&c.child());
        }
        false
    }

    /// Called from the crate's single GTK-thread display test so parallel
    /// `cargo test` never initializes GTK on two OS threads.
    pub(crate) fn assert_replace_text_nodes_damage_safe(display: &gdk4::Display) {
        let provider = gtk4::CssProvider::new();
        provider.load_from_string(
            r#"label.kanso-glyph-damage-test { font-family: "Adwaita Sans", sans-serif; font-size: 10pt; font-weight: 600; line-height: 1.3; color: #ffffff; }"#,
        );
        gtk4::style_context_add_provider_for_display(
            display,
            &provider,
            gtk4::STYLE_PROVIDER_PRIORITY_USER,
        );

        let mut renderers: Vec<(&str, gsk::Renderer)> = Vec::new();
        let cairo_r = gsk::CairoRenderer::new();
        if cairo_r.realize_for_display(display).is_ok() {
            renderers.push(("cairo", cairo_r.upcast()));
        }
        let gl_r = gsk::GLRenderer::new();
        if gl_r.realize_for_display(display).is_ok() {
            renderers.push(("gl", gl_r.upcast()));
        }
        if let Some(vk_type) = glib::Type::from_name("GskVulkanRenderer")
            && let Ok(vk_r) = glib::Object::with_type(vk_type).downcast::<gsk::Renderer>()
            && vk_r.realize_for_display(display).is_ok()
        {
            renderers.push(("vulkan", vk_r));
        }
        assert!(
            !renderers.is_empty(),
            "expected at least one GSK renderer to realize on active display"
        );

        let white = RGBA::new(1.0, 1.0, 1.0, 1.0);
        let shadow = gsk::Shadow::new(RGBA::new(0.0, 0.0, 0.0, 0.6), 0.0, 1.0, 2.0);
        let vp = graphene::Rect::new(0.0, 0.0, 80.0, 48.0);

        for digit in ["1", "2", "5", "7"] {
            let label = gtk4::Label::new(Some(digit));
            label.add_css_class("kanso-glyph-damage-test");
            let layout = label.layout();
            let mut iter = layout.iter();
            let baseline = iter.baseline() as f32 / pango::SCALE as f32;
            let run = iter.run_readonly().expect("glyph run");
            let font = run.item().analysis().font();
            let glyphs = run.glyph_string().clone();

            let make_text = |x: f32| -> gsk::RenderNode {
                gsk::TextNode::new(
                    &font,
                    &glyphs,
                    &white,
                    &graphene::Point::new(x, 10.0 + baseline),
                )
                .expect("text node")
                .upcast()
            };

            let raw_1 = make_text(10.0);
            let raw_2 = make_text(40.0);
            let raw_b1 = raw_1.bounds();

            let safe_1 = replace_text_nodes_with_cairo(&raw_1);
            let safe_2 = replace_text_nodes_with_cairo(&raw_2);
            assert!(safe_1.downcast_ref::<gsk::CairoNode>().is_some());
            assert!(!tree_has_text_node(&safe_1));
            let safe_b1 = safe_1.bounds();
            assert!(safe_b1.x() <= raw_b1.x() - GLYPH_BOUNDS_PAD + 0.01);
            assert!(safe_b1.y() <= raw_b1.y() - GLYPH_BOUNDS_PAD + 0.01);
            assert!(safe_b1.x() + safe_b1.width() >= raw_b1.x() + raw_b1.width() + GLYPH_BOUNDS_PAD - 0.01);
            assert!(safe_b1.y() + safe_b1.height() >= raw_b1.y() + raw_b1.height() + GLYPH_BOUNDS_PAD - 0.01);

            // Wrapper nodes (Transform + Shadow + Opacity + Container) must stay intact
            // while their inner TextNode leaves are replaced.
            let wrapped: gsk::RenderNode = gsk::ContainerNode::new(&[gsk::OpacityNode::new(
                gsk::TransformNode::new(
                    gsk::ShadowNode::new(&raw_1, std::slice::from_ref(&shadow)),
                    Some(&gsk::Transform::new().translate(&graphene::Point::new(2.0, 0.0))),
                ),
                0.85,
            )
            .upcast()])
            .upcast();
            let safe_wrapped = replace_text_nodes_with_cairo(&wrapped);
            assert!(!tree_has_text_node(&safe_wrapped));
            let container = safe_wrapped
                .downcast_ref::<gsk::ContainerNode>()
                .expect("preserved container");
            let children = container.children();
            let opacity = children[0]
                .downcast_ref::<gsk::OpacityNode>()
                .expect("preserved opacity");
            let opacity_child = opacity.child();
            let transform = opacity_child
                .downcast_ref::<gsk::TransformNode>()
                .expect("preserved transform");
            let transform_child = transform.child();
            let shadow_node = transform_child
                .downcast_ref::<gsk::ShadowNode>()
                .expect("preserved shadow");
            assert!(shadow_node.child().downcast_ref::<gsk::CairoNode>().is_some());

            // Simulate a persistent swapchain target across Frame 1 (x=10) -> Frame 2 (x=40)
            // updated strictly inside floor/ceil(old_bounds) U floor/ceil(new_bounds).
            for (rname, renderer) in &renderers {
                let render_rgba = |node: &gsk::RenderNode| -> (Vec<u8>, usize, i32, i32) {
                    let tex = renderer.render_texture(node, Some(&vp));
                    let mut dl = gdk4::TextureDownloader::new(&tex);
                    dl.set_format(gdk4::MemoryFormat::B8g8r8a8);
                    let (bytes, stride) = dl.download_bytes();
                    (bytes.as_ref().to_vec(), stride, tex.width(), tex.height())
                };
                let (mut fb, s1, w, h) = render_rgba(&safe_1);
                let (f2, s2, _, _) = render_rgba(&safe_2);

                let to_dmg = |b: graphene::Rect| -> (i32, i32, i32, i32) {
                    (
                        b.x().floor() as i32,
                        b.y().floor() as i32,
                        (b.x() + b.width()).ceil() as i32,
                        (b.y() + b.height()).ceil() as i32,
                    )
                };
                let d1 = to_dmg(safe_1.bounds());
                let d2 = to_dmg(safe_2.bounds());

                // Every painted pixel in Frame 1 must lie inside its declared damage rect.
                for y in 0..h {
                    for x in 0..w {
                        let a = fb[y as usize * s1 + x as usize * 4 + 3];
                        if a > 0 {
                            assert!(
                                x >= d1.0 && x < d1.2 && y >= d1.1 && y < d1.3,
                                "{rname}: digit {digit} painted pixel ({x},{y}) alpha={a} outside bounds {d1:?}"
                            );
                        }
                    }
                }

                // Repaint only the union of Frame 1 & Frame 2 damage rects; zero stale pixels may survive.
                for y in 0..h {
                    for x in 0..w {
                        let in_d1 = x >= d1.0 && x < d1.2 && y >= d1.1 && y < d1.3;
                        let in_d2 = x >= d2.0 && x < d2.2 && y >= d2.1 && y < d2.3;
                        if in_d1 || in_d2 {
                            let i = y as usize * s1 + x as usize * 4;
                            let j = y as usize * s2 + x as usize * 4;
                            fb[i..i + 4].copy_from_slice(&f2[j..j + 4]);
                        }
                        let a_fb = fb[y as usize * s1 + x as usize * 4 + 3];
                        let a_f2 = f2[y as usize * s2 + x as usize * 4 + 3];
                        assert_eq!(
                            a_fb, a_f2,
                            "{rname}: digit {digit} left stale pixel at ({x},{y}) after move"
                        );
                    }
                }
            }
        }

        for (_, renderer) in renderers {
            renderer.unrealize();
        }
        gtk4::style_context_remove_provider_for_display(display, &provider);
    }
}
