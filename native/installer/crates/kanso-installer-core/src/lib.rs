//! Shared core engine for the Kanso OS GUI and TUI installers.
//!
//! Contains zero UI framework dependencies so `kanso-installer` (kmscon TUI &
//! unattended cidata runner) never links GTK4 while `kanso-installer-gui`
//! shares the exact same disk discovery, safety invariants, partition planner,
//! Limine generator, and 8-stage installation engine.

pub mod cidata;
pub mod config;
pub mod disks;
pub mod engine;
pub mod errors;
pub mod firmware;
pub mod hardware;
pub mod limine;
pub mod rpc;
pub mod theme;

/// Process exited cleanly (or user chose Rescue Shell).
pub const EXIT_OK: i32 = 0;
/// Exit code requesting kmscon restart with newly written `keymap.env`.
pub const EXIT_RELOAD_KEYMAP: i32 = 75;
/// Exit code requesting launch of Try Kanso Live (`kanso-try-live`).
pub const EXIT_TRY_LIVE: i32 = 76;
/// Exit code requesting immediate system poweroff (unattended VM builds).
pub const EXIT_POWEROFF: i32 = 77;
