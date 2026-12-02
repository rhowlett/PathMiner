# v0.1
"""pathminer.report.templates — reusable report templates (AUTO-005).

AUTO-005: "Add report templates and immutable run selection." A
`ReportTemplate` is a named, pre-validated options set for one registered
report type -- saved once, then applied to any number of runs without
re-entering or re-validating the same options each time. Validating against
the report type's own ``options_schema`` at save time (via
`~pathminer.report.registry.ReportType.resolve_options`) means a saved
template can never apply invalid options to a run later; it reuses the
registry's validator rather than a second one here.

Templates name option *sets*, not runs -- applying the same template to two
different runs renders two independent reports; saving a template never
touches `~pathminer.report.selection.ImmutableRunStore`; the two concerns
compose at the call site (see `pathminer.report.registry.ReportRegistry.render`),
not inside either class.

Layer contract (ARCH-002): imports the sibling ``pathminer.report.registry``
module and the standard library only. No Qt, no wx, no KiCad, no file I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Mapping, Tuple

from .registry import ReportRegistry, _deep_freeze

__all__ = ["TemplateError", "ReportTemplate", "TemplateStore"]


class TemplateError(ValueError):
    """A report-template invariant was violated."""


@dataclass(frozen=True)
class ReportTemplate:
    """A named, schema-validated options set for one report type.

    ``options`` is already resolved (schema defaults merged in) and validated
    at save time -- see `TemplateStore.save` -- so applying a template never
    re-validates or silently changes behaviour based on a report type's
    current schema defaults drifting after the template was saved.

    ``options`` is deep-frozen on construction (coordinator review round 1,
    finding 4): a saved template is a snapshot, so a caller mutating
    ``template.options["sections"]`` (or the dict it originally passed to
    `TemplateStore.save`) after the fact must never retroactively change what
    was validated and saved.
    """

    name: str
    report_id: str
    options: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise TemplateError("template name must be a non-empty string")
        if not isinstance(self.report_id, str) or not self.report_id.strip():
            raise TemplateError("template report_id must be a non-empty string")
        if not isinstance(self.options, Mapping):
            raise TemplateError(
                f"template options must be a mapping, not {type(self.options).__name__}"
            )
        object.__setattr__(self, "options", _deep_freeze(self.options))


class TemplateStore:
    """Saved `ReportTemplate` instances, keyed by name, validated against a
    `ReportRegistry` at save time."""

    def __init__(self, registry: ReportRegistry) -> None:
        self._registry = registry
        self._templates: Dict[str, ReportTemplate] = {}

    def save(self, name: str, report_id: str,
              options: Mapping[str, Any] = None) -> ReportTemplate:
        """Validate *options* against *report_id*'s options schema and save
        the resolved result as template *name* (overwriting a previous
        template of the same name -- a template is a reusable preference, not
        an immutable run; see `pathminer.report.selection.ImmutableRunStore`
        for the run-identity guarantee AUTO-005 also requires)."""
        report_type = self._registry.get(report_id)
        resolved = report_type.resolve_options(options)
        template = ReportTemplate(name=name, report_id=report_id, options=resolved)
        self._templates[name] = template
        return template

    def get(self, name: str) -> ReportTemplate:
        try:
            return self._templates[name]
        except KeyError as exc:
            raise TemplateError(f"no template named {name!r}") from exc

    def names(self) -> Tuple[str, ...]:
        return tuple(sorted(self._templates))

    def remove(self, name: str) -> None:
        try:
            del self._templates[name]
        except KeyError as exc:
            raise TemplateError(f"no template named {name!r}") from exc
