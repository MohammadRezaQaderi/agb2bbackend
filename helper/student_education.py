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


class EducationValidationError(ValueError):
    """A registration or edit request carries an unacceptable education value."""


def canonical_education_field(education_field: str | None) -> str | None:
    if education_field is None:
        return None
    return EDUCATION_FIELD_ALIASES.get(education_field, education_field)


def validate_registration_education(education_level, education_field) -> tuple[str, str | None]:
    """Education of a newly registered student: first cycle has no field, second needs one."""
    if education_level not in EDUCATION_LEVEL_IDS:
        raise EducationValidationError("دوره تحصیلی انتخاب‌شده معتبر نیست.")
    if education_level == "first":
        return "first", None
    if education_field not in EDUCATION_FIELD_IDS:
        raise EducationValidationError("رشته تحصیلی انتخاب‌شده معتبر نیست.")
    return "second", education_field


def reject_education_change(stored_level, stored_field, requested_level, requested_field) -> None:
    """Education is fixed at registration; an edit request may only repeat the stored values."""
    if requested_level not in (None, "") and requested_level != stored_level:
        raise EducationValidationError("دوره تحصیلی دانش‌آموز پس از ثبت‌نام قابل تغییر نیست.")
    if requested_field not in (None, "") and (
        canonical_education_field(requested_field) != canonical_education_field(stored_field)
    ):
        raise EducationValidationError("رشته تحصیلی دانش‌آموز پس از ثبت‌نام قابل تغییر نیست.")
