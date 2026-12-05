# -*- coding: utf-8 -*-
"""نمودار نمره ۱۶ عامل (از ۱۰) برای کارنامه اجمالی مشاور — جایگزین نمودار میله‌ای قبلی.

عامل‌ها از بیشترین نمره به کمترین مرتب می‌شوند؛ رنگ هر میله سطح وضعیت را نشان می‌دهد.
ورودی:  {"addict": {"score": 7.5, "level": 3}, ...}   level: ۱ نرمال، ۲ خفیف، ۳ متوسط، ۴ شدید
Ported from the supplied r5/chart_scores.py; layout matches the template's image2.png frame.
"""
from helper.diagram.scl_report3.svgkit import LEVELS, fa, svg_doc, text
from helper.diagram.scl_report3.svgkit import PALETTE as P

NAMES = {
    "addict": "آمادگی برای اعتیاد", "body": "مشکلات جسمی", "sleep": "مشکلات خواب", "future": "ابهام در آینده",
    "game": "اعتیاد به بازی و اینترنت", "study": "مهارت‌های مطالعاتی", "dep": "افسردگی", "anx": "اضطراب",
    "ocd": "وسواس", "motive": "بی‌انگیزگی", "conf": "کمبود اعتماد به نفس", "ptsd": "تروما",
    "adhd": "بیش‌فعالی و نقص توجه", "family": "مشکلات خانوادگی", "interp": "روابط بین‌فردی", "ideal": "کمال‌گرایی",
}
CAT = {"addict": "surface", "body": "surface", "sleep": "surface", "future": "surface", "game": "surface",
       "study": "surface", "dep": "psych", "anx": "psych", "ocd": "psych", "motive": "psych", "conf": "psych",
       "ptsd": "root", "adhd": "root", "family": "root", "interp": "root", "ideal": "root"}
ORDER = list(NAMES)
W, ROW = 180, 8.6
NAME_R = 172
BAR_R, BAR_L = 124, 22


def _score_label(score):
    value = int(score) if score == int(score) else round(score, 2)
    return fa(value).replace(".", "٫")


def chart(data=None, vmax=10):
    keys = ORDER[:]
    if data:
        # Stable sort: equal scores keep the source factor order.
        keys.sort(key=lambda k: -float(data.get(k, {}).get("score", 0)))
    span = BAR_R - BAR_L
    b, y = "", 2
    b += text(NAME_R, y + 4, "عامل", size=3.2, fill=P["muted"], weight="bold")
    for t in range(0, int(vmax) + 1, 2):
        x = BAR_R - span * t / vmax
        b += text(x, y + 4, fa(t), size=3, fill=P["muted"], anchor="middle")
    b += text(BAR_L - 10, y + 4, "نمره", size=3.2, fill=P["muted"], weight="bold", anchor="middle")
    y += 7
    top = y
    for i, k in enumerate(keys):
        cy = y + ROW / 2
        if i % 2 == 0:
            b += f'<rect x="0" y="{y}" width="{W}" height="{ROW}" fill="#F7F8FB"/>'
        b += f'<rect x="{W - 3}" y="{y + 1.6}" width="2" height="{ROW - 3.2}" rx="1" fill="{P[CAT[k]]}"/>'
        b += text(NAME_R, cy + 1.2, NAMES[k], size=3.2, fill=P["ink"])
        b += f'<rect x="{BAR_L}" y="{cy - 2.3}" width="{span}" height="4.6" rx="2.3" fill="#ECEEF3"/>'
        if data and k in data:
            sc = max(0.0, min(float(data[k].get("score", 0)), vmax))
            lv = max(1, min(int(data[k].get("level", 1)), 4))
            col = P[LEVELS[lv - 1][1]]
            length = max(span * sc / vmax, 4.6)
            b += f'<rect x="{BAR_R - length}" y="{cy - 2.3}" width="{length}" height="4.6" rx="2.3" fill="{col}"/>'
            b += f'<rect x="3" y="{cy - 2.9}" width="15" height="5.8" rx="2.9" fill="{col}"/>'
            b += text(10.5, cy + 1.1, _score_label(sc), size=3.1, fill="#fff", weight="bold", anchor="middle")
        else:
            b += f'<rect x="3" y="{cy - 2.9}" width="15" height="5.8" rx="2.9" fill="none" stroke="#D1D5DB" stroke-width="0.4"/>'
        y += ROW
    for t in range(2, int(vmax) + 1, 2):
        x = BAR_R - span * t / vmax
        b += f'<line x1="{x}" y1="{top}" x2="{x}" y2="{y}" stroke="#FFFFFF" stroke-width="0.5"/>'
    y += 3
    lx = W - 3
    for name, k in LEVELS:
        b += f'<rect x="{lx - 4}" y="{y}" width="4" height="4" rx="1" fill="{P[k]}"/>'
        b += text(lx - 5.5, y + 3.4, name, size=3, fill=P["ink"])
        lx -= 24
    y += 7
    return svg_doc(W, round(y, 1), b)
