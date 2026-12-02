# v0.2
"""pathminer.report — serialisation and rendering (ARCH-008, AUTO-003, AUTO-005).

Layer contract: imports analysis (and transitively core, kicad, models).
No Qt.  No wx.

Modules:
    document.py   — the canonical JSON document built from an AnalysisResult
    registry.py   — ReportRegistry / ReportType: ID, options schema, runner,
                    and renderers, per report type (ARCH-008)
    render.py     — the shared JSON/text/Markdown/PDF renderers (AUTO-003)
    selection.py  — ImmutableRunStore: a run is selected once, never replaced
                    (AUTO-005)
    templates.py  — ReportTemplate / TemplateStore: named, reusable options
                    sets (AUTO-005)
    resistance.py — registers "resistance", the first report type (ARCH-008
                    Done-when)

Planned modules (extracted in later sessions):
    netsel.py   — net-selection JSON read/write
"""

from __future__ import annotations

from .document import ReportDocumentError, result_to_document
from .registry import ReportOptionsError, ReportRegistry, ReportRegistryError, ReportType
from .render import (
    DEFAULT_RENDERERS,
    render_json,
    render_markdown,
    render_pdf,
    render_text,
)
from .resistance import register as register_resistance_report
from .selection import ImmutableRunStore, RunSelectionError
from .templates import ReportTemplate, TemplateError, TemplateStore

__all__ = [
    "ReportDocumentError",
    "result_to_document",
    "ReportOptionsError",
    "ReportRegistry",
    "ReportRegistryError",
    "ReportType",
    "DEFAULT_RENDERERS",
    "render_json",
    "render_markdown",
    "render_pdf",
    "render_text",
    "register_resistance_report",
    "ImmutableRunStore",
    "RunSelectionError",
    "ReportTemplate",
    "TemplateError",
    "TemplateStore",
]
