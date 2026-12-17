//! MPRIS2 media player state over D-Bus and bounded album-art disk cache.

use std::collections::HashMap;
use std::fs;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;

use gdk_pixbuf::prelude::PixbufLoaderExt;
use gio::prelude::*;
use sha2::{Digest, Sha256};

const MAX_PLAYERS: usize = 10;
const MAX_ART_BYTES: u64 = 8 * 1024 * 1024;
const MAX_ART_DIM: i32 = 360;
const MAX_CACHE_FILES: usize = 32;
const DBUS_TIMEOUT_MS: i32 = 1500;
const MPRIS_PREFIX: &str = "org.mpris.MediaPlayer2.";
const MPRIS_PATH: &str = "/org/mpris/MediaPlayer2";
const MPRIS_PLAYER_IFACE: &str = "org.mpris.MediaPlayer2.Player";
const DBUS_PROPS_IFACE: &str = "org.freedesktop.DBus.Properties";

/// Snapshot of the currently active MPRIS2 media player.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct MediaSnapshot {
    pub title: String,
    pub artist: String,
    pub album: String,
    pub status: String,
    pub art_url: String,
    pub player: String,
    pub bus_name: String,
}

/// Lists up to 10 active MPRIS2 bus names on the session bus.
pub fn list_players(conn: &gio::DBusConnection) -> Vec<String> {
    let reply = conn.call_sync(
        Some("org.freedesktop.DBus"),
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "ListNames",
        None,
        Some(glib::VariantTy::new("(as)").expect("valid variant type")),
        gio::DBusCallFlags::NONE,
        DBUS_TIMEOUT_MS,
        gio::Cancellable::NONE,
    );
    let Ok(variant) = reply else {
        return Vec::new();
    };
    let Some(names) = variant.child_value(0).get::<Vec<String>>() else {
        return Vec::new();
    };
    names
        .into_iter()
        .filter(|name| name.starts_with(MPRIS_PREFIX))
        .take(MAX_PLAYERS)
        .collect()
}

/// Parses an MPRIS `org.freedesktop.DBus.Properties.GetAll` dictionary into a snapshot.
pub fn parse_mpris_properties(
    bus_name: &str,
    props: &HashMap<String, glib::Variant>,
) -> Option<MediaSnapshot> {
    let status = props
        .get("PlaybackStatus")
        .and_then(|v| v.get::<String>())
        .unwrap_or_default();
    if status != "Playing" && status != "Paused" {
        return None;
    }

    let metadata = props
        .get("Metadata")
        .and_then(|v| v.get::<HashMap<String, glib::Variant>>())
        .unwrap_or_default();

    let title = metadata
        .get("xesam:title")
        .and_then(variant_to_string)
        .unwrap_or_default();
    let artist = metadata
        .get("xesam:artist")
        .and_then(variant_to_artist)
        .unwrap_or_default();
    let album = metadata
        .get("xesam:album")
        .and_then(variant_to_string)
        .unwrap_or_default();
    let art_url = metadata
        .get("mpris:artUrl")
        .and_then(variant_to_string)
        .unwrap_or_default();

    let short_player = bus_name
        .strip_prefix(MPRIS_PREFIX)
        .unwrap_or(bus_name)
        .split('.')
        .next()
        .unwrap_or(bus_name)
        .to_string();

    Some(MediaSnapshot {
        title,
        artist,
        album,
        status,
        art_url,
        player: short_player,
        bus_name: bus_name.to_owned(),
    })
}

fn variant_to_string(variant: &glib::Variant) -> Option<String> {
    if let Some(s) = variant.get::<String>() {
        return Some(s);
    }
    if variant.is_container() && variant.n_children() == 1 {
        return variant.child_value(0).get::<String>();
    }
    None
}

fn variant_to_artist(variant: &glib::Variant) -> Option<String> {
    if let Some(list) = variant.get::<Vec<String>>() {
        let joined = list
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(", ");
        if !joined.is_empty() {
            return Some(joined);
        }
    }
    variant_to_string(variant)
}

/// Queries a single MPRIS2 bus name synchronously via `Properties.GetAll`.
pub fn query_player(conn: &gio::DBusConnection, bus_name: &str) -> Option<MediaSnapshot> {
    let reply = conn.call_sync(
        Some(bus_name),
        MPRIS_PATH,
        DBUS_PROPS_IFACE,
        "GetAll",
        Some(&(MPRIS_PLAYER_IFACE,).to_variant()),
        Some(glib::VariantTy::new("(a{sv})").expect("valid variant type")),
        gio::DBusCallFlags::NONE,
        DBUS_TIMEOUT_MS,
        gio::Cancellable::NONE,
    );
    let variant = reply.ok()?;
    let props = variant
        .child_value(0)
        .get::<HashMap<String, glib::Variant>>()?;
    parse_mpris_properties(bus_name, &props)
}

/// Resolve a desktop app for the source, without treating its MPRIS bus label as branding.
pub fn player_desktop_ids(snapshot: &MediaSnapshot) -> Vec<String> {
    let conn = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE).ok();
    let mut ids = Vec::new();
    if let Some(conn) = conn {
        let pid = conn.call_sync(
            Some("org.freedesktop.DBus"), "/org/freedesktop/DBus",
            "org.freedesktop.DBus", "GetConnectionUnixProcessID",
            Some(&(&snapshot.bus_name,).to_variant()), None,
            gio::DBusCallFlags::NONE, DBUS_TIMEOUT_MS, gio::Cancellable::NONE,
        ).ok().and_then(|reply| reply.get::<(u32,)>().map(|(pid,)| pid));
        let executable = pid.and_then(|pid| std::fs::read_link(format!("/proc/{pid}/exe")).ok());
        if executable.as_deref().is_some_and(is_zen_executable) {
            return ["app.zen_browser.zen", "zen-browser", "zen"]
                .into_iter().map(str::to_owned).collect();
        }
        let desktop = conn.call_sync(
            Some(&snapshot.bus_name), MPRIS_PATH, DBUS_PROPS_IFACE, "Get",
            Some(&("org.mpris.MediaPlayer2", "DesktopEntry").to_variant()), None,
            gio::DBusCallFlags::NONE, DBUS_TIMEOUT_MS, gio::Cancellable::NONE,
        ).ok().and_then(|reply| reply.get::<(glib::Variant,)>()?.0.get::<String>());
        if let Some(desktop) = desktop {
            ids.push(desktop);
        }
    }
    ids.push(snapshot.player.clone());
    ids
}

fn is_zen_executable(executable: &std::path::Path) -> bool {
    executable.components().any(|component|
        matches!(component.as_os_str().to_str(), Some("zen" | "zen-bin" | "zen-browser")))
}

/// Selects the active media snapshot from candidate snapshots:
/// first `Playing` wins; otherwise `preferred` if `include_paused`, otherwise first `Paused` if `include_paused`.
pub fn select_snapshot(
    candidates: &[MediaSnapshot],
    preferred: Option<&str>,
    include_paused: bool,
) -> Option<MediaSnapshot> {
    if let Some(playing) = candidates.iter().find(|c| c.status == "Playing") {
        return Some(playing.clone());
    }
    if !include_paused {
        return None;
    }
    if let Some(pref) = preferred.filter(|p| !p.is_empty())
        && let Some(found) = candidates.iter().find(|c| c.player == pref)
    {
        return Some(found.clone());
    }
    candidates.first().cloned()
}

/// Reads the current MPRIS snapshot directly over D-Bus without spawning subprocesses.
pub fn snapshot_dbus(
    conn: &gio::DBusConnection,
    preferred: Option<&str>,
    include_paused: bool,
) -> Option<MediaSnapshot> {
    let players = list_players(conn);
    let mut candidates = Vec::new();
    for bus_name in players {
        if let Some(snap) = query_player(conn, &bus_name) {
            if snap.status == "Playing" {
                return Some(snap);
            }
            candidates.push(snap);
        }
    }
    select_snapshot(&candidates, preferred, include_paused)
}

/// Reads the current MPRIS snapshot via session D-Bus, falling back to `playerctl` CLI if unavailable.
pub fn snapshot(preferred: Option<&str>, include_paused: bool) -> Option<MediaSnapshot> {
    if let Ok(conn) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) {
        if let Some(snap) = snapshot_dbus(&conn, preferred, include_paused) {
            return Some(snap);
        }
        return None;
    }
    snapshot_playerctl(preferred, include_paused)
}

fn snapshot_playerctl(preferred: Option<&str>, include_paused: bool) -> Option<MediaSnapshot> {
    let out = Command::new("playerctl")
        .args([
            "-a",
            "metadata",
            "--format",
            "{{playerName}}\t{{status}}\t{{xesam:title}}\t{{xesam:artist}}\t{{xesam:album}}\t{{mpris:artUrl}}",
        ])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let mut candidates = Vec::new();
    for line in text.lines().take(MAX_PLAYERS) {
        let mut parts = line.splitn(6, '\t');
        let Some(player) = parts.next() else {
            continue;
        };
        let Some(status) = parts.next() else {
            continue;
        };
        if status != "Playing" && status != "Paused" {
            continue;
        }
        let title = parts.next().unwrap_or_default().to_string();
        let artist = parts.next().unwrap_or_default().to_string();
        let album = parts.next().unwrap_or_default().to_string();
        let art_url = parts.next().unwrap_or_default().to_string();
        candidates.push(MediaSnapshot {
            title,
            artist,
            album,
            status: status.to_string(),
            art_url,
            player: player.to_string(),
            bus_name: format!("{MPRIS_PREFIX}{player}"),
        });
    }
    select_snapshot(&candidates, preferred, include_paused)
}

/// Sends an MPRIS2 playback control action (`Previous`, `PlayPause`, `Next`) to `player`.
pub fn player_action(conn: Option<&gio::DBusConnection>, player: &str, action: &str) -> bool {
    let method = match action {
        "Previous" | "previous" => "Previous",
        "PlayPause" | "play-pause" => "PlayPause",
        "Next" | "next" => "Next",
        _ => return false,
    };

    let owned_conn;
    let bus_conn = match conn {
        Some(c) => Some(c),
        None => {
            owned_conn = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE).ok();
            owned_conn.as_ref()
        }
    };

    if let Some(c) = bus_conn {
        let players = list_players(c);
        let target = if player.is_empty() {
            players.first().cloned()
        } else {
            players.into_iter().find(|name| {
                let short = name.strip_prefix(MPRIS_PREFIX).unwrap_or(name);
                short == player || short.split('.').next() == Some(player)
            })
        };
        if let Some(bus_name) = target
            && c.call_sync(
                Some(&bus_name),
                MPRIS_PATH,
                MPRIS_PLAYER_IFACE,
                method,
                None,
                None,
                gio::DBusCallFlags::NONE,
                DBUS_TIMEOUT_MS,
                gio::Cancellable::NONE,
            )
            .is_ok()
        {
            return true;
        }
    }

    let cli_action = match method {
        "Previous" => "previous",
        "PlayPause" => "play-pause",
        "Next" => "next",
        _ => return false,
    };
    let mut cmd = Command::new("playerctl");
    if !player.is_empty() {
        cmd.args(["-p", player]);
    }
    cmd.arg(cli_action)
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// Subscribes to MPRIS2 `PropertiesChanged` and `NameOwnerChanged` signals on the session bus.
///
/// The returned `SignalSubscription` handles automatically unsubscribe when dropped.
pub fn subscribe_mpris<F>(conn: &gio::DBusConnection, on_change: F) -> Vec<gio::SignalSubscription>
where
    F: Fn() + Clone + 'static,
{
    let cb1 = on_change.clone();
    let sub_props = conn.subscribe_to_signal(
        None,
        Some(DBUS_PROPS_IFACE),
        Some("PropertiesChanged"),
        Some(MPRIS_PATH),
        Some(MPRIS_PLAYER_IFACE),
        gio::DBusSignalFlags::NONE,
        move |sig| {
            let _ = sig;
            cb1();
        },
    );

    let sub_names = conn.subscribe_to_signal(
        Some("org.freedesktop.DBus"),
        Some("org.freedesktop.DBus"),
        Some("NameOwnerChanged"),
        Some("/org/freedesktop/DBus"),
        None,
        gio::DBusSignalFlags::NONE,
        move |sig| {
            if sig.parameters.is_container()
                && sig.parameters.n_children() > 0
                && let Some(name) = sig.parameters.child_value(0).get::<String>()
                && name.starts_with(MPRIS_PREFIX)
            {
                on_change();
            }
        },
    );

    vec![sub_props, sub_names]
}

/// Unsubscribes signal listeners previously returned by [`subscribe_mpris`].
pub fn unsubscribe_mpris(subs: Vec<gio::SignalSubscription>) {
    drop(subs);
}

/// Returns the default album-art cache directory (`~/.cache/kanso/album-art`).
pub fn default_art_cache_dir() -> Option<PathBuf> {
    let base = glib::user_cache_dir();
    Some(base.join("kanso").join("album-art"))
}

#[derive(Debug, PartialEq, Eq)]
enum ArtSource {
    File(PathBuf),
    Http(String),
}

fn parse_art_uri(uri: &str) -> Option<ArtSource> {
    let uri = uri.trim();
    if let Some(rest) = uri.strip_prefix("file://") {
        let (host, raw_path) = if let Some(slash) = rest.find('/') {
            (&rest[..slash], &rest[slash..])
        } else {
            return None;
        };
        if !host.is_empty() && host != "localhost" {
            return None;
        }
        let decoded = percent_decode(raw_path)?;
        return Some(ArtSource::File(PathBuf::from(decoded)));
    }
    if let Some(rest) = uri
        .strip_prefix("https://")
        .or_else(|| uri.strip_prefix("http://"))
    {
        let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
        if authority.is_empty() || authority.contains('@') {
            return None;
        }
        return Some(ArtSource::Http(uri.to_string()));
    }
    None
}

fn percent_decode(input: &str) -> Option<String> {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' {
            if i + 2 >= bytes.len() {
                return None;
            }
            let hi = (bytes[i + 1] as char).to_digit(16)?;
            let lo = (bytes[i + 2] as char).to_digit(16)?;
            out.push(((hi << 4) | lo) as u8);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8(out).ok()
}

/// Fetches, validates, scales (max 360x360 PNG), caches, and returns a local album-art file path.
pub fn cached_art(uri: &str) -> Option<PathBuf> {
    let dir = default_art_cache_dir()?;
    cached_art_in(uri, &dir)
}

/// Same as [`cached_art`] using a caller-supplied cache directory.
pub fn cached_art_in(uri: &str, cache_dir: &Path) -> Option<PathBuf> {
    let source = parse_art_uri(uri)?;
    let key = match &source {
        ArtSource::File(path) => {
            let meta = fs::metadata(path).ok()?;
            if !meta.is_file() || meta.len() > MAX_ART_BYTES {
                return None;
            }
            let mtime_ns = meta
                .mtime()
                .saturating_mul(1_000_000_000)
                .saturating_add(meta.mtime_nsec());
            format!("{uri}:{mtime_ns}:{}", meta.len())
        }
        ArtSource::Http(url) => url.clone(),
    };

    let mut hasher = Sha256::new();
    hasher.update(key.as_bytes());
    let hex: String = hasher
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    let target = cache_dir.join(format!("{hex}.png"));
    if target.is_file() {
        return Some(target);
    }

    fs::create_dir_all(cache_dir).ok()?;
    let _ = fs::set_permissions(cache_dir, fs::Permissions::from_mode(0o700));

    let raw_bytes = match source {
        ArtSource::File(path) => {
            let bytes = fs::read(&path).ok()?;
            if bytes.len() as u64 > MAX_ART_BYTES {
                return None;
            }
            bytes
        }
        ArtSource::Http(url) => {
            let output = Command::new("curl")
                .args([
                    "-fsSL",
                    "--max-time",
                    "2",
                    "--max-filesize",
                    &MAX_ART_BYTES.to_string(),
                    &url,
                ])
                .output()
                .ok()?;
            if !output.status.success() || output.stdout.len() as u64 > MAX_ART_BYTES {
                return None;
            }
            output.stdout
        }
    };

    let loader = gdk_pixbuf::PixbufLoader::new();
    loader.connect_size_prepared(|ldr, w, h| {
        if w > MAX_ART_DIM || h > MAX_ART_DIM {
            let scale = (MAX_ART_DIM as f64 / w.max(1) as f64)
                .min(MAX_ART_DIM as f64 / h.max(1) as f64);
            let nw = ((w as f64 * scale).round() as i32).max(1);
            let nh = ((h as f64 * scale).round() as i32).max(1);
            ldr.set_size(nw, nh);
        }
    });
    if loader.write(&raw_bytes).is_err() || loader.close().is_err() {
        return None;
    }
    let pixbuf = loader.pixbuf()?;

    let tmp = cache_dir.join(format!("{hex}.{}.tmp", std::process::id()));
    if pixbuf.savev(&tmp, "png", &[]).is_err() {
        let _ = fs::remove_file(&tmp);
        return None;
    }
    let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    if fs::rename(&tmp, &target).is_err() {
        let _ = fs::remove_file(&tmp);
        return None;
    }

    prune_cache(cache_dir);
    Some(target)
}

fn prune_cache(cache_dir: &Path) {
    let Ok(entries) = fs::read_dir(cache_dir) else {
        return;
    };
    let mut files: Vec<(std::time::SystemTime, PathBuf)> = entries
        .flatten()
        .filter_map(|entry| {
            let path = entry.path();
            if path.extension().and_then(|s| s.to_str()) != Some("png") {
                return None;
            }
            let modified = entry
                .metadata()
                .ok()
                .and_then(|m| m.modified().ok())
                .unwrap_or(std::time::SystemTime::UNIX_EPOCH);
            Some((modified, path))
        })
        .collect();

    if files.len() <= MAX_CACHE_FILES {
        return;
    }
    files.sort_by(|a, b| b.0.cmp(&a.0));
    for (_, old_path) in files.into_iter().skip(MAX_CACHE_FILES) {
        let _ = fs::remove_file(old_path);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(name: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let dir = std::env::temp_dir().join(format!(
            "kanso-shell-media-{name}-{}-{nanos}",
            std::process::id()
        ));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    #[test]
    fn distinguishes_zen_from_other_gecko_players_by_executable() {
        use std::path::Path;
        assert!(is_zen_executable(Path::new("/opt/zen-browser/zen-bin")));
        assert!(!is_zen_executable(Path::new("/opt/firefox/firefox-bin")));
    }

    #[test]
    fn validates_art_uris() {
        assert_eq!(parse_art_uri("ftp://example.com/a.png"), None);
        assert_eq!(parse_art_uri("javascript:alert(1)"), None);
        assert_eq!(parse_art_uri("file://remote/etc/passwd"), None);
        assert_eq!(parse_art_uri("https://user:pass@example.com/a.png"), None);
        assert_eq!(parse_art_uri("https:///missing-host.png"), None);
        assert_eq!(
            parse_art_uri("file://localhost/tmp/cover%20art.png"),
            Some(ArtSource::File(PathBuf::from("/tmp/cover art.png")))
        );
        assert_eq!(
            parse_art_uri("https://cdn.example.com/art.jpg"),
            Some(ArtSource::Http("https://cdn.example.com/art.jpg".into()))
        );
    }

    #[test]
    fn caches_and_revalidates_local_image() {
        let root = temp_dir("cache");
        let cache = root.join("cache");
        let src = root.join("cover.png");

        let pb = gdk_pixbuf::Pixbuf::new(gdk_pixbuf::Colorspace::Rgb, true, 8, 500, 250)
            .expect("pixbuf");
        pb.savev(&src, "png", &[]).expect("save source png");

        let uri = format!("file://{}", src.display());
        let cached1 = cached_art_in(&uri, &cache).expect("cached art 1");
        assert!(cached1.is_file());
        let scaled = gdk_pixbuf::Pixbuf::from_file(&cached1).expect("read cached png");
        assert_eq!(scaled.width(), 360);
        assert_eq!(scaled.height(), 180);

        let cached2 = cached_art_in(&uri, &cache).expect("cached art hit");
        assert_eq!(cached1, cached2);

        // Changing size alters the cache key and produces a new cache entry.
        let pb2 = gdk_pixbuf::Pixbuf::new(gdk_pixbuf::Colorspace::Rgb, true, 8, 400, 400)
            .expect("pixbuf 2");
        pb2.savev(&src, "png", &[]).expect("overwrite png");
        let cached3 = cached_art_in(&uri, &cache).expect("revalidated art");
        assert_ne!(cached1, cached3);

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn prunes_cache_beyond_32_files() {
        let root = temp_dir("prune");
        for i in 0..36 {
            let p = root.join(format!("item-{i:02}.png"));
            fs::write(&p, b"png").expect("write dummy");
        }
        prune_cache(&root);
        let count = fs::read_dir(&root)
            .expect("read dir")
            .filter(|e| {
                e.as_ref()
                    .map(|x| x.path().extension().and_then(|s| s.to_str()) == Some("png"))
                    .unwrap_or(false)
            })
            .count();
        assert_eq!(count, MAX_CACHE_FILES);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn parses_mpris_properties_and_selects_priority() {
        let mut meta: HashMap<String, glib::Variant> = HashMap::new();
        meta.insert("xesam:title".into(), "Track".to_variant());
        meta.insert(
            "xesam:artist".into(),
            vec!["Artist A".to_string(), "Artist B".to_string()].to_variant(),
        );
        meta.insert("xesam:album".into(), "Album".to_variant());
        meta.insert("mpris:artUrl".into(), "https://example.com/a.jpg".to_variant());

        let mut props: HashMap<String, glib::Variant> = HashMap::new();
        props.insert("PlaybackStatus".into(), "Paused".to_variant());
        props.insert("Metadata".into(), meta.to_variant());

        let paused = parse_mpris_properties("org.mpris.MediaPlayer2.spotify.instance12", &props)
            .expect("paused snapshot");
        assert_eq!(paused.player, "spotify");
        assert_eq!(paused.artist, "Artist A, Artist B");

        let mut playing = paused.clone();
        playing.player = "firefox".into();
        playing.status = "Playing".into();

        let chosen = select_snapshot(&[paused.clone(), playing.clone()], Some("spotify"), true)
            .expect("selected");
        assert_eq!(chosen.player, "firefox");

        assert_eq!(
            select_snapshot(std::slice::from_ref(&paused), None, false),
            None
        );
        assert_eq!(
            select_snapshot(std::slice::from_ref(&paused), Some("spotify"), true),
            Some(paused)
        );
    }
}
