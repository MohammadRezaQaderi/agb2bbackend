"""Report text of AG scoring legacy-v2: the legacy-v1 texts, each for its own IQ range.

legacy-v1 wrote three ranges backwards (``119 <= iq <= 110``), so IQ 85-119 always got the text for
the lowest results. The ranges are the ones written there; the norm table stores the same levels.
"""

from quiz_packages.ag.legacy_v1.reports import catel_data, get_iq_name

LOWEST_IQ_OF_TEXT = (132, 120, 110, 100, 85)  # catel_data[5] is for anything lower


def catel_info(iq_score):
    number, name = get_iq_name(iq_score)
    index = next((i for i, lowest in enumerate(LOWEST_IQ_OF_TEXT) if iq_score >= lowest), len(LOWEST_IQ_OF_TEXT))
    explanation, level = catel_data[index]
    return f"همانطور که مشاهده کرده‌اید بهره هوشی شما در دسته افراد {name} قرار دارد.{explanation}", level, name, number
