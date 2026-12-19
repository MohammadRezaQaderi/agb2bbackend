from contextlib import nullcontext
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from lxml import etree

import scheduler.scheduler as scheduler_module
from helper.diagram.ag_report2 import report as report2
from helper.office.word_helper import (
    _insert_report2_other_values,
    _insert_report2_table_values,
)
from quiz_packages.ag.legacy_v1.generated_brain import STATIC_CELLS, WORKBOOK_SHA256


def test_compiled_brain_workbook_confirms_field_row_legacy_id_reversal():
    assert WORKBOOK_SHA256 == "a955111e9747908aa4e5a088111c7e6c08dc4cad7abff98faa117c6b6abff779"
    assert STATIC_CELLS["CM5"] == "مدیریت و خدمات"
    assert STATIC_CELLS["CM6"] == "کشاورزی و امور دامی"
    assert any(
        STATIC_CELLS.get(f"B{row}") == "مشاغل حوزه کشاورزی و امور دامی" and STATIC_CELLS.get(f"C{row}") == 5
        for row in range(5, 206)
    )
    assert any(
        STATIC_CELLS.get(f"B{row}") == "مشاغل حوزه خدمات" and STATIC_CELLS.get(f"C{row}") == 6 for row in range(5, 206)
    )


def _branches_in_shuffled_order():
    labels = {identifier: label for identifier, label, _ in report2.BRANCHES}
    # 79.5 displays as 80 on page 5 and sits in the chart's existing High band.
    values = {1: 79.5, 2: 42, 3: 55, 4: 65, 5: 22, 6: 86, 7: 77}
    return [
        {"BranchId": identifier, "Branch": labels[identifier], "Value": values[identifier]}
        for identifier in (6, 3, 5, 1, 7, 2, 4)
    ]


def _brain_fields():
    # The workbook's field-row IDs 5 and 6 are reversed relative to its
    # canonical CM1:CM7 branch summary identities.
    fields = []
    for source_id in range(1, 8):
        for rank in range(2):
            if source_id == 5:
                origin = "agriculture"
            elif source_id == 6:
                origin = "management"
            else:
                origin = f"source-{source_id}"
            fields.append(
                {
                    "BranchId": source_id,
                    "Field": f"{origin}-recommended-{rank}",
                    "C1": 1,
                    "Personality": 9 - rank,
                    "Ratio": 40 + source_id,
                    "IQStars": "***",
                    "PersonalityStars": "****",
                    "Color": "3",
                }
            )
            fields.append(
                {
                    "BranchId": source_id,
                    "Field": f"{origin}-unsuitable-{rank}",
                    "C1": -1,
                    "Personality": 2 - rank,
                    "Ratio": 20 + source_id,
                    "IQStars": "*",
                    "PersonalityStars": "**",
                    "Color": "2",
                }
            )
    return fields


def _table_text(table, ns):
    return " ".join(table.xpath(".//w:t/text()", namespaces=ns))


def test_workbook_field_ids_normalize_to_canonical_branches_independent_of_order():
    worker = object.__new__(scheduler_module.AGReportScheduler)
    fields = _brain_fields()
    forward = worker._get_sorted_suggested_fields(fields)
    reverse = worker._get_sorted_suggested_fields(list(reversed(fields)))

    assert set(forward) == set(range(1, 8))
    assert {branch_id: sorted(row["Field"] for row in values[0]) for branch_id, values in forward.items()} == {
        branch_id: sorted(row["Field"] for row in values[0]) for branch_id, values in reverse.items()
    }
    assert [row["Field"] for row in forward[5][0]] == [
        "management-recommended-0",
        "management-recommended-1",
    ]
    assert [row["Field"] for row in forward[5][1]] == [
        "management-unsuitable-0",
        "management-unsuitable-1",
    ]
    assert [row["Field"] for row in forward[6][0]] == [
        "agriculture-recommended-0",
        "agriculture-recommended-1",
    ]
    assert [row["Field"] for row in forward[6][1]] == [
        "agriculture-unsuitable-0",
        "agriculture-unsuitable-1",
    ]

    placeholders = {}
    fields_matched = worker._prepare_field_matches(forward, placeholders)
    assert fields_matched[5][0][0][0] == "management-recommended-0"
    assert fields_matched[5][1][0][0] == "management-unsuitable-0"
    assert fields_matched[6][0][0][0] == "agriculture-recommended-0"
    assert fields_matched[6][1][0][0] == "agriculture-unsuitable-0"
    assert placeholders[scheduler_module.STATE_INFO_BY_BRANCH_ID[5][0][0]] == "management-recommended-0"
    assert placeholders[scheduler_module.STATE_INFO_BY_BRANCH_ID[6][0][0]] == "agriculture-recommended-0"
    assert [placeholders[tag] for tag in scheduler_module.STATE_INFO_BY_BRANCH_ID[5][0]] == [
        "management-recommended-0",
        "management-recommended-1",
        "رشته ای یافت نشد!",
    ]
    assert [placeholders[tag] for tag in scheduler_module.STATE_INFO_BY_BRANCH_ID[6][0]] == [
        "agriculture-recommended-0",
        "agriculture-recommended-1",
        "رشته ای یافت نشد!",
    ]
    assert [placeholders[tag] for tag in scheduler_module.STATE_INFO_BY_BRANCH_ID[5][1]] == [
        "management-unsuitable-1",
        "management-unsuitable-0",
        "رشته ای یافت نشد!",
    ]
    assert [placeholders[tag] for tag in scheduler_module.STATE_INFO_BY_BRANCH_ID[6][1]] == [
        "agriculture-unsuitable-1",
        "agriculture-unsuitable-0",
        "رشته ای یافت نشد!",
    ]


@pytest.mark.private_docx
def test_report2_docx_placeholder_bindings_match_canonical_ids_and_visual_order():
    assert report2.TEMPLATE_DISPLAY_ORDER == (2, 1, 3, 4, 6, 5, 7)
    assert scheduler_module.FIELDS_BENCHMARK_NAME[5][0][0] == "Reshteha_Modiriat"
    assert scheduler_module.FIELDS_BENCHMARK_NAME[5][1][0] == "Sayer_Modiriat"
    assert scheduler_module.FIELDS_BENCHMARK_NAME[6][0][0] == "Reshteha_Keshavarzi"
    assert scheduler_module.FIELDS_BENCHMARK_NAME[6][1][0] == "Sayer_Keshavarzi"

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with ZipFile("report_templates/ag/Report2.docx") as archive:
        tree = etree.ElementTree(etree.fromstring(archive.read("word/document.xml")))
    summary_tables = tree.xpath("//w:tbl", namespaces=ns)[13:20]
    summary_rows = ["".join(table.xpath(".//w:t/text()", namespaces=ns)).replace(" ", "") for table in summary_tables]
    assert any("علوم تجربی".replace(" ", "") in row and "#t_state" in row for row in summary_rows)
    assert any("گروه کشاورزی".replace(" ", "") in row and "#f_state" in row for row in summary_rows)
    assert any("گروه مدیریت و خدمات".replace(" ", "") in row and "#m_state" in row for row in summary_rows)

    for branch_id, expected_word, placeholder in (
        (5, "مدیریت", "رشته_پیشنهادی_مدیریت"),
        (6, "کشاورزی", "رشته_پیشنهادی_کشاورزی"),
    ):
        before = [t for t in tree.xpath("//w:tbl", namespaces=ns) if placeholder in _table_text(t, ns)]
        assert len(before) == 1
        table = before[0]
        benchmark = scheduler_module.FIELDS_BENCHMARK_NAME[branch_id][0][1]
        sentinel = f"canonical-{expected_word}"
        assert _insert_report2_table_values(tree, benchmark, [[sentinel, "1", "*", "2", "**"]], placeholder)
        assert sentinel in _table_text(table, ns)

    for branch_id, expected_word, row_placeholder in (
        (5, "مدیریت", "سایر_مدیریت"),
        (6, "کشاورزی", "سایر_کشاورزی"),
    ):
        benchmark = scheduler_module.FIELDS_BENCHMARK_NAME[branch_id][1][1]
        sentinel = f"unsuitable-{expected_word}"
        assert _insert_report2_other_values(
            tree,
            benchmark,
            [[sentinel, "↓↓"]],
            row_placeholder,
            "سایر_رنگ",
        )
        assert sum(sentinel in _table_text(t, ns) for t in tree.xpath("//w:tbl", namespaces=ns)) == 1


def test_summary_suitability_and_both_charts_share_canonical_branch_values(monkeypatch, tmp_path):
    branches = _branches_in_shuffled_order()
    expected_scores = report2.branch_scores_by_id(branches)
    assert expected_scores[1] == 79.5
    assert expected_scores[5] == 22
    assert expected_scores[6] == 86

    captured = {}

    def load_chart(filename):
        if filename == "branch_fit_chart.py":
            return SimpleNamespace(
                render_branch_fit_chart=lambda items, **kwargs: captured.setdefault(
                    "branch_fit", {item["name"]: item["score"] for item in items}
                )
                or "<svg/>"
            )
        if filename == "domains_bar_chart.py":
            return SimpleNamespace(render_domains_bar_chart=lambda *args, **kwargs: "<svg/>")
        return SimpleNamespace(
            render_scatter_chart=lambda items, **kwargs: captured.setdefault(
                "scatter", [(item["branch"], item["name"]) for item in items]
            )
            or "<svg/>"
        )

    monkeypatch.setattr(report2, "_load_chart_module", load_chart)
    categories = [{"Category": name, "Value": 50} for name, _ in report2.DOMAIN_TARGETS]
    fields = [
        {"BranchId": 6, "Field": "management-field", "Personality": 2, "Ratio": 20},
        {"BranchId": 5, "Field": "agriculture-field", "Personality": 3, "Ratio": 30},
    ]
    renderers = report2._renderers(branches, categories, fields)
    renderers["image7.png"]()
    renderers["image58.png"]()
    assert captured["branch_fit"]["علوم تجربی"] == expected_scores[1]
    assert round(captured["branch_fit"]["علوم تجربی"]) == 80
    assert captured["branch_fit"]["مدیریت و خدمات"] == expected_scores[5]
    assert captured["branch_fit"]["کشاورزی و امور دامی"] == expected_scores[6]
    assert ("مدیریت و خدمات", "management-field") in captured["scatter"]
    assert ("کشاورزی و امور دامی", "agriculture-field") in captured["scatter"]

    worker = object.__new__(scheduler_module.AGReportScheduler)
    monkeypatch.setattr(scheduler_module, "personality_info", lambda _: "")
    monkeypatch.setattr(scheduler_module, "render_report2_media", lambda *args: {})
    monkeypatch.setattr(scheduler_module, "session_scope", lambda: nullcontext(object()))
    stored = {}
    monkeypatch.setattr(
        scheduler_module,
        "upsert_result_state",
        lambda **kwargs: stored.update(state_data=kwargs["state_data"]),
    )
    empty_fields = {branch_id: ([], [], []) for branch_id in range(1, 8)}
    report_info = worker._generate_second_report_charts(
        {}, categories, branches, empty_fields, str(tmp_path), "", "", "1", "", str(tmp_path)
    )[1]
    assert report_info["#t_state"] == "زیاد"
    assert report_info["#m_state"] == "کم"
    assert report_info["#f_state"] == "خیلی زیاد"
    assert scheduler_module.get_fields_matches(79.5)[0] == "خیلی کم"
    assert scheduler_module.report2_suitability(79.5)[0] == scheduler_module.report2_branch_level(79.5)
    assert stored["state_data"] == [
        scheduler_module.report2_suitability(expected_scores[branch_id])[0] for branch_id in range(1, 8)
    ]

    raw_field_id_by_canonical = {1: 1, 2: 2, 3: 3, 4: 4, 5: 6, 6: 5, 7: 7}
    scatter_groups = {
        branch_id: (
            [],
            [],
            [
                {
                    "BranchId": raw_field_id_by_canonical[branch_id],
                    "Personality": float(branch_id),
                    "Ratio": branch_id * 10,
                }
            ],
        )
        for branch_id in range(1, 8)
    }
    first = worker._prepare_scatter_data(branches, scatter_groups, {}, [], [], "1", "")
    second = worker._prepare_scatter_data(list(reversed(branches)), scatter_groups, {}, [], [], "1", "")
    assert first["state_data"] == second["state_data"] == stored["state_data"]
    assert first["branch_labels"] == second["branch_labels"]
    assert (
        first["all_colors"]
        == second["all_colors"]
        == [scheduler_module.BRANCH_COLOR[branch_id] for branch_id in range(1, 8)]
    )
