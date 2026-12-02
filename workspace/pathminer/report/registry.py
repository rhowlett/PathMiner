# v0.1
"""pathminer.report.registry — the report-type registration contract (ARCH-008).

ARCH-008: "New report types must register an ID, options schema, runner, and
renderers without enlarging a monolithic Report tab." A `ReportType` is exactly
those four things:

- ``report_id`` — the stable registration key (e.g. ``"resistance"``).
- ``options_schema`` — a draft-07 schema (same subset
  ``pathminer.storage.schema.validate`` already covers) describing the
  renderer-facing options this report type accepts (``schema/
  report_options.schema.json`` is the shared shape every report type may
  reuse; a report type may supply its own instead).
- ``runner`` — ``(AnalysisResult, options) -> document``; builds the canonical
  document a report renders. For a report over the shared
  :class:`~pathminer.models.result.AnalysisResult` contract, this is
  :func:`pathminer.report.document.result_to_document` (options never change
  the canonical document -- AUTO-003).
- ``renderers`` — ``{format_name: (document, options) -> str | bytes}``. Every
  report type must supply a ``"json"`` renderer -- the canonical machine
  output every other format renders alongside (AUTO-003).

Adding a report type is one `ReportRegistry.register` call; it touches no
other report type's registration and enlarges nothing monolithic (ARCH-008
Done-when: "resistance reporting is the first registered implementation" --
see ``pathminer/report/resistance.py``).

Layer contract (ARCH-002): imports ``pathminer.storage.schema`` (read-only
reuse of its generic validator) and the standard library only. No Qt, no wx,
no KiCad, no file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Dict, Mapping, Tuple

from pathminer.storage.schema import validate

__all__ = [
    "ReportRegistryError",
    "ReportOptionsError",
    "ReportType",
    "ReportRegistry",
]

Runner = Callable[[Any, Mapping[str, Any]], Mapping[str, Any]]
Renderer = Callable[[Mapping[str, Any], Mapping[str, Any]], Any]


class ReportRegistryError(ValueError):
    """A report-type registration invariant was violated."""


class ReportOptionsError(ValueError):
    """Report options failed validation against the report type's schema."""

    def __init__(self, report_id: str, errors: Any):
        self.report_id = report_id
        self.errors = list(errors)
        super().__init__(
            f"options for report {report_id!r} failed validation:\n  "
            + "\n  ".join(self.errors)
        )


class _FrozenList(list):
    """A ``list`` subclass that rejects every mutating call.

    ``pathminer.storage.schema.validate`` tests a JSON-Schema array keyword
    (``"type": [...]``, ``"enum": [...]``, ``"required": [...]``) with
    ``isinstance(x, list)`` -- a plain ``tuple`` would silently fail that
    check and corrupt validation, so a read-only *list* must still pass it.
    Subclassing ``list`` satisfies `isinstance` for free; only the mutating
    methods are overridden to raise.
    """

    def _frozen(self, *_a, **_k):
        raise TypeError("this report-registry list is read-only")

    __setitem__ = __delitem__ = append = extend = insert = remove = pop = \
        clear = sort = reverse = __iadd__ = __imul__ = _frozen


def _deep_freeze(value: Any) -> Any:
    """Recursively wrap *value*'s own mappings/sequences in read-only
    containers (`MappingProxyType` / `_FrozenList`), so a public attribute
    chain (``registry.get(id).renderers["json"]``, a registered type's
    ``options_schema``, or a saved template's ``options["sections"]``) cannot
    mutate state a validated registration or a saved template already checked
    (coordinator review round 1, finding 4: `dataclass(frozen=True)` only
    blocks rebinding the *attribute*, not mutating the mutable dict/list it
    still pointed at). Every level is a *new* container, so the caller's own
    input is never aliased either. See `_thaw` for the inverse (a plain,
    mutable working copy)."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _deep_freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return _FrozenList(_deep_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    """The inverse of `_deep_freeze`: a fresh, ordinary, mutable ``dict``/
    ``list`` copy of *value*, regardless of whether it is currently frozen.
    ``copy.deepcopy`` cannot be used for this -- `MappingProxyType` cannot be
    pickled/deep-copied -- so this is the one place a schema default or a
    report document is copied for a caller to work with."""
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


def _collect_schema_defaults(schema: Mapping[str, Any]) -> Dict[str, Any]:
    """Defaults declared by *schema*'s own ``"default"`` keyword, one level of
    nested objects deep (the only nesting ``report_options.schema.json`` uses).

    This mirrors ARCH-009's principle -- the schema is the one place a default
    is written down -- for report options specifically; it does not import
    ``pathminer.storage.schema``'s own (private) default collector, which is
    scoped to the registered storage schema kinds this module's schema is
    deliberately not one of (report options are validated structurally with
    the shared `validate` function, not registered into the storage layer's
    schema-kind table, which is out of this session's write scope).
    """
    defaults: Dict[str, Any] = {}
    for key, spec in schema.get("properties", {}).items():
        if not isinstance(spec, Mapping):
            continue
        if "default" in spec:
            defaults[key] = _thaw(spec["default"])
        elif spec.get("type") == "object":
            nested = _collect_schema_defaults(spec)
            if nested:
                defaults[key] = nested
    return defaults


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    merged: Dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, Mapping) and isinstance(value, Mapping):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


@dataclass(frozen=True)
class ReportType:
    """One registered report type (ARCH-008): an ID, an options schema, a
    runner, and a set of named renderers. Immutable once constructed --
    `ReportRegistry.register` stores it as given; changing a report type means
    registering a new one, never mutating this record in place. ``renderers``
    and ``options_schema`` are deep-frozen (`_deep_freeze`) on construction,
    not merely deep-copied: `dataclass(frozen=True)` only blocks rebinding the
    *attribute*, so a plain copy would still let
    ``registry.get(id).renderers["json"]`` be deleted, or a nested
    ``options_schema["properties"][...]`` value be edited, bypassing the
    mandatory-JSON-renderer invariant and validated registration respectively
    (coordinator review round 1, finding 4)."""

    report_id: str
    options_schema: Mapping[str, Any]
    runner: Runner
    renderers: Mapping[str, Renderer]

    def __post_init__(self) -> None:
        if not isinstance(self.report_id, str) or not self.report_id.strip():
            raise ReportRegistryError("report_id must be a non-empty string")
        if not isinstance(self.options_schema, Mapping):
            raise ReportRegistryError(
                f"options_schema must be a mapping, not "
                f"{type(self.options_schema).__name__}"
            )
        if not callable(self.runner):
            raise ReportRegistryError("runner must be callable")
        if not isinstance(self.renderers, Mapping) or not self.renderers:
            raise ReportRegistryError(
                "renderers must be a non-empty mapping of format name to renderer"
            )
        if "json" not in self.renderers:
            raise ReportRegistryError(
                f"report {self.report_id!r} must register a 'json' renderer "
                "(AUTO-003: JSON is the canonical machine output every other "
                "format renders alongside)"
            )
        for name, renderer in self.renderers.items():
            if not isinstance(name, str) or not name.strip():
                raise ReportRegistryError("renderer format names must be non-empty strings")
            if not callable(renderer):
                raise ReportRegistryError(f"renderer {name!r} must be callable")
        object.__setattr__(self, "options_schema", _deep_freeze(self.options_schema))
        object.__setattr__(self, "renderers", MappingProxyType(dict(self.renderers)))

    def resolve_options(self, options: Mapping[str, Any] = None) -> Dict[str, Any]:
        """Merge *options* onto this type's schema defaults and validate the
        result against `options_schema`. Raises `ReportOptionsError` on a
        violation; never mutates the report type."""
        if options is None:
            options = {}
        if not isinstance(options, Mapping):
            raise ReportRegistryError(
                f"options must be a mapping, not {type(options).__name__}"
            )
        merged = _deep_merge(_collect_schema_defaults(self.options_schema), options)
        errors = validate(merged, self.options_schema)
        if errors:
            raise ReportOptionsError(self.report_id, errors)
        return merged

    def formats(self) -> Tuple[str, ...]:
        return tuple(sorted(self.renderers))


class ReportRegistry:
    """The report-type registry (ARCH-008): register, look up, and render by
    ``report_id``. New report types register here; nothing about an existing
    registration is enlarged or edited to add one (ARCH-008 objective)."""

    def __init__(self) -> None:
        self._types: Dict[str, ReportType] = {}

    def register(
        self,
        report_id: str,
        *,
        options_schema: Mapping[str, Any],
        runner: Runner,
        renderers: Mapping[str, Renderer],
    ) -> ReportType:
        """Register a report type; raises `ReportRegistryError` if
        ``report_id`` is already registered (re-registering means
        `unregister` first -- an explicit act, not an implicit overwrite)."""
        if report_id in self._types:
            raise ReportRegistryError(f"report type {report_id!r} is already registered")
        report_type = ReportType(
            report_id=report_id,
            options_schema=options_schema,
            runner=runner,
            renderers=renderers,
        )
        self._types[report_id] = report_type
        return report_type

    def unregister(self, report_id: str) -> None:
        try:
            del self._types[report_id]
        except KeyError as exc:
            raise ReportRegistryError(f"report type {report_id!r} is not registered") from exc

    def get(self, report_id: str) -> ReportType:
        try:
            return self._types[report_id]
        except KeyError as exc:
            raise ReportRegistryError(
                f"report type {report_id!r} is not registered; known types: "
                f"{', '.join(sorted(self._types)) or '(none)'}"
            ) from exc

    def registered(self) -> Tuple[str, ...]:
        return tuple(sorted(self._types))

    def render(
        self,
        report_id: str,
        result: Any,
        *,
        options: Mapping[str, Any] = None,
        formats: Tuple[str, ...] = ("json",),
    ) -> Dict[str, Any]:
        """Render *result* under *report_id* to every named *format*.

        Builds the canonical document once (the runner never sees individual
        formats) and renders each requested format from that same document, so
        every format in the return value agrees field-for-field (AUTO-003
        Done-when: "GUI, CLI, and reports agree field-for-field").
        """
        report_type = self.get(report_id)
        resolved_options = report_type.resolve_options(options)
        document = report_type.runner(result, resolved_options)
        unknown = set(formats) - set(report_type.renderers)
        if unknown:
            raise ReportRegistryError(
                f"report {report_id!r} has no renderer for format(s) "
                f"{sorted(unknown)}; known formats: {report_type.formats()}"
            )
        # Each renderer gets its own fresh, plain-mutable copy of *document*
        # and *resolved_options* (via `_thaw`, not `copy.deepcopy` --
        # *resolved_options* may embed a saved template's frozen
        # `MappingProxyType`/`_FrozenList` pieces, which `copy.deepcopy`
        # cannot handle): a renderer that mutates its argument must never
        # affect another renderer's view of the same render() call, nor
        # depend on the order *formats* were requested in (coordinator
        # review round 1, finding 4).
        return {
            fmt: report_type.renderers[fmt](_thaw(document), _thaw(resolved_options))
            for fmt in formats
        }
