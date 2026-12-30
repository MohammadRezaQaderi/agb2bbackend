EDUCATION_LEVELS = (
    {"id": "first", "label": "اول"},
    {"id": "second", "label": "دوم"},
)

EDUCATION_FIELDS = (
    {"id": "experimental", "label": "تجربی"},
    {"id": "mathematics", "label": "ریاضی"},
    {"id": "humanities", "label": "انسانی"},
    {"id": "technical_vocational_work_knowledge", "label": "فنی حرفه‌ای - کاردانش"},
)

EDUCATION_LEVEL_IDS = {item["id"] for item in EDUCATION_LEVELS}
EDUCATION_FIELD_IDS = {item["id"] for item in EDUCATION_FIELDS}
# Accept earlier values in case any were saved before the options were unified.
EDUCATION_FIELD_IDS.update({"technical_vocational", "work_knowledge"})

# Second-cycle academic tracks, keyed by the stored education_field. The AG
# guidance report of a second-cycle student is generated only for this track.
TECHNICAL_VOCATIONAL = "technical_vocational_work_knowledge"
EDUCATION_FIELD_ALIASES = {"technical_vocational": TECHNICAL_VOCATIONAL, "work_knowledge": TECHNICAL_VOCATIONAL}


# Labels for display. Earlier vocational values keep their own name, as in the student profile.
_LEVEL_TITLES = {item["id"]: f"دوره {item['label']}" for item in EDUCATION_LEVELS}
_FIELD_TITLES = {item["id"]: item["label"] for item in EDUCATION_FIELDS}
_FIELD_TITLES.update({"technical_vocational": "فنی حرفه‌ای", "work_knowledge": "کاردانش"})


def _title(titles: dict[str, str], value: str | None) -> str:
    # Text that is already Persian is shown as stored; an unknown code is not shown to anyone.
    value = (value or "").strip()
    return titles.get(value) or (value if any("\u0600" <= char <= "\u06ff" for char in value) else "")


def education_title(education_level: str | None, education_field: str | None) -> str:
    """Stored education in Persian: «دوره اول», «دوره دوم - ریاضی».

    The first cycle has no field, so a field stored beside it is not shown. The text is empty
    when neither value is known.
    """
    level = _title(_LEVEL_TITLES, education_level)
    field = "" if education_level == "first" else _title(_FIELD_TITLES, education_field)
    return " - ".join(part for part in (level, field) if part)


class EducationValidationError(ValueError):
    """A registration or edit request carries an unacceptable education value."""


def canonical_education_field(education_field: str | None) -> str | None:
    if education_field is None:
        return None
    return EDUCATION_FIELD_ALIASES.get(education_field, education_field)


def validate_registration_education(education_level, education_field) -> tuple[str, str | None]:
    """Education of a newly registered student: first cycle has no field, second needs one."""
    if not isinstance(education_level, str) or education_level not in EDUCATION_LEVEL_IDS:
        raise EducationValidationError("دوره تحصیلی انتخاب‌شده معتبر نیست.")
    if education_level == "first":
        return "first", None
    if not isinstance(education_field, str) or education_field not in EDUCATION_FIELD_IDS:
        raise EducationValidationError("رشته تحصیلی انتخاب‌شده معتبر نیست.")
    return "second", education_field


def reject_education_change(stored_level, stored_field, requested_level, requested_field) -> None:
    """Education is fixed once the student has any access; an edit request may only repeat the stored values."""
    if requested_level not in (None, "") and requested_level != stored_level:
        raise EducationValidationError("دوره تحصیلی دانش‌آموز پس از ثبت‌نام قابل تغییر نیست.")
    if requested_field not in (None, "") and (
        canonical_education_field(requested_field) != canonical_education_field(stored_field)
    ):
        raise EducationValidationError("رشته تحصیلی دانش‌آموز پس از ثبت‌نام قابل تغییر نیست.")
