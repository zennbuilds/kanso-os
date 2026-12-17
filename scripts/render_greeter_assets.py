#!/usr/bin/env python3
"""Render themed wallpaper and palette assets for the greetd login screen."""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps

import kanso_paths

ROOT = kanso_paths.share_root()
for candidate_scripts in (ROOT / "scripts", kanso_paths.DEFAULT_PACKAGED_LIB / "scripts", kanso_paths.DEFAULT_PACKAGED_LIB / "themes"):
    if candidate_scripts.is_dir() and str(candidate_scripts) not in sys.path:
        sys.path.insert(0, str(candidate_scripts))
from desktop_appearance import luminance, mix, palette, rgb  # noqa: E402
from login_style import AVATAR_SIZE, screen_style  # noqa: E402
from theme_engine import STATE, normalize_theme_id, theme_directory  # noqa: E402

LOGIN_SIZE = (1920, 1080)
MARK_SIZE = (256, 256)
KANSO_MARK_POLYGONS = (
    ((72, 72), (172, 72), (172, 440), (72, 440)),
    ((204, 72), (440, 72), (204, 308)),
    ((310, 244), (440, 374), (440, 440), (336, 440), (225, 329)),
)


def _rgba_hex(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = (round(value * 255) for value in rgb(color))
    return (r, g, b, alpha)


def brand_mark(colors: dict[str, str]) -> Image.Image:
    """Render the geometric Kanso OS mark tinted to the active light/dark palette."""
    light_mode = luminance(colors["bg"]) >= 0.179
    if light_mode:
        tones = (
            mix(colors["fg"], colors["primary"], 0.10),
            mix(colors["fg"], colors["primary"], 0.36),
            mix(colors["fg"], colors["primary"], 0.62),
        )
    else:
        tones = (
            mix(colors["fg"], colors["primary"], 0.14),
            mix(colors["fg"], colors["primary"], 0.42),
            colors["primary"],
        )
    canvas = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    for polygon, tone in zip(KANSO_MARK_POLYGONS, tones):
        draw.polygon(polygon, fill=_rgba_hex(tone))
    return canvas.resize(MARK_SIZE, resample=Image.Resampling.LANCZOS)


def resolve_wallpaper(repo: Path, state_dir: Path, appearance: dict, explicit: Path | None) -> Path | None:
    """Locate the wallpaper to render behind the login card."""
    if appearance.get("system_background"):
        return None
    if explicit is not None and explicit.is_file():
        return explicit
    current = state_dir / "current-wallpaper"
    if current.is_file():
        return current
    theme = appearance.get("theme", "monochrome")
    mode = appearance.get("mode", "dark")
    try:
        theme_dir = theme_directory(theme, state=state_dir, repo=repo)
    except (OSError, ValueError):
        return None
    for candidate in (f"wp-{mode}.png", f"wp-{mode}.jpg", "naruto_wp.png", "wp.jpg", "wp.png"):
        path = theme_dir / candidate
        if path.is_file():
            return path
    return None


def render_wallpaper_background(wallpaper: Path, brightness: float, contrast: float, target: Path) -> None:
    """Create a cover-fitted, softly blurred wallpaper matching Hyprlock's backdrop."""
    with Image.open(wallpaper) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        fitted = ImageOps.fit(image, LOGIN_SIZE, method=Image.Resampling.LANCZOS)
    blurred = fitted.filter(ImageFilter.GaussianBlur(radius=18))
    toned = ImageEnhance.Brightness(blurred).enhance(brightness)
    toned = ImageEnhance.Contrast(toned).enhance(contrast)
    toned.save(target, format="PNG", optimize=False, compress_level=6)


def render_solid_background(colors: dict[str, str], target: Path) -> None:
    """Render a clean, minimal solid background with a subtle center glow."""
    bg = tuple(round(value * 255) for value in rgb(colors["bg"]))
    accent = tuple(round(value * 255) for value in rgb(colors["primary"]))
    canvas = Image.new("RGB", LOGIN_SIZE, bg)
    overlay = Image.new("RGBA", LOGIN_SIZE, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    cx, cy = LOGIN_SIZE[0] // 2, LOGIN_SIZE[1] // 2
    max_radius = int(min(LOGIN_SIZE) * 0.65)
    for step in range(24, 0, -1):
        ratio = step / 24
        alpha = round(14 * (1 - ratio) ** 1.6)
        if alpha <= 0:
            continue
        r = int(max_radius * ratio)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*accent, alpha))
    combined = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    combined.save(target, format="PNG", optimize=False, compress_level=6)


def render_regreet_css(template: str, colors: dict[str, str]) -> str:
    mapping = {
        "#080b10": colors["bg"],
        "#f3f6fb": colors["fg"],
        "#8b98ab": colors["fg-muted"],
        "#9eb8e8": colors["primary"],
        "#263244": colors["elevated"],
        "#101722": colors["surface"],
        "#10151d": colors["surface"],
        "#172130": mix(colors["bg"], colors["primary"], 0.12),
        "#1c2a3d": mix(colors["bg"], colors["primary"], 0.18),
        "#526789": mix(colors["bg"], colors["primary"], 0.5),
        "#c4cddd": colors["fg"],
        "#9eabbc": colors["fg-muted"],
        "#f3d9df": colors["red"],
        "#533d4a": mix(colors["bg"], colors["red"], 0.4),
        "#251820": mix(colors["bg"], colors["red"], 0.08),
    }
    css = re.sub(r"#[0-9a-f]{6}", lambda match: mapping.get(match[0], match[0]), template)
    css = css.replace("rgba(8, 11, 16, 0.78)", colors["surface"])
    css = css.replace("rgba(158, 184, 232, 0.45)", mix(colors["bg"], colors["primary"], 0.45))
    return css


def render_greeter_assets(
    *,
    repo: Path = ROOT,
    palette_path: Path | None = None,
    wallpaper_path: Path | None = None,
    output_dir: Path | None = None,
    include_profile: bool = False,
) -> dict:
    greeter_dir = output_dir or kanso_paths.system_dir("greeter", repo=repo)
    greeter_dir.mkdir(parents=True, exist_ok=True)
    preferences = json.loads(kanso_paths.readable_preferences_file(repo=repo).read_text(encoding="utf-8"))
    appearance = preferences.get("appearance", {})
    name = appearance.get("distro_name", "")
    if not isinstance(name, str) or len(name) > 40 or any(ord(ch) < 32 for ch in name):
        raise ValueError("Use a name of up to 40 characters, without line breaks.")
    name = name.strip()

    colors = palette(repo=repo, runtime=palette_path)
    state_dir = palette_path.parent if palette_path is not None else STATE
    mode = appearance.get("mode", "dark")
    mode_file = state_dir / "appearance-mode"
    if palette_path is not None and palette_path.is_file() and mode_file.is_file():
        active_mode = mode_file.read_text(encoding="utf-8").strip()
        if active_mode in {"light", "dark"}:
            mode = active_mode
    if appearance.get("system_background"):
        mode = "light" if luminance(colors["bg"]) >= 0.179 else "dark"
    theme = colors.setdefault("theme", normalize_theme_id(appearance.get("theme", "monochrome")))
    style = screen_style(theme, mode)

    wallpaper = resolve_wallpaper(repo, state_dir, {**appearance, "theme": theme, "mode": mode}, wallpaper_path)
    login_bg = greeter_dir / "kanso-login.png"
    background_kind = "color"
    if wallpaper is not None:
        try:
            render_wallpaper_background(wallpaper, style.wallpaper_brightness, style.wallpaper_contrast, login_bg)
            background_kind = "wallpaper"
        except (OSError, ValueError):
            render_solid_background(colors, login_bg)
    else:
        render_solid_background(colors, login_bg)

    brand_mark(colors).save(greeter_dir / "kanso-mark.png", format="PNG", compress_level=6)

    metadata = {
        "name": name,
        "mode": mode,
        "background": background_kind,
        "colors": colors,
    }
    # The login screen runs under greetd's system account. Export a small copy
    # tied to the publishing account and leave the private profile file in place.
    avatar = state_dir / "profile-picture.png"
    try:
        if include_profile and avatar.is_file():
            with Image.open(avatar) as source:
                image = ImageOps.fit(source.convert("RGBA"), (AVATAR_SIZE * 2,) * 2, method=Image.Resampling.LANCZOS)
                with io.BytesIO() as data:
                    image.save(data, format="PNG")
                    metadata["profile"] = {"uid": os.getuid(), "png": base64.b64encode(data.getvalue()).decode("ascii")}
    except (OSError, ValueError):
        pass
    (greeter_dir / "appearance.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    template_path = greeter_dir / "regreet.css.in"
    for candidate in (
        repo / "system/greeter/regreet.css.in",
        repo / "greeter/regreet.css.in",
        repo / "greeter.css.in",
        kanso_paths.share_root(repo=repo) / "greeter/regreet.css.in",
    ):
        if not template_path.is_file() and candidate.is_file():
            template_path = candidate
    if template_path.is_file():
        css = render_regreet_css(template_path.read_text(encoding="utf-8"), colors)
        (greeter_dir / "regreet.css").write_text(css, encoding="utf-8")

    regreet_toml = greeter_dir / "regreet.toml"
    if regreet_toml.is_file():
        updated_toml = re.sub(
            r"^greeting_msg = .*$",
            lambda _: "greeting_msg = " + json.dumps(name or "Welcome", ensure_ascii=False),
            regreet_toml.read_text(encoding="utf-8"),
            flags=re.M,
        )
        regreet_toml.write_text(updated_toml, encoding="utf-8")

    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--palette", type=Path, help="Active desktop palette JSON")
    parser.add_argument("--wallpaper", type=Path, help="Active desktop wallpaper image")
    parser.add_argument("--repo", type=Path, default=ROOT, help="Repository root")
    parser.add_argument("--output-dir", type=Path, help="Destination greeter asset directory")
    parser.add_argument("--include-profile", action="store_true", help="Include the profile picture for publication to login")
    args = parser.parse_args(argv)
    if args.include_profile and args.output_dir is None:
        parser.error("--include-profile requires an explicit --output-dir")

    metadata = render_greeter_assets(
        repo=args.repo,
        palette_path=args.palette,
        wallpaper_path=args.wallpaper,
        output_dir=args.output_dir,
        include_profile=args.include_profile,
    )
    greeter_dir = args.output_dir or kanso_paths.system_dir("greeter", repo=args.repo)
    bg_path = greeter_dir / "kanso-login.png"
    print(f"{bg_path} ({bg_path.stat().st_size:,} bytes, {metadata['background']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
