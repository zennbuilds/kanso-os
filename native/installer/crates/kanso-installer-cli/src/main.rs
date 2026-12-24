//! CLI entrypoint for the Kanso OS offline Btrfs installer (`kanso-installer`).
//!
//! Deliberately links zero GTK4/GUI libraries so it runs cleanly inside the
//! minimal kmscon live ISO boot environment as well as acting as the privileged
//! `--rpc` backend for `kanso-installer-gui`.

mod rpc_server;
mod tui;
mod unattended;

use std::path::PathBuf;
use std::process::ExitCode;

use kanso_installer_core::cidata::{
    CidataEntry, default_cidata_search_dirs, discover_cidata_entry, discover_cidata_source,
    resolve_cidata_keyboard,
};
use kanso_installer_core::config::write_keymap_reload_env;
use kanso_installer_core::{EXIT_OK, EXIT_RELOAD_KEYMAP, EXIT_TRY_LIVE, EXIT_POWEROFF};

#[derive(Debug, Default)]
struct CliArgs {
    state_file: PathBuf,
    autoinstall: Option<PathBuf>,
    discover_cidata: bool,
    discover_cidata_mode: bool,
    autoinstall_discovered: bool,
    dry_run: bool,
    rpc: bool,
    help: bool,
    version: bool,
}

fn parse_args() -> Result<CliArgs, String> {
    let mut args = CliArgs {
        state_file: PathBuf::from("/run/kanso-installer/state.json"),
        ..Default::default()
    };
    let mut iter = std::env::args().skip(1);
    while let Some(flag) = iter.next() {
        match flag.as_str() {
            "--state-file" => {
                let val = iter
                    .next()
                    .ok_or_else(|| "Missing path after --state-file".to_string())?;
                args.state_file = PathBuf::from(val);
            }
            "--autoinstall" => {
                let val = iter
                    .next()
                    .ok_or_else(|| "Missing path after --autoinstall".to_string())?;
                args.autoinstall = Some(PathBuf::from(val));
            }
            "--discover-cidata" => args.discover_cidata = true,
            "--discover-cidata-mode" => args.discover_cidata_mode = true,
            "--autoinstall-discovered" => args.autoinstall_discovered = true,
            "--dry-run" => args.dry_run = true,
            "--rpc" => args.rpc = true,
            "--version" | "-V" => args.version = true,
            "--help" | "-h" => args.help = true,
            other => return Err(format!("Unknown argument: {other}")),
        }
    }
    Ok(args)
}

fn print_help() {
    println!(
        "Kanso OS Offline Btrfs Installer ({})\n\n\
         Usage: kanso-installer [OPTIONS]\n\n\
         Options:\n  \
           --state-file <PATH>       Wizard state JSON path (default: /run/kanso-installer/state.json)\n  \
           --autoinstall <PATH>      Run unattended install from NoCloud cidata JSON/YAML file or dir\n  \
           --discover-cidata         Exit 0 and print path if a cidata install source is present\n  \
           --discover-cidata-mode    Print 'try_live' or 'install' and exit 0 if cidata directive found\n  \
           --autoinstall-discovered  Automatically discover and run a NoCloud cidata install\n  \
           --rpc                     Run privileged newline-delimited JSON-RPC backend for GUI\n  \
           --dry-run                 Simulate disk & system operations without writing to drives\n  \
           -V, --version             Print installer version\n  \
           -h, --help                Show this help\n\n\
         Exit codes: {EXIT_OK}=OK, {EXIT_RELOAD_KEYMAP}=Reload keymap, {EXIT_TRY_LIVE}=Try Live, {EXIT_POWEROFF}=Poweroff",
        env!("CARGO_PKG_VERSION")
    );
}

fn run() -> i32 {
    let args = match parse_args() {
        Ok(a) => a,
        Err(err) => {
            eprintln!("ERROR: {err}");
            return 2;
        }
    };

    if args.help {
        print_help();
        return EXIT_OK;
    }
    if args.version {
        println!("kanso-installer {}", env!("CARGO_PKG_VERSION"));
        return EXIT_OK;
    }

    let search_dirs = default_cidata_search_dirs();

    if args.discover_cidata_mode {
        match discover_cidata_entry(&search_dirs) {
            Some(CidataEntry::TryLive { keyboard_code, .. }) => {
                if let Some(code) = keyboard_code
                    && let Some(layout) = resolve_cidata_keyboard(&code)
                    && let Some(parent) = args.state_file.parent()
                {
                    let _ = write_keymap_reload_env(layout, parent);
                }
                println!("try_live");
                return EXIT_OK;
            }
            Some(CidataEntry::Install { .. }) => {
                println!("install");
                return EXIT_OK;
            }
            None => return 1,
        }
    }

    if args.discover_cidata {
        return match discover_cidata_source(&search_dirs) {
            Some(path) => {
                println!("{}", path.display());
                EXIT_OK
            }
            None => 1,
        };
    }

    if args.rpc {
        return match rpc_server::run_rpc_server(args.dry_run, &args.state_file) {
            Ok(()) => EXIT_OK,
            Err(err) => {
                eprintln!("ERROR: RPC server failed: {err}");
                1
            }
        };
    }

    if args.autoinstall_discovered || args.autoinstall.is_some() {
        let target = if args.autoinstall_discovered {
            match discover_cidata_source(&search_dirs) {
                Some(p) => p,
                None => {
                    eprintln!("ERROR: No cidata source discovered.");
                    return 1;
                }
            }
        } else {
            match args.autoinstall {
                Some(p) => p,
                None => return 1,
            }
        };
        return match unattended::run_unattended(&target, args.dry_run) {
            Ok(code) => code,
            Err(err) => {
                eprintln!("ERROR: unattended Kanso OS install refused or failed: {err}");
                1
            }
        };
    }

    tui::run_tui(args.state_file, args.dry_run)
}

fn main() -> ExitCode {
    let code = run();
    ExitCode::from(code.clamp(0, 255) as u8)
}
