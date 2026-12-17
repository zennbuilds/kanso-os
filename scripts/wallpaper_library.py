"""Find theme defaults, related artwork, and wallpapers imported by the user."""

from dataclasses import dataclass
import filecmp
from pathlib import Path
import shutil
import tempfile

from theme_engine import BUILTINS, CATPPUCCIN_THEMES, catalog, normalize_theme_id
from wallpaper_media import MEDIA_TYPES

THEME_PREFIXES = {
    "dot_mono": ("dot-prism-monochrome-", "dot-ferrofluid-monochrome-"),
    "dot_spectrum": ("dot-prism-spectrum-", "dot-ferrofluid-spectrum-"),
    "cloud": ("cloudscape-",),
    "cloud_ink": ("cloud-ink-",),
    "sea_glass": ("sea-glass-",),
    **dict.fromkeys(("y2k", "y2k_air", "y2k_light"), ("y2k-",)),
    **dict.fromkeys(CATPPUCCIN_THEMES, ("catppuccin-terraces-", "catppuccin-balcony-")),
    "flex": ("flex-onboarding-",),
}


def state_value(state, name):
    try:
        return (state / name).read_text().strip()
    except OSError:
        return ""


def default_wallpaper_directory(repo: Path) -> Path:
    import kanso_paths
    return kanso_paths.wallpapers_dir(repo=repo)


def list_wallpapers(directory):
    if not directory.is_dir():
        return []
    return sorted({path.resolve() for path in directory.iterdir()
                   if path.suffix.lower() in MEDIA_TYPES and path.is_file()
                   and "Screenshots" not in path.parts}, key=lambda path: path.name.casefold())


def same_wallpaper(first: Path, second: Path) -> bool:
    try:
        return filecmp.cmp(first, second, shallow=False)
    except OSError:
        return False


def canonical_copies(paths) -> dict[Path, Path]:
    """Prefer the first copy and compare bytes only for equal-size candidates."""
    canonical = {}
    by_size: dict[int, list[Path]] = {}
    for path in dict.fromkeys(paths):
        try:
            peers = by_size.setdefault(path.stat().st_size, [])
        except OSError:
            canonical[path] = path
            continue
        match = next((peer for peer in peers if same_wallpaper(path, peer)), None)
        if match is None:
            peers.append(path)
        canonical[path] = match or path
    return canonical


def active_wallpaper_source(state: Path) -> Path | None:
    marker = state / "wallpaper-source"
    if marker.is_symlink() or not marker.is_file():
        return None
    try:
        with marker.open(encoding="utf-8") as handle:
            source = handle.readline().strip()
    except (OSError, UnicodeError):
        return None
    return Path(source).resolve() if source else None


def theme_default(theme_dir: Path, mode: str) -> Path | None:
    names = (f"wp-{mode}.png", f"wp-{mode}.jpg", "naruto_wp.png", "wp.jpg", "wp.png")
    return next((path.resolve() for name in names if (path := theme_dir / name).is_file()), None)


@dataclass(frozen=True)
class WallpaperLibrary:
    theme: str
    theme_name: str
    mode: str
    directory: Path
    default: Path | None
    active: Path | None
    tailored: tuple[Path, ...]
    general: tuple[Path, ...]


def load_library(repo, state, directory, imported, explicit_directory=False):
    theme = normalize_theme_id(state_value(state, "active-theme"))
    appearance = state_value(state, "appearance-mode")
    mode = appearance or ("light" if theme == "sea_glass" else "dark")
    entry = catalog(state=state, repo=repo).get(theme)
    if entry is None and theme in BUILTINS:
        entry = {"path": repo / "themes" / theme, "name": BUILTINS[theme]}
    bundled_dir = default_wallpaper_directory(repo)
    bundled = list_wallpapers(bundled_dir)
    selected = bundled if directory == bundled_dir else list_wallpapers(directory)
    if not selected and not explicit_directory:
        directory = bundled_dir
    default = None
    theme_paths = ()
    if entry:
        theme_dir = entry["path"]
        other_mode = "light" if mode == "dark" else "dark"
        default = theme_default(theme_dir, mode)
        alternates = (default, theme_default(theme_dir, other_mode))
        collection = list_wallpapers(theme_dir / "wallpapers")
        prefixes = THEME_PREFIXES.get(theme, ())
        related = [path for path in bundled if path.name.startswith(prefixes)]
        theme_paths = tuple(path for path in (*alternates, *collection, *related) if path is not None)

    active = active_wallpaper_source(state)
    personal_paths = (*list_wallpapers(imported), *selected)
    sources = (*bundled, *theme_paths, *personal_paths)
    canonical = canonical_copies((*sources, active) if active is not None else sources)
    tailored = dict.fromkeys(canonical[path] for path in theme_paths)
    general = dict.fromkeys(canonical[path] for path in (*bundled, *personal_paths))
    return WallpaperLibrary(
        theme=theme, theme_name=entry["name"] if entry else "Current theme", mode=mode,
        directory=directory, default=canonical.get(default), active=canonical.get(active),
        tailored=tuple(tailored), general=tuple(path for path in general if path not in tailored),
    )


def save_directory(directory, state):
    marker = state / ".managed-by-kanso"
    if state.is_symlink() or marker.is_symlink() or not marker.is_file():
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state,
                                     prefix=".wallpaper-directory.", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(f"{directory}\n")
            handle.close()
            temporary.replace(state / "wallpaper-directory")
        finally:
            temporary.unlink(missing_ok=True)


def import_wallpapers(sources, destination):
    for source in sources:
        if source.suffix.lower() not in MEDIA_TYPES or not source.is_file():
            raise ValueError(f"Choose a supported wallpaper file: {source.name}")
    destination.mkdir(parents=True, exist_ok=True)
    imported = []
    for source in sources:
        target = destination / source.name
        index = 2
        while target.exists() and not filecmp.cmp(source, target, shallow=False):
            target = destination / f"{source.stem} ({index}){source.suffix}"
            index += 1
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=destination, prefix=".import-", delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    with source.open("rb") as data:
                        shutil.copyfileobj(data, handle)
                    handle.close()
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
        imported.append(target)
    return imported
