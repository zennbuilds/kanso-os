//! Runtime paths (`XDG_RUNTIME_DIR`, `XDG_STATE_HOME`, `kanso/source`, packaged `/usr`).

use std::env;
use std::path::{Path, PathBuf};

const DEFAULT_PACKAGED_SHARE: &str = "/usr/share/kanso";
const DEFAULT_PACKAGED_LIB: &str = "/usr/lib/kanso";

/// Resolved repository, state, cache, and runtime directories for `kanso-shell`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RepoPaths {
    pub repo_root: PathBuf,
    pub home_dir: PathBuf,
    pub state_dir: PathBuf,
    pub cache_dir: PathBuf,
    pub runtime_dir: PathBuf,
    pub preferences_file: PathBuf,
    pub defaults_file: PathBuf,
    pub palette_file: PathBuf,
    pub themes_dir: PathBuf,
    pub user_themes_dir: PathBuf,
    pub assets_icons_dir: PathBuf,
    pub current_wallpaper: PathBuf,
    pub scripts_dir: PathBuf,
    pub native_material_build_dir: PathBuf,
}

impl RepoPaths {
    /// Resolve all paths from the current process environment and filesystem layout.
    pub fn resolve() -> Self {
        let home_dir = env::var_os("HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("/tmp"));
        let xdg_config = env::var_os("XDG_CONFIG_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        let xdg_state = env::var_os("XDG_STATE_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        let xdg_cache = env::var_os("XDG_CACHE_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        let xdg_runtime = env::var_os("XDG_RUNTIME_DIR")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        let env_root = env::var_os("KANSO_DESKTOP_ROOT")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        let env_material_build = env::var_os("KANSO_NATIVE_GLASS_BUILD")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from);
        let exe_path = env::current_exe().ok();
        let cwd = env::current_dir().ok();
        let uid = unsafe { libc::geteuid() };

        Self::resolve_with_system(
            home_dir,
            xdg_config,
            xdg_state,
            xdg_cache,
            xdg_runtime,
            env_root,
            env_material_build,
            exe_path,
            cwd,
            PathBuf::from(DEFAULT_PACKAGED_SHARE),
            PathBuf::from(DEFAULT_PACKAGED_LIB),
            uid,
        )
    }

    /// Deterministic path resolution for testing and isolated environments.
    #[allow(clippy::too_many_arguments)]
    pub fn resolve_with(
        home_dir: PathBuf,
        xdg_state_home: Option<PathBuf>,
        xdg_cache_home: Option<PathBuf>,
        xdg_runtime_dir: Option<PathBuf>,
        kanso_desktop_root: Option<PathBuf>,
        kanso_native_glass_build: Option<PathBuf>,
        exe_path: Option<PathBuf>,
        cwd: Option<PathBuf>,
        uid: u32,
    ) -> Self {
        Self::resolve_with_system(
            home_dir,
            None,
            xdg_state_home,
            xdg_cache_home,
            xdg_runtime_dir,
            kanso_desktop_root,
            kanso_native_glass_build,
            exe_path,
            cwd,
            PathBuf::from(DEFAULT_PACKAGED_SHARE),
            PathBuf::from(DEFAULT_PACKAGED_LIB),
            uid,
        )
    }

    /// Deterministic path resolution with configurable packaged system roots.
    #[allow(clippy::too_many_arguments)]
    pub fn resolve_with_system(
        home_dir: PathBuf,
        xdg_config_home: Option<PathBuf>,
        xdg_state_home: Option<PathBuf>,
        xdg_cache_home: Option<PathBuf>,
        xdg_runtime_dir: Option<PathBuf>,
        kanso_desktop_root: Option<PathBuf>,
        kanso_native_glass_build: Option<PathBuf>,
        exe_path: Option<PathBuf>,
        cwd: Option<PathBuf>,
        system_share: PathBuf,
        system_lib: PathBuf,
        uid: u32,
    ) -> Self {
        let config_dir = xdg_config_home.unwrap_or_else(|| home_dir.join(".config"));
        let state_base = xdg_state_home.unwrap_or_else(|| home_dir.join(".local/state"));
        let state_dir = state_base.join("kanso");
        let cache_dir = xdg_cache_home.unwrap_or_else(|| home_dir.join(".cache"));
        let runtime_dir =
            xdg_runtime_dir.unwrap_or_else(|| PathBuf::from(format!("/run/user/{uid}")));
        let native_material_build_dir =
            kanso_native_glass_build.unwrap_or_else(|| cache_dir.join("native-material-build"));

        if let Some(repo_root) = resolve_checkout_root(
            kanso_desktop_root.as_deref(),
            exe_path.as_deref(),
            cwd.as_deref(),
            &home_dir,
        ) {
            return Self {
                preferences_file: repo_root.join("settings/preferences.json"),
                defaults_file: repo_root.join("settings/defaults.json"),
                palette_file: state_dir.join("gtk-apps-theme.json"),
                themes_dir: repo_root.join("themes"),
                user_themes_dir: state_dir.join("themes"),
                assets_icons_dir: repo_root.join("assets/shell/icons"),
                current_wallpaper: state_dir.join("current-wallpaper"),
                scripts_dir: repo_root.join("scripts"),
                repo_root,
                home_dir,
                state_dir,
                cache_dir,
                runtime_dir,
                native_material_build_dir,
            };
        }

        Self {
            preferences_file: config_dir.join("kanso/preferences.json"),
            defaults_file: system_share.join("settings/defaults.json"),
            palette_file: state_dir.join("gtk-apps-theme.json"),
            themes_dir: system_share.join("themes"),
            user_themes_dir: state_dir.join("themes"),
            assets_icons_dir: system_share.join("shell/icons"),
            current_wallpaper: state_dir.join("current-wallpaper"),
            scripts_dir: system_lib.join("scripts"),
            repo_root: system_share,
            home_dir,
            state_dir,
            cache_dir,
            runtime_dir,
            native_material_build_dir,
        }
    }

    /// Resolve a script path inside `scripts_dir`.
    pub fn script(&self, name: &str) -> PathBuf {
        self.scripts_dir.join(name)
    }
}

fn looks_like_repo_root(dir: &Path) -> bool {
    dir.join("settings/defaults.json").is_file() && dir.join("scripts").is_dir()
}

fn find_repo_in_ancestors(start: &Path) -> Option<PathBuf> {
    let canonical = start.canonicalize().ok().unwrap_or_else(|| start.to_path_buf());
    for ancestor in canonical.ancestors() {
        if looks_like_repo_root(ancestor) {
            return Some(ancestor.to_path_buf());
        }
    }
    None
}

fn resolve_checkout_root(
    env_root: Option<&Path>,
    exe_path: Option<&Path>,
    cwd: Option<&Path>,
    home_dir: &Path,
) -> Option<PathBuf> {
    if let Some(root) = env_root {
        if looks_like_repo_root(root) {
            return Some(root.canonicalize().unwrap_or_else(|_| root.to_path_buf()));
        }
        if root.is_dir() {
            return Some(root.to_path_buf());
        }
    }

    if let Some(exe) = exe_path
        && let Some(found) = find_repo_in_ancestors(exe)
    {
        return Some(found);
    }

    if let Some(dir) = cwd
        && let Some(found) = find_repo_in_ancestors(dir)
    {
        return Some(found);
    }

    let registered = home_dir.join(".local/share/kanso/source");
    if let Ok(target) = registered.canonicalize()
        && looks_like_repo_root(&target)
    {
        return Some(target);
    }

    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::os::unix::fs::symlink;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_dir(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = env::temp_dir().join(format!("kanso-shell-paths-{label}-{nanos}-{}", std::process::id()));
        fs::create_dir_all(&dir).expect("create temp dir");
        dir
    }

    fn make_fake_repo(root: &Path) {
        fs::create_dir_all(root.join("settings")).expect("settings dir");
        fs::create_dir_all(root.join("scripts")).expect("scripts dir");
        fs::write(root.join("settings/defaults.json"), "{}").expect("defaults.json");
    }

    #[test]
    fn env_root_takes_precedence_over_exe_and_cwd() {
        let root = temp_dir("env");
        let env_repo = root.join("env-repo");
        let cwd_repo = root.join("cwd-repo");
        make_fake_repo(&env_repo);
        make_fake_repo(&cwd_repo);

        let resolved = RepoPaths::resolve_with(
            root.join("home"),
            None,
            None,
            None,
            Some(env_repo.clone()),
            None,
            Some(cwd_repo.join("native/shell/target/debug/kanso-shell")),
            Some(cwd_repo),
            1000,
        );

        assert_eq!(resolved.repo_root, env_repo.canonicalize().expect("canon"));
        assert_eq!(resolved.preferences_file, resolved.repo_root.join("settings/preferences.json"));
        assert_eq!(resolved.palette_file, root.join("home/.local/state/kanso/gtk-apps-theme.json"));
        assert_eq!(resolved.runtime_dir, PathBuf::from("/run/user/1000"));
        assert_eq!(resolved.native_material_build_dir, root.join("home/.cache/native-material-build"));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn exe_ancestors_resolve_repo_before_registered_source() {
        let root = temp_dir("exe");
        let exe_repo = root.join("checkout");
        make_fake_repo(&exe_repo);
        let exe = exe_repo.join("native/shell/target/release/kanso-shell");
        fs::create_dir_all(exe.parent().expect("parent")).expect("exe parent");
        fs::write(&exe, b"").expect("exe file");

        let resolved = RepoPaths::resolve_with(
            root.join("home"),
            Some(root.join("custom-state")),
            Some(root.join("custom-cache")),
            Some(root.join("custom-run")),
            None,
            Some(root.join("custom-material")),
            Some(exe),
            Some(root.join("unrelated-cwd")),
            1000,
        );

        assert_eq!(resolved.repo_root, exe_repo.canonicalize().expect("canon"));
        assert_eq!(resolved.state_dir, root.join("custom-state/kanso"));
        assert_eq!(resolved.cache_dir, root.join("custom-cache"));
        assert_eq!(resolved.runtime_dir, root.join("custom-run"));
        assert_eq!(resolved.native_material_build_dir, root.join("custom-material"));
        assert_eq!(resolved.current_wallpaper, root.join("custom-state/kanso/current-wallpaper"));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn registered_source_symlink_fallback_resolves_when_cwd_outside_repo() {
        let root = temp_dir("reg");
        let real_repo = root.join("actual-repo");
        make_fake_repo(&real_repo);
        let home = root.join("home");
        let reg_parent = home.join(".local/share/kanso");
        fs::create_dir_all(&reg_parent).expect("reg parent");
        symlink(&real_repo, reg_parent.join("source")).expect("symlink");

        let resolved = RepoPaths::resolve_with(
            home,
            None,
            None,
            None,
            None,
            None,
            None,
            Some(root.join("elsewhere")),
            1000,
        );

        assert_eq!(resolved.repo_root, real_repo.canonicalize().expect("canon"));
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn packaged_paths_resolve_to_system_and_xdg_dirs() {
        let root = temp_dir("packaged");
        let home = root.join("home");
        let config = home.join(".config");
        let system_share = root.join("usr/share/kanso");
        let system_lib = root.join("usr/lib/kanso");
        fs::create_dir_all(&home).expect("home");

        let packaged = RepoPaths::resolve_with_system(
            home.clone(),
            Some(config.clone()),
            None,
            None,
            None,
            None,
            None,
            Some(PathBuf::from("/usr/bin/kanso-shell")),
            Some(home),
            system_share.clone(),
            system_lib.clone(),
            1000,
        );

        assert_eq!(packaged.repo_root, system_share);
        assert_eq!(packaged.preferences_file, config.join("kanso/preferences.json"));
        assert_eq!(packaged.defaults_file, system_share.join("settings/defaults.json"));
        assert_eq!(packaged.themes_dir, system_share.join("themes"));
        assert_eq!(packaged.assets_icons_dir, system_share.join("shell/icons"));
        assert_eq!(packaged.scripts_dir, system_lib.join("scripts"));

        let _ = fs::remove_dir_all(&root);
    }
}
