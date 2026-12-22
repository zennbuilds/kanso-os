"""Procedural Cairo previews for the selectable Personal Companion avatars."""
from __future__ import annotations

import math

AVATARS = {
    'mochi': 'Mochi',
    'mug': 'Mug',
    'bot': 'Bot',
}

_TAU = math.tau


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _luminance(rgb: tuple[float, float, float]) -> float:
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def _rounded_rect(ctx, x: float, y: float, w: float, h: float, r: float) -> None:
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    ctx.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    ctx.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    ctx.close_path()


def mochi_style(
    primary_rgb: tuple[float, float, float],
    is_air: bool = False,
    is_cloud: bool = False,
    is_light: bool = False,
) -> tuple[str, tuple[float, float, float]]:
    """Return ('white' | 'black' | 'accent', ink_rgb) for Mochi across theme modes."""
    if is_cloud:
        return ('white', (0.0, 0.0, 0.0)) if is_light else ('black', (1.0, 1.0, 1.0))
    if is_air:
        return ('white', (0.0, 0.0, 0.0))
    ink = (0.06, 0.09, 0.13) if _luminance(primary_rgb) > 0.42 else (1.0, 1.0, 1.0)
    return ('accent', ink)


def draw(
    ctx,
    width: float,
    height: float,
    elapsed: float,
    avatar: str,
    primary_rgb: tuple[float, float, float],
    is_air: bool = False,
    is_light: bool = False,
    is_cloud: bool = False,
) -> None:
    """Draw an animated cute companion avatar centered inside a Cairo surface."""
    cx = width / 2.0
    cy = height / 2.0 + 2.0
    scale = min(width, height) / 42.0
    bob = math.sin(elapsed * 2.1) * 1.5
    gx = math.sin(elapsed * 1.15) * 2.0
    gy = math.cos(elapsed * 0.85) * 0.8
    blink_cycle = elapsed % 4.4
    blink = 1.0 - max(0.0, 1.0 - abs(blink_cycle - 4.22) / 0.08)

    ar, ag, ab = primary_rgb
    ink = (0.06, 0.09, 0.13) if (is_air or _luminance(primary_rgb) > 0.42) else (1.0, 1.0, 1.0)

    ctx.save()
    ctx.translate(cx, cy + bob)
    ctx.scale(scale, scale)

    if avatar == 'bot':
        _draw_bot(ctx, elapsed, gx, gy, blink, (ar, ag, ab), is_air, is_light)
    elif avatar == 'mug':
        _draw_mug(ctx, elapsed, gx, gy, blink, (ar, ag, ab), ink, is_air)
    else:
        body_style, mochi_ink = mochi_style((ar, ag, ab), is_air=is_air, is_cloud=is_cloud, is_light=is_light)
        _draw_mochi(ctx, gx, gy, blink, (ar, ag, ab), mochi_ink, body_style)

    ctx.restore()


def _fill_body(ctx, primary_rgb: tuple[float, float, float], is_air: bool, body_style: str | None = None) -> None:
    ar, ag, ab = primary_rgb
    style = body_style if body_style is not None else ('white' if is_air else 'accent')
    if style == 'white':
        ctx.set_source_rgba(1.0, 1.0, 1.0, 1.0)
        ctx.fill_preserve()
        ctx.set_source_rgba(0.15, 0.22, 0.32, 0.14)
        ctx.set_line_width(0.95)
        ctx.stroke()
    elif style == 'black':
        ctx.set_source_rgba(0.0, 0.0, 0.0, 1.0)
        ctx.fill_preserve()
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.22)
        ctx.set_line_width(0.95)
        ctx.stroke()
    else:
        import cairo
        grad = cairo.LinearGradient(-13.0, -15.0, 14.0, 16.0)
        grad.add_color_stop_rgba(0.0, min(1.0, ar + 0.22), min(1.0, ag + 0.22), min(1.0, ab + 0.22), 0.98)
        grad.add_color_stop_rgba(1.0, ar, ag, ab, 0.92)
        ctx.set_source(grad)
        ctx.fill_preserve()
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.40)
        ctx.set_line_width(1.0)
        ctx.stroke()


def _draw_expressive_eyes(
    ctx,
    eye_xs: tuple[float, float],
    eye_y: float,
    gx: float,
    gy: float,
    blink: float,
    ink: tuple[float, float, float],
    rx: float = 2.0,
    ry: float = 2.25,
    pill: bool = False,
    led_glow: bool = False,
) -> None:
    """Draw lively eyes with subtle pupils/catchlights so simple silhouettes feel warm and alive."""
    ink_is_light = _luminance(ink) > 0.55
    for ex in eye_xs:
        ctx.save()
        ctx.translate(ex + gx, eye_y + gy)
        ctx.scale(1.0, max(0.14, blink))
        ctx.set_source_rgb(*ink)
        if pill:
            _rounded_rect(ctx, -rx, -ry, rx * 2.0, ry * 2.0, rx * 0.9)
            ctx.fill()
        else:
            ctx.save()
            ctx.scale(rx, ry)
            ctx.arc(0.0, 0.0, 1.0, 0.0, _TAU)
            ctx.fill()
            ctx.restore()

        if blink > 0.35:
            px = max(-0.55, min(0.55, gx * 0.22))
            py = max(-0.45, min(0.45, gy * 0.22))
            if led_glow:
                ctx.set_source_rgba(1.0, 1.0, 1.0, 0.88)
                ctx.arc(-rx * 0.26 + px * 0.35, -ry * 0.28 + py * 0.35, rx * 0.32, 0.0, _TAU)
                ctx.fill()
            elif ink_is_light:
                # White/luminous eye: crisp solid black sparkle glint (no grey haze)
                ctx.set_source_rgba(0.0, 0.0, 0.0, 1.0)
                ctx.arc(-rx * 0.28 + px * 0.4, -ry * 0.28 + py * 0.4, rx * 0.30, 0.0, _TAU)
                ctx.fill()
            else:
                # Dark ink eye: crisp bright specular catchlight glint
                ctx.set_source_rgba(1.0, 1.0, 1.0, 0.94)
                ctx.arc(-rx * 0.28 + px * 0.4, -ry * 0.28 + py * 0.4, rx * 0.30, 0.0, _TAU)
                ctx.fill()
        ctx.restore()


def _draw_mochi(ctx, gx: float, gy: float, blink: float, primary_rgb, ink, body_style: str) -> None:
    ctx.move_to(-14.0, 4.0)
    ctx.curve_to(-18.0, -7.0, -9.0, -15.0, 0.0, -14.0)
    ctx.curve_to(12.0, -17.0, 19.0, -3.0, 14.0, 7.0)
    ctx.curve_to(9.0, 16.0, 4.0, 10.0, 0.0, 12.0)
    ctx.curve_to(-7.0, 16.0, -14.0, 12.0, -14.0, 4.0)
    ctx.close_path()
    _fill_body(ctx, primary_rgb, body_style == 'white', body_style=body_style)

    if body_style != 'black':
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.34)
        ctx.arc(-6.0, -8.0, 2.4, 0.0, _TAU)
        ctx.fill()

    _draw_expressive_eyes(ctx, (-4.2, 4.8), -1.0, gx, gy, blink, ink)
    ctx.set_source_rgb(*ink)
    ctx.set_line_width(1.35)
    ctx.set_line_cap(1)
    ctx.move_to(-1.2 + gx * 0.2, 3.6 + gy * 0.2)
    ctx.curve_to(-0.2 + gx * 0.2, 5.5 + gy * 0.2, 2.2 + gx * 0.2, 5.5 + gy * 0.2, 3.2 + gx * 0.2, 3.6 + gy * 0.2)
    ctx.stroke()


def _draw_mug(ctx, elapsed: float, gx: float, gy: float, blink: float, primary_rgb, ink, is_air: bool) -> None:
    ar, ag, ab = primary_rgb
    # Gently curling steam wisps rising above the mug
    ctx.set_line_cap(1)
    ctx.set_line_width(1.25)
    steam_rgb = (0.30, 0.38, 0.50) if is_air else (_clamp01(ar + 0.30), _clamp01(ag + 0.30), _clamp01(ab + 0.30))
    for idx, sx in enumerate((-4.5, 1.5)):
        phase = elapsed * 2.2 + idx * 1.9
        w1 = math.sin(phase) * 1.4
        w2 = math.sin(phase + 1.4) * 1.5
        ctx.set_source_rgba(steam_rgb[0], steam_rgb[1], steam_rgb[2], 0.52)
        ctx.move_to(sx, -10.8)
        ctx.curve_to(sx + w1, -13.0, sx - w2, -14.8, sx + w1 * 0.6, -16.8)
        ctx.stroke()

    # Rounded C-handle on the right side
    ctx.set_line_width(2.8)
    ctx.set_line_cap(1)
    if is_air:
        ctx.set_source_rgba(0.96, 0.98, 1.0, 0.98)
    else:
        ctx.set_source_rgba(ar, ag, ab, 0.95)
    ctx.move_to(8.8, -4.6)
    ctx.curve_to(15.6, -4.6, 15.6, 5.8, 8.6, 5.8)
    ctx.stroke()
    ctx.set_source_rgba(1.0, 1.0, 1.0, 0.28)
    ctx.set_line_width(0.8)
    ctx.move_to(9.2, -4.4)
    ctx.curve_to(15.0, -4.4, 15.0, 5.4, 9.0, 5.4)
    ctx.stroke()

    # Chunky ceramic mug body (slightly shifted left so body+handle looks visually centered)
    _rounded_rect(ctx, -13.2, -9.2, 22.8, 22.0, 6.2)
    _fill_body(ctx, primary_rgb, is_air)

    # Top rim & warm dark espresso surface
    ctx.save()
    ctx.translate(-1.8, -8.2)
    ctx.scale(10.0, 2.4)
    ctx.arc(0.0, 0.0, 1.0, 0.0, _TAU)
    ctx.restore()
    ctx.set_source_rgba(1.0, 1.0, 1.0, 0.45)
    ctx.fill()

    ctx.save()
    ctx.translate(-1.8, -8.1)
    ctx.scale(8.2, 1.65)
    ctx.arc(0.0, 0.0, 1.0, 0.0, _TAU)
    ctx.restore()
    ctx.set_source_rgba(0.24, 0.14, 0.09, 0.90)
    ctx.fill()

    # Subtle glossy vertical ceramic reflection
    ctx.set_source_rgba(1.0, 1.0, 1.0, 0.24)
    _rounded_rect(ctx, -11.0, -4.0, 2.2, 11.2, 1.1)
    ctx.fill()

    # Cute expressive face centered on the mug front (x center = -1.8)
    _draw_expressive_eyes(ctx, (-5.8, 2.2), 0.8, gx * 0.75, gy * 0.75, blink, ink, rx=1.9, ry=2.15)
    ctx.set_source_rgb(*ink)
    ctx.set_line_width(1.35)
    ctx.set_line_cap(1)
    mx = -1.8 + gx * 0.2
    my = 5.2 + gy * 0.2
    ctx.move_to(mx - 2.3, my)
    ctx.curve_to(mx - 0.9, my + 2.0, mx + 0.9, my + 2.0, mx + 2.3, my)
    ctx.stroke()


def _draw_bot(
    ctx,
    elapsed: float,
    gx: float,
    gy: float,
    blink: float,
    primary_rgb,
    is_air: bool,
    is_light: bool,
) -> None:
    ar, ag, ab = primary_rgb
    sway = math.sin(elapsed * 2.8) * 1.15
    # Antenna stem + bobble
    ctx.set_source_rgba(0.22, 0.32, 0.46, 0.65) if is_light else ctx.set_source_rgba(1.0, 1.0, 1.0, 0.78)
    ctx.set_line_width(1.4)
    ctx.set_line_cap(1)
    ctx.move_to(0.0, -11.4)
    ctx.line_to(sway * 0.65, -15.4)
    ctx.stroke()
    ctx.set_source_rgba(
        ar if is_light else _clamp01(ar + 0.25),
        ag if is_light else _clamp01(ag + 0.25),
        ab if is_light else _clamp01(ab + 0.25),
        0.98,
    )
    ctx.arc(sway * 0.65, -16.2, 2.0, 0.0, _TAU)
    ctx.fill()

    # Rounded-square robot shell
    _rounded_rect(ctx, -14.2, -11.4, 28.4, 24.4, 8.2)
    _fill_body(ctx, primary_rgb, is_air)

    # Recessed glass visor screen: crisp bright white in light mode, sleek dark glass in dark mode
    _rounded_rect(ctx, -11.2, -7.8, 22.4, 16.8, 5.4)
    if is_light:
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.97)
        ctx.fill_preserve()
        ctx.set_source_rgba(ar, ag, ab, 0.26)
        ctx.set_line_width(0.9)
        ctx.stroke()
        face_ink = (max(0.05, ar * 0.35), max(0.08, ag * 0.35), max(0.14, ab * 0.45))
    else:
        ctx.set_source_rgba(0.06, 0.09, 0.15, 0.94)
        ctx.fill_preserve()
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.20)
        ctx.set_line_width(0.85)
        ctx.stroke()
        # Subtle glass glare bar on dark visor
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.10)
        _rounded_rect(ctx, -9.2, -6.4, 18.4, 3.5, 1.7)
        ctx.fill()
        face_ink = (0.48, 0.92, 1.0) if is_air else (min(1.0, ar + 0.35), min(1.0, ag + 0.35), min(1.0, ab + 0.35))

    _draw_expressive_eyes(
        ctx,
        (-4.4, 4.4),
        -0.8,
        gx * 0.85,
        gy * 0.85,
        blink,
        face_ink,
        rx=2.0,
        ry=2.6,
        pill=True,
        led_glow=not is_light,
    )
    ctx.set_source_rgb(*face_ink)
    ctx.set_line_width(1.35)
    ctx.set_line_cap(1)
    mx = gx * 0.3
    my = 4.2 + gy * 0.3
    ctx.move_to(-2.2 + mx, my)
    ctx.curve_to(-0.8 + mx, my + 1.8, 0.8 + mx, my + 1.8, 2.2 + mx, my)
    ctx.stroke()
