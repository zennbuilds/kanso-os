//! Hyprland's shortcut events and one-shot window previews.

use std::collections::HashMap;
use std::fs::File;
use std::io;
use std::os::fd::{AsFd, AsRawFd, FromRawFd};
use std::os::unix::fs::FileExt;
use std::time::{Duration, Instant};

use wayland_client::backend::{ObjectId, WaylandError};
use wayland_client::globals::{GlobalListContents, registry_queue_init};
use wayland_client::protocol::{wl_buffer, wl_registry, wl_shm, wl_shm_pool};
use wayland_client::{Connection, Dispatch, EventQueue, Proxy, QueueHandle, WEnum, delegate_noop};
use wayland_protocols_hyprland::global_shortcuts::v1::client::{
    hyprland_global_shortcut_v1 as shortcut,
    hyprland_global_shortcuts_manager_v1 as shortcuts_manager,
};
use wayland_protocols_hyprland::toplevel_export::v1::client::{
    hyprland_toplevel_export_frame_v1 as export_frame,
    hyprland_toplevel_export_manager_v1 as export_manager,
};

use crate::state::switcher::capture_handle;

const APP_ID: &str = "org.kanso_os.WindowSwitcher";
const MAX_FRAME_BYTES: u32 = 68 * 1024 * 1024;
const MAX_FRAME_SIDE: u32 = 16384;
const MAX_PREVIEW_WIDTH: u32 = 660;
const MAX_PREVIEW_HEIGHT: u32 = 420;
const CAPTURE_BATCH: usize = 4;
const CAPTURE_DEADLINE: Duration = Duration::from_millis(280);
const POLL_SLICE: Duration = Duration::from_millis(40);

fn would_block(error: &WaylandError) -> bool {
    matches!(error, WaylandError::Io(error) if error.kind() == io::ErrorKind::WouldBlock)
}

fn poll_wayland(fd: &mut libc::pollfd, timeout: Duration) -> io::Result<bool> {
    // The descriptor comes from the live Wayland connection and remains
    // borrowed by the event queue throughout poll.
    let result = unsafe { libc::poll(fd, 1, timeout.as_millis().max(1) as i32) };
    if result < 0 {
        let error = io::Error::last_os_error();
        return if error.kind() == io::ErrorKind::Interrupted {
            Ok(false)
        } else {
            Err(error)
        };
    }
    if fd.revents & (libc::POLLERR | libc::POLLHUP | libc::POLLNVAL) != 0 {
        return Err(io::Error::new(
            io::ErrorKind::BrokenPipe,
            "Wayland connection closed",
        ));
    }
    Ok(result > 0)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Shortcut {
    Forward,
    Backward,
    Finish,
    Cancel,
}

#[derive(Clone, Copy)]
enum Binding {
    Dispatch(Shortcut),
    Modifier,
}

impl Binding {
    fn event(self, event: shortcut::Event) -> Option<Shortcut> {
        match (self, event) {
            (Self::Modifier, shortcut::Event::Released { .. })
            | (
                Self::Dispatch(Shortcut::Finish),
                shortcut::Event::Pressed { .. } | shortcut::Event::Released { .. },
            ) => Some(Shortcut::Finish),
            (Self::Dispatch(action), shortcut::Event::Pressed { .. }) => Some(action),
            _ => None,
        }
    }
}

#[derive(Default)]
struct InputEvents(Vec<Shortcut>);

impl Dispatch<wl_registry::WlRegistry, GlobalListContents> for InputEvents {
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
delegate_noop!(InputEvents: ignore shortcuts_manager::HyprlandGlobalShortcutsManagerV1);

impl Dispatch<shortcut::HyprlandGlobalShortcutV1, Binding> for InputEvents {
    fn event(
        state: &mut Self,
        _: &shortcut::HyprlandGlobalShortcutV1,
        event: shortcut::Event,
        binding: &Binding,
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        if let Some(action) = binding.event(event) {
            state.0.push(action);
        }
    }
}

pub struct ShortcutEvents {
    queue: EventQueue<InputEvents>,
    state: InputEvents,
}

impl ShortcutEvents {
    pub fn connect() -> Result<Self, Box<dyn std::error::Error>> {
        let connection = Connection::connect_to_env()?;
        let (globals, mut queue) = registry_queue_init(&connection)?;
        let qh = queue.handle();
        let manager: shortcuts_manager::HyprlandGlobalShortcutsManagerV1 =
            globals.bind(&qh, 1..=1, ())?;
        for (id, description, binding) in [
            (
                "forward",
                "Switch to the next window",
                Binding::Dispatch(Shortcut::Forward),
            ),
            (
                "backward",
                "Switch to the previous window",
                Binding::Dispatch(Shortcut::Backward),
            ),
            (
                "finish",
                "Accept the selected window",
                Binding::Dispatch(Shortcut::Finish),
            ),
            (
                "cancel",
                "Dismiss the window switcher",
                Binding::Dispatch(Shortcut::Cancel),
            ),
            ("modifier", "Track the switcher modifier", Binding::Modifier),
        ] {
            manager.register_shortcut(
                id.into(),
                APP_ID.into(),
                description.into(),
                String::new(),
                &qh,
                binding,
            );
        }
        let mut state = InputEvents::default();
        queue.roundtrip(&mut state)?;
        Ok(Self { queue, state })
    }

    pub fn dispatch(&mut self) -> Result<Vec<Shortcut>, Box<dyn std::error::Error>> {
        if self.state.0.is_empty() {
            self.queue.blocking_dispatch(&mut self.state)?;
        }
        Ok(std::mem::take(&mut self.state.0))
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct PreviewKey {
    pub address: String,
    pub stable_id: String,
}

pub struct Thumbnail {
    pub key: PreviewKey,
    pub width: i32,
    pub height: i32,
    pub pixels: Vec<u8>,
}

#[derive(Default)]
struct CaptureEvents {
    shm: Option<wl_shm::WlShm>,
    frames: HashMap<ObjectId, PendingFrame>,
    ready: Vec<Thumbnail>,
}

struct PendingFrame {
    key: PreviewKey,
    format: Option<wl_shm::Format>,
    dimensions: (u32, u32, u32),
    buffer: Option<(wl_buffer::WlBuffer, File)>,
    flipped: bool,
}

impl PendingFrame {
    fn finish(self) -> Option<Thumbnail> {
        let (buffer, file) = self.buffer?;
        buffer.destroy();
        let (width, height, stride) = self.dimensions;
        let mut source = vec![0; (stride * height) as usize];
        file.read_exact_at(&mut source, 0).ok()?;
        let (width, height, pixels) =
            preview_pixels(&source, width, height, stride, self.format?, self.flipped);
        Some(Thumbnail {
            key: self.key,
            width: width as i32,
            height: height as i32,
            pixels,
        })
    }

    fn discard(self) {
        if let Some((buffer, _)) = self.buffer {
            buffer.destroy();
        }
    }
}

fn preview_pixels(
    source: &[u8],
    width: u32,
    height: u32,
    stride: u32,
    format: wl_shm::Format,
    flipped: bool,
) -> (u32, u32, Vec<u8>) {
    let divisor = (width as f64 / MAX_PREVIEW_WIDTH as f64)
        .max(height as f64 / MAX_PREVIEW_HEIGHT as f64)
        .max(1.0);
    let target_width = ((width as f64 / divisor).round() as u32).max(1);
    let target_height = ((height as f64 / divisor).round() as u32).max(1);
    let mut pixels = Vec::with_capacity((target_width * target_height * 4) as usize);
    let swap = matches!(format, wl_shm::Format::Xbgr8888 | wl_shm::Format::Abgr8888);
    // Average four subpixel samples to keep fine text legible when a large
    // window is reduced to a small card. Ignore the unused SHM alpha byte.
    for y in 0..target_height {
        let source_y = |offset| {
            let row = (4 * y + offset) * height / (4 * target_height);
            if flipped { height - 1 - row } else { row }
        };
        let rows = [source_y(1u32), source_y(3u32)];
        for x in 0..target_width {
            let mut channels = [0u16; 3];
            for row in rows {
                for offset in [1, 3] {
                    let col = (4 * x + offset) * width / (4 * target_width);
                    let index = (row * stride + col * 4) as usize;
                    for (channel, byte) in channels.iter_mut().zip(&source[index..index + 3]) {
                        *channel += u16::from(*byte);
                    }
                }
            }
            if swap {
                channels.swap(0, 2);
            }
            pixels.extend([
                (channels[0] / 4) as u8,
                (channels[1] / 4) as u8,
                (channels[2] / 4) as u8,
                255,
            ]);
        }
    }
    (target_width, target_height, pixels)
}

impl Dispatch<wl_registry::WlRegistry, GlobalListContents> for CaptureEvents {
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
delegate_noop!(CaptureEvents: ignore wl_shm::WlShm);
delegate_noop!(CaptureEvents: ignore wl_shm_pool::WlShmPool);
delegate_noop!(CaptureEvents: ignore wl_buffer::WlBuffer);
delegate_noop!(CaptureEvents: ignore export_manager::HyprlandToplevelExportManagerV1);

impl Dispatch<export_frame::HyprlandToplevelExportFrameV1, PreviewKey> for CaptureEvents {
    fn event(
        state: &mut Self,
        frame: &export_frame::HyprlandToplevelExportFrameV1,
        event: export_frame::Event,
        key: &PreviewKey,
        _: &Connection,
        qh: &QueueHandle<Self>,
    ) {
        use export_frame::Event;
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
                if valid && let Some(pending) = state.frames.get_mut(&id) {
                    pending.format = Some(format);
                    pending.dimensions = (width, height, stride);
                }
            }
            Event::BufferDone => {
                let Some(pending) = state.frames.get_mut(&id) else {
                    return;
                };
                if let (Some(shm), Some(format)) = (&state.shm, pending.format)
                    && let Ok((buffer, file)) = create_buffer(shm, qh, format, pending.dimensions)
                {
                    frame.copy(&buffer, 1);
                    pending.buffer = Some((buffer, file));
                } else {
                    frame.destroy();
                    state.frames.remove(&id);
                }
            }
            Event::Flags {
                flags: WEnum::Value(flags),
            } => {
                if let Some(pending) = state.frames.get_mut(&id) {
                    pending.flipped = flags.contains(export_frame::Flags::YInvert);
                }
            }
            Event::Ready { .. } => {
                frame.destroy();
                if let Some(thumbnail) = state.frames.remove(&id).and_then(PendingFrame::finish) {
                    debug_assert_eq!(&thumbnail.key, key);
                    state.ready.push(thumbnail);
                }
            }
            Event::Failed => {
                frame.destroy();
                if let Some(pending) = state.frames.remove(&id) {
                    pending.discard();
                }
            }
            _ => {}
        }
    }
}

fn create_buffer(
    shm: &wl_shm::WlShm,
    qh: &QueueHandle<CaptureEvents>,
    format: wl_shm::Format,
    (width, height, stride): (u32, u32, u32),
) -> io::Result<(wl_buffer::WlBuffer, File)> {
    let size = stride * height;
    let fd = unsafe { libc::memfd_create(c"kanso-window-preview".as_ptr(), libc::MFD_CLOEXEC) };
    if fd < 0 {
        return Err(io::Error::last_os_error());
    }
    // The kernel returned a new descriptor, which is transferred to File.
    let file = unsafe { File::from_raw_fd(fd) };
    file.set_len(u64::from(size))?;
    let pool = shm.create_pool(file.as_fd(), size as i32, qh, ());
    let buffer = pool.create_buffer(
        0,
        width as i32,
        height as i32,
        stride as i32,
        format,
        qh,
        (),
    );
    pool.destroy();
    Ok((buffer, file))
}

pub struct PreviewCapture {
    manager: export_manager::HyprlandToplevelExportManagerV1,
    queue: EventQueue<CaptureEvents>,
    state: CaptureEvents,
}

impl PreviewCapture {
    pub fn connect() -> Result<Self, Box<dyn std::error::Error>> {
        let connection = Connection::connect_to_env()?;
        let (globals, queue) = registry_queue_init(&connection)?;
        let qh = queue.handle();
        let manager = globals.bind(&qh, 2..=2, ())?;
        let shm = globals.bind(&qh, 1..=1, ())?;
        Ok(Self {
            manager,
            queue,
            state: CaptureEvents {
                shm: Some(shm),
                ..Default::default()
            },
        })
    }

    /// The caller runs this off the UI thread and supplies windows in display priority.
    pub fn capture(
        &mut self,
        windows: &[PreviewKey],
        is_current: impl Fn() -> bool,
        mut on_thumbnail: impl FnMut(Thumbnail),
    ) -> Result<(), Box<dyn std::error::Error>> {
        let qh = self.queue.handle();
        for batch in windows.chunks(CAPTURE_BATCH) {
            if !is_current() {
                break;
            }
            let frames: Vec<_> = batch
                .iter()
                .filter_map(|key| {
                    let handle = capture_handle(&key.address)?;
                    let frame = self.manager.capture_toplevel(0, handle, &qh, key.clone());
                    self.state.frames.insert(
                        frame.id(),
                        PendingFrame {
                            key: key.clone(),
                            format: None,
                            dimensions: (0, 0, 0),
                            buffer: None,
                            flipped: false,
                        },
                    );
                    Some(frame)
                })
                .collect();
            let deadline = Instant::now() + CAPTURE_DEADLINE;
            while !self.state.frames.is_empty() && is_current() {
                self.queue.dispatch_pending(&mut self.state)?;
                for thumbnail in self.state.ready.drain(..) {
                    on_thumbnail(thumbnail);
                }
                let write_blocked = match self.queue.flush() {
                    Ok(()) => false,
                    Err(error) if would_block(&error) => true,
                    Err(error) => return Err(error.into()),
                };
                if self.state.frames.is_empty() {
                    break;
                }
                let Some(left) = deadline.checked_duration_since(Instant::now()) else {
                    break;
                };
                let Some(read) = self.queue.prepare_read() else {
                    continue;
                };
                let mut fd = libc::pollfd {
                    fd: self.queue.as_fd().as_raw_fd(),
                    events: libc::POLLIN | if write_blocked { libc::POLLOUT } else { 0 },
                    revents: 0,
                };
                if poll_wayland(&mut fd, left.min(POLL_SLICE))?
                    && fd.revents & libc::POLLIN != 0
                    && let Err(error) = read.read()
                    && !would_block(&error)
                {
                    return Err(error.into());
                }
            }
            for frame in frames {
                if let Some(pending) = self.state.frames.remove(&frame.id()) {
                    frame.destroy();
                    pending.discard();
                }
            }
            if let Err(error) = self.queue.flush()
                && !would_block(&error)
            {
                return Err(error.into());
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_both_compositor_release_encodings_and_ignores_observed_key_down() {
        let pressed = || shortcut::Event::Pressed {
            tv_sec_hi: 0,
            tv_sec_lo: 0,
            tv_nsec: 0,
        };
        let released = || shortcut::Event::Released {
            tv_sec_hi: 0,
            tv_sec_lo: 0,
            tv_nsec: 0,
        };
        let explicit_release = Binding::Dispatch(Shortcut::Finish);
        assert_eq!(explicit_release.event(pressed()), Some(Shortcut::Finish));
        assert_eq!(explicit_release.event(released()), Some(Shortcut::Finish));
        assert_eq!(Binding::Modifier.event(pressed()), None);
        assert_eq!(Binding::Modifier.event(released()), Some(Shortcut::Finish));
        assert_eq!(Binding::Dispatch(Shortcut::Forward).event(released()), None);
    }

    #[test]
    fn thumbnail_pixels_respect_padding_channel_order_and_y_inversion() {
        let source = [250, 120, 80, 0, 255, 255, 255, 255, 2, 4, 6, 0, 0, 0, 0, 0];
        assert_eq!(
            preview_pixels(&source, 1, 2, 8, wl_shm::Format::Xbgr8888, true),
            (1, 2, vec![6, 4, 2, 255, 80, 120, 250, 255]),
        );
    }
}
