"""Guided-mode floating AI cursor renderer (pure PIL, no Qt imports).

Adapted from OpenUltron's cursor_render module for JARVIS.
"""

from __future__ import annotations

import math
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont

RED, AMBER, GREEN, GREY = (255, 42, 31), (255, 176, 32), (48, 209, 88), (150, 150, 158)
CYAN = (0, 212, 255)
COLOUR = {
    "idle": CYAN,
    "thinking": CYAN,
    "flying": CYAN,
    "click": RED,
    "typing": CYAN,
    "confirm": AMBER,
    "done": GREEN,
    "stopped": GREY,
    "error": (255, 69, 58),
}
_FONTS = {
    "mono": [
        "C:/Windows/Fonts/CascadiaMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ],
    "bold": [
        "C:/Windows/Fonts/consolab.ttf",
        "C:/Windows/Fonts/CascadiaMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    ],
}
_fc: dict = {}


def font(kind: str, px: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if (kind, px) not in _fc:
        path = next((p for p in _FONTS[kind] if os.path.exists(p)), None)
        _fc[(kind, px)] = ImageFont.truetype(path, px) if path else ImageFont.load_default(px)
    return _fc[(kind, px)]


def ease(t: float) -> float:
    """Smooth ease-in-out on [0, 1]."""
    return 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))


def flight(p0: tuple[float, float], p1: tuple[float, float], t: float) -> tuple[float, float]:
    """Point along a gentle arc from p0 to p1 at normalized progress t."""
    e = ease(t)
    lift = min(140.0, math.dist(p0, p1) / 4.0)
    return (
        p0[0] + (p1[0] - p0[0]) * e,
        p0[1] + (p1[1] - p0[1]) * e - lift * math.sin(math.pi * e),
    )


def _dart(x: float, y: float, k: float, a: float = 0.0) -> list[tuple[float, float]]:
    """Sharp dart pointing up-left with tip at (x, y)."""
    pts = [(0, 0), (19, 9), (10, 11.5), (7.5, 21)]
    ca, sa = math.cos(a), math.sin(a)
    return [(x + (px * ca - py * sa) * k, y + (px * sa + py * ca) * k) for px, py in pts]


def draw_overlay(
    img: Image.Image,
    k: float,
    *,
    tip: tuple[float, float],
    state: str,
    t: float,
    trail=(),
    target=None,
    lock: float = 0.0,
    ripple: float = -1.0,
    label: str = "",
    verb: str = "",
    step: int = 0,
    typed: str = "",
    accent: tuple[int, int, int] | None = None,
) -> None:
    """Draw one guided-cursor overlay frame onto an RGBA PIL image."""
    c = accent if accent is not None else COLOUR.get(state, CYAN)
    glow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    d = ImageDraw.Draw(img)

    pts = [*trail, tip]
    for i in range(1, len(pts)):
        f = i / len(pts)
        d.line(
            (*pts[i - 1], *pts[i]),
            fill=(*c, int(190 * f * f)),
            width=max(1, round(3.6 * k * f)),
        )
        g.line(
            (*pts[i - 1], *pts[i]),
            fill=(*c, int(120 * f)),
            width=max(1, round(8 * k * f)),
        )

    if target and lock > 0:
        x0, y0, x1, y1 = target
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        s = 1 + 0.35 * (1 - ease(lock))
        hw, hh = (x1 - x0) / 2 * s + 5 * k, (y1 - y0) / 2 * s + 5 * k
        ln = min(hw, hh) * 0.55
        a = int(255 * ease(lock))
        w = max(1, round(2 * k))
        for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            px, py = cx + sx * hw, cy + sy * hh
            d.line((px, py, px - sx * ln, py), fill=(*c, a), width=w)
            d.line((px, py, px, py - sy * ln), fill=(*c, a), width=w)
        g.rectangle((cx - hw, cy - hh, cx + hw, cy + hh), fill=(*c, int(22 * ease(lock))))

    if 0 <= ripple <= 1:
        r = (6 + 30 * ease(ripple)) * k
        d.ellipse(
            (tip[0] - r, tip[1] - r, tip[0] + r, tip[1] + r),
            outline=(*c, int(230 * (1 - ripple))),
            width=max(1, round(2 * k)),
        )

    if state == "thinking":
        r = 15 * k
        for i in range(8):
            a0 = (t * 240 + i * 45) % 360
            d.arc(
                (tip[0] - r, tip[1] - r, tip[0] + r, tip[1] + r),
                a0,
                a0 + 18,
                fill=(*c, 90 + int(120 * (0.5 + 0.5 * math.sin(t * 6 + i)))),
                width=max(1, round(1.6 * k)),
            )

    sq = 1 - 0.18 * math.sin(math.pi * ripple) if 0 <= ripple <= 1 else 1.0
    jx = 4 * k * math.sin(t * 60) if state == "error" else 0
    dart = _dart(tip[0] + jx, tip[1], k * 1.5 * sq)
    g.polygon(dart, fill=(*c, 150))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(7 * k)))
    d = ImageDraw.Draw(img)
    d.polygon(dart, fill=(*c, 255), outline=(255, 255, 255, 150))
    d.line((dart[0], dart[2]), fill=(255, 235, 230, 200), width=max(1, round(k)))

    if label or typed or verb:
        f, fb, fs = (
            font("mono", round(13 * k)),
            font("bold", round(13 * k)),
            font("mono", round(11 * k)),
        )
        x, y = tip[0] + 26 * k, tip[1] + 30 * k
        parts = []
        if step:
            parts.append((f"{step:02d}", fs, (130, 130, 140, 255)))
        if verb:
            parts.append((verb, fb, (*c, 255)))
        parts.append((label + typed, f, (238, 238, 242, 255)))
        gap = 8 * k
        widths = [d.textlength(s, font=ft) for s, ft, _ in parts]
        caret = bool(typed) and (t * 2) % 1 < 0.6
        w_ = sum(widths) + gap * (len(parts) - 1) + 22 * k + (8 * k if typed else 0)
        h_ = 26 * k
        d.rounded_rectangle(
            (x, y, x + w_, y + h_),
            7 * k,
            fill=(12, 12, 16, 232),
            outline=(255, 255, 255, 30),
            width=max(1, round(k)),
        )
        d.rounded_rectangle((x, y + 6 * k, x + 2.5 * k, y + h_ - 6 * k), k, fill=(*c, 255))
        cx = x + 12 * k
        for (s, ft, col), wd in zip(parts, widths, strict=True):
            d.text((cx, y + h_ / 2), s, font=ft, fill=col, anchor="lm")
            cx += wd + gap
        if caret:
            d.rectangle(
                (cx - gap + 2 * k, y + 7 * k, cx - gap + 3.6 * k, y + h_ - 7 * k),
                fill=(*c, 255),
            )
