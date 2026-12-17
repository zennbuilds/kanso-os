"""Appearance shared by the login greeter and the lock screen."""

from dataclasses import dataclass

FONT_FAMILY = "Inter"
CLOCK_WIDTH = 320
CLOCK_HEIGHT = 122
CARD_WIDTH = 420
AVATAR_SIZE = 176
FIELD_WIDTH = 300
FIELD_HEIGHT = 54
DOT_SIZE = 0.22
DOT_SPACING = 0.22

RESTART_ICON = "view-refresh-symbolic"
SHUTDOWN_ICON = "system-shutdown-symbolic"


def clock_face(theme: str) -> str:
    if theme in {"dot_mono", "dot_spectrum", "monochrome"}:
        return "segments"
    if theme in {"y2k", "y2k_light", "y2k_air"}:
        return "glass"
    if theme == "cloud_ink":
        return "fraunces_ink"
    return "nunito"


@dataclass(frozen=True)
class ScreenStyle:
    card_alpha: int
    card_radius: int
    border_role: str
    border_alpha: int
    field_alpha: int
    field_radius: int
    shadow_alpha: int
    wallpaper_brightness: float
    wallpaper_contrast: float


def screen_style(theme: str, mode: str) -> ScreenStyle:
    light = mode == "light"
    dot = theme in {"dot_mono", "dot_spectrum"}
    cloud = theme == "cloud"
    if dot:
        card_opacity = (250, 242)
    elif cloud:
        card_opacity = (232, 209)
    else:
        card_opacity = (217, 204)
    return ScreenStyle(
        card_alpha=card_opacity[0 if light else 1],
        card_radius=20 if dot else 30 if cloud else 28,
        border_role="fg" if dot else "primary",
        border_alpha=(36 if light else 32) if dot else 120,
        field_alpha=(255 if light else 245) if dot else (237 if light else 223),
        field_radius=27 if dot else 18,
        shadow_alpha=0 if dot else 53 if light else 112,
        wallpaper_brightness=0.88 if light else 0.58,
        wallpaper_contrast=0.94 if light else 0.90,
    )
