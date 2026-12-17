//! Warm keyboard window switcher with on-demand previews.

use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::path::Path;
use std::rc::{Rc, Weak};
use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{Sender, channel};
use std::thread;
use std::time::{Duration, Instant};

use gdk4::prelude::*;
use gtk4::prelude::*;
use gtk4_layer_shell::{KeyboardMode, Layer, LayerShell};

use crate::config::css::chrome_background;
use crate::config::preferences::ShellPreferences;
use crate::config::theme::{Palette, contrast_ink, rgba_css};
use crate::config::typography::{bar_font, css_font_props, register_global};
use crate::platform::hyprland::{
    HyprActiveWindow, HyprClient, HyprEventListener, HyprSnapshot, HyprlandClient, WorkspaceRef,
};
use crate::platform::layer::{
    EdgeAnchors, EdgeMargins, LayerConfig, find_gdk_monitor, init_layer_window,
};
use crate::platform::paths::RepoPaths;
use crate::platform::switcher_wayland::{
    PreviewCapture, PreviewKey, Shortcut, ShortcutEvents, Thumbnail,
};
use crate::state::switcher::{
    Direction, Selection, SwitcherConfig, SwitcherLayout, ordered_clients, selector,
};
use crate::ui::motion::{MotionPolicy, bind_reduced_motion_class};

mod gallery;
mod orientation;
use gallery::{Gallery, GalleryStage};

const PREVIEW_INTERVAL: Duration = Duration::from_millis(250);
const PREVIEW_TTL: Duration = Duration::from_secs(45);
const PREVIEW_LIMIT: usize = 24;
const GRID_GAP: i32 = 24;
const GRID_PADDING: i32 = 17;
const GRID_SELECTED_SCALE: f64 = 1.035;
const GRID_ZOOM_MS: u32 = 120;
const CARD_CHROME_WIDTH: i32 = 20;
const WORKSPACE_BADGE_WIDTH: i32 = 44;
const WORKSPACE_BADGE_HEIGHT: i32 = 26;
const CAPTION_HEIGHT: i32 = WORKSPACE_BADGE_HEIGHT + 4;
const CARD_CHROME_HEIGHT: i32 = CAPTION_HEIGHT + 8 + 20;
const PANEL_GUTTER: i32 = 32;

thread_local! {
    static ACTIVE_SWITCHER: RefCell<Weak<Switcher>> = const { RefCell::new(Weak::new()) };
}

fn on_main(action: impl FnOnce(&Rc<Switcher>) + Send + 'static) {
    glib::MainContext::default().spawn(async move {
        if let Some(switcher) = ACTIVE_SWITCHER.with(|current| current.borrow().upgrade()) {
            action(&switcher);
        }
    });
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Grid {
    columns: usize,
    rows: usize,
    card: CardSize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct CardSize {
    width: i32,
    preview_height: i32,
}

impl Grid {
    fn fit(count: usize, width: i32, height: i32) -> Self {
        let width = (width - 2 * PANEL_GUTTER).max(96);
        let available_columns =
            ((width + GRID_GAP) / (180 + CARD_CHROME_WIDTH + GRID_GAP)).clamp(1, 4) as usize;
        let columns = match count {
            1..=3 => count,
            4 => 2,
            5..=9 => 3,
            _ => 4,
        }
        .min(available_columns);
        let card_width = (((width - GRID_GAP * (columns as i32 - 1)) / columns as i32)
            - CARD_CHROME_WIDTH)
            .min(if count <= 2 { 302 } else { 252 });
        let preview_height = (card_width * 9 / 16).min((height - 122).max(48));
        let rows = ((height - 60) / (preview_height + CARD_CHROME_HEIGHT + GRID_GAP)).clamp(1, 3);
        Self {
            columns,
            rows: rows as usize,
            card: CardSize {
                width: card_width,
                preview_height,
            },
        }
    }

    fn page_size(self) -> usize {
        self.columns * self.rows
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Viewport {
    Grid(Grid),
    Gallery(Gallery),
}

struct Card {
    key: PreviewKey,
    tile: gtk4::Overlay,
    button: gtk4::Button,
    close: gtk4::Button,
    scrim: gtk4::Box,
    title: gtk4::Label,
    caption: gtk4::Box,
    workspace_badge: gtk4::Overlay,
    workspace: gtk4::Label,
    card_width: i32,
    picture: gtk4::Picture,
    fallback: gtk4::Image,
}

impl Card {
    fn set_badge_at_start(&self, at_start: bool) {
        let badge_is_first =
            self.caption.first_child().as_ref() == Some(self.workspace_badge.upcast_ref());
        if badge_is_first == at_start {
            return;
        }
        self.caption.reorder_child_after(
            &self.workspace_badge,
            if at_start { None } else { Some(&self.title) },
        );
    }

    fn set_preview(&self, preview: Option<&gdk4::MemoryTexture>) {
        if self.picture.paintable().as_ref() == preview.map(|texture| texture.upcast_ref()) {
            return;
        }
        self.picture.set_paintable(preview);
        self.picture.set_visible(preview.is_some());
        self.fallback.set_visible(preview.is_none());
    }

    fn describe(&self, title: &str, workspace: &WorkspaceRef) {
        let space = workspace
            .name
            .strip_prefix("special:")
            .unwrap_or(&workspace.name);
        let marker = if space.is_empty() && workspace.id > 0 {
            workspace.id.to_string()
        } else {
            space.to_owned()
        };
        if self.title.label() == title && self.workspace.label() == marker {
            return;
        }
        self.title.set_label(title);
        self.workspace.set_label(&marker);
        self.workspace_badge.set_size_request(
            workspace_badge_width(self.card_width, &marker),
            WORKSPACE_BADGE_HEIGHT,
        );
        if marker.is_empty() {
            self.workspace_badge.add_css_class("empty");
        } else {
            self.workspace_badge.remove_css_class("empty");
        }
        let label = if marker.is_empty() {
            title.to_owned()
        } else {
            format!("{title}, workspace {marker}")
        };
        self.button
            .update_property(&[gtk4::accessible::Property::Label(&label)]);
        self.close
            .update_property(&[gtk4::accessible::Property::Label(&format!("Close {title}"))]);
    }
}

struct CachedPreview {
    texture: gdk4::MemoryTexture,
    captured: Instant,
}

enum Command {
    Focus(u64, HyprClient),
    Close(HyprClient),
}

struct CaptureBatch {
    generation: u64,
    keys: Vec<PreviewKey>,
}

struct Switcher {
    paths: RepoPaths,
    display: gdk4::Display,
    loop_: glib::MainLoop,
    window: gtk4::Window,
    panel: gtk4::Box,
    rows: gtk4::Box,
    _motion: MotionPolicy,
    css: gtk4::CssProvider,
    appearance: RefCell<Option<(Palette, ShellPreferences)>>,
    config_monitors: RefCell<Vec<gio::FileMonitor>>,
    icons: HashMap<String, gio::Icon>,
    config: RefCell<SwitcherConfig>,
    snapshot: RefCell<HyprSnapshot>,
    gesture: RefCell<Option<Selection>>,
    cards: RefCell<Vec<Rc<Card>>>,
    gallery: RefCell<Option<Rc<GalleryStage>>>,
    viewport: Cell<Option<Viewport>>,
    previews: RefCell<HashMap<PreviewKey, CachedPreview>>,
    page_generation: Arc<AtomicU64>,
    preview_timer: RefCell<Option<glib::SourceId>>,
    preview_pending: Cell<bool>,
    capture_active: Cell<bool>,
    capture: Sender<CaptureBatch>,
    command: Sender<Command>,
    focus_serial: Cell<u64>,
    pending_focus: RefCell<Option<(u64, String, Instant)>>,
    failed: Cell<bool>,
}

impl Switcher {
    fn new(
        paths: RepoPaths,
        display: gdk4::Display,
        loop_: glib::MainLoop,
        capture: Sender<CaptureBatch>,
        command: Sender<Command>,
    ) -> Rc<Self> {
        let window = gtk4::Window::builder()
            .title("Switch windows")
            .decorated(false)
            .build();
        let layer = LayerConfig {
            namespace: "kanso-window-switcher".into(),
            layer: Layer::Overlay,
            anchors: EdgeAnchors {
                top: true,
                right: true,
                bottom: true,
                left: true,
            },
            margins: EdgeMargins::default(),
            keyboard_mode: KeyboardMode::Exclusive,
            exclusive_zone: -1,
        };
        init_layer_window(&window, None, &layer);
        window.add_css_class("kanso-switcher-window");

        let overlay = gtk4::Overlay::new();
        let backdrop = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        backdrop.add_css_class("kanso-switcher-backdrop");
        overlay.set_child(Some(&backdrop));
        let panel = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        panel.add_css_class("kanso-switcher-panel");
        panel.set_halign(gtk4::Align::Center);
        panel.set_valign(gtk4::Align::Center);
        let rows = gtk4::Box::new(gtk4::Orientation::Vertical, GRID_GAP);
        panel.append(&rows);
        overlay.add_overlay(&panel);
        window.set_child(Some(&overlay));

        let css = gtk4::CssProvider::new();
        gtk4::style_context_add_provider_for_display(
            &display,
            &css,
            gtk4::STYLE_PROVIDER_PRIORITY_APPLICATION,
        );
        let motion = bind_reduced_motion_class(&window, "reduced-motion");
        let switcher = Rc::new(Self {
            paths,
            display,
            loop_,
            window,
            panel,
            rows,
            _motion: motion,
            css,
            appearance: RefCell::new(None),
            config_monitors: RefCell::new(Vec::new()),
            icons: app_icons(),
            config: RefCell::new(SwitcherConfig::default()),
            snapshot: RefCell::new(HyprSnapshot::default()),
            gesture: RefCell::new(None),
            cards: RefCell::new(Vec::new()),
            gallery: RefCell::new(None),
            viewport: Cell::new(None),
            previews: RefCell::new(HashMap::new()),
            page_generation: Arc::new(AtomicU64::new(0)),
            preview_timer: RefCell::new(None),
            preview_pending: Cell::new(false),
            capture_active: Cell::new(false),
            capture,
            command,
            focus_serial: Cell::new(0),
            pending_focus: RefCell::new(None),
            failed: Cell::new(false),
        });
        switcher.watch_configuration();
        // Initialize the renderer at service startup while the layer is still hidden.
        WidgetExt::realize(&switcher.window);
        let weak = Rc::downgrade(&switcher);
        if let Some(clock) = switcher.window.frame_clock() {
            clock.connect_after_paint(move |_| {
                if let Some(switcher) = weak.upgrade()
                    && switcher.window.is_visible()
                {
                    if switcher.preview_timer.borrow().is_none() {
                        if matches!(switcher.viewport.get(), Some(Viewport::Grid(_))) {
                            // A held gesture can animate after the initial selection has painted.
                            switcher.panel.add_css_class("grid-motion");
                        }
                        switcher.start_previews();
                    } else if switcher.preview_pending.get() {
                        switcher.request_previews();
                    }
                }
            });
        }
        let weak = Rc::downgrade(&switcher);
        switcher.window.connect_css_classes_notify(move |window| {
            if window.has_css_class("reduced-motion")
                && let Some(switcher) = weak.upgrade()
                && let Some(gallery) = switcher.gallery.borrow().as_ref()
            {
                gallery.finish();
            }
        });

        let click = gtk4::GestureClick::new();
        let weak = Rc::downgrade(&switcher);
        click.connect_released(move |_, _, _, _| {
            if let Some(switcher) = weak.upgrade() {
                switcher.dismiss(false);
            }
        });
        backdrop.add_controller(click);

        let keys = gtk4::EventControllerKey::new();
        keys.set_propagation_phase(gtk4::PropagationPhase::Capture);
        let weak = Rc::downgrade(&switcher);
        keys.connect_key_pressed(move |_, key, keycode, _| {
            if let Some(switcher) = weak.upgrade() {
                return switcher.keyboard(key, keycode);
            }
            glib::Propagation::Proceed
        });
        let weak = Rc::downgrade(&switcher);
        keys.connect_key_released(move |_, key, _, _| {
            if let Some(switcher) = weak.upgrade()
                && switcher.window.is_visible()
                && is_modifier_release(&switcher.config.borrow().modifier, key)
            {
                switcher.dismiss(true);
            }
        });
        switcher.window.add_controller(keys);
        let weak = Rc::downgrade(&switcher);
        switcher.window.connect_close_request(move |_| {
            if let Some(switcher) = weak.upgrade() {
                switcher.dismiss(false);
            }
            glib::Propagation::Stop
        });
        switcher
    }

    fn reload_css(&self) {
        let appearance = (
            Palette::load_from_path(&self.paths.palette_file),
            ShellPreferences::read_or_default(&self.paths.preferences_file),
        );
        if self.appearance.borrow().as_ref() == Some(&appearance) {
            return;
        }
        let (palette, prefs) = &appearance;
        let themes_dir = &self.paths.themes_dir;
        let user_themes = Some(self.paths.user_themes_dir.as_path());
        register_global(palette, themes_dir, user_themes);
        let font = bar_font(palette, prefs, themes_dir, user_themes);
        self.css
            .load_from_string(&switcher_css(palette, prefs, font));
        *self.appearance.borrow_mut() = Some(appearance);
    }

    fn reload_shortcut(&self) {
        *self.config.borrow_mut() =
            SwitcherConfig::load(&self.paths.home_dir.join(".config/hypr/hyprshell.toml"));
    }

    fn watch_configuration(self: &Rc<Self>) {
        self.watch_file(&self.paths.palette_file, Self::reload_css);
        self.watch_file(&self.paths.preferences_file, Self::reload_css);
        let path = self.paths.home_dir.join(".config/hypr/hyprshell.toml");
        // Settings replaces the Stow target atomically. Watch the installed
        // path as well so replacing its symlink also refreshes the shortcut.
        if let Ok(target) = path.canonicalize()
            && target != path
        {
            self.watch_file(&target, Self::reload_shortcut);
        }
        self.watch_file(&path, Self::reload_shortcut);
        self.reload_css();
        self.reload_shortcut();
    }

    fn watch_file(self: &Rc<Self>, path: &Path, reload: fn(&Self)) {
        let file = gio::File::for_path(path);
        if let Ok(monitor) =
            file.monitor_file(gio::FileMonitorFlags::WATCH_MOVES, gio::Cancellable::NONE)
        {
            let weak = Rc::downgrade(self);
            monitor.connect_changed(move |_, _, _, _| {
                if let Some(switcher) = weak.upgrade() {
                    reload(&switcher);
                }
            });
            self.config_monitors.borrow_mut().push(monitor);
        }
    }

    fn update_snapshot(self: &Rc<Self>, mut snapshot: HyprSnapshot, dispatched: Option<u64>) {
        let mut pending = self.pending_focus.borrow_mut();
        if let Some((serial, address, time)) = pending.as_ref() {
            if dispatched == Some(*serial) || time.elapsed() >= Duration::from_millis(160) {
                pending.take();
            } else if snapshot
                .active_window
                .as_ref()
                .is_none_or(|window| &window.address != address)
            {
                reorder_after_focus(&mut snapshot, address);
            }
        }
        self.previews.borrow_mut().retain(|key, _| {
            snapshot
                .clients
                .iter()
                .any(|client| client.address == key.address && client.stable_id == key.stable_id)
        });
        let empty = if let Some(gesture) = self.gesture.borrow_mut().as_mut() {
            gesture.reconcile(&snapshot);
            gesture.windows.is_empty()
        } else {
            false
        };
        *self.snapshot.borrow_mut() = snapshot;
        if empty {
            self.dismiss(false);
        } else if self.window.is_visible() && self.draw() {
            self.request_previews();
        }
    }

    fn shortcut(self: &Rc<Self>, shortcut: Shortcut) {
        match shortcut {
            Shortcut::Forward => self.cycle(Direction::Forward),
            Shortcut::Backward => self.cycle(Direction::Backward),
            Shortcut::Finish => self.dismiss(true),
            Shortcut::Cancel => self.dismiss(false),
        }
    }

    fn cycle(self: &Rc<Self>, direction: Direction) {
        if let Some(gesture) = self.gesture.borrow_mut().as_mut() {
            gesture.step(direction);
        } else {
            let snapshot = self.snapshot.borrow();
            let practice = snapshot.active_window.as_ref().is_some_and(|window| {
                window.class == "org.kanso_os.Welcome"
                    && window.title == "Feel the keys — Welcome to Kanso OS"
            });
            let selection = Selection::begin(&snapshot, direction).or_else(|| {
                // A fresh onboarding session can have only the Welcome window.
                // Still show the real switcher and let the normal release dismiss it.
                if practice {
                    let windows = ordered_clients(&snapshot);
                    (!windows.is_empty()).then_some(Selection { windows, index: 0 })
                } else {
                    None
                }
            });
            drop(snapshot);
            if let Some(selection) = selection {
                *self.gesture.borrow_mut() = Some(selection);
                self.show();
                if practice {
                    let _ = gio::Subprocess::newv(
                        &[
                            "gapplication".as_ref(),
                            "action".as_ref(),
                            "org.kanso_os.Welcome".as_ref(),
                            "practice-shortcut".as_ref(),
                            "'switcher'".as_ref(),
                        ],
                        gio::SubprocessFlags::NONE,
                    );
                }
            }
            return;
        }
        if self.window.is_visible() && self.draw() {
            self.request_previews();
        }
    }

    fn show(self: &Rc<Self>) {
        let monitor = self
            .snapshot
            .borrow()
            .monitors
            .iter()
            .find(|monitor| monitor.focused)
            .and_then(|monitor| find_gdk_monitor(&self.display, &monitor.name))
            .or_else(|| {
                self.display
                    .monitors()
                    .item(0)?
                    .downcast::<gdk4::Monitor>()
                    .ok()
            });
        self.window.set_monitor(monitor.as_ref());
        let (width, height) = monitor.as_ref().map_or((1280, 800), |monitor| {
            let geometry = monitor.geometry();
            (geometry.width(), geometry.height())
        });
        let count = self
            .gesture
            .borrow()
            .as_ref()
            .map_or(0, |gesture| gesture.windows.len());
        if count == 0 {
            return;
        }
        // A Settings save can arrive just before the file monitor notification.
        let viewport = match SwitcherLayout::load(&self.paths.preferences_file) {
            SwitcherLayout::Grid => {
                self.panel.remove_css_class("gallery");
                Viewport::Grid(Grid::fit(count, width, height))
            }
            SwitcherLayout::Gallery => {
                self.panel.add_css_class("gallery");
                Viewport::Gallery(Gallery::fit(width, height))
            }
        };
        if self.viewport.replace(Some(viewport)) != Some(viewport) {
            if let Some(stage) = self.gallery.borrow_mut().take() {
                stage.finish();
            }
            self.cards.borrow_mut().clear();
            while let Some(row) = self.rows.first_child() {
                self.rows.remove(&row);
            }
        }
        self.draw();
        self.window.present();
    }

    fn start_previews(self: &Rc<Self>) {
        // The card layout can paint from cache or icons before frame exports
        // compete with the first overlay frame for compositor work.
        let weak = Rc::downgrade(self);
        *self.preview_timer.borrow_mut() =
            Some(glib::timeout_add_local(PREVIEW_INTERVAL, move || {
                if let Some(switcher) = weak.upgrade() {
                    switcher.request_previews();
                    glib::ControlFlow::Continue
                } else {
                    glib::ControlFlow::Break
                }
            }));
        self.request_previews();
    }

    fn dismiss(&self, commit: bool) {
        let selected = self
            .gesture
            .borrow_mut()
            .take()
            .filter(|gesture| !gesture.windows.is_empty());
        if self.window.is_visible() {
            self.window.set_visible(false);
        }
        if let Some(timer) = self.preview_timer.borrow_mut().take() {
            timer.remove();
        }
        self.panel.remove_css_class("grid-motion");
        self.preview_pending.set(false);
        self.page_generation.fetch_add(1, Ordering::Relaxed);
        if commit && let Some(gesture) = selected {
            self.focus(gesture.selected().clone());
        }
    }

    fn focus(&self, client: HyprClient) {
        let mut snapshot = self.snapshot.borrow_mut();
        if snapshot
            .active_window
            .as_ref()
            .is_some_and(|active| active.address == client.address)
        {
            return;
        }
        let serial = self.focus_serial.get() + 1;
        self.focus_serial.set(serial);
        *self.pending_focus.borrow_mut() = Some((serial, client.address.clone(), Instant::now()));
        reorder_after_focus(&mut snapshot, &client.address);
        let _ = self.command.send(Command::Focus(serial, client));
    }

    fn keyboard(self: &Rc<Self>, key: gdk4::Key, keycode: u32) -> glib::Propagation {
        if key == gdk4::Key::Escape {
            self.dismiss(false);
        } else if matches!(key, gdk4::Key::Return | gdk4::Key::KP_Enter) {
            self.dismiss(true);
        } else if matches!(
            key,
            gdk4::Key::Left | gdk4::Key::Right | gdk4::Key::Up | gdk4::Key::Down
        ) {
            if let Some(gesture) = self.gesture.borrow_mut().as_mut() {
                let columns = match self.viewport.get() {
                    Some(Viewport::Grid(grid)) => grid.columns,
                    _ => 1,
                };
                let length = gesture.windows.len();
                let step = match key {
                    gdk4::Key::Left => length - 1,
                    gdk4::Key::Up => length - columns % length,
                    gdk4::Key::Down => columns,
                    _ => 1,
                };
                gesture.index = (gesture.index + step) % length;
            }
            if self.draw() {
                self.request_previews();
            }
        } else if matches_key(&self.config.borrow().kill_key, key, keycode) {
            if let Some(gesture) = self.gesture.borrow().as_ref() {
                let _ = self
                    .command
                    .send(Command::Close(gesture.selected().clone()));
            }
        } else {
            return glib::Propagation::Proceed;
        }
        glib::Propagation::Stop
    }

    fn draw(self: &Rc<Self>) -> bool {
        let gesture = self.gesture.borrow();
        let (Some(gesture), Some(viewport)) = (gesture.as_ref(), self.viewport.get()) else {
            return false;
        };
        let count = gesture.windows.len();
        let indices: Vec<_> = match viewport {
            Viewport::Grid(grid) => {
                let page_size = grid.page_size();
                let start = gesture.index / page_size * page_size;
                (start..(start + page_size).min(count)).collect()
            }
            Viewport::Gallery(gallery) => gallery.indices(gesture),
        };
        let keys: Vec<_> = indices
            .iter()
            .map(|index| preview_key(&gesture.windows[*index]))
            .collect();
        let (layout_changed, previews_changed) = {
            let cards = self.cards.borrow();
            (
                !cards.iter().map(|card| &card.key).eq(keys.iter()),
                cards.len() != keys.len()
                    || keys
                        .iter()
                        .any(|key| !cards.iter().any(|card| &card.key == key)),
            )
        };
        if layout_changed {
            let cards = match viewport {
                Viewport::Grid(grid) => self.draw_grid(gesture, &indices, grid),
                Viewport::Gallery(gallery) => self.draw_gallery(gesture, gallery),
            };
            *self.cards.borrow_mut() = cards;
        }
        if matches!(viewport, Viewport::Gallery(_))
            && let Some(stage) = self.gallery.borrow().as_ref()
        {
            stage.update_orientation(gesture);
        }

        let mut previews = self.previews.borrow_mut();
        previews.retain(|_, preview| preview.captured.elapsed() < PREVIEW_TTL);
        for (card, index) in self.cards.borrow().iter().zip(indices) {
            let client = &gesture.windows[index];
            card.describe(window_title(client), &client.workspace);
            if index == gesture.index {
                card.tile.add_css_class("selected");
            } else {
                card.tile.remove_css_class("selected");
            }
            card.set_preview(previews.get(&card.key).map(|preview| &preview.texture));
        }
        if previews_changed || (layout_changed && matches!(viewport, Viewport::Gallery(_))) {
            self.page_generation.fetch_add(1, Ordering::Relaxed);
        }
        previews_changed
    }

    fn draw_grid(
        self: &Rc<Self>,
        gesture: &Selection,
        indices: &[usize],
        grid: Grid,
    ) -> Vec<Rc<Card>> {
        while let Some(row) = self.rows.first_child() {
            self.rows.remove(&row);
        }
        let cards: Vec<_> = indices
            .iter()
            .map(|index| {
                let card = self.new_card(&gesture.windows[*index], grid.card, false);
                card.tile.add_css_class("grid-card");
                card
            })
            .collect();
        for row_cards in cards.chunks(grid.columns) {
            let row = gtk4::Box::new(gtk4::Orientation::Horizontal, GRID_GAP);
            row.set_halign(gtk4::Align::Center);
            for card in row_cards {
                row.append(&card.tile);
            }
            self.rows.append(&row);
        }
        cards
    }

    fn draw_gallery(self: &Rc<Self>, gesture: &Selection, gallery: Gallery) -> Vec<Rc<Card>> {
        let mut stage = self.gallery.borrow_mut();
        let stage = stage.get_or_insert_with(|| {
            let weak = Rc::downgrade(self);
            let stage = GalleryStage::new(gallery, move |key| {
                if let Some(switcher) = weak.upgrade() {
                    switcher.choose_gallery_window(key);
                }
            });
            self.rows.append(stage.widget());
            stage
        });
        let animate =
            self.preview_timer.borrow().is_some() && !self.window.has_css_class("reduced-motion");
        stage.retarget(gesture, animate, |client, size, left| {
            self.new_card(client, size, left)
        })
    }

    fn choose_gallery_window(self: &Rc<Self>, key: &PreviewKey) {
        if !self.window.is_visible() {
            return;
        }
        {
            let mut current = self.gesture.borrow_mut();
            let Some(gesture) = current.as_mut() else {
                return;
            };
            let Some(index) = card_index(gesture, key) else {
                return;
            };
            if index == gesture.index {
                return;
            }
            gesture.index = index;
        }
        if self.draw() {
            self.request_previews();
        }
    }

    fn request_previews(&self) {
        if !self.window.is_visible() || self.preview_timer.borrow().is_none() {
            return;
        }
        if self
            .gallery
            .borrow()
            .as_ref()
            .is_some_and(|stage| stage.is_animating())
        {
            self.preview_pending.set(true);
            return;
        }
        if self.capture_active.get() {
            return;
        }
        self.preview_pending.set(false);
        let gesture = self.gesture.borrow();
        let Some(gesture) = gesture.as_ref() else {
            return;
        };
        let selected = preview_key(gesture.selected());
        let cards = self.cards.borrow();
        let keys = std::iter::once(selected.clone())
            .chain(
                cards
                    .iter()
                    .filter(|card| card.key != selected)
                    .map(|card| card.key.clone()),
            )
            .collect();
        let generation = self.page_generation.load(Ordering::Relaxed);
        self.capture_active
            .set(self.capture.send(CaptureBatch { generation, keys }).is_ok());
    }

    fn capture_finished(&self, generation: u64) {
        self.capture_active.set(false);
        if self.preview_pending.get() || self.page_generation.load(Ordering::Relaxed) != generation
        {
            self.request_previews();
        }
    }

    fn new_card(
        self: &Rc<Self>,
        client: &HyprClient,
        size: CardSize,
        badge_at_start: bool,
    ) -> Rc<Card> {
        let key = preview_key(client);
        let identity = self.icon(client);
        let tile = gtk4::Overlay::new();
        tile.add_css_class("kanso-switcher-tile");
        let button = gtk4::Button::new();
        button.add_css_class("kanso-switcher-card");
        button.set_focus_on_click(false);
        button.set_focusable(false);
        let content = gtk4::Box::new(gtk4::Orientation::Vertical, 8);
        let caption = gtk4::Box::new(gtk4::Orientation::Horizontal, 8);
        let icon = gtk4::Image::from_gicon(&identity);
        icon.set_pixel_size(18);
        caption.append(&icon);
        let title = gtk4::Label::new(None);
        title.set_xalign(0.0);
        title.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        title.set_single_line_mode(true);
        title.set_max_width_chars(1);
        title.set_hexpand(true);
        caption.append(&title);
        let workspace = gtk4::Label::new(None);
        workspace.set_valign(gtk4::Align::Center);
        workspace.set_ellipsize(gtk4::pango::EllipsizeMode::End);
        workspace.set_single_line_mode(true);
        let workspace_badge = gtk4::Overlay::new();
        workspace_badge.add_css_class("kanso-switcher-workspace");
        workspace_badge.set_valign(gtk4::Align::Center);
        workspace_badge.set_hexpand(false);
        workspace_badge.add_overlay(&workspace);
        workspace_badge.set_measure_overlay(&workspace, false);
        workspace_badge.set_clip_overlay(&workspace, true);
        if badge_at_start {
            caption.prepend(&workspace_badge);
        } else {
            caption.append(&workspace_badge);
        }
        content.append(&fixed_well(&caption, size.width, CAPTION_HEIGHT));

        let picture = gtk4::Picture::new();
        picture.set_visible(false);
        picture.set_can_shrink(true);
        picture.set_content_fit(gtk4::ContentFit::Contain);
        let preview = fixed_well(&picture, size.width, size.preview_height);
        preview.add_css_class("kanso-switcher-preview");
        preview.set_overflow(gtk4::Overflow::Hidden);
        let fallback = gtk4::Image::from_gicon(&identity);
        fallback.set_pixel_size(48.min(size.preview_height / 2));
        fallback.set_halign(gtk4::Align::Center);
        fallback.set_valign(gtk4::Align::Center);
        preview.add_overlay(&fallback);
        content.append(&preview);
        button.set_child(Some(&content));
        tile.set_child(Some(&button));

        let scrim = gtk4::Box::new(gtk4::Orientation::Vertical, 0);
        scrim.add_css_class("kanso-switcher-card-scrim");
        scrim.set_can_target(false);
        scrim.set_opacity(0.0);
        tile.add_overlay(&scrim);
        tile.set_measure_overlay(&scrim, false);

        let close = gtk4::Button::new();
        close.add_css_class("kanso-switcher-close");
        close.set_focus_on_click(false);
        close.set_focusable(false);
        close.set_cursor_from_name(Some("pointer"));
        close.set_visible(false);
        let close_icon = gtk4::Image::from_icon_name("window-close-symbolic");
        close_icon.set_pixel_size(13);
        close.set_child(Some(&close_icon));
        tile.add_overlay(&close);
        tile.set_measure_overlay(&close, false);
        // The badge stays allocated when hidden by hover, so the sibling
        // action fits exactly in its space without moving the title.
        let badge = workspace_badge.downgrade();
        tile.connect_get_child_position(move |tile, child| {
            if !child.has_css_class("kanso-switcher-close") {
                return None;
            }
            let bounds = badge.upgrade()?.compute_bounds(tile)?;
            Some(gdk4::Rectangle::new(
                bounds.x().round() as i32,
                bounds.y().round() as i32,
                bounds.width().round() as i32,
                bounds.height().round() as i32,
            ))
        });

        let motion = gtk4::EventControllerMotion::new();
        let close_for_motion = close.downgrade();
        motion.connect_contains_pointer_notify(move |motion| {
            if let (Some(tile), Some(close)) = (motion.widget(), close_for_motion.upgrade()) {
                if motion.contains_pointer() {
                    tile.add_css_class("pointer-over");
                    close.set_visible(true);
                } else {
                    tile.remove_css_class("pointer-over");
                    close.set_visible(false);
                }
            }
        });
        tile.add_controller(motion);
        let close_for_unmap = close.downgrade();
        tile.connect_unmap(move |tile| {
            tile.remove_css_class("pointer-over");
            if let Some(close) = close_for_unmap.upgrade() {
                close.set_visible(false);
            }
        });

        let weak = Rc::downgrade(self);
        let clicked_key = key.clone();
        button.connect_clicked(move |_| {
            if let Some(switcher) = weak.upgrade()
                && switcher
                    .cards
                    .borrow()
                    .iter()
                    .any(|card| card.key == clicked_key)
            {
                {
                    let mut current = switcher.gesture.borrow_mut();
                    let Some(gesture) = current.as_mut() else {
                        return;
                    };
                    let Some(index) = card_index(gesture, &clicked_key) else {
                        return;
                    };
                    gesture.index = index;
                }
                switcher.dismiss(true);
            }
        });
        let weak = Rc::downgrade(self);
        let close_key = key.clone();
        close.connect_clicked(move |_| {
            if let Some(switcher) = weak.upgrade()
                && switcher
                    .cards
                    .borrow()
                    .iter()
                    .any(|card| card.key == close_key)
            {
                let window = switcher.gesture.borrow().as_ref().and_then(|gesture| {
                    card_index(gesture, &close_key).map(|index| gesture.windows[index].clone())
                });
                if let Some(window) = window {
                    switcher.dismiss(false);
                    let _ = switcher.command.send(Command::Close(window));
                }
            }
        });
        Rc::new(Card {
            key,
            tile,
            button,
            close,
            scrim,
            title,
            caption,
            workspace_badge,
            workspace,
            card_width: size.width,
            picture,
            fallback,
        })
    }

    fn icon(&self, client: &HyprClient) -> gio::Icon {
        let icon_theme = gtk4::IconTheme::for_display(&self.display);
        for class in [&client.initial_class, &client.class] {
            let key = class.to_ascii_lowercase();
            // Prefer themed icons from the active icon pack (e.g. kanso-custom) over raw FileIcon paths
            // when a matching class or desktop icon stem exists.
            for name in [class.as_str(), key.as_str()] {
                if !name.is_empty() && icon_theme.has_icon(name) {
                    return gio::ThemedIcon::new(name).upcast();
                }
            }
            if let Some(icon) = self.icons.get(&key) {
                if let Some(file_icon) = icon.downcast_ref::<gio::FileIcon>()
                    && let Some(stem) = file_icon
                        .file()
                        .path()
                        .and_then(|p| p.file_stem().map(|s| s.to_string_lossy().into_owned()))
                    && icon_theme.has_icon(&stem)
                {
                    return gio::ThemedIcon::new(&stem).upcast();
                }
                return icon.clone();
            }
        }
        gio::ThemedIcon::new("application-x-executable-symbolic").upcast()
    }

    fn receive_thumbnail(&self, thumbnail: Thumbnail) {
        let present = self.snapshot.borrow().clients.iter().any(|client| {
            client.address == thumbnail.key.address && client.stable_id == thumbnail.key.stable_id
        });
        if !present {
            return;
        }
        let texture = gdk4::MemoryTexture::new(
            thumbnail.width,
            thumbnail.height,
            gdk4::MemoryFormat::B8g8r8a8Premultiplied,
            &glib::Bytes::from_owned(thumbnail.pixels),
            thumbnail.width as usize * 4,
        );
        if self.window.is_visible() {
            for card in self
                .cards
                .borrow()
                .iter()
                .filter(|card| card.key == thumbnail.key)
            {
                card.set_preview(Some(&texture));
            }
        }
        let mut cache = self.previews.borrow_mut();
        if cache.len() >= PREVIEW_LIMIT
            && !cache.contains_key(&thumbnail.key)
            && let Some(oldest) = cache
                .iter()
                .min_by_key(|(_, preview)| preview.captured)
                .map(|(key, _)| key.clone())
        {
            cache.remove(&oldest);
        }
        cache.insert(
            thumbnail.key,
            CachedPreview {
                texture,
                captured: Instant::now(),
            },
        );
    }
}

/// Only the spacer participates in size requests. Long titles and a texture's
/// intrinsic pixel size cannot widen a card once a preview arrives.
fn fixed_well(child: &impl IsA<gtk4::Widget>, width: i32, height: i32) -> gtk4::Overlay {
    let overlay = gtk4::Overlay::new();
    let size = gtk4::Box::new(gtk4::Orientation::Horizontal, 0);
    size.set_size_request(width, height);
    overlay.set_child(Some(&size));
    overlay.add_overlay(child);
    overlay.set_measure_overlay(child, false);
    overlay.set_clip_overlay(child, true);
    overlay
}

fn workspace_badge_width(card_width: i32, label: &str) -> i32 {
    let baseline = (card_width / 4).clamp(26, WORKSPACE_BADGE_WIDTH);
    // Keep the bar-like width for numbers and leave space for the app title
    // and icon when a named workspace needs a wider label.
    let name_width = if label.chars().any(|ch| !ch.is_ascii_digit()) {
        16 + label.chars().take(10).count() as i32 * 8
    } else {
        0
    };
    baseline.max(name_width).min((card_width / 2).clamp(26, 92))
}

fn window_title(client: &HyprClient) -> &str {
    if !client.title.trim().is_empty() {
        client.title.trim()
    } else if !client.class.is_empty() {
        &client.class
    } else {
        "Window"
    }
}

fn is_modifier_release(configured: &str, key: gdk4::Key) -> bool {
    use gdk4::Key;
    match configured.to_ascii_lowercase().as_str() {
        "super" => matches!(key, Key::Super_L | Key::Super_R),
        "ctrl" => matches!(key, Key::Control_L | Key::Control_R),
        "shift" => matches!(key, Key::Shift_L | Key::Shift_R),
        _ => matches!(key, Key::Alt_L | Key::Alt_R),
    }
}

fn matches_key(configured_key: &str, key: gdk4::Key, code: u32) -> bool {
    if let Some(configured_code) = configured_key.strip_prefix("code:") {
        configured_code.parse() == Ok(code)
    } else {
        gdk4::Key::from_name(configured_key)
            .is_some_and(|configured| key.to_lower() == configured.to_lower())
    }
}

fn preview_key(client: &HyprClient) -> PreviewKey {
    PreviewKey {
        address: client.address.clone(),
        stable_id: client.stable_id.clone(),
    }
}

fn card_index(gesture: &Selection, key: &PreviewKey) -> Option<usize> {
    gesture
        .windows
        .iter()
        .position(|client| client.address == key.address && client.stable_id == key.stable_id)
}

fn app_executable_name(app: &gio::AppInfo) -> Option<String> {
    use glib::translate::ToGlibPtr;
    use std::ffi::CStr;
    use std::os::unix::ffi::OsStrExt;

    // D-Bus-activatable desktop entries can have an icon but no Exec field.
    // The Rust AppInfo::executable() accessor assumes a non-null filename.
    let executable = unsafe { gio::ffi::g_app_info_get_executable(app.to_glib_none().0) };
    if executable.is_null() {
        return None;
    }
    // The string is owned by AppInfo and remains valid for this lookup.
    let bytes = unsafe { CStr::from_ptr(executable) }.to_bytes();
    Path::new(std::ffi::OsStr::from_bytes(bytes))
        .file_name()?
        .to_str()
        .map(str::to_ascii_lowercase)
}

fn app_icons() -> HashMap<String, gio::Icon> {
    let mut icons = HashMap::new();
    for app in gio::AppInfo::all() {
        let Some(icon) = app.icon() else { continue };
        if let Some(id) = app.id() {
            let id = id.trim_end_matches(".desktop").to_ascii_lowercase();
            icons.insert(id, icon.clone());
        }
        if let Some(executable) = app_executable_name(&app) {
            icons.entry(executable).or_insert(icon);
        }
    }
    icons
}

fn reorder_after_focus(snapshot: &mut HyprSnapshot, address: &str) {
    let order = ordered_clients(snapshot);
    let Some(client) = order.iter().find(|client| client.address == address) else {
        return;
    };
    snapshot.active_window = Some(HyprActiveWindow {
        address: address.into(),
        class: client.class.clone(),
        title: client.title.clone(),
        monitor: client.monitor,
        workspace: client.workspace.clone(),
        floating: client.floating,
        size: client.size,
    });
    for (rank, window) in order
        .iter()
        .filter(|window| window.address != address)
        .enumerate()
    {
        if let Some(target) = snapshot
            .clients
            .iter_mut()
            .find(|target| target.address == window.address)
        {
            target.focus_history_id = Some(rank as i64 + 1);
        }
    }
}

fn switcher_css(
    palette: &Palette,
    prefs: &ShellPreferences,
    mut badge_font: gtk4::pango::FontDescription,
) -> String {
    let Palette {
        fg,
        fg_muted,
        surface,
        elevated,
        bg,
        primary,
        ..
    } = palette;
    let rim = rgba_css(fg, if palette.is_light() { 0.17 } else { 0.20 });
    let card_surface = rgba_css(fg, 0.035);
    let selection = rgba_css(primary, if palette.is_light() { 0.14 } else { 0.16 });
    let hover = rgba_css(fg, 0.09);
    let well = rgba_css(bg, 0.76);
    let scrim = if palette.is_light() { 0.19 } else { 0.25 };
    let orientation_fill = rgba_css(surface, 0.92);
    let position_mark = rgba_css(fg, 0.37);
    let (panel_background, plate_background, panel_radius, plate_radius, card_font) =
        if palette.is_cloud() {
            let frost = format!(
                "{}, linear-gradient({surface}, {surface})",
                chrome_background(palette, false)
            );
            (
                frost.clone(),
                frost,
                24,
                24,
                "font-family: \"Plus Jakarta Sans\", sans-serif;",
            )
        } else {
            (
                format!("linear-gradient(160deg, {elevated}, {surface} 69%)"),
                format!("linear-gradient(155deg, {elevated}, {surface} 72%)"),
                23,
                17,
                "",
            )
        };
    // The fixed caption follows the bar typography but fits extra-large fonts.
    let max_size = if badge_font.is_size_absolute() {
        20 * gtk4::pango::SCALE
    } else {
        15 * gtk4::pango::SCALE
    };
    if badge_font.size() > max_size {
        if badge_font.is_size_absolute() {
            badge_font.set_absolute_size(f64::from(max_size));
        } else {
            badge_font.set_size(max_size);
        }
    }
    let badge_font = css_font_props(&badge_font);
    let badge_ink = contrast_ink(primary, bg);
    let badge_radius = if prefs.corners == "square" { 0 } else { 999 };
    format!(
        r#"
        window.kanso-switcher-window {{ background: transparent; color: {fg}; }}
        .kanso-switcher-backdrop {{ background: rgba(8, 10, 18, {scrim}); }}
        .kanso-switcher-panel {{
            background-image: {panel_background};
            border: 1px solid {rim}; border-radius: {panel_radius}px; padding: {GRID_PADDING}px;
            box-shadow: 0 15px 42px rgba(0, 0, 0, .40), inset 0 1px rgba(255, 255, 255, .09);
            animation: none; transition: none;
        }}
        .kanso-switcher-panel.gallery {{
            background: transparent; border: none; box-shadow: none; padding: 0;
        }}
        button.kanso-switcher-card {{
            min-width: 0; min-height: 0; padding: 8px; margin: 0;
            border: 2px solid transparent; border-radius: 15px; color: {fg};
            background: {card_surface}; box-shadow: none; {card_font} font-size: 13px; font-weight: 550;
            animation: none; transition: none;
        }}
        .kanso-switcher-tile.pointer-over > button.kanso-switcher-card {{ background: {hover}; }}
        .kanso-switcher-tile.selected > button.kanso-switcher-card {{
            border-color: {primary}; background: {selection};
            box-shadow: inset 0 1px rgba(255, 255, 255, .10);
        }}
        .kanso-switcher-tile.grid-card {{
            transform: scale(1);
            transform-origin: center;
            transition: none;
        }}
        .grid-motion .kanso-switcher-tile.grid-card {{
            transition: transform {GRID_ZOOM_MS}ms cubic-bezier(.25, .65, .35, 1);
        }}
        .kanso-switcher-tile.grid-card.selected {{ transform: scale({GRID_SELECTED_SCALE}); }}
        .reduced-motion .grid-motion .kanso-switcher-tile.grid-card {{ transition: none; }}
        .kanso-switcher-tile.plate > button.kanso-switcher-card {{
            background-image: {plate_background};
            border-color: {rim};
            box-shadow: 0 8px 24px rgba(0, 0, 0, .36);
            border-radius: {plate_radius}px;
        }}
        .kanso-switcher-tile.plate.selected > button.kanso-switcher-card {{
            border-color: {primary};
            box-shadow: 0 14px 32px rgba(0, 0, 0, .44), inset 0 1px rgba(255, 255, 255, .12);
        }}
        .kanso-switcher-card-scrim {{
            border-radius: {plate_radius}px;
            background: #070a11;
        }}
        .kanso-switcher-orientation {{
            padding: 2px 7px;
            border: 1px solid {rim};
            border-radius: 999px;
            background: {orientation_fill};
            color: {fg};
        }}
        button.kanso-switcher-position-button {{
            min-width: 0; min-height: 0; padding: 0; border: 0;
            border-radius: 999px;
            background: transparent; box-shadow: none; transition: none;
            color: {fg_muted};
        }}
        button.kanso-switcher-position-button:hover {{ background: {hover}; }}
        button.kanso-switcher-position-button:disabled {{ opacity: .36; }}
        .kanso-switcher-position-mark {{
            min-width: 4px; min-height: 4px;
            border-radius: 999px;
            background: {position_mark};
        }}
        button.kanso-switcher-position-button.current .kanso-switcher-position-mark {{
            min-width: 13px;
            background: {primary};
        }}
        .kanso-switcher-count {{
            font-size: 11px; font-weight: 650; font-feature-settings: "tnum";
        }}
        .kanso-switcher-preview {{
            background: {well};
            border-radius: 8px; color: {fg_muted};
        }}
        .kanso-switcher-workspace,
        .kanso-switcher-tile > button.kanso-switcher-close {{
            background: {primary};
            border-radius: {badge_radius}px;
            box-shadow: none;
        }}
        .kanso-switcher-workspace label {{
            {badge_font}
            color: {badge_ink};
            padding: 0 5px;
            font-feature-settings: "tnum";
        }}
        .kanso-switcher-workspace.empty,
        .kanso-switcher-tile.pointer-over .kanso-switcher-workspace {{ opacity: 0; }}
        .kanso-switcher-tile > button.kanso-switcher-close {{
            min-width: 0; min-height: 0; padding: 0;
            border: none; transition: none;
        }}
        .kanso-switcher-tile > button.kanso-switcher-close image {{ color: {badge_ink}; opacity: .85; }}
        .kanso-switcher-tile > button.kanso-switcher-close:hover image {{ opacity: 1; }}
    "#
    )
}

pub fn run() -> u8 {
    if let Err(error) = gtk4::init() {
        eprintln!("Window switcher could not start GTK: {error}");
        return 1;
    }
    let Some(display) = gdk4::Display::default() else {
        return 1;
    };
    if !gtk4_layer_shell::is_supported() {
        eprintln!("Window switching requires a Wayland compositor with layer-shell support");
        return 1;
    }
    let mut shortcuts = match ShortcutEvents::connect() {
        Ok(shortcuts) => shortcuts,
        Err(error) => {
            eprintln!("Window switcher could not register shortcuts: {error}");
            return 1;
        }
    };

    let paths = RepoPaths::resolve();
    let hypr = HyprlandClient::from_env(&paths.runtime_dir);
    let loop_ = glib::MainLoop::new(None, false);
    let (capture_tx, capture_rx) = channel::<CaptureBatch>();
    let (command_tx, command_rx) = channel::<Command>();
    let switcher = Switcher::new(paths, display, loop_.clone(), capture_tx, command_tx);
    ACTIVE_SWITCHER.with(|current| *current.borrow_mut() = Rc::downgrade(&switcher));

    let query = hypr.clone();
    let _watcher = match HyprEventListener::start_raw(hypr, move |batch| {
        if batch.refresh_needed
            && let Ok(snapshot) = query.snapshot()
        {
            on_main(move |switcher| switcher.update_snapshot(snapshot, None));
        }
    }) {
        Ok(watcher) => watcher,
        Err(error) => {
            eprintln!("Window switcher could not watch window changes: {error}");
            return 1;
        }
    };
    let hypr = HyprlandClient::from_env(&switcher.paths.runtime_dir);
    let page_generation = Arc::clone(&switcher.page_generation);
    thread::spawn(move || {
        if let Ok(snapshot) = hypr.snapshot() {
            on_main(move |switcher| switcher.update_snapshot(snapshot, None));
        }
        for command in command_rx {
            let (action, client, serial) = match command {
                Command::Focus(serial, client) => ("focus", client, Some(serial)),
                Command::Close(client) => ("window.close", client, None),
            };
            let result = crate::platform::hyprland::dispatcher_call(
                action,
                Some(&serde_json::json!({ "window": selector(&client) })),
            )
            .and_then(|expression| hypr.dispatch(&expression));
            if let Err(error) = result {
                eprintln!("Window switcher {action} failed: {error}");
            }
            if let Ok(snapshot) = hypr.snapshot() {
                on_main(move |switcher| switcher.update_snapshot(snapshot, serial));
            }
        }
    });
    thread::spawn(move || {
        let mut capture = match PreviewCapture::connect() {
            Ok(capture) => Some(capture),
            Err(error) => {
                eprintln!("Window previews are unavailable: {error}");
                None
            }
        };
        let mut retry_at = Instant::now() + Duration::from_secs(1);
        while let Ok(CaptureBatch { generation, keys }) = capture_rx.recv() {
            let is_current = || page_generation.load(Ordering::Relaxed) == generation;
            if is_current() && capture.is_none() && Instant::now() >= retry_at {
                capture = PreviewCapture::connect().ok();
                retry_at = Instant::now() + Duration::from_secs(1);
            }
            if let Some(connection) = capture.as_mut()
                && let Err(error) = connection.capture(&keys, is_current, |thumbnail| {
                    on_main(move |switcher| switcher.receive_thumbnail(thumbnail));
                })
            {
                eprintln!("Window preview connection will retry: {error}");
                capture = None;
                retry_at = Instant::now() + Duration::from_secs(1);
            }
            on_main(move |switcher| switcher.capture_finished(generation));
        }
    });
    thread::spawn(move || {
        loop {
            match shortcuts.dispatch() {
                Ok(events) if events.is_empty() => {}
                Ok(events) => on_main(move |switcher| {
                    for event in events {
                        switcher.shortcut(event);
                    }
                }),
                Err(error) => {
                    eprintln!("Window switcher lost the shortcut connection: {error}");
                    on_main(|switcher| {
                        switcher.failed.set(true);
                        switcher.loop_.quit();
                    });
                    break;
                }
            }
        }
    });
    loop_.run();
    u8::from(switcher.failed.get())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn workspace_badge_preserves_room_for_titles_on_narrow_cards() {
        assert_eq!(workspace_badge_width(252, "1"), 44);
        assert_eq!(workspace_badge_width(252, "16"), 44);
        assert_eq!(workspace_badge_width(252, "scratchpad"), 92);
        assert_eq!(workspace_badge_width(96, "1"), 26);
        assert_eq!(workspace_badge_width(96, "scratchpad"), 48);
    }

    #[test]
    fn switcher_badge_uses_bar_font_with_room_for_ordinary_sizes() {
        let palette = Palette {
            material: Some("y2k_air".into()),
            ..Default::default()
        };
        let prefs = ShellPreferences::default();
        let ordinary = switcher_css(
            &palette,
            &prefs,
            gtk4::pango::FontDescription::from_string("Adwaita Sans Semi-Bold 10"),
        );
        assert!(ordinary.contains("font-family: \"Adwaita Sans\"; font-size: 10pt"));
        assert!(ordinary.contains("background: #cba6f7;"));
        assert!(ordinary.contains("button.kanso-switcher-close image { color: #11111b;"));
        let large = switcher_css(
            &palette,
            &prefs,
            gtk4::pango::FontDescription::from_string("Serif Bold 40"),
        );
        assert!(large.contains("font-family: \"Serif\"; font-size: 15pt"));
    }

    #[test]
    fn grid_fits_compact_and_large_monitors_without_a_ragged_fifth_column() {
        let normal = Grid::fit(6, 1920, 1080);
        assert_eq!(normal.columns, 3);
        assert!(normal.page_size() >= 6);
        let narrow = Grid::fit(30, 550, 410);
        assert_eq!(narrow.columns, 2);
        assert!(narrow.page_size() < 30);
        assert!(2 * (narrow.card.width + CARD_CHROME_WIDTH) + GRID_GAP + 2 * PANEL_GUTTER <= 550);
        let single = Grid::fit(1, 1200, 800);
        assert_eq!((single.columns, single.card.width), (1, 302));
    }

    #[test]
    fn grid_gutters_fit_adjacent_cards_during_selection_retargeting() {
        // Two wide cards can be mid-transition during a fast reversal.
        let grid = Grid::fit(2, 1920, 1080);
        let width_growth =
            f64::from(grid.card.width + CARD_CHROME_WIDTH) * (GRID_SELECTED_SCALE - 1.0);
        let height_growth =
            f64::from(grid.card.preview_height + CARD_CHROME_HEIGHT) * (GRID_SELECTED_SCALE - 1.0);
        assert!(width_growth.max(height_growth) < f64::from(GRID_GAP));
        assert!(width_growth.max(height_growth) / 2.0 < f64::from(GRID_PADDING));
    }

    #[test]
    fn grid_zoom_requires_motion_to_be_enabled_after_the_first_paint() {
        let css = switcher_css(
            &Palette::default(),
            &ShellPreferences::default(),
            gtk4::pango::FontDescription::from_string("Sans 10"),
        );
        let base = css
            .split_once(".kanso-switcher-tile.grid-card {")
            .and_then(|(_, rules)| rules.split_once('}'))
            .expect("Grid card rules")
            .0;
        assert!(base.contains("transition: none;"));
        assert!(css.contains(
            ".grid-motion .kanso-switcher-tile.grid-card {\n            transition: transform"
        ));
        assert!(css.contains(
            ".reduced-motion .grid-motion .kanso-switcher-tile.grid-card { transition: none; }"
        ));
    }

    #[test]
    fn mouse_actions_match_the_card_identity_after_selection_changes() {
        let selected = HyprClient {
            address: "0x1".into(),
            stable_id: "a".into(),
            ..Default::default()
        };
        let other = HyprClient {
            address: "0x2".into(),
            stable_id: "b".into(),
            ..Default::default()
        };
        let key = preview_key(&other);
        let mut gesture = Selection {
            windows: vec![selected, other],
            index: 0,
        };
        assert_eq!(card_index(&gesture, &key), Some(1));
        gesture.windows[1].stable_id = "c".into();
        assert_eq!(card_index(&gesture, &key), None);
        assert_eq!(gesture.index, 0);
    }

    #[test]
    fn releasing_shift_does_not_commit_reverse_alt_tab() {
        assert!(!is_modifier_release("alt", gdk4::Key::Shift_L));
        assert!(is_modifier_release("alt", gdk4::Key::Alt_L));
        assert!(is_modifier_release("CTRL", gdk4::Key::Control_R));
    }
}
