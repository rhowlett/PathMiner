# v0.1
"""pathminer.storage.schema — versioned JSON Schema loading, validation, and
schema-derived defaults (DATA-002; ARCH-009 schema-layer slice).

`pathminer.models.scenario` and `pathminer.models.selection` are explicitly
serialization-neutral (ADR-002: "Binding them to the draft-07 schemas and
``.pathminer/`` storage is Session 10/11's responsibility"). This module is
that binding for the schema half: it loads the versioned schema files in
``schema/``, validates documents against them, derives the
``OverrideLevel.SCHEMA_DEFAULT`` values from each schema's own ``"default"``
keyword (so the schema is the *one* place a default is written down, per
ARCH-009), and converts between validated JSON documents and the
`pathminer.models` contracts.

Validator scope
----------------
``validate`` implements the same draft-07 subset the v0.13 facade's
``validate_netsel`` checker covers (type, enum, pattern, numeric bounds,
required/additionalProperties, array items), plus a JSON-Schema array
``"type"`` (e.g. ``["string", "null"]``) so a new schema can express an
optional field without a second validator family. This is a second,
independent implementation of that subset — not an import from
``tools/pcb_trace_resistance.py`` (out of this session's write scope, and
``pathminer`` must not depend downward on the legacy facade it is being
extracted from) and not a dependency on the third-party ``jsonschema``
package (the package declares no mandatory runtime dependencies;
``pyproject.toml`` is out of this session's write scope). Duplicating a
generic schema-walking utility is not the "duplicated formula/state source"
the acceptance gate forbids — that gate is about physics and defaults, both of
which live only here and in the schema files themselves.

Layer contract (ARCH-002): imports the standard library and sibling
``pathminer.models`` contracts only. No Qt, wx, KiCad.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from pathminer.models.scenario import AnalysisProfile, FabricationSettings, ReportSections
from pathminer.models.selection import (
    NetSelection,
    OperatingOverride,
    PairRef,
    SelectionModel,
)

__all__ = [
    "SchemaError",
    "ValidationError",
    "SCHEMA_DIR",
    "SCHEMA_FILES",
    "load_schema",
    "validate",
    "validate_document",
    "defaults_for",
    "analysis_profile_defaults",
    "net_selection_options_defaults",
    "default_analysis_profile",
    "analysis_profile_from_options",
    "options_from_analysis_profile",
    "selection_model_from_document",
    "document_from_selection_model",
]

# ---------------------------------------------------------------------------
# Schema loading
# ---------------------------------------------------------------------------

# pathminer/storage/schema.py -> pathminer/storage -> pathminer -> <repo>/schema
SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schema"

SCHEMA_FILES: Mapping[str, str] = {
    "project": "project.schema.json",
    "analysis_profile": "analysis_profile.schema.json",
    "net_selection": "pcb_net_selection.schema.json",
    "result": "result.schema.json",
    "run_manifest": "run_manifest.schema.json",
    "captured_path": "captured_path.schema.json",
    "component_model": "component_model.schema.json",
    "signal_channels": "signal_channels.schema.json",
}
"""Logical schema-kind name -> filename under `SCHEMA_DIR`."""


class SchemaError(ValueError):
    """An unknown schema kind was requested, or a schema file is unreadable."""


class ValidationError(ValueError):
    """A document failed schema validation; ``errors`` lists every violation."""

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__(
            "document failed schema validation:\n  " + "\n  ".join(self.errors)
        )


_CACHE: Dict[str, Mapping[str, Any]] = {}


def load_schema(kind: str) -> Mapping[str, Any]:
    """Load and cache the schema document named *kind* (a `SCHEMA_FILES` key).

    Raises `SchemaError` for an unknown *kind* or an unreadable/invalid file.
    """
    if kind in _CACHE:
        return _CACHE[kind]
    try:
        filename = SCHEMA_FILES[kind]
    except KeyError as exc:
        raise SchemaError(
            f"unknown schema kind {kind!r}; known kinds: "
            f"{', '.join(sorted(SCHEMA_FILES))}"
        ) from exc
    path = SCHEMA_DIR / filename
    try:
        with open(path, "r", encoding="utf-8") as fh:
            schema = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaError(f"could not load schema {kind!r} from {path}: {exc}") from exc
    _CACHE[kind] = schema
    return schema


# ---------------------------------------------------------------------------
# Minimal draft-07-subset validator
# ---------------------------------------------------------------------------


def _type_ok(value: Any, spec: Mapping[str, Any]) -> bool:
    type_spec = spec.get("type")
    if type_spec is None:
        return True
    types = type_spec if isinstance(type_spec, list) else [type_spec]
    for t in types:
        if t == "null" and value is None:
            return True
        if t == "object" and isinstance(value, dict):
            return True
        if t == "array" and isinstance(value, list):
            return True
        if t == "string" and isinstance(value, str):
            return True
        if t == "boolean" and isinstance(value, bool):
            return True
        if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
    return False


def validate(doc: Any, schema: Mapping[str, Any], path: str = "$") -> List[str]:
    """Validate *doc* against *schema* (draft-07 subset); return error strings.

    An empty list means *doc* is valid. See the module docstring for the exact
    subset covered.
    """
    errors: List[str] = []
    if "enum" in schema:
        if doc not in schema["enum"]:
            errors.append(f"{path}: {doc!r} is not one of {schema['enum']}")
        return errors
    if not _type_ok(doc, schema):
        errors.append(
            f"{path}: expected {schema.get('type')}, got {type(doc).__name__}"
        )
        return errors
    if doc is None:
        return errors

    type_spec = schema.get("type")
    if type_spec in ("number", "integer"):
        if "minimum" in schema and doc < schema["minimum"]:
            errors.append(f"{path}: {doc} is below the minimum {schema['minimum']}")
        if "exclusiveMinimum" in schema and doc <= schema["exclusiveMinimum"]:
            errors.append(
                f"{path}: {doc} must be greater than {schema['exclusiveMinimum']}"
            )
        if "maximum" in schema and doc > schema["maximum"]:
            errors.append(f"{path}: {doc} is above the maximum {schema['maximum']}")
    if type_spec == "string" and "pattern" in schema and isinstance(doc, str):
        if not re.match(schema["pattern"], doc):
            errors.append(f"{path}: {doc!r} does not match {schema['pattern']}")

    is_object = type_spec == "object" or (isinstance(type_spec, list) and "object" in type_spec)
    if is_object and isinstance(doc, dict):
        for req in schema.get("required", []):
            if req not in doc:
                errors.append(f"{path}: missing required key {req!r}")
        props = schema.get("properties", {})
        addl = schema.get("additionalProperties")
        if addl is False:
            for k in doc:
                if k not in props:
                    errors.append(
                        f"{path}: unexpected key {k!r} "
                        f"(allowed: {', '.join(sorted(props))})"
                    )
        for k, v in doc.items():
            if k in props:
                errors.extend(validate(v, props[k], f"{path}.{k}"))
            elif isinstance(addl, dict):
                errors.extend(validate(v, addl, f"{path}.{k}"))

    is_array = type_spec == "array" or (isinstance(type_spec, list) and "array" in type_spec)
    if is_array and isinstance(doc, list):
        item_schema = schema.get("items", {})
        for i, item in enumerate(doc):
            errors.extend(validate(item, item_schema, f"{path}[{i}]"))
    return errors


def validate_document(doc: Any, kind: str) -> None:
    """Validate *doc* against the named schema *kind*; raise `ValidationError`
    (DATA-002 Done-when: "every persisted input ... validates before use or
    save")."""
    errors = validate(doc, load_schema(kind))
    if errors:
        raise ValidationError(errors)


# ---------------------------------------------------------------------------
# Schema-derived defaults (ARCH-009)
# ---------------------------------------------------------------------------


def _collect_defaults(schema: Mapping[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, spec in schema.get("properties", {}).items():
        if spec.get("type") == "object" and "properties" in spec:
            nested = _collect_defaults(spec)
            if nested:
                result[key] = nested
                continue
        if "default" in spec:
            result[key] = copy.deepcopy(spec["default"])
    return result


def defaults_for(kind: str) -> Dict[str, Any]:
    """Recursively collect every ``"default"`` declared in schema *kind*.

    This is ARCH-009's single source: a schema's own ``default`` keyword, not
    a second hand-maintained constants dict. A key is present only when its
    schema declares a default; an absent key means "no schema default", and
    the caller's override cascade (`OverrideLevel`) decides the effective
    value.
    """
    return _collect_defaults(load_schema(kind))


def analysis_profile_defaults() -> Dict[str, Any]:
    """Schema-derived defaults shaped like `AnalysisProfile`."""
    return defaults_for("analysis_profile")


def net_selection_options_defaults() -> Dict[str, Any]:
    """The v0.13-shaped flat ``options`` defaults, derived from the *same*
    ``analysis_profile`` schema that supplies `AnalysisProfile`'s defaults
    (ARCH-009: one schema definition for both shapes; parity with
    ``tools.pcb_trace_resistance.DEFAULT_OPTIONS`` is asserted in
    ``tests/test_schema.py``).

    This does not remove the ``DEFAULT_OPTIONS`` module-level constant in
    ``tools/pcb_trace_resistance.py``, nor the field defaults duplicated in
    ``pathminer/models/scenario.py`` / ``pathminer/analysis/builders/mesh.py``
    — those files are out of this session's owned write scope. Pointing the
    legacy facade, GUI, and CLI defaults at this function instead of their own
    literal values is ARCH-009's remaining, not-yet-closed slice (see the
    Session 10 handoff).
    """
    profile = analysis_profile_defaults()
    fabrication = profile.get("fabrication", {})
    report = profile.get("report", {})
    return {
        "plating_um": fabrication.get("plating_um"),
        "hole_convention": fabrication.get("hole_convention"),
        "length_convention": fabrication.get("length_convention"),
        "outer_plating_adds": fabrication.get("outer_plating_adds"),
        "zone_model": profile.get("zone_model"),
        "mesh_pitch_mm": profile.get("mesh_pitch_mm"),
        "ambient_c": profile.get("ambient_c"),
        "current_a": profile.get("current_a"),
        "pairs": profile.get("default_pair_rule"),
        "max_pairs_warn": profile.get("max_pairs_warn"),
        "signal_voltage_v": profile.get("source_voltage_v"),
        "sections": dict(report),
    }


def default_analysis_profile() -> AnalysisProfile:
    """An `AnalysisProfile` built entirely from `analysis_profile_defaults`."""
    d = analysis_profile_defaults()
    fab = d.get("fabrication", {})
    rep = d.get("report", {})
    return AnalysisProfile(
        fabrication=FabricationSettings(
            plating_um=fab.get("plating_um"),
            hole_convention=fab.get("hole_convention"),
            length_convention=fab.get("length_convention"),
            outer_plating_adds=fab.get("outer_plating_adds"),
        ),
        ambient_c=d.get("ambient_c"),
        source_voltage_v=d.get("source_voltage_v"),
        current_a=d.get("current_a"),
        zone_model=d.get("zone_model"),
        mesh_pitch_mm=d.get("mesh_pitch_mm"),
        default_pair_rule=d.get("default_pair_rule"),
        max_pairs_warn=d.get("max_pairs_warn"),
        report=ReportSections(
            assumptions=rep.get("assumptions"),
            stackup=rep.get("stackup"),
            selection=rep.get("selection"),
            summary=rep.get("summary"),
            detail=rep.get("detail"),
            notes=rep.get("notes"),
        ),
    )


# ---------------------------------------------------------------------------
# AnalysisProfile <-> v0.13 'options' dict
# ---------------------------------------------------------------------------


def analysis_profile_from_options(options: Mapping[str, Any]) -> AnalysisProfile:
    """An `AnalysisProfile` from a v0.13 ``options`` mapping (scenario.py's
    documented key table). *options* is read as given -- the caller decides
    whether it has already been merged with `net_selection_options_defaults`
    or carries only explicit per-file overrides."""
    sections = options.get("sections", {}) or {}
    return AnalysisProfile(
        fabrication=FabricationSettings(
            plating_um=options.get("plating_um"),
            hole_convention=options.get("hole_convention"),
            length_convention=options.get("length_convention"),
            outer_plating_adds=options.get("outer_plating_adds"),
        ),
        zone_model=options.get("zone_model"),
        mesh_pitch_mm=options.get("mesh_pitch_mm"),
        ambient_c=options.get("ambient_c"),
        current_a=options.get("current_a"),
        source_voltage_v=options.get("signal_voltage_v"),
        default_pair_rule=options.get("pairs"),
        max_pairs_warn=options.get("max_pairs_warn"),
        report=ReportSections(
            assumptions=sections.get("assumptions"),
            stackup=sections.get("stackup"),
            selection=sections.get("selection"),
            summary=sections.get("summary"),
            detail=sections.get("detail"),
            notes=sections.get("notes"),
        ),
    )


def options_from_analysis_profile(profile: AnalysisProfile) -> Dict[str, Any]:
    """The inverse of `analysis_profile_from_options`: a v0.13-shaped
    ``options`` dict carrying only the fields *profile* actually sets (``None``
    fields are omitted, matching v0.13's "absent means inherit the default")."""
    fab = profile.fabrication
    rep = profile.report
    options: Dict[str, Any] = {}

    def _put(key: str, value: Any) -> None:
        if value is not None:
            options[key] = value.value if hasattr(value, "value") else value

    _put("plating_um", fab.plating_um)
    _put("hole_convention", fab.hole_convention)
    _put("length_convention", fab.length_convention)
    _put("outer_plating_adds", fab.outer_plating_adds)
    _put("zone_model", profile.zone_model)
    _put("mesh_pitch_mm", profile.mesh_pitch_mm)
    _put("ambient_c", profile.ambient_c)
    _put("current_a", profile.current_a)
    _put("signal_voltage_v", profile.source_voltage_v)
    _put("pairs", profile.default_pair_rule)
    _put("max_pairs_warn", profile.max_pairs_warn)

    sections: Dict[str, bool] = {}
    for name in ("assumptions", "stackup", "selection", "summary", "detail", "notes"):
        value = getattr(rep, name)
        if value is not None:
            sections[name] = value
    if sections:
        options["sections"] = sections
    return options


# ---------------------------------------------------------------------------
# SelectionModel <-> schema-validated net-selection document
# ---------------------------------------------------------------------------


def selection_model_from_document(doc: Mapping[str, Any]) -> SelectionModel:
    """Build a `SelectionModel` from a ``net_selection``-schema-shaped
    document (validate or migrate it first; this function trusts the shape).

    Every ``nets.<net>`` combination the schema accepts is representable (this
    mirrors `pathminer.models.selection`'s own "lossless for v0.13 selections"
    invariant), including explicit pairs and per-pair operating overrides.
    """
    nets: Dict[str, NetSelection] = {}
    for name, net_doc in doc.get("nets", {}).items():
        pair_overrides: Dict[str, OperatingOverride] = {}
        for pair_key, over in (net_doc.get("pair_overrides") or {}).items():
            pair_overrides[pair_key] = OperatingOverride(
                voltage_v=over.get("voltage_v"),
                current_a=over.get("current_a"),
                zone_model=over.get("zone_model"),
                mesh_pitch_mm=over.get("mesh_pitch_mm"),
            )
        explicit_pairs = tuple(
            PairRef.parse(p) for p in net_doc.get("explicit_pairs", [])
        )
        nets[name] = NetSelection(
            net_name=name,
            pairs=net_doc.get("pairs"),
            source=net_doc.get("source", ""),
            explicit_pairs=explicit_pairs,
            pair_overrides=pair_overrides,
        )
    return SelectionModel(
        select=tuple(doc.get("select", [])),
        ignore=tuple(doc.get("ignore", [])),
        nets=nets,
    )


def document_from_selection_model(
    selection: SelectionModel,
    *,
    meta: Mapping[str, Any],
    available_nets: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """The inverse of `selection_model_from_document`: a ``net_selection``
    schema-shaped dict.

    *meta* is the document's ``_meta`` object (version, and any provenance
    such as ``description`` / ``board`` / ``generated``); `SelectionModel`
    itself carries none of that envelope (it is storage-layer owned per
    ``pathminer/models/selection.py``'s docstring), so the caller supplies it
    -- typically the ``_meta`` read back from the original document, to
    preserve provenance across a load/modify/save cycle.
    """
    doc: Dict[str, Any] = {"_meta": dict(meta)}
    if selection.select:
        doc["select"] = list(selection.select)
    if selection.ignore:
        doc["ignore"] = list(selection.ignore)
    if available_nets is not None:
        doc["_available_nets"] = list(available_nets)

    nets_doc: Dict[str, Any] = {}
    for name, net_sel in selection.nets.items():
        entry: Dict[str, Any] = {}
        if net_sel.pairs is not None:
            entry["pairs"] = net_sel.pairs.value
        if net_sel.source:
            entry["source"] = net_sel.source
        if net_sel.explicit_pairs:
            entry["explicit_pairs"] = [str(p) for p in net_sel.explicit_pairs]
        if net_sel.pair_overrides:
            po_doc: Dict[str, Any] = {}
            for pair_key, override in net_sel.pair_overrides.items():
                od: Dict[str, Any] = {}
                if override.voltage_v is not None:
                    od["voltage_v"] = override.voltage_v
                if override.current_a is not None:
                    od["current_a"] = override.current_a
                if override.zone_model is not None:
                    od["zone_model"] = override.zone_model.value
                if override.mesh_pitch_mm is not None:
                    od["mesh_pitch_mm"] = override.mesh_pitch_mm
                po_doc[pair_key] = od
            entry["pair_overrides"] = po_doc
        if entry:
            nets_doc[name] = entry
    if nets_doc:
        doc["nets"] = nets_doc
    return doc
