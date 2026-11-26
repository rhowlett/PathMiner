# v0.2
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

Repair round (coordinator review of commit 8e755b2): the validator now
rejects non-finite numbers, applies bounds under a nullable (``["number",
"null"]``-style) ``"type"``, keeps evaluating a schema's other constraints
after an ``"enum"`` check, and tells a JSON ``bool`` apart from ``1``/``0`` in
an ``"enum"``. ``validate_document`` also enforces, for every registered kind,
the one schema/meta version this build currently reads (not just structural
shape), and -- for ``"result"`` documents only -- validates the embedded
``scenario.selection`` / ``scenario.profile`` sub-documents and the result's
own semantic invariants by constructing the real `pathminer.models.result` /
`pathminer.models.scenario` contracts from the document and reusing *their*
``__post_init__`` checks, rather than restating those invariants a second time
in JSON Schema.

Repair round 2 (coordinator re-review of commit 4888004): ``validate_document``
now scans the *entire* document for non-finite numbers in a single
whole-document `_find_nonfinite` walk, for every kind -- not a set of named
"result"-only positions assumed to already be the right shape. The old
per-field scans both missed unlisted positions (e.g. an unknown key under
``scenario``) and crashed with a raw ``TypeError`` on a structurally
malformed value (e.g. ``effective_inputs`` given as an int, not a list).

Layer contract (ARCH-002): imports the standard library and sibling
``pathminer.models`` contracts only. No Qt, wx, KiCad.
"""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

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
    "CURRENT_SCHEMA_VERSIONS",
    "SUPPORTED_SCHEMA_VERSIONS",
    "CURRENT_NET_SELECTION_VERSION",
    "SUPPORTED_NET_SELECTION_VERSIONS",
    "normalize_version",
    "load_schema",
    "validate",
    "validate_document",
    "defaults_for",
    "analysis_profile_defaults",
    "net_selection_options_defaults",
    "default_analysis_profile",
    "analysis_profile_from_options",
    "options_from_analysis_profile",
    "analysis_profile_from_document",
    "selection_model_from_document",
    "document_from_selection_model",
]


class SchemaError(ValueError):
    """An unknown schema kind was requested, or a schema file is unreadable."""


class ValidationError(ValueError):
    """A document failed schema validation; ``errors`` lists every violation."""

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__(
            "document failed schema validation:\n  " + "\n  ".join(self.errors)
        )


# ---------------------------------------------------------------------------
# Schema loading
# ---------------------------------------------------------------------------


def _resolve_schema_dir() -> Path:
    """Find the one canonical ``schema/`` directory, in a source checkout or
    an installed distribution (coordinator review finding 1: a wheel built
    from this package shipped zero ``*.schema.json`` files, and the old
    ``SCHEMA_DIR`` assumed the source-tree layout unconditionally).

    Preference order:

    1. The sibling ``schema/`` directory next to the source tree (``.. /..``
       from this file) -- a dev checkout or an editable install, so local
       schema edits are picked up without reinstalling.
    2. The installed ``schema`` namespace package (``pyproject.toml`` ships
       it as package data) -- a real install outside the source tree.

    Either way ``schema/`` stays the single, hand-maintained source; nothing
    here duplicates its contents.
    """
    # pathminer/storage/schema.py -> pathminer/storage -> pathminer -> <repo>/schema
    source_tree = Path(__file__).resolve().parents[2] / "schema"
    if source_tree.is_dir():
        return source_tree
    try:
        import importlib.resources as importlib_resources
    except ImportError:  # pragma: no cover - importlib.resources is stdlib on 3.10+
        importlib_resources = None
    if importlib_resources is not None:
        try:
            resource = importlib_resources.files("schema")
        except (ModuleNotFoundError, TypeError):
            resource = None
        if resource is not None:
            candidate = Path(str(resource))
            if candidate.is_dir():
                return candidate
    raise SchemaError(
        "could not locate the 'schema/' directory: it is not beside the "
        "source tree and no installed 'schema' package is importable "
        "(check pyproject.toml's [tool.setuptools.packages.find] / "
        "[tool.setuptools.package-data] if this is an installed distribution)"
    )


SCHEMA_DIR = _resolve_schema_dir()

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

# Coordinator review finding 2: "unsupported and malformed versions are
# accepted" -- the public `validate_document` boundary now enforces, for every
# registered kind, the one set of versions this build currently reads, not
# just `pathminer.storage.migration`'s net-selection-only check. This is the
# single source for "currently supported"; `migration.py` imports the
# net-selection entries from here rather than keeping its own copy.
CURRENT_SCHEMA_VERSIONS: Mapping[str, str] = {
    "project": "1.0",
    "analysis_profile": "1.0",
    "result": "1.0",
    "run_manifest": "1.0",
    "captured_path": "1.0",
    "component_model": "1.0",
    "signal_channels": "1.0",
}
SUPPORTED_SCHEMA_VERSIONS: Mapping[str, Tuple[str, ...]] = {
    kind: (version,) for kind, version in CURRENT_SCHEMA_VERSIONS.items()
}
CURRENT_NET_SELECTION_VERSION = "1.0"
SUPPORTED_NET_SELECTION_VERSIONS: Tuple[str, ...] = ("0.1", "1.0")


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


def _types_of(spec: Mapping[str, Any]) -> List[str]:
    """The effective ``"type"`` list of *spec* (``[]`` when untyped)."""
    type_spec = spec.get("type")
    if type_spec is None:
        return []
    return list(type_spec) if isinstance(type_spec, list) else [type_spec]


def _type_ok(value: Any, spec: Mapping[str, Any]) -> bool:
    types = _types_of(spec)
    if not types:
        return True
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


def _json_equal(a: Any, b: Any) -> bool:
    """JSON-equality for ``"enum"`` membership: unlike Python's ``==``, a
    ``bool`` never equals an ``int``/``float`` of the same numeric value
    (coordinator review finding 4: ``True in [1]`` is ``True`` in Python,
    which let a JSON Schema ``"enum": [1]`` wrongly accept ``true``)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    return a == b


def _enum_ok(value: Any, enum_values: Any) -> bool:
    return any(_json_equal(value, candidate) for candidate in enum_values)


def validate(doc: Any, schema: Mapping[str, Any], path: str = "$") -> List[str]:
    """Validate *doc* against *schema* (draft-07 subset); return error strings.

    An empty list means *doc* is valid. See the module docstring for the exact
    subset covered.
    """
    errors: List[str] = []
    if "enum" in schema and not _enum_ok(doc, schema["enum"]):
        errors.append(f"{path}: {doc!r} is not one of {schema['enum']}")
    if not _type_ok(doc, schema):
        errors.append(
            f"{path}: expected {schema.get('type')}, got {type(doc).__name__}"
        )
        return errors
    if doc is None:
        return errors

    types = _types_of(schema)
    is_numeric = isinstance(doc, (int, float)) and not isinstance(doc, bool)
    if is_numeric and ("number" in types or "integer" in types):
        if isinstance(doc, float) and not math.isfinite(doc):
            errors.append(f"{path}: {doc!r} must be a finite number")
        else:
            if "minimum" in schema and doc < schema["minimum"]:
                errors.append(f"{path}: {doc} is below the minimum {schema['minimum']}")
            if "exclusiveMinimum" in schema and doc <= schema["exclusiveMinimum"]:
                errors.append(
                    f"{path}: {doc} must be greater than {schema['exclusiveMinimum']}"
                )
            if "maximum" in schema and doc > schema["maximum"]:
                errors.append(f"{path}: {doc} is above the maximum {schema['maximum']}")
    if "string" in types and "pattern" in schema and isinstance(doc, str):
        if not re.match(schema["pattern"], doc):
            errors.append(f"{path}: {doc!r} does not match {schema['pattern']}")

    is_object = "object" in types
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

    is_array = "array" in types
    if is_array and isinstance(doc, list):
        item_schema = schema.get("items", {})
        for i, item in enumerate(doc):
            errors.extend(validate(item, item_schema, f"{path}[{i}]"))
    return errors


_VERSION_TOKEN_RE = re.compile(r"^v?(\d+\.\d+(?:\.\d+)?)$")


def normalize_version(raw: Any) -> Optional[str]:
    """Parse a ``v?X.Y(.Z)?`` version token, stripping at most one leading
    ``"v"``. Returns ``None`` for anything that is not a well-formed token
    (not a string, or malformed syntax such as ``"vv0.1"`` -- coordinator
    review finding 2: the old ``str.lstrip("v")`` stripped *every* leading
    ``"v"``, so a malformed ``"vv0.1"`` silently normalized to ``"0.1"``
    instead of being rejected). Shared by this module's own version-boundary
    check and `pathminer.storage.migration`, so both enforce the identical
    syntax."""
    if not isinstance(raw, str):
        return None
    match = _VERSION_TOKEN_RE.match(raw)
    return match.group(1) if match else None


def _check_supported_version(doc: Any, kind: str, path: str = "$") -> List[str]:
    """Enforce, at the public validation boundary, the one set of schema/meta
    versions this build currently reads for *kind* (coordinator review
    finding 2: unsupported and malformed versions previously passed
    `validate_document` silently; only `migration.migrate_net_selection`
    checked net-selection versions, and nothing checked the new kinds)."""
    if kind == "net_selection":
        if not isinstance(doc, Mapping):
            return []
        meta = doc.get("_meta")
        if not isinstance(meta, Mapping) or "version" not in meta:
            return []  # missing/malformed shape is already a structural error
        raw = meta["version"]
        version = normalize_version(raw)
        if version is None:
            return [f"{path}._meta.version: {raw!r} is not a well-formed version token"]
        if version not in SUPPORTED_NET_SELECTION_VERSIONS:
            return [
                f"{path}._meta.version: unsupported net-selection schema version "
                f"{raw!r}; this build supports: "
                f"{', '.join(SUPPORTED_NET_SELECTION_VERSIONS)}"
            ]
        return []

    supported = SUPPORTED_SCHEMA_VERSIONS.get(kind)
    if supported is None or not isinstance(doc, Mapping) or "schema_version" not in doc:
        return []
    raw = doc["schema_version"]
    version = normalize_version(raw)
    if version is None:
        return [f"{path}.schema_version: {raw!r} is not a well-formed version token"]
    if version not in supported:
        return [
            f"{path}.schema_version: unsupported {kind} schema version {raw!r}; "
            f"this build supports: {', '.join(supported)}"
        ]
    return []


# File-envelope keys that are required on a *standalone* document of this
# kind but meaningless -- and not to be required -- on the same shape embedded
# inside another document (coordinator review finding 3: "do not accidentally
# require standalone file-envelope fields on embedded domain objects").
_EMBEDDED_DROPS_REQUIRED: Mapping[str, Tuple[str, ...]] = {
    "net_selection": ("_meta",),
    "analysis_profile": ("schema_version",),
}


def _embedded_schema(kind: str) -> Mapping[str, Any]:
    """The schema for *kind* as it applies to an *embedded* occurrence: the
    same canonical schema (no second, hand-maintained copy), minus the
    required keys that only make sense on a standalone file."""
    schema = load_schema(kind)
    dropped = set(_EMBEDDED_DROPS_REQUIRED.get(kind, ()))
    if not dropped:
        return schema
    embedded = dict(schema)
    embedded["required"] = [r for r in schema.get("required", []) if r not in dropped]
    return embedded


def _find_nonfinite(value: Any, path: str) -> List[str]:
    """Recursively find a non-finite ``float`` (``NaN`` or +/-``Infinity``)
    anywhere inside *value* -- for the open-ended / untyped document
    positions a typed JSON Schema node cannot cover on its own (coordinator
    review finding 3: "reject NaN and positive/negative infinity throughout
    persisted document values, including open mappings, lists, overrides,
    and provenance"). ``bool`` is excluded (it is never a float); legitimate
    ``False``/``0``/``[]``/``{}``/``None`` values are left untouched --
    only a genuinely non-finite float is an error.
    """
    if isinstance(value, bool):
        return []
    if isinstance(value, float) and not math.isfinite(value):
        return [f"{path}: {value!r} must be a finite number"]
    if isinstance(value, Mapping):
        errors: List[str] = []
        for key, item in value.items():
            errors.extend(_find_nonfinite(item, f"{path}.{key}"))
        return errors
    if isinstance(value, (list, tuple)):
        errors = []
        for i, item in enumerate(value):
            errors.extend(_find_nonfinite(item, f"{path}[{i}]"))
        return errors
    return []


def validate_document(doc: Any, kind: str) -> None:
    """Validate *doc* against the named schema *kind*; raise `ValidationError`
    (DATA-002 Done-when: "every persisted input ... validates before use or
    save").

    For ``kind == "result"``, this additionally validates the embedded
    ``scenario.selection`` / ``scenario.profile`` sub-documents against their
    own canonical schemas, *including* their own version field when one is
    present (finding 3 originally, version check added for finding 2: an
    embedded envelope stays optional, but a declared version is still checked
    for syntax and support, not silently accepted and discarded).

    For every kind, this recursively rejects non-finite numbers anywhere in
    *doc* (coordinator re-review finding: the previous scan only walked a
    handful of named "result" positions by assuming their shape -- e.g.
    ``enumerate()``-ing ``effective_inputs`` without checking it was actually
    a list -- so a structurally malformed document (``effective_inputs: 1``)
    raised a raw ``TypeError`` instead of `ValidationError`, and an
    unlisted position such as ``scenario.<anything>`` never got scanned at
    all. A single whole-document walk with `_find_nonfinite` has no such
    per-field blind spot and never assumes a value's shape, since it checks
    ``isinstance`` before recursing into it).

    Once the document is structurally clean (schema shape, version, and
    non-finite checks all pass), a "result" document's semantic invariants
    are enforced (see `_result_semantic_errors`); malformed data never
    reaches that stage.

    Every kind's own declared version is checked against what this build
    currently supports (finding 2).
    """
    errors = validate(doc, load_schema(kind))
    errors.extend(_check_supported_version(doc, kind))

    if kind == "result" and isinstance(doc, Mapping):
        scenario = doc.get("scenario")
        if isinstance(scenario, Mapping):
            selection_doc = scenario.get("selection")
            if isinstance(selection_doc, Mapping):
                errors.extend(
                    validate(selection_doc, _embedded_schema("net_selection"),
                             "$.scenario.selection")
                )
                errors.extend(
                    _check_supported_version(selection_doc, "net_selection",
                                              "$.scenario.selection")
                )
            profile_doc = scenario.get("profile")
            if isinstance(profile_doc, Mapping):
                errors.extend(
                    validate(profile_doc, _embedded_schema("analysis_profile"),
                             "$.scenario.profile")
                )
                errors.extend(
                    _check_supported_version(profile_doc, "analysis_profile",
                                              "$.scenario.profile")
                )

    errors.extend(_find_nonfinite(doc, "$"))

    if kind == "result" and isinstance(doc, Mapping) and not errors:
        errors.extend(_result_semantic_errors(doc))

    if errors:
        raise ValidationError(errors)


def _result_semantic_errors(doc: Mapping[str, Any]) -> List[str]:
    """Semantic invariants a "result" document's JSON Schema shape cannot
    express (verdict exclusivity, cross-field consistency, effective-input
    provenance) -- enforced by constructing the real
    `pathminer.models.result.AnalysisResult` (and the scenario/profile/
    selection/verdict/solver/effective-input contracts it holds) from the
    document and reusing *their* ``__post_init__`` invariants, rather than
    restating them a second time in JSON Schema (coordinator review finding 3:
    "reuse existing domain invariants where practical rather than introducing
    a conflicting second set of rules"). Only called once the document has
    already passed structural validation, so a bad shape never reaches here.
    """
    from pathminer.models.result import (
        AnalysisResult,
        Confidence,
        EffectiveInput,
        ReasonCode,
        ResultError,
        SolverReport,
        Verdict,
    )
    from pathminer.models.scenario import (
        AnalysisScenario,
        EffectiveValue,
        OverrideLevel,
        ScenarioError,
    )
    from pathminer.models.selection import SelectionError

    try:
        scenario_doc = doc.get("scenario") or {}
        selection = selection_model_from_document(scenario_doc.get("selection") or {})
        profile = analysis_profile_from_document(scenario_doc.get("profile") or {})
        scenario = AnalysisScenario(
            analysis_type=scenario_doc.get("analysis_type", doc.get("analysis_type")),
            selection=selection,
            profile=profile,
            overrides=scenario_doc.get("overrides") or {},
        )

        verdict_doc = doc.get("verdict") or {}
        reasons = tuple(ReasonCode(r) for r in verdict_doc.get("reasons", []))
        verdict = Verdict(reasons=reasons)

        solver_doc = doc.get("solver")
        solver = SolverReport(**solver_doc) if solver_doc else None

        effective_inputs = []
        for entry in doc.get("effective_inputs") or ():
            effective_doc = entry["effective"]
            source = OverrideLevel[effective_doc["source"]]
            value = EffectiveValue(value=effective_doc["value"], source=source)
            pair_text = entry.get("pair")
            # `is not None`, not truthiness (coordinator review finding 3):
            # a malformed-but-falsy value ("" -- the structural schema
            # already rejects [], {}, False, 0 as not string-or-null) must
            # still fail, not be silently normalized into "no pair".
            pair = PairRef.parse(pair_text) if pair_text is not None else None
            effective_inputs.append(
                EffectiveInput(
                    name=entry["name"],
                    effective=value,
                    net=entry.get("net", ""),
                    pair=pair,
                )
            )

        AnalysisResult(
            run_id=doc.get("run_id"),
            analysis_type=doc.get("analysis_type"),
            scenario=scenario,
            verdict=verdict,
            metrics=doc.get("metrics") or {},
            units=doc.get("units") or {},
            voltage_margin_pct=doc.get("voltage_margin_pct"),
            delivered_pct=doc.get("delivered_pct"),
            margins=doc.get("margins") or {},
            representative_ohms=doc.get("representative_ohms"),
            network_equivalent_ohms=doc.get("network_equivalent_ohms"),
            breakdown=tuple(doc.get("breakdown") or ()),
            maps=doc.get("maps") or {},
            effective_inputs=tuple(effective_inputs),
            warnings=tuple(doc.get("warnings") or ()),
            assumptions=tuple(doc.get("assumptions") or ()),
            limitations=tuple(doc.get("limitations") or ()),
            confidence=Confidence(doc.get("confidence", "low")),
            solver=solver,
            input_hash=doc.get("input_hash"),
            tool_version=doc.get("tool_version"),
            tool_hash=doc.get("tool_hash"),
            schema_version=doc.get("schema_version"),
            schema_hash=doc.get("schema_hash"),
        )
    except (ResultError, ScenarioError, SelectionError, ValueError, KeyError, TypeError) as exc:
        return [f"$: {exc}"]
    return []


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


def _analysis_profile_from_nested_dict(d: Mapping[str, Any]) -> AnalysisProfile:
    """Shared builder for the ``analysis_profile`` schema's nested shape
    (``fabrication``/``report`` sub-objects) -- used both for the schema's own
    defaults (`default_analysis_profile`) and for an arbitrary document of
    that shape, such as a "result" document's embedded ``scenario.profile``
    (`analysis_profile_from_document`), so there is exactly one place that
    maps this nesting onto `AnalysisProfile`.

    Maps every `AnalysisProfile` domain field the schema carries -- including
    ``name``, ``fabrication_ref``, ``solver_backend``, ``thresholds``, and
    ``min_confidence`` (coordinator review finding 1: these five were
    previously dropped here, silently losing the document's declared values).
    Storage-envelope keys (``schema_version``, ``id``, ``$schema``) are *not*
    read here -- they are not `AnalysisProfile` fields; only the domain
    content is mapped.
    """
    fab = d.get("fabrication") or {}
    rep = d.get("report") or {}
    return AnalysisProfile(
        name=d.get("name", ""),
        fabrication_ref=d.get("fabrication_ref"),
        fabrication=FabricationSettings(
            plating_um=fab.get("plating_um"),
            hole_convention=fab.get("hole_convention"),
            length_convention=fab.get("length_convention"),
            outer_plating_adds=fab.get("outer_plating_adds"),
        ),
        ambient_c=d.get("ambient_c"),
        source_voltage_v=d.get("source_voltage_v"),
        current_a=d.get("current_a"),
        solver_backend=d.get("solver_backend"),
        zone_model=d.get("zone_model"),
        mesh_pitch_mm=d.get("mesh_pitch_mm"),
        default_pair_rule=d.get("default_pair_rule"),
        max_pairs_warn=d.get("max_pairs_warn"),
        thresholds=d.get("thresholds") or {},
        min_confidence=d.get("min_confidence"),
        report=ReportSections(
            assumptions=rep.get("assumptions"),
            stackup=rep.get("stackup"),
            selection=rep.get("selection"),
            summary=rep.get("summary"),
            detail=rep.get("detail"),
            notes=rep.get("notes"),
        ),
    )


def default_analysis_profile() -> AnalysisProfile:
    """An `AnalysisProfile` built entirely from `analysis_profile_defaults`."""
    return _analysis_profile_from_nested_dict(analysis_profile_defaults())


def analysis_profile_from_document(doc: Mapping[str, Any]) -> AnalysisProfile:
    """An `AnalysisProfile` from an ``analysis_profile``-schema-shaped
    mapping (the nested ``fabrication``/``report`` shape, as opposed to
    `analysis_profile_from_options`'s flat v0.13 ``options`` shape). *doc* is
    read as given, with no envelope fields (``schema_version``) required --
    this is also how a "result" document's embedded ``scenario.profile`` is
    bound to the contract (coordinator review finding 3)."""
    return _analysis_profile_from_nested_dict(doc)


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

    Normalization: ``select``/``ignore``/``nets``/``_available_nets`` are
    written only when non-empty -- a field *absent* from the source document
    round-trips as absent, never as an explicit ``[]``/``{}``. The caller
    composes the file-level ``options`` key the same way, from
    `options_from_analysis_profile` (also empty-omitting), since that belongs
    to `AnalysisProfile`, not `SelectionModel` (see
    ``tests/test_schema.py``'s combined-document round-trip tests).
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
