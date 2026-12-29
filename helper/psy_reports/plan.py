"""A filled-document recipe produced by each PSY package builder."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from helper.psy_reports.docx_engine import DocxTemplate


@dataclass
class DocumentPlan:
    template: str                 # path under report_templates/psy
    output: str                   # file stem, e.g. PSY_ANX_Report
    families: tuple[str, ...]     # marker families this template uses
    keep: set[str]                # marker labels whose blocks stay
    exact_labels: tuple[str, ...] = ()  # un-numbered marker labels (e.g. NEO's E-H, COMBO-NONE)
    wording: dict[str, str] = field(default_factory=dict)  # template sentence -> corrected sentence
    variables: dict[str, str] = field(default_factory=dict)
    fields: dict[str, str] = field(default_factory=dict)
    dotted_fields: dict[str, str] = field(default_factory=dict)
    media: dict[str, bytes] = field(default_factory=dict)
    drawings: dict[str, bytes] = field(default_factory=dict)  # drawing name -> its own new PNG

    def fill(self, template_dir: Path, destination_dir: Path, suffix: str = "") -> Path:
        document = DocxTemplate(template_dir / self.template)
        document.correct_wording(self.wording)
        document.apply_blocks(self.families, self.keep, self.exact_labels)
        if self.fields:
            document.append_to_labels(self.fields)
        if self.dotted_fields:
            document.fill_dotted_fields(self.dotted_fields)
        document.replace_variables(self.variables)
        for name, data in self.media.items():
            document.replace_media(name, data)
        for name, data in self.drawings.items():
            document.set_drawing_image(name, data)
        return document.save(destination_dir / f"{self.output}{suffix}.docx")
