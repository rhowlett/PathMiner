# v0.1
"""pathminer.report.resistance — the resistance report type (ARCH-008).

ARCH-008 Done-when: "resistance reporting is the first registered
implementation." This module registers the ``"resistance"`` report type on a
`~pathminer.report.registry.ReportRegistry`: the shared
``schema/report_options.schema.json`` options schema, a runner that rejects
any result whose ``analysis_type`` is not
:data:`pathminer.analysis.resistance.RESISTANCE_ANALYSIS_TYPE` and otherwise
defers entirely to :func:`~pathminer.report.document.result_to_document`
(options never change the canonical document -- AUTO-003), and the shared
:data:`~pathminer.report.render.DEFAULT_RENDERERS`.

No resistance-specific renderer exists here, and none is needed: resistance
metrics/margins/breakdown already flow through
``pathminer.analysis.resistance.resistance_result`` into the canonical
`~pathminer.models.result.AnalysisResult` fields the generic renderers already
read (``metrics``, ``units``, ``breakdown``, ``representative_ohms``, ...).
A later report type registers the same way, with its own runner/renderers if
it needs them -- registering "resistance" here enlarges nothing else
(ARCH-008 objective).

Layer contract (ARCH-002): imports sibling ``pathminer.report`` modules and
``pathminer.analysis.resistance`` (for the analysis-type constant only). No
Qt, no wx, no KiCad, no file I/O.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from pathminer.analysis.resistance import RESISTANCE_ANALYSIS_TYPE
from pathminer.models.result import AnalysisResult

from .document import ReportDocumentError, result_to_document
from .registry import ReportRegistry, ReportType
from .render import DEFAULT_RENDERERS

__all__ = ["REPORT_OPTIONS_SCHEMA_PATH", "load_report_options_schema", "register"]

# schema/report_options.schema.json is a sibling of pathminer/ and schema/ at
# the repository root (pathminer/report/resistance.py -> pathminer/report ->
# pathminer -> <repo> -> schema), the same resolution pathminer.storage.schema
# uses for its own registered schema kinds.
REPORT_OPTIONS_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "schema" / "report_options.schema.json"
)


def load_report_options_schema() -> Mapping[str, Any]:
    """Load ``schema/report_options.schema.json`` fresh from disk (not cached
    here -- `ReportType` deep-freezes it once at registration)."""
    with open(REPORT_OPTIONS_SCHEMA_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _resistance_runner(result: AnalysisResult, options: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(result, AnalysisResult):
        raise ReportDocumentError(
            f"resistance report requires an AnalysisResult, not {type(result).__name__}"
        )
    if result.analysis_type != RESISTANCE_ANALYSIS_TYPE:
        raise ReportDocumentError(
            f"resistance report requires analysis_type "
            f"{RESISTANCE_ANALYSIS_TYPE!r}, got {result.analysis_type!r}"
        )
    return result_to_document(result)


def register(registry: ReportRegistry) -> ReportType:
    """Register the ``"resistance"`` report type on *registry*."""
    return registry.register(
        RESISTANCE_ANALYSIS_TYPE,
        options_schema=load_report_options_schema(),
        runner=_resistance_runner,
        renderers=dict(DEFAULT_RENDERERS),
    )
