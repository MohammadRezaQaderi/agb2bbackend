"""SVG charts for PSY summary reports, rasterized with the bundled IRAN font."""

from __future__ import annotations

import math
from collections.abc import Sequence
from html import escape

from helper.psy_reports.formatting import fa_int

INK, MUTED, GRID = "#2B2F45", "#8A8FA8", "#E3E5EF"
LEVEL_COLORS = {1: "#B9C3EA", 2: "#6476C4", 3: "#3D51A1"}
SERIES, PREVIOUS = "#3D51A1", "#A9AFC2"


def _text(x, y, value, size, fill=INK, anchor="middle", weight="bold"):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="IRAN" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(str(value))}</text>')


def severity_bar_chart(
    items: Sequence[tuple[str, float, int]],
    thresholds: Sequence[float] = (40, 70),
    width: int = 1600,
    height: int = 1000,
) -> str:
    """Bars of 0–100 scores, right to left, coloured by level (1–3)."""
    left, right, top, bottom = 150, width - 40, 80, height - 220
    span = bottom - top
    y = lambda v: bottom - span * max(0.0, min(100.0, v)) / 100
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" direction="ltr">',
             f'<rect width="{width}" height="{height}" fill="#FFFFFF"/>',
             _text(right - 10, 50, "شدت (۰ تا ۱۰۰)", 34, MUTED, "end")]
    for tick in range(0, 101, 20):
        parts.append(f'<line x1="{left}" x2="{right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" stroke="{GRID}" stroke-width="2"/>')
        parts.append(_text(left - 30, y(tick) + 10, fa_int(tick), 28, MUTED, "end", "normal"))
    for index, value in enumerate(thresholds):
        color = "#3D51A1" if index == len(thresholds) - 1 else "#8E9AD6"
        parts.append(f'<line x1="{left}" x2="{right}" y1="{y(value):.1f}" y2="{y(value):.1f}" '
                     f'stroke="{color}" stroke-width="3" stroke-dasharray="18 12"/>')
    slot = (right - left) / len(items)
    bar_w = min(120, slot * 0.42)
    for index, (label, score, level) in enumerate(items):
        cx = right - slot * (index + 0.5)
        top_y = y(score)
        parts.append(f'<rect x="{cx - bar_w / 2:.1f}" y="{top_y:.1f}" width="{bar_w:.1f}" '
                     f'height="{bottom - top_y:.1f}" rx="14" fill="{LEVEL_COLORS.get(level, LEVEL_COLORS[2])}"/>')
        parts.append(f'<rect x="{cx - bar_w / 2:.1f}" y="{bottom - 14:.1f}" width="{bar_w:.1f}" height="14" '
                     f'fill="{LEVEL_COLORS.get(level, LEVEL_COLORS[2])}"/>')
        parts.append(_text(cx, top_y - 18, fa_int(score), 46))
        words = label.split(" ")
        lines = [" ".join(words[:-1]), words[-1]] if len(words) > 1 and len(label) > 10 else [label]
        for line_no, line in enumerate(lines):
            parts.append(_text(cx, bottom + 70 + line_no * 50, line, 38))
    parts.append("</svg>")
    return "".join(parts)


def profile_radar_chart(
    axes: Sequence[str],
    current: Sequence[float],
    previous: Sequence[float] | None = None,
    size: int = 1300,
) -> str:
    """Radar of 0–100 scores; first axis at the top, then clockwise."""
    cx = cy = size / 2
    count = len(axes)
    radius = size * (0.29 if count <= 4 else 0.26)  # side labels need more room with 5+ axes

    def point(index, value):
        angle = -math.pi / 2 + 2 * math.pi * index / count
        r = radius * max(0.0, min(100.0, value)) / 100
        return cx + r * math.cos(angle), cy + r * math.sin(angle)

    def polygon(values):
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in (point(i, v) for i, v in enumerate(values)))

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
             f'viewBox="0 0 {size} {size}" direction="ltr">',
             f'<rect width="{size}" height="{size}" fill="#FFFFFF"/>']
    for ring in (20, 40, 60, 80, 100):
        parts.append(f'<polygon points="{polygon([ring] * count)}" fill="none" stroke="#D5D8E6" stroke-width="2"/>')
    for index in range(count):
        x, y = point(index, 100)
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#D5D8E6" stroke-width="2"/>')
    if previous is not None:
        parts.append(f'<polygon points="{polygon(previous)}" fill="none" stroke="{PREVIOUS}" '
                     f'stroke-width="5" stroke-dasharray="16 12"/>')
    parts.append(f'<polygon points="{polygon(current)}" fill="{SERIES}" fill-opacity="0.35" '
                 f'stroke="{SERIES}" stroke-width="6"/>')
    for index, value in enumerate(current):
        x, y = point(index, value)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="14" fill="{SERIES}"/>')
    for index, label in enumerate(axes):
        x, y = point(index, 128)
        anchor = "middle" if abs(x - cx) < 5 else ("start" if x > cx else "end")
        if anchor == "start":
            x = min(x, size - 20) - 0
        parts.append(_text(x, y + 14, label, 40, INK, anchor))
    parts.append(f'<line x1="{size - 60}" x2="{size - 150}" y1="62" y2="62" stroke="{SERIES}" stroke-width="8"/>')
    parts.append(_text(size - 175, 75, "آزمون فعلی", 36, SERIES, "end"))
    if previous is not None:
        parts.append(f'<line x1="{size - 60}" x2="{size - 150}" y1="118" y2="118" stroke="{PREVIOUS}" '
                     f'stroke-width="6" stroke-dasharray="14 10"/>')
        parts.append(_text(size - 175, 131, "آزمون قبلی", 36, PREVIOUS, "end"))
    parts.append("</svg>")
    return "".join(parts)


def render_png(svg: str) -> bytes:
    import cairosvg

    from helper.diagram.scl_report3.report import _register_bundled_iran_font, _shape_svg_text

    _register_bundled_iran_font()
    return cairosvg.svg2png(bytestring=_shape_svg_text(svg))
