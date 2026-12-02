# v0.1
"""pathminer.report.document — the canonical JSON document (ARCH-008, AUTO-003).

ADR-007: "canonical JSON `AnalysisResult`; all reports are renderings." This
module is the one place that turns the in-memory, serialization-neutral
:class:`~pathminer.models.result.AnalysisResult` into the JSON document every
renderer (JSON, text, Markdown, PDF) consumes. It computes no metric, margin,
or verdict of its own — it only marshals the contract's own fields, reusing
``pathminer.storage.schema.validate_document`` (the storage layer's existing
"result" validator) to prove the document it builds is schema-valid and
round-trips to an equivalent `AnalysisResult`, rather than re-stating that
validation here (acceptance gate: "no duplicated formula/state source").

Layer contract (ARCH-002): imports ``pathminer.models`` and
``pathminer.storage.schema`` (read-only reuse of the existing validator) only.
No Qt, no wx, no KiCad.
"""

from __future__ import annotations

import dataclasses
from enum import Enum
from typing import Any, Dict, Mapping

from pathminer.models.result import AnalysisResult
from pathminer.models.scenario import OverrideLevel
from pathminer.models.selection import PairRef
from pathminer.storage.schema import CURRENT_SCHEMA_VERSIONS, validate_document

__all__ = ["ReportDocumentError", "result_to_document"]


class ReportDocumentError(ValueError):
    """A canonical document could not be built from an `AnalysisResult`."""


# Fields a dataclass carries only for its own identity/lookup purposes, which
# the schema deliberately omits because the enclosing mapping's key already
# names it (e.g. `NetSelection.net_name` duplicates the `nets` map key --
# schema/pcb_net_selection.schema.json's `nets.<net>` object has no
# `net_name` property at all).
_REDUNDANT_FIELDS = {
    "NetSelection": {"net_name"},
}


def _jsonable(value: Any) -> Any:
    """Recursively marshal a contract value into a plain JSON-able value.

    `AnalysisResult` and everything it holds (`AnalysisScenario`,
    `SelectionModel`, `AnalysisProfile`, ...) is built from frozen dataclasses,
    `FrozenMap`, tuples, and enums (project specification contracts, Session
    09). Walking those four shapes generically reproduces the schema's nested
    structure without hand-listing every field name a second time here.

    Special cases, each justified by the contracts' own documented semantics:

    - A dataclass field whose *default* is ``None`` and whose current value is
      ``None`` is *omitted*, not written as JSON ``null``. Every contract
      module in this project documents an optional field's ``None`` default as
      "not set at this level" / "absent means inherit the default"
      (`AnalysisProfile`, `NetSelection.pairs`, ...) -- the schema-correct
      representation of "absent" is an absent key, and the nested
      ``analysis_profile`` / ``net_selection`` schemas reject an explicit
      ``null`` for most of these fields (they declare a ``"default"``, not a
      nullable ``"type"``). `AnalysisResult`'s own top-level optional fields
      (e.g. ``voltage_margin_pct``) declare ``["number", "null"]`` and are
      never in the schema's ``required`` list either way, so omitting them
      when unset validates identically to writing an explicit ``null``.
    - A dataclass field with *no* default (a required field, e.g.
      `EffectiveValue.value`, which is genuinely polymorphic and may itself be
      ``None``) is **never** omitted: a value of ``None`` there is written as
      JSON ``null`` -- coordinator review round 1, finding 1. The distinction
      is field.default (declared "absent means inherit"), not the runtime
      value: a required field holding ``None`` is a fact about the run, not an
      absence.
    - `NetSelection.net_name` is dropped (see `_REDUNDANT_FIELDS`).
    - `OverrideLevel` is an ``IntEnum`` (S7.4 precedence order), but the
      "result" schema's ``effective_inputs[].effective.source`` enum is the
      *name* token (``"SCHEMA_DEFAULT"`` ... ``"RUN_OVERRIDE"``), not the
      integer rank -- so it serializes by ``.name``, not ``.value``.
    - `PairRef` serializes to its ``"SOURCE>SINK"`` string form (the schema's
      pair-reference token), not a two-field object.
    """
    if isinstance(value, OverrideLevel):
        return value.name
    if isinstance(value, PairRef):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        drop = _REDUNDANT_FIELDS.get(type(value).__name__, ())
        doc: Dict[str, Any] = {}
        for f in dataclasses.fields(value):
            if f.name in drop:
                continue
            raw = getattr(value, f.name)
            if raw is None and f.default is None:
                # Optional field whose own default is None: absent means
                # "not set at this level", so the key is omitted entirely.
                continue
            doc[f.name] = _jsonable(raw)
        return doc
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, frozenset)):
        return [_jsonable(item) for item in value]
    raise ReportDocumentError(
        f"cannot serialize {type(value).__name__} into a report document"
    )


def result_to_document(result: AnalysisResult) -> Dict[str, Any]:
    """The canonical JSON document for *result* (project specification S7.5,
    ADR-007). Every renderer (JSON, text, Markdown, PDF) is built from this
    same document, so they agree field-for-field (AUTO-003 Done-when).

    Raises `ReportDocumentError` wrapping the storage layer's
    ``ValidationError`` when the built document does not validate against
    ``schema/result.schema.json`` -- this would mean the `AnalysisResult`
    contract and its schema have drifted apart, not a report-layer bug, but it
    must never reach a renderer silently.
    """
    if not isinstance(result, AnalysisResult):
        raise ReportDocumentError(
            f"result must be an AnalysisResult, not {type(result).__name__}"
        )
    doc = _jsonable(result)
    if not doc.get("schema_version"):
        doc["schema_version"] = CURRENT_SCHEMA_VERSIONS["result"]
    try:
        validate_document(doc, "result")
    except Exception as exc:  # noqa: BLE001 - re-raised as a named report error
        raise ReportDocumentError(
            f"the document built for run {result.run_id!r} failed result-schema "
            f"validation: {exc}"
        ) from exc
    return doc
