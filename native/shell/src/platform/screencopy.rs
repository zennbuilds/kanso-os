//! Native Wayland output capture via `zwlr_screencopy_manager_v1`.
//!
//! Frames are captured *before* any screenshot overlay is mapped, so the
//! compositor framebuffer is frozen exactly as the user last saw it and the
//! overlay can never capture itself. A `grim` subprocess fallback (invoked
//! with the same before-overlay ordering) covers compositors without the
//! screencopy global; the VM lab harness itself depends on guest `grim`, so
//! the package stays installed even though the user path prefers native
//! capture (see the screenshot row in `docs/ARCHITECTURE.md`).

use std::collections::HashMap;
use std::fs::File;
use std::io;
use std::os::fd::{AsFd, AsRawFd, FromRawFd};
use std::os::unix::fs::FileExt;
use std::process::Command;
use std::time::{Duration, Instant};

use wayland_client::backend::{ObjectId, WaylandError};
use wayland_client::globals::{GlobalListContents, registry_queue_init};
use wayland_client::protocol::{wl_buffer, wl_output, wl_registry, wl_shm, wl_shm_pool};
use wayland_client::{Connection, Dispatch, Proxy, QueueHandle, WEnum, delegate_noop};
use wayland_protocols_wlr::screencopy::v1::client::{
    zwlr_screencopy_frame_v1 as frame_proto,
    zwlr_screencopy_manager_v1 as screencopy_manager,
};

const MAX_FRAME_BYTES: u32 = 96 * 1024 * 1024;
const MAX_FRAME_SIDE: u32 = 16384;
const CAPTURE_DEADLINE: Duration = Duration::from_secs(3);
const POLL_SLICE: Duration = Duration::from_millis(50);

/// One captured output frame: tight RGBA8, top-down row order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RawFrame {
    pub connector: String,
    pub width: i32,
    pub height: i32,
    pub pixels: Vec<u8>,
    /// `wl_output` transform (0 = normal) reported for this output.
    pub transform: i32,
    /// True when the `grim` fallback produced this frame instead of the
    /// native screencopy protocol.
    pub via_grim: bool,
}

#[derive(Default)]
struct CaptureState {
    shm: Option<wl_shm::WlShm>,
    frames: HashMap<ObjectId, PendingFrame>,
    ready: Vec<RawFrame>,
    failed: Vec<ObjectId>,
    flipped: HashMap<ObjectId, bool>,
    output_info: HashMap<ObjectId, OutputInfo>,
}

struct PendingFrame {
    connector: String,
    transform: i32,
    format: Option<wl_shm::Format>,
    dimensions: (u32, u32, u32),
    buffer: Option<(wl_buffer::WlBuffer, File)>,
}

impl PendingFrame {
    fn finish(self, flipped: bool) -> Option<RawFrame> {
        let (buffer, file) = self.buffer?;
        buffer.destroy();
        let (width, height, stride) = self.dimensions;
        let mut source = vec![0u8; (stride * height) as usize];
        file.read_exact_at(&mut source, 0).ok()?;
        let pixels = convert_to_rgba(&source, width, height, stride, self.format?, flipped);
        Some(RawFrame {
            connector: self.connector,
            width: width as i32,
            height: height as i32,
            pixels,
            transform: self.transform,
            via_grim: false,
        })
    }

    fn discard(&mut self) {
        if let Some((buffer, _)) = self.buffer.take() {
            buffer.destroy();
        }
    }
}

#[derive(Default, Clone)]
struct OutputInfo {
    name: String,
    transform: i32,
}

/// Convert a wl_shm frame buffer to tight RGBA8 top-down pixels.
/// `Xrgb8888`/`Argb8888` store B,G,R,(A) in memory on little-endian;
/// `Xbgr8888`/`Abgr8888` store R,G,B,(A).
fn convert_to_rgba(
    source: &[u8],
    width: u32,
    height: u32,
    stride: u32,
    format: wl_shm::Format,
    flipped: bool,
) -> Vec<u8> {
    let swap_rb = matches!(format, wl_shm::Format::Xrgb8888 | wl_shm::Format::Argb8888);
    let has_alpha = matches!(format, wl_shm::Format::Argb8888 | wl_shm::Format::Abgr8888);
    let width = width as usize;
    let height = height as usize;
    let stride = stride as usize;
    let mut out = Vec::with_capacity(width * height * 4);
    for row in 0..height {
        let source_row = if flipped { height - 1 - row } else { row };
        let base = source_row * stride;
        for col in 0..width {
            let index = base + col * 4;
            let (b0, b1, b2, b3) = (
                source[index],
                source[index + 1],
                source[index + 2],
                source[index + 3],
            );
            let (r, g, b) = if swap_rb { (b2, b1, b0) } else { (b0, b1, b2) };
            let a = if has_alpha && b3 != 0 { b3 } else { 255 };
            out.extend([r, g, b, a]);
        }
    }
    out
}

impl Dispatch<wl_registry::WlRegistry, GlobalListContents> for CaptureState {
    fn event(
        _: &mut Self,
        _: &wl_registry::WlRegistry,
        _: wl_registry::Event,
        _: &GlobalListContents,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
    }
}
delegate_noop!(CaptureState: ignore wl_shm::WlShm);
delegate_noop!(CaptureState: ignore wl_shm_pool::WlShmPool);
delegate_noop!(CaptureState: ignore wl_buffer::WlBuffer);
delegate_noop!(CaptureState: ignore screencopy_manager::ZwlrScreencopyManagerV1);

impl Dispatch<wl_output::WlOutput, ()> for CaptureState {
    fn event(
        state: &mut Self,
        output: &wl_output::WlOutput,
        event: wl_output::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        let info = state.output_info.entry(output.id()).or_default();
        match event {
            wl_output::Event::Name { name } => info.name = name,
            wl_output::Event::Geometry { transform, .. } => {
                info.transform = match transform {
                    WEnum::Value(t) => t as u32 as i32,
                    WEnum::Unknown(_) => 0,
                };
            }
            _ => {}
        }
    }
}

impl Dispatch<frame_proto::ZwlrScreencopyFrameV1, ObjectId> for CaptureState {
    fn event(
        state: &mut Self,
        frame: &frame_proto::ZwlrScreencopyFrameV1,
        event: frame_proto::Event,
        _: &ObjectId,
        _: &Connection,
        qh: &QueueHandle<Self>,
    ) {
        use frame_proto::Event;
        let id = frame.id();
        match event {
            Event::Buffer {
                format: WEnum::Value(format),
                width,
                height,
                stride,
            } => {
                let valid = matches!(
                    format,
                    wl_shm::Format::Xrgb8888
                        | wl_shm::Format::Argb8888
                        | wl_shm::Format::Xbgr8888
                        | wl_shm::Format::Abgr8888
                ) && (1..=MAX_FRAME_SIDE).contains(&width)
                    && (1..=MAX_FRAME_SIDE).contains(&height)
                    && stride >= width.saturating_mul(4)
                    && stride.saturating_mul(height) <= MAX_FRAME_BYTES;
                if valid {
                    if let Some(pending) = state.frames.get_mut(&id) {
                        pending.format = Some(format);
                        pending.dimensions = (width, height, stride);
                    }
                    if let Some(shm) = &state.shm
                        && let Ok((buffer, file)) =
                            create_buffer(shm, qh, format, (width, height, stride))
                    {
                        frame.copy(&buffer);
                        if let Some(pending) = state.frames.get_mut(&id) {
                            pending.buffer = Some((buffer, file));
                        }
                    } else {
                        state.failed.push(id.clone());
                    }
                } else {
                    state.failed.push(id.clone());
                }
            }
            Event::Flags {
                flags: WEnum::Value(flags),
            } => {
                if let Some(pending) = state.frames.get_mut(&id) {
                    let _ = pending;
                    // Stash flip state on the pending frame via its buffer
                    // companion: reuse `transform` sign trick is fragile, so
                    // track separately below in `flipped` side map.
                    let flipped = flags.contains(frame_proto::Flags::YInvert);
                    state.flipped.insert(id, flipped);
                }
            }
            Event::Ready { .. } => {
                let flipped = state.flipped.remove(&id).unwrap_or(false);
                if let Some(pending) = state.frames.remove(&id)
                    && let Some(done) = pending.finish(flipped)
                {
                    state.ready.push(done);
                }
            }
            Event::Failed => {
                state.failed.push(id.clone());
                if let Some(mut pending) = state.frames.remove(&id) {
                    pending.discard();
                }
            }
            _ => {}
        }
    }
}

fn create_buffer(
    shm: &wl_shm::WlShm,
    qh: &QueueHandle<CaptureState>,
    format: wl_shm::Format,
    (width, height, stride): (u32, u32, u32),
) -> io::Result<(wl_buffer::WlBuffer, File)> {
    let size = stride * height;
    let fd = unsafe { libc::memfd_create(c"kanso-screenshot".as_ptr(), libc::MFD_CLOEXEC) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    let file = unsafe { File::from_raw_fd(fd) };
    file.set_len(u64::from(size))?;
    let pool = shm.create_pool(file.as_fd(), size as i32, qh, ());
    let buffer = pool.create_buffer(0, width as i32, height as i32, stride as i32, format, qh, ());
    pool.destroy();
    Ok((buffer, file))
}

fn would_block(error: &WaylandError) -> bool {
    matches!(error, WaylandError::Io(e) if e.kind() == io::ErrorKind::WouldBlock)
}

fn poll_wayland(fd: &mut libc::pollfd, timeout: Duration) -> io::Result<bool> {
    let result = unsafe { libc::poll(fd, 1, timeout.as_millis().max(1) as i32) };
    if result < 0 {
        let error = io::Error::last_os_error();
        if error.kind() == io::ErrorKind::Interrupted {
            return Ok(false);
        }
        return Err(error);
    }
    if fd.revents & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) != 0 {
        return Err(io::Error::new(io::ErrorKind::BrokenPipe, "Wayland connection closed"));
    }
    Ok(result > 0)
}

/// Capture a single output with the native protocol. Blocks the calling
/// thread for one compositor round-trip (tens of milliseconds warm); callers
/// invoke it before mapping any overlay surface.
pub fn capture_output_native(
    connector: Option<&str>,
) -> Result<RawFrame, Box<dyn std::error::Error>> {
    let connection = Connection::connect_to_env()?;
    let (globals, mut queue) = registry_queue_init::<CaptureState>(&connection)
        .map_err(|e| Box::<dyn std::error::Error>::from(format!("screencopy registry: {e}")))?;
    let qh = queue.handle();
    let manager: screencopy_manager::ZwlrScreencopyManagerV1 = globals.bind(&qh, 1..=1, ())?;
    let shm: wl_shm::WlShm = globals.bind(&qh, 1..=1, ())?;

    let advertised: Vec<(u32, u32)> = globals.contents().with_list(|list| {
        list.iter()
            .filter(|g| g.interface == "wl_output")
            .map(|g| (g.name, g.version.min(4)))
            .collect()
    });
    if advertised.is_empty() {
        return Err("no wl_output globals advertised".into());
    }

    let mut state = CaptureState {
        shm: Some(shm),
        ..Default::default()
    };
    let registry = globals.registry().clone();
    let mut bound: Vec<(wl_output::WlOutput, ObjectId)> = Vec::new();
    for (name, version) in advertised {
        let output: wl_output::WlOutput = registry.bind(name, version, &qh, ());
        bound.push((output.clone(), output.id()));
    }
    queue.roundtrip(&mut state)?;

    let target = pick_output(&bound, &state, connector);
    let Some((output, info)) = target else {
        return Err("no matching output for screencopy".into());
    };
    let frame = manager.capture_output(0, &output, &qh, output.id());
    state.frames.insert(
        frame.id(),
        PendingFrame {
            connector: info.name.clone(),
            transform: info.transform,
            format: None,
            dimensions: (0, 0, 0),
            buffer: None,
        },
    );
    queue.flush()?;

    let deadline = Instant::now() + CAPTURE_DEADLINE;
    loop {
        queue.dispatch_pending(&mut state)?;
        if let Some(done) = state.ready.first() {
            return Ok(done.clone());
        }
        if !state.failed.is_empty() || state.frames.is_empty() {
            return Err("screencopy frame failed or used an unsupported format".into());
        }
        let write_blocked = match queue.flush() {
            Ok(()) => false,
            Err(error) if would_block(&error) => true,
            Err(error) => return Err(Box::new(error)),
        };
        let Some(left) = deadline.checked_duration_since(Instant::now()) else {
            return Err("screencopy timed out".into());
        };
        let Some(read) = queue.prepare_read() else {
            continue;
        };
        let mut fd = libc::pollfd {
            fd: queue.as_fd().as_raw_fd(),
            events: libc::POLLIN | if write_blocked { libc::POLLOUT } else { 0 },
            revents: 0,
        };
        if poll_wayland(&mut fd, left.min(POLL_SLICE))?
            && fd.revents & libc::POLLIN != 0
            && let Err(error) = read.read()
            && !would_block(&error)
        {
            return Err(Box::new(error));
        }
    }
}

fn pick_output(
    bound: &[(wl_output::WlOutput, ObjectId)],
    state: &CaptureState,
    connector: Option<&str>,
) -> Option<(wl_output::WlOutput, OutputInfo)> {
    let info_of = |id: &ObjectId| {
        state
            .output_info
            .get(id)
            .cloned()
            .unwrap_or_default()
    };
    if let Some(wanted) = connector {
        if let Some((output, id)) = bound
            .iter()
            .find(|(_, id)| info_of(id).name == wanted)
        {
            return Some((output.clone(), info_of(id)));
        }
        // Names only arrive with wl_output v4; without them a single-output
        // setup is unambiguous, anything else falls back to grim upstream.
        if bound.len() == 1 {
            let (output, id) = &bound[0];
            return Some((output.clone(), info_of(id)));
        }
        return None;
    }
    bound.first().map(|(output, id)| (output.clone(), info_of(id)))
}

/// Capture `connector` natively, falling back to `grim` on any failure.
pub fn capture_output(connector: &str) -> Result<RawFrame, Box<dyn std::error::Error>> {
    match capture_output_native(Some(connector)) {
        Ok(mut frame) => {
            if frame.connector.is_empty() {
                frame.connector = connector.to_string();
            }
            Ok(frame)
        }
        Err(native_error) => {
            eprintln!("Native screencopy failed ({native_error}); falling back to grim");
            capture_output_grim(connector)
        }
    }
}

/// Capture every requested output (native per output, grim fallback).
pub fn capture_outputs(connectors: &[String]) -> Result<Vec<RawFrame>, Box<dyn std::error::Error>> {
    if connectors.is_empty() {
        return Err("no outputs to capture".into());
    }
    let mut frames = Vec::with_capacity(connectors.len());
    for connector in connectors {
        frames.push(capture_output(connector)?);
    }
    Ok(frames)
}

/// `grim -o <connector> -` fallback with before-overlay ordering.
pub fn capture_output_grim(connector: &str) -> Result<RawFrame, Box<dyn std::error::Error>> {
    let output = Command::new("grim").args(["-o", connector, "-"]).output()?;
    if !output.status.success() {
        return Err(format!(
            "grim failed for output {connector}: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        )
        .into());
    }
    frame_from_png(&output.stdout, connector)
}

fn frame_from_png(png: &[u8], connector: &str) -> Result<RawFrame, Box<dyn std::error::Error>> {
    let stream = gio::MemoryInputStream::from_bytes(&glib::Bytes::from(png));
    let pixbuf = gdk_pixbuf::Pixbuf::from_stream(&stream, gio::Cancellable::NONE)?;
    let width = pixbuf.width();
    let height = pixbuf.height();
    let rowstride = pixbuf.rowstride();
    let has_alpha = pixbuf.has_alpha();
    let bytes = pixbuf.read_pixel_bytes();
    let raw = bytes.as_ref();
    let channels: i32 = if has_alpha { 4 } else { 3 };
    let mut pixels = Vec::with_capacity((width * height * 4) as usize);
    for y in 0..height {
        let row_start = (y * rowstride) as usize;
        for x in 0..width {
            let index = row_start + (x * channels) as usize;
            if has_alpha {
                pixels.extend_from_slice(&raw[index..index + 4]);
            } else {
                pixels.extend_from_slice(&raw[index..index + 3]);
                pixels.push(255);
            }
        }
    }
    Ok(RawFrame {
        connector: connector.to_string(),
        width,
        height,
        pixels,
        transform: 0,
        via_grim: true,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_shm_formats_and_y_inversion() {
        // 2x2 Xrgb8888 (memory B,G,R,x), flipped rows.
        let mut source = Vec::new();
        source.extend([0, 0, 255, 0, 0, 255, 0, 0]); // bottom row: red, green
        source.extend([255, 0, 0, 0, 255, 255, 255, 0]); // top row: blue, white
        let rgba = convert_to_rgba(&source, 2, 2, 8, wl_shm::Format::Xrgb8888, true);
        assert_eq!(
            rgba,
            vec![
                0, 0, 255, 255, 255, 255, 255, 255,
                255, 0, 0, 255, 0, 255, 0, 255,
            ]
        );

        // Xbgr8888 (memory R,G,B,x) needs no swap.
        let source = [10u8, 20, 30, 0, 40, 50, 60, 0];
        let rgba = convert_to_rgba(&source, 2, 1, 8, wl_shm::Format::Xbgr8888, false);
        assert_eq!(rgba, vec![10, 20, 30, 255, 40, 50, 60, 255]);
    }

    #[test]
    fn decodes_24bit_rgb_png_without_alpha_channel() {
        // 3x1 opaque RGB (3 bytes/pixel) PNG must not index with stride 4.
        let rgb = [10u8, 20, 30, 40, 50, 60, 70, 80, 90];
        let pixbuf = gdk_pixbuf::Pixbuf::from_bytes(
            &glib::Bytes::from(&rgb),
            gdk_pixbuf::Colorspace::Rgb,
            false,
            8,
            3,
            1,
            9,
        );
        let png = pixbuf.save_to_bufferv("png", &[]).expect("encode 24-bit png");
        let frame = frame_from_png(&png, "eDP-1").expect("decode 24-bit png");
        assert_eq!((frame.width, frame.height), (3, 1));
        assert_eq!(
            frame.pixels,
            vec![10, 20, 30, 255, 40, 50, 60, 255, 70, 80, 90, 255]
        );
    }
}
