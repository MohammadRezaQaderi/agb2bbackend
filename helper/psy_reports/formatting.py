"""Persian number and Jalali date formatting for PSY reports."""

from __future__ import annotations

from datetime import date, datetime

_FA_DIGITS = str.maketrans("0123456789.-", "۰۱۲۳۴۵۶۷۸۹٫−")


def fa(value: object) -> str:
    """Render digits in Persian (decimal point as ٫)."""
    return str(value).translate(_FA_DIGITS)


def fa_int(value: float | int) -> str:
    return fa(int(round(float(value))))


def fa_delta(delta: float | None) -> str:
    """Change against the previous attempt: ▲ up, ▼ down, ■ unchanged, — first attempt."""
    if delta is None:
        return "—"
    rounded = int(round(delta))
    if rounded > 0:
        return f"▲ {fa(rounded)}"
    if rounded < 0:
        return f"▼ {fa(-rounded)}"
    return "■"


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = (0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334)
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400
        + gd + g_d_m[gm - 1]
    )
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm, jd = 1 + days // 31, 1 + days % 31
    else:
        jm, jd = 7 + (days - 186) // 30, 1 + (days - 186) % 30
    return jy, jm, jd


def jalali_date(value: date | datetime | None) -> str:
    if value is None:
        return "—"
    jy, jm, jd = gregorian_to_jalali(value.year, value.month, value.day)
    return fa(f"{jy}/{jm:02d}/{jd:02d}")
