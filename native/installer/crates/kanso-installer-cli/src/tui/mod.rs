//! Interactive Ratatui TUI wizard synced 1:1 with `kanso-installer-gui`.

mod render;
mod widgets;

use std::io::{self, IsTerminal};
use std::path::PathBuf;
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant};

use crossterm::event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use crossterm::execute;
use crossterm::terminal::{
    EnterAlternateScreen, LeaveAlternateScreen, disable_raw_mode, enable_raw_mode,
};
use ratatui::Terminal;
use ratatui::backend::CrosstermBackend;

use kanso_installer_core::config::{
    DiskMode, SUPPORTED_LOCALES, WizardState, detect_system_timezone, discover_timezones,
    filter_keyboards, filter_timezones, load_wizard_state, save_wizard_state, suggest_hostname,
    suggest_username, validate_full_name, validate_hostname, validate_password_pair,
    validate_username, write_keymap_reload_env,
};
use kanso_installer_core::disks::{
    DiskInfo, FreeRegion, PartitionPlan, build_partition_plan, discover_disks,
    disk_fingerprint, dry_run_fixture_disks, required_free_space_mib,
    select_default_disk_and_mode, unmount_disk_partitions, validate_disk_identity,
};
use kanso_installer_core::engine::{
    InstallEngine, InstallReport, StepProgress, StepStatus, smooth_stage_fraction,
};
use kanso_installer_core::errors::write_install_error_log;
use kanso_installer_core::firmware::{Firmware, detect_firmware};
use kanso_installer_core::hardware::PreflightSummary;
use kanso_installer_core::theme::ThemePalette;
use kanso_installer_core::{EXIT_OK, EXIT_POWEROFF, EXIT_RELOAD_KEYMAP, EXIT_TRY_LIVE};

pub const SPINNER_FRAMES: &[&str] = &["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];

pub const DISCOVER_TIPS: &[(&str, &str)] = &[
    (
        "Built-in Recovery Snapshots",
        "Kanso OS saves a read-only Factory Reset snapshot right after installation. You can boot back to a clean baseline straight from the startup menu anytime.",
    ),
    (
        "Fast, Private & Zero Telemetry",
        "Every driver and package in this installer runs 100% offline. No accounts, no tracking, no background surprises.",
    ),
    (
        "Fluid Hyprland + Glass Desktop",
        "Press Super to open the Launcher, Super+T for Terminal, and Super+, for Settings. Live themes update every app instantly.",
    ),
    (
        "Undo System Updates Effortlessly",
        "Run 'kanso update' from the terminal or open Kanso Store → Updates. Kanso snapshots before upgrading so updates stay stress-free.",
    ),
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LocaleFocus {
    Keyboard,
    Timezone,
    Locale,
    TestKey,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AccountField {
    FullName,
    Username,
    Hostname,
    Password,
    Confirm,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SecurityFocus {
    ModeToggle,
    Passphrase,
    Confirm,
}

enum WorkerEvent {
    Progress(StepProgress),
    Log(String),
    Done(Result<InstallReport, (String, Vec<Vec<String>>)>),
}

pub struct TuiApp {
    pub state_file: PathBuf,
    pub dry_run: bool,
    pub state: WizardState,
    pub palette: ThemePalette,
    pub firmware: Firmware,
    pub preflight: PreflightSummary,
    pub disks: Vec<DiskInfo>,
    pub current_plan: Option<PartitionPlan>,
    pub plan_error: Option<String>,
    pub welcome_idx: usize,
    pub all_timezones: Vec<String>,
    pub locale_focus: LocaleFocus,
    pub kb_query: String,
    pub kb_idx: usize,
    pub tz_query: String,
    pub tz_idx: usize,
    pub kb_test_text: String,
    pub account_field: AccountField,
    pub username_touched: bool,
    pub hostname_touched: bool,
    pub password_confirm: String,
    pub show_password: bool,
    pub security_focus: SecurityFocus,
    pub luks_confirm: String,
    pub form_error: Option<String>,
    pub status_notice: Option<String>,
    pub disk_idx: usize,
    pub region_idx: usize,
    pub confirm_modal_open: bool,
    pub confirm_modal_yes: bool,
    pub show_logs: bool,
    pub show_log_modal: bool,
    pub log_lines: Vec<String>,
    pub latest_progress: Option<StepProgress>,
    pub completed_stages: Vec<String>,
    pub display_fraction: f64,
    pub install_started: Option<Instant>,
    pub stage_started: Option<Instant>,
    pub last_tip_swap: Instant,
    pub install_elapsed_secs: f64,
    pub spinner_tick: usize,
    pub tip_idx: usize,
    pub install_finished: bool,
    pub install_error: Option<String>,
    pub install_report: Option<InstallReport>,
    pub done_menu_idx: usize,
    worker_rx: Option<Receiver<WorkerEvent>>,
}

impl TuiApp {
    pub fn new(state_file: PathBuf, dry_run: bool) -> Self {
        let state_existed = state_file.is_file();
        let mut state = load_wizard_state(&state_file);
        if !state_existed && state.config.timezone == "UTC" {
            state.config.timezone = detect_system_timezone();
        }
        let firmware = state.config.firmware.unwrap_or_else(detect_firmware);
        state.config.firmware = Some(firmware);
        let preflight = PreflightSummary::probe_default(dry_run);
        let all_timezones = discover_timezones();
        let disks = if dry_run {
            dry_run_fixture_disks()
        } else {
            discover_disks().unwrap_or_default()
        };
        let usable_owned: Vec<DiskInfo> =
            disks.iter().filter(|d| !d.is_boot_media).cloned().collect();

        // Restore previously confirmed drive on resume, else use shared smart default (prefers Dual-Boot!).
        let (default_disk_idx, default_mode) = select_default_disk_and_mode(&usable_owned);
        let (disk_idx, chosen_mode) = if !state.config.target_disk.is_empty()
            && let Some(pos) = usable_owned
                .iter()
                .position(|d| d.path == state.config.target_disk)
        {
            (pos, state.config.disk_mode)
        } else {
            (default_disk_idx, default_mode)
        };
        state.config.disk_mode = chosen_mode;

        let password_confirm = state.config.password.clone();
        let luks_confirm = state.config.luks_passphrase.clone();
        let mut app = Self {
            state_file,
            dry_run,
            state,
            palette: ThemePalette::load_active(),
            firmware,
            preflight,
            disks,
            current_plan: None,
            plan_error: None,
            welcome_idx: 0,
            all_timezones,
            locale_focus: LocaleFocus::Keyboard,
            kb_query: String::new(),
            kb_idx: 0,
            tz_query: String::new(),
            tz_idx: 0,
            kb_test_text: String::new(),
            account_field: AccountField::FullName,
            username_touched: false,
            hostname_touched: false,
            password_confirm,
            show_password: false,
            security_focus: SecurityFocus::ModeToggle,
            luks_confirm,
            form_error: None,
            status_notice: None,
            disk_idx,
            region_idx: 0,
            confirm_modal_open: false,
            confirm_modal_yes: false,
            show_logs: false,
            show_log_modal: false,
            log_lines: Vec::new(),
            latest_progress: None,
            completed_stages: Vec::new(),
            display_fraction: 0.0,
            install_started: None,
            stage_started: None,
            last_tip_swap: Instant::now(),
            install_elapsed_secs: 0.0,
            spinner_tick: 0,
            tip_idx: 0,
            install_finished: false,
            install_error: None,
            install_report: None,
            done_menu_idx: 0,
            worker_rx: None,
        };
        app.kb_idx = filter_keyboards("")
            .iter()
            .position(|k| k.code == app.state.config.keyboard_code)
            .unwrap_or(0);
        app.tz_idx = filter_timezones(&app.all_timezones, "")
            .iter()
            .position(|t| *t == app.state.config.timezone)
            .unwrap_or(0);
        app.recompute_plan();
        app
    }

    pub fn usable_disks(&self) -> Vec<&DiskInfo> {
        self.disks.iter().filter(|d| !d.is_boot_media).collect()
    }

    pub fn qualifying_regions(&self, disk: &DiskInfo) -> Vec<FreeRegion> {
        let min_mib = required_free_space_mib(disk, self.firmware);
        disk.free_regions
            .iter()
            .copied()
            .filter(|r| r.size_mib() >= min_mib)
            .collect()
    }

    fn save(&self) {
        let _ = save_wizard_state(&self.state, &self.state_file);
    }

    fn recompute_plan(&mut self) {
        let usable = self.usable_disks();
        let Some(disk) = usable.get(self.disk_idx).copied().cloned() else {
            self.current_plan = None;
            self.plan_error =
                Some("No installable internal drive (at least 21 GiB) was found.".to_string());
            return;
        };
        let regions = self.qualifying_regions(&disk);
        let free_region = if self.state.config.disk_mode == DiskMode::FreeSpace {
            regions
                .get(self.region_idx)
                .copied()
                .or_else(|| disk.largest_free_region())
        } else {
            None
        };
        let reuse_esp = if self.state.config.disk_mode == DiskMode::FreeSpace
            && self.firmware == Firmware::Uefi
        {
            disk.existing_esp().map(|p| p.path.as_str())
        } else {
            None
        };
        match build_partition_plan(
            &disk,
            self.state.config.disk_mode,
            self.state.config.luks_enabled,
            free_region,
            reuse_esp,
            self.firmware,
        ) {
            Ok(plan) => {
                self.current_plan = Some(plan);
                self.plan_error = None;
            }
            Err(err) => {
                self.current_plan = None;
                self.plan_error = Some(err);
            }
        }
    }

    fn rescan_disks(&mut self) {
        let prev_path = self
            .usable_disks()
            .get(self.disk_idx)
            .map(|d| d.path.clone());
        let prev_mode = self.state.config.disk_mode;
        self.disks = if self.dry_run {
            dry_run_fixture_disks()
        } else {
            discover_disks().unwrap_or_default()
        };
        let usable_owned: Vec<DiskInfo> =
            self.disks.iter().filter(|d| !d.is_boot_media).cloned().collect();
        let (default_idx, default_mode) = select_default_disk_and_mode(&usable_owned);
        if let Some(ref p) = prev_path
            && let Some(pos) = usable_owned.iter().position(|d| &d.path == p)
        {
            self.disk_idx = pos;
            self.state.config.disk_mode = prev_mode;
        } else {
            self.disk_idx = default_idx;
            self.state.config.disk_mode = default_mode;
        }
        self.region_idx = 0;
        self.recompute_plan();
    }

    fn unmount_selected_disk(&mut self) {
        let Some(disk) = self.usable_disks().get(self.disk_idx).copied().cloned() else {
            return;
        };
        if disk.mounted_partitions().is_empty() {
            return;
        }
        if self.dry_run {
            if let Some(d) = self.disks.iter_mut().find(|d| d.path == disk.path) {
                for p in &mut d.partitions {
                    p.mountpoint.clear();
                }
            }
            self.status_notice = Some(format!("Unmounted partitions on {} (dry-run).", disk.path));
            self.recompute_plan();
            return;
        }
        match unmount_disk_partitions(&disk) {
            Ok(()) => {
                self.status_notice = Some(format!("Unmounted partitions on {}.", disk.path));
                self.disks = discover_disks().unwrap_or_default();
                self.recompute_plan();
            }
            Err(err) => {
                self.status_notice = Some(err);
            }
        }
    }

    fn start_install(&mut self) {
        if !self.dry_run && !self.preflight.offline_media_ready {
            self.install_error = Some(
                "Offline installer image (kanso-root.sfs) was not found. Boot from the official Kanso OS ISO and try again."
                    .to_string(),
            );
            return;
        }
        let Some(plan) = self.current_plan.clone() else {
            self.install_error = Some("No validated partition plan is available.".to_string());
            return;
        };
        if let Err(err) =
            validate_disk_identity(&plan.disk, &self.state.config.target_disk_fingerprint)
        {
            self.install_error = Some(err);
            return;
        }
        let config = self.state.config.clone();
        let dry_run = self.dry_run;
        let state_dir = self
            .state_file
            .parent()
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("/run/kanso-installer"));
        let (tx, rx) = mpsc::channel();
        self.worker_rx = Some(rx);
        let now = Instant::now();
        self.install_started = Some(now);
        self.stage_started = Some(now);
        self.last_tip_swap = now;
        self.completed_stages.clear();
        self.log_lines.clear();
        self.display_fraction = 0.0;
        self.install_finished = false;
        self.install_error = None;
        self.install_report = None;
        self.status_notice = None;
        self.done_menu_idx = 0;

        thread::spawn(move || {
            let mut engine = InstallEngine::new(&config, &plan, dry_run)
                .with_progress(|p| {
                    let _ = tx.send(WorkerEvent::Progress(p));
                })
                .with_log(|line| {
                    let _ = tx.send(WorkerEvent::Log(line.to_string()));
                });
            match engine.run() {
                Ok(report) => {
                    let _ = tx.send(WorkerEvent::Done(Ok(report)));
                }
                Err(err) => {
                    let _ = write_install_error_log(
                        &err,
                        &engine.report.commands,
                        &state_dir.join("install-error.log"),
                    );
                    let _ = tx.send(WorkerEvent::Done(Err((err, engine.report.commands))));
                }
            }
        });
    }

    fn poll_worker(&mut self) {
        if let Some(started) = self.install_started
            && !self.install_finished
            && self.install_error.is_none()
        {
            self.install_elapsed_secs = started.elapsed().as_secs_f64();
            self.spinner_tick = self.spinner_tick.wrapping_add(1);
            // Wall-clock tip rotation (never accelerated by keypresses).
            if self.last_tip_swap.elapsed() >= Duration::from_secs(8) {
                self.last_tip_swap = Instant::now();
                self.tip_idx = (self.tip_idx + 1) % DISCOVER_TIPS.len();
            }
        }
        let mut finished = false;
        if let Some(ref rx) = self.worker_rx {
            while let Ok(ev) = rx.try_recv() {
                match ev {
                    WorkerEvent::Progress(p) => {
                        if self.latest_progress.as_ref().map(|x| x.index) != Some(p.index) {
                            self.stage_started = Some(Instant::now());
                        }
                        if p.status == StepStatus::Done
                            && !self.completed_stages.contains(&p.name)
                        {
                            self.completed_stages.push(p.name.clone());
                        }
                        self.latest_progress = Some(p);
                    }
                    WorkerEvent::Log(line) => {
                        self.log_lines.push(line);
                        if self.log_lines.len() > 250 {
                            self.log_lines.drain(..50);
                        }
                    }
                    WorkerEvent::Done(Ok(report)) => {
                        self.display_fraction = 1.0;
                        self.install_report = Some(report);
                        self.install_finished = true;
                        self.status_notice = None;
                        finished = true;
                    }
                    WorkerEvent::Done(Err((err, _cmds))) => {
                        self.install_error = Some(err);
                        self.status_notice = None;
                        finished = true;
                    }
                }
            }
        }
        if finished {
            self.worker_rx = None;
        }
        if !self.install_finished
            && self.install_error.is_none()
            && let (Some(prog), Some(st)) = (&self.latest_progress, self.stage_started)
        {
            let f = smooth_stage_fraction(prog.index, prog.status, st.elapsed().as_secs_f64());
            if f > self.display_fraction {
                self.display_fraction = f;
            }
        }
    }

    pub fn is_installing(&self) -> bool {
        self.worker_rx.is_some()
    }

    pub fn handle_key(&mut self, key: KeyEvent) -> Option<i32> {
        if key.kind == KeyEventKind::Release {
            return None;
        }
        if key.code == KeyCode::Char('c') && key.modifiers.contains(KeyModifiers::CONTROL) {
            if self.is_installing() {
                self.status_notice = Some(
                    "Installation is in progress — please wait for safe completion.".to_string(),
                );
                return None;
            }
            return Some(EXIT_OK);
        }
        if self.show_log_modal {
            if matches!(key.code, KeyCode::Esc | KeyCode::Char('l') | KeyCode::Char('L')) {
                self.show_log_modal = false;
            }
            return None;
        }

        match self.state.step {
            0 => self.handle_welcome_key(key),
            1 => self.handle_locale_key(key),
            2 => self.handle_account_key(key),
            3 => self.handle_storage_key(key),
            4 => self.handle_security_key(key),
            5 => self.handle_review_key(key),
            _ => self.handle_install_key(key),
        }
    }

    fn handle_welcome_key(&mut self, key: KeyEvent) -> Option<i32> {
        match key.code {
            KeyCode::Up | KeyCode::Char('k') | KeyCode::Char('K') => {
                self.welcome_idx = (self.welcome_idx + 2) % 3;
            }
            KeyCode::Down | KeyCode::Char('j') | KeyCode::Char('J') => {
                self.welcome_idx = (self.welcome_idx + 1) % 3;
            }
            KeyCode::Char('1') => {
                if self.dry_run || self.preflight.offline_media_ready {
                    self.state.step = 1;
                    self.save();
                } else {
                    self.status_notice = Some("Offline installer image (kanso-root.sfs) not found.".to_string());
                }
            }
            KeyCode::Char('2') => return Some(EXIT_TRY_LIVE),
            KeyCode::Char('3') | KeyCode::Char('q') | KeyCode::Char('Q') => return Some(EXIT_OK),
            KeyCode::Enter => match self.welcome_idx {
                0 => {
                    if self.dry_run || self.preflight.offline_media_ready {
                        self.state.step = 1;
                        self.save();
                    } else {
                        self.status_notice = Some("Offline installer image (kanso-root.sfs) not found.".to_string());
                    }
                }
                1 => return Some(EXIT_TRY_LIVE),
                _ => return Some(EXIT_OK),
            },
            _ => {}
        }
        None
    }

    fn handle_locale_key(&mut self, key: KeyEvent) -> Option<i32> {
        match key.code {
            KeyCode::Esc => {
                self.state.step = 0;
                self.save();
            }
            KeyCode::Tab => {
                self.locale_focus = match self.locale_focus {
                    LocaleFocus::Keyboard => LocaleFocus::Timezone,
                    LocaleFocus::Timezone => LocaleFocus::Locale,
                    LocaleFocus::Locale => LocaleFocus::TestKey,
                    LocaleFocus::TestKey => LocaleFocus::Keyboard,
                };
            }
            KeyCode::BackTab => {
                self.locale_focus = match self.locale_focus {
                    LocaleFocus::Keyboard => LocaleFocus::TestKey,
                    LocaleFocus::Timezone => LocaleFocus::Keyboard,
                    LocaleFocus::Locale => LocaleFocus::Timezone,
                    LocaleFocus::TestKey => LocaleFocus::Locale,
                };
            }
            KeyCode::Up => match self.locale_focus {
                LocaleFocus::Keyboard => self.kb_idx = self.kb_idx.saturating_sub(1),
                LocaleFocus::Timezone => self.tz_idx = self.tz_idx.saturating_sub(1),
                LocaleFocus::Locale => {
                    let cur = SUPPORTED_LOCALES
                        .iter()
                        .position(|l| l.code == self.state.config.locale)
                        .unwrap_or(0);
                    let prev = (cur + SUPPORTED_LOCALES.len() - 1) % SUPPORTED_LOCALES.len();
                    self.state.config.locale = SUPPORTED_LOCALES[prev].code.to_string();
                }
                LocaleFocus::TestKey => {}
            },
            KeyCode::Down => match self.locale_focus {
                LocaleFocus::Keyboard => {
                    let max = filter_keyboards(&self.kb_query).len().saturating_sub(1);
                    self.kb_idx = (self.kb_idx + 1).min(max);
                }
                LocaleFocus::Timezone => {
                    let max = filter_timezones(&self.all_timezones, &self.tz_query)
                        .len()
                        .saturating_sub(1);
                    self.tz_idx = (self.tz_idx + 1).min(max);
                }
                LocaleFocus::Locale => {
                    let cur = SUPPORTED_LOCALES
                        .iter()
                        .position(|l| l.code == self.state.config.locale)
                        .unwrap_or(0);
                    let next = (cur + 1) % SUPPORTED_LOCALES.len();
                    self.state.config.locale = SUPPORTED_LOCALES[next].code.to_string();
                }
                LocaleFocus::TestKey => {}
            },
            KeyCode::Backspace => match self.locale_focus {
                LocaleFocus::Keyboard => {
                    self.kb_query.pop();
                    self.kb_idx = 0;
                }
                LocaleFocus::Timezone => {
                    self.tz_query.pop();
                    self.tz_idx = 0;
                }
                LocaleFocus::TestKey => {
                    self.kb_test_text.pop();
                }
                LocaleFocus::Locale => {}
            },
            KeyCode::Char(c) => match self.locale_focus {
                LocaleFocus::Keyboard => {
                    self.kb_query.push(c);
                    self.kb_idx = 0;
                }
                LocaleFocus::Timezone => {
                    self.tz_query.push(c);
                    self.tz_idx = 0;
                }
                LocaleFocus::TestKey => {
                    self.kb_test_text.push(c);
                }
                LocaleFocus::Locale => {}
            },
            KeyCode::Enter => {
                if self.locale_focus == LocaleFocus::Keyboard {
                    if let Some(kb) = filter_keyboards(&self.kb_query).get(self.kb_idx).copied()
                        && kb.code != self.state.config.keyboard_code
                    {
                        self.state.config.keyboard_code = kb.code.to_string();
                        self.state.keymap_reloaded = true;
                        self.state.step = 1;
                        self.save();
                        if let Some(parent) = self.state_file.parent() {
                            let _ = write_keymap_reload_env(kb, parent);
                        }
                        return Some(EXIT_RELOAD_KEYMAP);
                    }
                    self.locale_focus = LocaleFocus::Timezone;
                } else {
                    if let Some(tz) = filter_timezones(&self.all_timezones, &self.tz_query)
                        .get(self.tz_idx)
                        .copied()
                    {
                        self.state.config.timezone = tz.to_string();
                    }
                    self.state.step = 2;
                    self.save();
                }
            }
            _ => {}
        }
        None
    }

    fn handle_account_key(&mut self, key: KeyEvent) -> Option<i32> {
        if key.code == KeyCode::Char('e') && key.modifiers.contains(KeyModifiers::CONTROL) {
            self.show_password = !self.show_password;
            return None;
        }
        match key.code {
            KeyCode::Esc => {
                self.form_error = None;
                self.state.step = 1;
                self.save();
            }
            KeyCode::Tab | KeyCode::Down => {
                self.account_field = match self.account_field {
                    AccountField::FullName => AccountField::Username,
                    AccountField::Username => AccountField::Hostname,
                    AccountField::Hostname => AccountField::Password,
                    AccountField::Password => AccountField::Confirm,
                    AccountField::Confirm => AccountField::FullName,
                };
            }
            KeyCode::BackTab | KeyCode::Up => {
                self.account_field = match self.account_field {
                    AccountField::FullName => AccountField::Confirm,
                    AccountField::Username => AccountField::FullName,
                    AccountField::Hostname => AccountField::Username,
                    AccountField::Password => AccountField::Hostname,
                    AccountField::Confirm => AccountField::Password,
                };
            }
            KeyCode::Backspace => match self.account_field {
                AccountField::FullName => {
                    self.state.config.full_name.pop();
                }
                AccountField::Username => {
                    self.username_touched = true;
                    self.state.config.username.pop();
                }
                AccountField::Hostname => {
                    self.hostname_touched = true;
                    self.state.config.hostname.pop();
                }
                AccountField::Password => {
                    self.state.config.password.pop();
                }
                AccountField::Confirm => {
                    self.password_confirm.pop();
                }
            },
            KeyCode::Char(c) => match self.account_field {
                AccountField::FullName => {
                    self.state.config.full_name.push(c);
                    if !self.username_touched {
                        self.state.config.username = suggest_username(&self.state.config.full_name);
                    }
                    if !self.hostname_touched {
                        self.state.config.hostname =
                            suggest_hostname(&self.state.config.username, self.preflight.is_laptop);
                    }
                }
                AccountField::Username => {
                    self.username_touched = true;
                    self.state.config.username.push(c.to_ascii_lowercase());
                }
                AccountField::Hostname => {
                    self.hostname_touched = true;
                    self.state.config.hostname.push(c.to_ascii_lowercase());
                }
                AccountField::Password => {
                    self.state.config.password.push(c);
                }
                AccountField::Confirm => {
                    self.password_confirm.push(c);
                }
            },
            KeyCode::Enter => {
                if let Some(err) = validate_full_name(&self.state.config.full_name) {
                    self.form_error = Some(err);
                    return None;
                }
                if let Some(err) = validate_username(&self.state.config.username) {
                    self.form_error = Some(err);
                    return None;
                }
                if !validate_hostname(&self.state.config.hostname) {
                    self.form_error =
                        Some("Hostname must be lowercase letters, digits, or hyphens.".to_string());
                    return None;
                }
                let pw_errs = validate_password_pair(
                    &self.state.config.password,
                    &self.password_confirm,
                    4,
                    "Password",
                );
                if let Some(first) = pw_errs.first() {
                    self.form_error = Some(first.clone());
                    return None;
                }
                self.form_error = None;
                self.recompute_plan();
                self.state.step = 3;
                self.save();
            }
            _ => {}
        }
        None
    }

    fn handle_storage_key(&mut self, key: KeyEvent) -> Option<i32> {
        let count = self.usable_disks().len();
        match key.code {
            KeyCode::Esc => {
                self.status_notice = None;
                self.state.step = 2;
                self.save();
            }
            KeyCode::Up | KeyCode::Char('k') | KeyCode::Char('K') => {
                if count > 0 {
                    self.disk_idx = (self.disk_idx + count - 1) % count;
                    self.region_idx = 0;
                    self.status_notice = None;
                    self.recompute_plan();
                }
            }
            KeyCode::Down | KeyCode::Char('j') | KeyCode::Char('J') => {
                if count > 0 {
                    self.disk_idx = (self.disk_idx + 1) % count;
                    self.region_idx = 0;
                    self.status_notice = None;
                    self.recompute_plan();
                }
            }
            KeyCode::Char('m') | KeyCode::Char('M') | KeyCode::Char(' ') => {
                self.state.config.disk_mode = match self.state.config.disk_mode {
                    DiskMode::FullDisk => DiskMode::FreeSpace,
                    DiskMode::FreeSpace => DiskMode::FullDisk,
                };
                self.region_idx = 0;
                self.status_notice = None;
                self.recompute_plan();
            }
            KeyCode::Char('f') | KeyCode::Char('F') => {
                if let Some(disk) = self.usable_disks().get(self.disk_idx).copied() {
                    let num = self.qualifying_regions(disk).len();
                    if num > 1 {
                        self.region_idx = (self.region_idx + 1) % num;
                        self.recompute_plan();
                    }
                }
            }
            KeyCode::Char('u') | KeyCode::Char('U') => {
                self.unmount_selected_disk();
            }
            KeyCode::Char('r') | KeyCode::Char('R') => {
                self.status_notice = None;
                self.rescan_disks();
            }
            KeyCode::Enter => {
                if let Some(plan) = self.current_plan.clone() {
                    let chosen_region = if plan.mode == DiskMode::FreeSpace {
                        self.qualifying_regions(&plan.disk)
                            .get(self.region_idx)
                            .copied()
                            .or_else(|| plan.disk.largest_free_region())
                    } else {
                        None
                    };
                    let cfg = &mut self.state.config;
                    cfg.target_disk = plan.disk.path.clone();
                    cfg.target_disk_fingerprint = disk_fingerprint(&plan.disk);
                    cfg.disk_mode = plan.mode;
                    if plan.mode == DiskMode::FreeSpace {
                        if let Some(fr) = chosen_region {
                            cfg.free_space_start_mib = Some(fr.start_mib);
                            cfg.free_space_end_mib = Some(fr.end_mib);
                        }
                        cfg.reuse_esp_path = if !plan.esp_partition.format_partition {
                            Some(plan.esp_partition.path.clone())
                        } else {
                            None
                        };
                    } else {
                        cfg.free_space_start_mib = None;
                        cfg.free_space_end_mib = None;
                        cfg.reuse_esp_path = None;
                    }
                    self.state.confirmed_destructive = false;
                    self.security_focus = SecurityFocus::ModeToggle;
                    self.status_notice = None;
                    self.state.step = 4;
                    self.save();
                }
            }
            _ => {}
        }
        None
    }

    fn handle_security_key(&mut self, key: KeyEvent) -> Option<i32> {
        if key.code == KeyCode::Char('e') && key.modifiers.contains(KeyModifiers::CONTROL) {
            self.show_password = !self.show_password;
            return None;
        }
        if key.code == KeyCode::Char('u')
            && key.modifiers.contains(KeyModifiers::CONTROL)
            && self.state.config.luks_enabled
        {
            if self.state.config.password.chars().count() >= 8 {
                self.state.config.luks_passphrase = self.state.config.password.clone();
                self.luks_confirm = self.state.config.password.clone();
                self.form_error = None;
            } else {
                self.form_error =
                    Some("Your login password is shorter than 8 characters.".to_string());
            }
            return None;
        }

        match key.code {
            KeyCode::Esc => {
                self.form_error = None;
                self.state.step = 3;
                self.save();
            }
            KeyCode::Tab => {
                if self.state.config.luks_enabled {
                    self.security_focus = match self.security_focus {
                        SecurityFocus::ModeToggle => SecurityFocus::Passphrase,
                        SecurityFocus::Passphrase => SecurityFocus::Confirm,
                        SecurityFocus::Confirm => SecurityFocus::ModeToggle,
                    };
                }
            }
            KeyCode::BackTab => {
                if self.state.config.luks_enabled {
                    self.security_focus = match self.security_focus {
                        SecurityFocus::ModeToggle => SecurityFocus::Confirm,
                        SecurityFocus::Passphrase => SecurityFocus::ModeToggle,
                        SecurityFocus::Confirm => SecurityFocus::Passphrase,
                    };
                }
            }
            KeyCode::Up => {
                if self.state.config.luks_enabled {
                    self.security_focus = match self.security_focus {
                        SecurityFocus::ModeToggle => {
                            self.state.config.luks_enabled = false;
                            self.state.confirmed_destructive = false;
                            self.form_error = None;
                            self.recompute_plan();
                            SecurityFocus::ModeToggle
                        }
                        SecurityFocus::Passphrase => SecurityFocus::ModeToggle,
                        SecurityFocus::Confirm => SecurityFocus::Passphrase,
                    };
                } else {
                    self.state.config.luks_enabled = true;
                    self.state.confirmed_destructive = false;
                    self.form_error = None;
                    self.recompute_plan();
                }
            }
            KeyCode::Down => {
                if self.state.config.luks_enabled {
                    self.security_focus = match self.security_focus {
                        SecurityFocus::ModeToggle => SecurityFocus::Passphrase,
                        SecurityFocus::Passphrase => SecurityFocus::Confirm,
                        SecurityFocus::Confirm => SecurityFocus::Confirm,
                    };
                } else {
                    self.state.config.luks_enabled = true;
                    self.state.confirmed_destructive = false;
                    self.form_error = None;
                    self.recompute_plan();
                }
            }
            KeyCode::Char(' ') if self.security_focus == SecurityFocus::ModeToggle => {
                self.state.config.luks_enabled = !self.state.config.luks_enabled;
                self.state.confirmed_destructive = false;
                self.form_error = None;
                self.recompute_plan();
            }
            KeyCode::Backspace if self.state.config.luks_enabled => match self.security_focus {
                SecurityFocus::Passphrase => {
                    self.state.config.luks_passphrase.pop();
                }
                SecurityFocus::Confirm => {
                    self.luks_confirm.pop();
                }
                SecurityFocus::ModeToggle => {}
            },
            KeyCode::Char(c)
                if self.state.config.luks_enabled
                    && !key.modifiers.contains(KeyModifiers::CONTROL) =>
            {
                match self.security_focus {
                    SecurityFocus::Passphrase => self.state.config.luks_passphrase.push(c),
                    SecurityFocus::Confirm => self.luks_confirm.push(c),
                    SecurityFocus::ModeToggle => {}
                }
            }
            KeyCode::Enter => {
                if self.state.config.luks_enabled
                    && self.security_focus == SecurityFocus::ModeToggle
                    && self.state.config.luks_passphrase.is_empty()
                {
                    self.security_focus = SecurityFocus::Passphrase;
                    return None;
                }
                if self.state.config.luks_enabled {
                    let errs = validate_password_pair(
                        &self.state.config.luks_passphrase,
                        &self.luks_confirm,
                        8,
                        "Encryption passphrase",
                    );
                    if let Some(first) = errs.first() {
                        self.form_error = Some(first.clone());
                        return None;
                    }
                } else {
                    self.state.config.luks_passphrase.clear();
                    self.luks_confirm.clear();
                }
                self.form_error = None;
                // Re-probe battery status fresh right before Review and always require fresh confirmation.
                self.preflight = PreflightSummary::probe_default(self.dry_run);
                self.recompute_plan();
                self.state.confirmed_destructive = false;
                self.confirm_modal_open = false;
                self.confirm_modal_yes = false;
                self.state.step = 5;
                self.save();
            }
            _ => {}
        }
        None
    }

    fn handle_review_key(&mut self, key: KeyEvent) -> Option<i32> {
        if self.confirm_modal_open {
            match key.code {
                KeyCode::Esc | KeyCode::Char('n') | KeyCode::Char('N') => {
                    self.confirm_modal_open = false;
                    self.confirm_modal_yes = false;
                }
                KeyCode::Left
                | KeyCode::Right
                | KeyCode::Tab
                | KeyCode::BackTab
                | KeyCode::Char('h')
                | KeyCode::Char('l') => {
                    self.confirm_modal_yes = !self.confirm_modal_yes;
                }
                KeyCode::Enter => {
                    if self.confirm_modal_yes {
                        self.confirm_modal_open = false;
                        self.confirm_modal_yes = false;
                        self.state.step = 6;
                        self.save();
                        self.start_install();
                    } else {
                        self.confirm_modal_open = false;
                        self.confirm_modal_yes = false;
                    }
                }
                _ => {}
            }
            return None;
        }
        match key.code {
            KeyCode::Esc => {
                self.state.step = 4;
                self.save();
            }
            KeyCode::Char('1') => self.state.step = 1,
            KeyCode::Char('2') => self.state.step = 2,
            KeyCode::Char('3') => self.state.step = 3,
            KeyCode::Char('4') => self.state.step = 4,
            KeyCode::Char(' ') => {
                self.state.confirmed_destructive = !self.state.confirmed_destructive;
                self.save();
            }
            KeyCode::Enter => {
                if self.state.confirmed_destructive {
                    self.confirm_modal_open = true;
                    self.confirm_modal_yes = false;
                }
            }
            _ => {}
        }
        None
    }

    fn handle_install_key(&mut self, key: KeyEvent) -> Option<i32> {
        if matches!(key.code, KeyCode::Char('l') | KeyCode::Char('L')) {
            if self.install_error.is_some() || self.install_finished {
                self.show_log_modal = true;
            } else {
                self.show_logs = !self.show_logs;
            }
            return None;
        }
        if self.install_error.is_some() {
            match key.code {
                KeyCode::Up | KeyCode::Char('k') => self.done_menu_idx = (self.done_menu_idx + 1) % 2,
                KeyCode::Down | KeyCode::Char('j') => {
                    self.done_menu_idx = (self.done_menu_idx + 1) % 2
                }
                KeyCode::Enter => {
                    if self.done_menu_idx == 1 {
                        return Some(EXIT_OK);
                    }
                    self.install_error = None;
                    self.state.step = 3;
                    self.state.confirmed_destructive = false;
                    self.rescan_disks();
                    self.save();
                }
                _ => {}
            }
        } else if self.install_finished {
            match key.code {
                KeyCode::Up | KeyCode::Char('k') => self.done_menu_idx = (self.done_menu_idx + 2) % 3,
                KeyCode::Down | KeyCode::Char('j') => {
                    self.done_menu_idx = (self.done_menu_idx + 1) % 3
                }
                KeyCode::Enter => match self.done_menu_idx {
                    0 => {
                        if let Some(dir) = self.state_file.parent() {
                            let _ = std::fs::create_dir_all(dir);
                            let _ = std::fs::write(dir.join("reboot-requested"), "1\n");
                        }
                        return Some(EXIT_OK);
                    }
                    1 => return Some(EXIT_POWEROFF),
                    _ => return Some(EXIT_OK),
                },
                _ => {}
            }
        }
        None
    }
}

pub fn run_tui(state_file: PathBuf, dry_run: bool) -> i32 {
    if !io::stdin().is_terminal() || !io::stdout().is_terminal() {
        println!("Kanso OS Installer — run in a terminal or use --autoinstall / --rpc.");
        return EXIT_OK;
    }

    let mut app = TuiApp::new(state_file, dry_run);
    if enable_raw_mode().is_err() {
        eprintln!("ERROR: Could not enable raw terminal mode.");
        return 1;
    }
    let mut stdout = io::stdout();
    let _ = execute!(stdout, EnterAlternateScreen);

    let backend = CrosstermBackend::new(stdout);
    let mut terminal = match Terminal::new(backend) {
        Ok(t) => t,
        Err(e) => {
            let _ = disable_raw_mode();
            eprintln!("ERROR: Could not initialize TUI: {e}");
            return 1;
        }
    };

    let exit_code = loop {
        app.poll_worker();
        if terminal.draw(|f| render::draw_app(f, &app)).is_err() {
            break 1;
        }
        if event::poll(Duration::from_millis(60)).unwrap_or(false)
            && let Ok(Event::Key(key)) = event::read()
            && let Some(code) = app.handle_key(key)
        {
            break code;
        }
    };

    let _ = disable_raw_mode();
    let _ = execute!(terminal.backend_mut(), LeaveAlternateScreen);
    let _ = terminal.show_cursor();
    exit_code
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::backend::TestBackend;

    fn test_app() -> TuiApp {
        let state_file = std::env::temp_dir().join(format!(
            "kanso-tui-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));
        TuiApp::new(state_file, true)
    }

    #[test]
    fn tui_defaults_to_safe_dual_boot_on_windows_fixture() {
        // Pin UEFI: containerized CI has no /sys/firmware/efi, and BIOS (correctly) yields no
        // dual-boot plan, which made this test host-dependent.
        let mut app = test_app();
        app.firmware = Firmware::Uefi;
        app.recompute_plan();
        assert_eq!(app.disk_idx, 0);
        assert_eq!(app.state.config.disk_mode, DiskMode::FreeSpace);
        assert!(app.current_plan.as_ref().is_some_and(|p| !p.wipe_disk));
    }

    #[test]
    fn luks_passphrase_accepts_leading_u_spaces_and_safe_up_nav() {
        let mut app = test_app();
        app.state.step = 4;
        app.state.config.luks_enabled = true;
        app.security_focus = SecurityFocus::Passphrase;
        for ch in "umbrella horse 99".chars() {
            app.handle_key(KeyEvent::new(KeyCode::Char(ch), KeyModifiers::NONE));
        }
        assert!(app.state.config.luks_enabled);
        assert_eq!(app.state.config.luks_passphrase, "umbrella horse 99");

        // Pressing Down moves to Confirm, Up returns to Passphrase without disabling LUKS.
        app.handle_key(KeyEvent::new(KeyCode::Down, KeyModifiers::NONE));
        assert_eq!(app.security_focus, SecurityFocus::Confirm);
        app.handle_key(KeyEvent::new(KeyCode::Up, KeyModifiers::NONE));
        assert_eq!(app.security_focus, SecurityFocus::Passphrase);
        assert!(app.state.config.luks_enabled);
    }

    #[test]
    fn ctrl_c_is_blocked_while_install_worker_is_active() {
        let mut app = test_app();
        let (_tx, rx) = mpsc::channel();
        app.worker_rx = Some(rx);
        app.state.step = 6;
        let rc = app.handle_key(KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL));
        assert!(rc.is_none());
        assert!(app.status_notice.as_ref().is_some_and(|n| n.contains("in progress")));
    }

    #[test]
    fn account_rejects_colon_in_full_name() {
        let mut app = test_app();
        app.state.step = 2;
        app.state.config.full_name = "Alex:Admin".to_string();
        app.state.config.username = "alex".to_string();
        app.state.config.hostname = "alex-laptop".to_string();
        app.state.config.password = "Secret123!".to_string();
        app.password_confirm = "Secret123!".to_string();
        app.handle_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert_eq!(app.state.step, 2);
        assert!(app.form_error.as_ref().is_some_and(|e| e.contains("colon")));
    }

    #[test]
    fn review_requires_modal_confirmation_defaulting_to_go_back() {
        let mut app = test_app();
        app.state.config.full_name = "Alex Rivera".to_string();
        app.state.config.username = "alex".to_string();
        app.state.config.hostname = "alex-laptop".to_string();
        app.state.config.password = "Secret123!".to_string();
        app.password_confirm = "Secret123!".to_string();
        app.state.confirmed_destructive = true;
        app.state.step = 4;
        app.recompute_plan();

        // Entering Review from Security must reset any stale confirmation.
        app.handle_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert_eq!(app.state.step, 5);
        assert!(!app.state.confirmed_destructive);
        assert!(!app.confirm_modal_open);

        // Space checks confirmation, Enter opens modal with Go Back selected by default.
        app.handle_key(KeyEvent::new(KeyCode::Char(' '), KeyModifiers::NONE));
        assert!(app.state.confirmed_destructive);
        app.handle_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert_eq!(app.state.step, 5);
        assert!(app.confirm_modal_open);
        assert!(!app.confirm_modal_yes);

        // A second accidental Enter cancels back to Review without starting install.
        app.handle_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert_eq!(app.state.step, 5);
        assert!(!app.confirm_modal_open);

        // Re-open, move to confirm button, and press Enter to begin installation.
        app.handle_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert!(app.confirm_modal_open);
        app.handle_key(KeyEvent::new(KeyCode::Right, KeyModifiers::NONE));
        assert!(app.confirm_modal_yes);
        app.handle_key(KeyEvent::new(KeyCode::Enter, KeyModifiers::NONE));
        assert_eq!(app.state.step, 6);
        assert!(!app.confirm_modal_open);
    }

    #[test]
    fn kanso_mark_rows_have_uniform_width_and_straight_stem() {
        for (name, mark) in [
            ("KANSO_MARK_COMPACT", widgets::KANSO_MARK_COMPACT),
            ("KANSO_MARK_FULL", widgets::KANSO_MARK_FULL),
        ] {
            let expected_w = mark[0].chars().count();
            for (i, row) in mark.iter().enumerate() {
                assert_eq!(
                    row.chars().count(),
                    expected_w,
                    "{name} row {i} width mismatch"
                );
                assert!(
                    row.starts_with('█'),
                    "{name} row {i} must start with straight vertical pillar"
                );
            }
        }
    }

    #[test]
    fn header_has_left_padding_no_diamond_and_symmetric_step_rail() {
        for (w, h) in [(98u16, 28u16), (120u16, 34u16)] {
            let backend = TestBackend::new(w, h);
            let mut terminal = Terminal::new(backend).expect("test backend");
            let app = test_app();
            terminal
                .draw(|f| render::draw_app(f, &app))
                .expect("render welcome");
            let buf = terminal.backend().buffer();
            let header_rows: Vec<String> = (0..h)
                .map(|y| {
                    (0..w)
                        .map(|x| buf[(x, y)].symbol())
                        .collect::<String>()
                })
                .filter(|line| line.contains("Kanso OS"))
                .collect();
            let header = header_rows
                .first()
                .expect("header row with Kanso OS must exist");
            assert!(header.contains("  Kanso OS"), "expected left padding: {header:?}");
            assert!(!header.contains('◈'), "diamond icon must be removed: {header:?}");

            // When full rail fits, Welcome left gap and Install right gap must be symmetrical.
            if let Some(w_pos) = header.find("Welcome")
                && let Some(i_pos) = header.find("Install")
            {
                let brand_end = header.find("Kanso OS").expect("Kanso OS label") + "Kanso OS".len();
                let rail_end = header[i_pos..]
                    .find('│')
                    .map(|off| i_pos + off)
                    .unwrap_or(header.len());
                let left_gap = w_pos.saturating_sub(brand_end);
                let right_gap = rail_end.saturating_sub(i_pos + "Install".len());
                assert!(
                    right_gap >= 2,
                    "Install must have right breathing room at {w}x{h}: {header:?}"
                );
                assert!(
                    left_gap.abs_diff(right_gap) <= 1,
                    "rail should be symmetrically centered (left={left_gap}, right={right_gap}): {header:?}"
                );
            }
        }
    }

    #[test]
    fn renders_min_size_guard_when_terminal_too_small() {
        let backend = TestBackend::new(60, 16);
        let mut terminal = Terminal::new(backend).expect("test backend");
        let app = test_app();
        terminal
            .draw(|f| render::draw_app(f, &app))
            .expect("tiny render must succeed");
        let buf_text: String = terminal
            .backend()
            .buffer()
            .content()
            .iter()
            .map(|c| c.symbol())
            .collect();
        assert!(
            buf_text.contains("Terminal is too small"),
            "min-size guard must warn clearly on 60x16"
        );
    }

    #[test]
    fn renders_all_7_screens_without_panic_across_sizes() {
        for (w, h) in [(80u16, 24u16), (98u16, 28u16), (200u16, 60u16)] {
            let backend = TestBackend::new(w, h);
            let mut terminal = Terminal::new(backend).expect("test backend");
            let mut app = test_app();
            app.state.config.full_name = "Alex Rivera".to_string();
            app.state.config.username = "alex".to_string();
            app.state.config.hostname = "alex-laptop".to_string();
            app.state.config.password = "Secret123!".to_string();
            app.password_confirm = "Secret123!".to_string();
            app.state.config.luks_enabled = true;
            app.state.config.luks_passphrase = "Correct Horse Battery".to_string();
            app.luks_confirm = "Correct Horse Battery".to_string();
            app.form_error = Some("Sample validation error".to_string());
            app.recompute_plan();

            for step in 0..=6u8 {
                app.state.step = step;
                if step == 6 {
                    app.display_fraction = 0.62;
                    app.completed_stages =
                        vec!["Verify offline media & SHA-256 checksums".to_string()];
                }
                terminal
                    .draw(|f| render::draw_app(f, &app))
                    .expect("render must succeed");
            }
            // Verify error text actually rendered on Account screen.
            app.state.step = 2;
            terminal.draw(|f| render::draw_app(f, &app)).expect("account render");
            let buf_text: String = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|c| c.symbol())
                .collect();
            assert!(buf_text.contains("Sample validation error"), "error must remain visible at {w}x{h}");

            // Completion state
            app.state.step = 6;
            app.install_finished = true;
            app.display_fraction = 1.0;
            terminal.draw(|f| render::draw_app(f, &app)).expect("complete render");

            // Error recovery state
            app.install_finished = false;
            app.install_error = Some("mkfs.btrfs failed on /dev/nvme0n1p3".to_string());
            terminal.draw(|f| render::draw_app(f, &app)).expect("error render");
        }
    }
}
