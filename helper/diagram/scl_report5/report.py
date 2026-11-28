"""Build and rasterize the SCL Report5 factor-score chart from the shared SCL context."""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from helper.diagram.scl_report3.report import (
    R3_FACTOR_KEY_MAP,
    R3_STATE_LEVELS,
    _register_bundled_iran_font,
    _shape_svg_text,
)

from . import chart_scores


def build_r5_chart_scores(
        factor_scores: Mapping[str, float],
        severity_states: Mapping[str, str],
        text_replacements: Mapping[str, object],
) -> dict[str, dict[str, float | int]]:
    """Use the same out-of-10 score and severity level printed in the report text."""
    scores: dict[str, dict[str, float | int]] = {}
    for calc_key, prefix in R3_FACTOR_KEY_MAP.values():
        if calc_key not in factor_scores:
            raise ValueError(f"Missing SCL factor score for Report5 chart: {calc_key}")
        raw = float(factor_scores[calc_key])
        if not 0 <= raw <= 4:
            raise ValueError(f"SCL factor score outside expected 0–4 range: {calc_key}={raw}")
        score10 = text_replacements.get(f"{prefix}scorefast")
        if score10 is None:
            raise ValueError(f"Missing Report5 out-of-10 score for {calc_key}")
        score = float(score10)
        if not 0 <= score <= 10:
            raise ValueError(f"Report5 score outside 0–10 range: {calc_key}={score}")
        state = severity_states.get(calc_key)
        if state not in R3_STATE_LEVELS:
            raise ValueError(f"Missing or unknown SCL severity state for {calc_key}: {state!r}")
        scores[prefix] = {"score": score, "level": R3_STATE_LEVELS[state]}
    return scores


def render_r5_scores_chart(
        factor_scores: Mapping[str, float],
        severity_states: Mapping[str, str],
        text_replacements: Mapping[str, object],
        output_path: Path | str,
        dpi: int = 200,
) -> Path:
    _register_bundled_iran_font()
    try:
        import cairosvg
    except ImportError as exc:
        raise RuntimeError("CairoSVG is required to render SCL Report5 charts") from exc
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    svg = chart_scores.chart(build_r5_chart_scores(factor_scores, severity_states, text_replacements), vmax=10)
    cairosvg.svg2png(bytestring=_shape_svg_text(svg), write_to=str(output_path), dpi=dpi)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("SCL Report5 score chart was not rendered")
    return output_path
