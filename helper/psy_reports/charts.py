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


def _label_x(x: float, anchor: str, label: str, size: float, font: float, margin: float = 24) -> float:
    """Keep a side label inside the image, using a rough width estimate for Persian text."""
    width = len(label) * font * 0.52
    if anchor == "end":
        return max(x, width + margin)
    if anchor == "start":
        return min(x, size - width - margin)
    return x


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
        parts.append(_text(_label_x(x, anchor, label, size, 40), y + 14, label, 40, INK, anchor))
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


def _card(width, height, title=None):
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" direction="ltr">',
             f'<rect width="{width}" height="{height}" fill="#FFFFFF"/>',
             f'<rect x="6" y="6" width="{width - 12}" height="{height - 12}" rx="40" fill="#F9FAFE" '
             f'stroke="#B7BEDD" stroke-width="4"/>']
    if title:
        parts.append(_text(width / 2, 88, title, 48, "#3D51A1"))
    return parts


def _pale(color: str, amount: float = 0.86) -> str:
    """Mix a #RRGGBB colour with white."""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    mix = lambda c: round(c + (255 - c) * amount)
    return f"#{mix(r):02X}{mix(g):02X}{mix(b):02X}"


def bipolar_chart(rows: Sequence[tuple[str, str, float, str]], title: str,
                  width: int = 2000, height: int = 1000) -> str:
    """Rows of (high-pole label, low-pole label, percent 0–100, colour); bars grow from the centre line
    toward the high pole (right) above 50 and toward the low pole (left) below 50."""
    parts = _card(width, height, title)
    left, right = 520, width - 520
    centre = (left + right) / 2
    half = (right - left) / 2
    top, step, bar_h = 190, 160, 68
    for index, (high, low, pct, color) in enumerate(rows):
        cy = top + index * step
        parts.append(f'<rect x="{left}" y="{cy - bar_h / 2}" width="{right - left}" height="{bar_h}" '
                     f'rx="{bar_h / 2}" fill="{_pale(color)}"/>')
        length = half * abs(pct - 50) / 50
        if length > 1:
            x = centre if pct >= 50 else centre - length
            parts.append(f'<rect x="{x:.1f}" y="{cy - bar_h / 2}" width="{max(length, bar_h):.1f}" '
                         f'height="{bar_h}" rx="{bar_h / 2}" fill="{color}"/>')
        bold_high = pct >= 50
        parts.append(_text(right + 20, cy + 14, high, 40, INK if bold_high else MUTED, "start",
                           "bold" if bold_high else "normal"))
        parts.append(_text(left - 20, cy + 14, low, 40, MUTED if bold_high else INK, "end",
                           "normal" if bold_high else "bold"))
    parts.append(f'<line x1="{centre}" x2="{centre}" y1="150" y2="{top + step * (len(rows) - 1) + 110}" '
                 f'stroke="#3D51A1" stroke-width="4"/>')
    parts.append("</svg>")
    return "".join(parts)


def gradient_marker_bar(pct: float, color: str, width: int = 2000, height: int = 100) -> str:
    """Thin gradient bar (pale → colour, left → right) with a marker showing the percent."""
    left, right = 40, width - 40
    x = left + (right - left) * max(0.0, min(100.0, pct)) / 100
    x = min(max(x, left + 40), right - 40)
    return "".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" direction="ltr">',
        f'<defs><linearGradient id="g" x1="0" x2="1" y1="0" y2="0"><stop offset="0" stop-color="{_pale(color)}"/>'
        f'<stop offset="1" stop-color="{color}"/></linearGradient></defs>',
        f'<rect x="{left}" y="30" width="{right - left}" height="40" fill="url(#g)"/>',
        f'<circle cx="{x:.1f}" cy="50" r="38" fill="#FFFFFF" stroke="{color}" stroke-width="7"/>',
        _text(x, 62, fa_int(pct), 34, color),
        "</svg>",
    ])


def colored_radar(axes: Sequence[tuple[str, str]], values: Sequence[float], title: str,
                  size: int = 1000, width: int | None = None) -> str:
    """Radar card with one colour per axis label and point; axes = (label, colour).
    ``width`` makes a wide card (height = ``size``) with the radar centred."""
    width = width or size
    cx, cy, radius = width / 2, size * 0.55, size * 0.24
    count = len(axes)

    def point(index, value):
        angle = -math.pi / 2 + 2 * math.pi * index / count
        r = radius * max(0.0, min(100.0, value)) / 100
        return cx + r * math.cos(angle), cy + r * math.sin(angle)

    def polygon(vals):
        return " ".join(f"{x:.1f},{y:.1f}" for x, y in (point(i, v) for i, v in enumerate(vals)))

    parts = _card(width, size, title)
    for ring in (25, 50, 75, 100):
        parts.append(f'<polygon points="{polygon([ring] * count)}" fill="none" stroke="#C9CDE3" stroke-width="2"/>')
    for index in range(count):
        x, y = point(index, 100)
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#C9CDE3" stroke-width="2"/>')
    parts.append(f'<polygon points="{polygon(values)}" fill="{SERIES}" fill-opacity="0.35" '
                 f'stroke="{SERIES}" stroke-width="3"/>')
    for index, ((label, color), value) in enumerate(zip(axes, values)):
        x, y = point(index, value)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{16 if count <= 6 else 11}" fill="{color}"/>')
        lx, ly = point(index, 128)
        anchor = "middle" if abs(lx - cx) < 5 else ("start" if lx > cx else "end")
        ly = ly - 18 if anchor == "middle" and ly < cy else ly
        parts.append(_text(_label_x(lx, anchor, label, width, 34), ly + 12, label, 34, color, anchor))
    parts.append("</svg>")
    return "".join(parts)


def donut_chart(right_label: str, left_label: str, right_pct: float, color: str,
                centre_label: str, centre_pct: float, width: int = 966, height: int = 891) -> str:
    """Two-pole donut: the right pole's share in ``color`` clockwise from the top, the rest pale."""
    cx, cy, outer, inner = width / 2, height * 0.55, 250, 120
    share = max(0.0, min(100.0, right_pct)) / 100
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" direction="ltr">',
             f'<rect width="{width}" height="{height}" fill="#FFFFFF"/>',
             f'<rect x="6" y="6" width="{width - 12}" height="{height - 12}" rx="40" fill="{_pale(color, 0.95)}" '
             f'stroke="{_pale(color, 0.5)}" stroke-width="5"/>',
             f'<circle cx="{cx}" cy="{cy}" r="{(outer + inner) / 2}" fill="none" stroke="{_pale(color, 0.6)}" '
             f'stroke-width="{outer - inner}"/>']
    if share >= 0.999:
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="{(outer + inner) / 2}" fill="none" stroke="{color}" '
                     f'stroke-width="{outer - inner}"/>')
    elif share > 0.001:
        angle = 2 * math.pi * share
        end = (cx + outer * math.sin(angle), cy - outer * math.cos(angle))
        end_in = (cx + inner * math.sin(angle), cy - inner * math.cos(angle))
        large = 1 if share > 0.5 else 0
        parts.append(
            f'<path d="M {cx} {cy - outer} A {outer} {outer} 0 {large} 1 {end[0]:.1f} {end[1]:.1f} '
            f'L {end_in[0]:.1f} {end_in[1]:.1f} A {inner} {inner} 0 {large} 0 {cx} {cy - inner} Z" fill="{color}"/>')
    parts.append(f'<circle cx="{cx}" cy="{cy}" r="{inner}" fill="#FFFFFF"/>')
    right_wins = right_pct > 50  # exact ties go to the left pole (I, N, F, P)
    parts.append(_text(width - 90, 115, right_label, 46, color if right_wins else _pale(color, 0.35), "end"))
    parts.append(_text(90, 115, left_label, 46, _pale(color, 0.35) if right_wins else color, "start"))
    parts.append(_text(cx, cy + 10, f"٪{fa_int(centre_pct)}", 64, INK))
    parts.append(_text(cx, cy + 62, centre_label, 34, MUTED, weight="normal"))
    parts.append("</svg>")
    return "".join(parts)


def tube_chart(pct: float, color: str, width: int = 352, height: int = 1028) -> str:
    """Vertical test tube filled to ``pct`` with ten tick marks and the percent label."""
    left, right, top, bottom = 95, 257, 45, 985
    inner_l, inner_r, inner_b = left + 12, right - 12, bottom - 12
    radius = (right - left) / 2
    usable = inner_b - (top + 12)
    fill_top = inner_b - usable * max(0.0, min(100.0, pct)) / 100
    fill_top = min(fill_top, inner_b - (inner_r - inner_l))  # keep at least a rounded cap visible
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" direction="ltr">',
             f'<rect width="{width}" height="{height}" fill="#FFFFFF"/>',
             f'<rect x="{left}" y="{top}" width="{right - left}" height="{bottom - top}" rx="{radius}" '
             f'fill="#F5F6FC" stroke="{_pale(color, 0.35)}" stroke-width="8"/>',
             f'<rect x="{inner_l}" y="{fill_top:.1f}" width="{inner_r - inner_l}" height="{inner_b - fill_top:.1f}" '
             f'rx="{(inner_r - inner_l) / 2}" fill="{color}"/>']
    for tick in range(11):
        y = top + 35 + (bottom - top - 40) * tick / 10
        parts.append(f'<line x1="262" x2="300" y1="{y:.1f}" y2="{y:.1f}" stroke="{_pale(color, 0.35)}" stroke-width="4"/>')
    if fill_top > top + 120:   # room above the fill
        parts.append(_text((left + right) / 2, min(fill_top - 40, 430), f"٪{fa_int(pct)}", 54, INK))
    else:                      # tall fill: write the percent inside it
        parts.append(_text((left + right) / 2, fill_top + 90, f"٪{fa_int(pct)}", 54, "#FFFFFF"))
    parts.append("</svg>")
    return "".join(parts)


def column_chart(items: Sequence[tuple[str, float, str]], title: str,
                 width: int = 2000, height: int = 1200, value_labels: Sequence[str] | None = None) -> str:
    """Card of coloured columns (label, percent, colour), first item on the right, percent on top.
    ``value_labels`` replaces the «٪n» text above each column."""
    parts = _card(width, height, title)
    left, right, top, bottom = 100, width - 100, 200, height - 250
    slot = (right - left) / len(items)
    bar_w = slot * 0.65
    for index, (label, pct, color) in enumerate(items):
        cx = right - slot * (index + 0.5)
        top_y = bottom - (bottom - top) * max(0.0, min(100.0, pct)) / 100
        parts.append(f'<rect x="{cx - bar_w / 2:.1f}" y="{top_y:.1f}" width="{bar_w:.1f}" '
                     f'height="{max(bottom - top_y, 30):.1f}" rx="26" fill="{color}"/>')
        shown = value_labels[index] if value_labels else f"٪{fa_int(pct)}"
        parts.append(_text(cx, top_y - 22, shown, 40, INK))
        parts.append(_text(cx, bottom + 72, label, 38, INK))
    parts.append(f'<line x1="{left}" x2="{right}" y1="{bottom}" y2="{bottom}" stroke="#3D51A1" stroke-width="5"/>')
    parts.append("</svg>")
    return "".join(parts)


def zone_bar_chart(items: Sequence[tuple[str, float, str]], zones: Sequence[tuple[str, str]],
                   maximum: float, title: str, width: int = 2000, height: int = 1300) -> str:
    """Horizontal bars growing right-to-left over equal coloured zones (label, colour), labels on the right."""
    parts = _card(width, height, title)
    left, right, top, bottom = 150, 1570, 150, 1190
    zone_w = (right - left) / len(zones)
    for index, (label, color) in enumerate(zones):
        x = right - zone_w * (index + 1)
        parts.append(f'<rect x="{x:.1f}" y="{top}" width="{zone_w:.1f}" height="{bottom - top}" fill="{_pale(color, 0.9)}"/>')
        parts.append(_text(x + zone_w / 2, bottom + 50, label, 30, color))
    step = (bottom - top) / len(items)
    bar_h = min(54, step * 0.55)
    for index, (label, value, color) in enumerate(items):
        cy = top + step * (index + 0.5)
        length = max((right - left) * max(0.0, min(maximum, value)) / maximum, bar_h)
        parts.append(f'<rect x="{right - length:.1f}" y="{cy - bar_h / 2:.1f}" width="{length:.1f}" height="{bar_h:.1f}" '
                     f'rx="{bar_h / 2:.1f}" fill="{color}"/>')
        parts.append(_text(1920, cy + 12, label, 36, INK, "end"))
    parts.append("</svg>")
    return "".join(parts)


def track_bar_chart(items: Sequence[tuple[str, float, str]], title: str,
                    width: int = 1200, height: int = 1300) -> str:
    """Horizontal bars (label, percent, colour) on pale tracks, growing right-to-left, labels on the right."""
    parts = _card(width, height, title)
    left, right, top, bottom = 90, width - 360, 130, height - 60
    step = (bottom - top) / len(items)
    bar_h = min(40, step * 0.55)
    for index, (label, pct, color) in enumerate(items):
        cy = top + step * (index + 0.5)
        parts.append(f'<rect x="{left}" y="{cy - bar_h / 2:.1f}" width="{right - left}" height="{bar_h:.1f}" '
                     f'rx="{bar_h / 2:.1f}" fill="{_pale(color, 0.85)}"/>')
        length = max((right - left) * max(0.0, min(100.0, pct)) / 100, bar_h)
        parts.append(f'<rect x="{right - length:.1f}" y="{cy - bar_h / 2:.1f}" width="{length:.1f}" '
                     f'height="{bar_h:.1f}" rx="{bar_h / 2:.1f}" fill="{color}"/>')
        parts.append(_text(width - 60, cy + 11, label, 30, INK, "end"))
    parts.append("</svg>")
    return "".join(parts)
