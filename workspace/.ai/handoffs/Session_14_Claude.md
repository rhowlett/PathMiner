# Session 14 — AI Handoff

- Status: READY_FOR_REVIEW
- AI / model / speed / effort: Claude / claude-sonnet-5 / not-applicable / high
- Branch / worktree: `ai/session-14-claude-report-registry`
- Base commit: `2c3fe07341f8696a093e5ed6df555bbaa74b3c2e` (coordinator-supplied, prerequisites Session 09 + Session 10 integrated)
- Final commit: `6361a42409130ccf11bd4d85f0646c7228b6de0e` (repair round 3 implementation)
- Patch or commit checksum: n/a (commits on the session branch: `196cb85` round 1 impl, `df6b7ce` round 1 handoffs, `7e905e9` repair round 1 impl, `2ba76d3` repair round 1 handoffs, `71f8b2f` repair round 2 impl, `62a7202` repair round 2 handoffs, `6361a42` repair round 3 impl, plus this handoff update)

## Objective

Create a plugin-like report registry and render canonical immutable results to
JSON, text, Markdown, and PDF. Deliverables: report registration contract,
canonical JSON output, immutable run selection, renderer equality tests.

## Preflight (recorded before any code change)

- Active model: Claude Sonnet 5 (`claude-sonnet-5`).
- Branch: `ai/session-14-claude-report-registry`; starting `HEAD` was
  `63e876d` (`chore: integrate Session 13 and assign Session 14`), one commit
  ahead of the ledger's recorded `base_commit` `2c3fe07` — the extra commit is
  the session-tooling auto-commit that recorded this session's assignment
  onto the branch, not a competing writer (consistent with prior sessions).
- Owned write scope: `pathminer/report/`, `tests/test_report_registry.py`,
  `tests/test_renderers.py`, `schema/report_options.schema.json`.
- Prerequisite state: `.ai/coordination/SESSION_STATUS.csv` shows Session 09
  (Shared domain contracts) and Session 10 (Schemas, defaults and migration)
  both `INTEGRATED`.
- Required tests: `python3 -m pytest -q tests/test_report_registry.py
  tests/test_renderers.py`, plus the full suite and the legacy selftest.
- Blocker: none. Working tree was clean at start.

## Repair round 1 (coordinator review)

The coordinator's round-1 review found four defects, each with a concrete
reproduction; all four are fixed here with failing-first regression tests
(19 new: 12 in `tests/test_report_registry.py`, 7 in `tests/test_renderers.py`).

1. **`result_to_document` dropped a required field's explicit `null`.**
   `EffectiveValue.value` is polymorphic and may legitimately be `None`; the
   round-1 code omitted *every* `None`-valued field, which silently deleted
   the schema-required `"value"` key from `effective_inputs[].effective`
   whenever the resolved value genuinely was `None`. Fixed: a field is
   omitted only when that field's own *declared default* is `None`
   (`dataclasses.fields(...).default`), not merely because its current value
   is `None` — a required field holding `None` is a fact about the run, not
   an absence.
2. **`render_text`/`render_pdf` corrupted literal data content.** The round-1
   code built one decorated Markdown string and stripped `|`/`` ` ``/`**` out
   of it to get the plain-text form — which also stripped those characters
   out of any *data* value that happened to contain them (a run ID, a
   warning). Separately, `render_pdf`'s Courier base-14 font cannot draw `Ω`
   (outside Latin-1); the round-1 code silently replaced it with `?`, and the
   round-1 handoff's claim that no current content exercised that path was
   itself wrong — the resistance report's own unit does. Fixed:
   `render_text` now introduces no Markdown syntax at all (nothing to strip,
   so nothing can be corrupted by stripping); `render_markdown` escapes only
   the data it places next to its own syntax (`_md_escape`); `render_pdf`
   gives known engineering symbols an explicit, documented spelling
   (`"Ω" -> "Ohm"`) via `_pdf_textify`, and NFKD-decomposes or `\uXXXX`-escapes
   anything else outside Latin-1 rather than silently dropping it.
3. **Populated provenance/result metadata was silently absent from every
   human-readable format.** `effective_inputs`, `input_hash`/`tool_version`,
   `voltage_margin_pct`/`delivered_pct`, and `solver.runtime_s`/
   `estimate_accuracy` were already in the canonical JSON document but never
   rendered in text/Markdown/PDF. Fixed: `render_text`/`render_markdown` now
   render all of these (gated by the existing `"detail"`/always-shown section
   options, matching the pre-existing Run/Analysis-type/Verdict/Confidence
   precedent); the cross-format equality test now also checks the metric
   value *and* its PDF-transliterated unit, not just run ID and verdict.
4. **Registration/template/renderer mutation boundaries.** `dataclass(frozen=
   True)` only blocks rebinding the *attribute*, not mutating the mutable
   dict/list it still points at, so `del registry.get(id).renderers["json"]`
   bypassed the mandatory-JSON invariant, a saved template's
   `options["sections"]` could be edited after save, and a registered
   `options_schema` could be edited in place to accept a value it was meant
   to reject. Fixed: `ReportType.renderers`/`options_schema` and
   `ReportTemplate.options` are now deep-frozen (`MappingProxyType` /
   `_FrozenList` — a `list` subclass that still satisfies
   `pathminer.storage.schema.validate`'s `isinstance(x, list)` checks, since a
   plain `tuple` would silently break JSON-Schema array keywords like
   `"type": [...]`). `ReportRegistry.render` now gives every renderer its own
   fresh, plain-mutable copy of the document/options (a new `_thaw` helper,
   not `copy.deepcopy` — `MappingProxyType` cannot be deep-copied), so one
   renderer's mutation can never leak into another's output or make the
   result depend on the requested format order.

## Repair round 2 (coordinator review)

The coordinator's round-2 review confirmed round 1's four fixes are accepted
and must be preserved, and found three new defects, all in
`pathminer/report/render.py`; all three are fixed here with failing-first
regression tests (7 new, all in `tests/test_renderers.py`).

1. **Markdown escaping context bug.** Net names were rendered as
   `` `{_md_escape(name)}` `` — backslash-escaping a value and then wrapping it
   in a fixed single-backtick pair. CommonMark readers never process
   backslash escapes *inside* a code span (the content between matching
   backtick runs is taken literally), so a net named `"NET|A"` showed a
   visible literal backslash before the pipe, and a net named `` "NET`A" ``
   broke the span open early at its own embedded backtick.  Separately,
   `_md_escape` did not escape underscore or angle brackets, so a warning like
   `"_literal_ and <tag>signal</tag>"` could be reinterpreted as emphasis or
   raw HTML outside of a code span. Fixed: a new `_md_code_span(value)`
   implements CommonMark's own writer-side-safe algorithm — choose a
   backtick-run delimiter strictly longer than any backtick run already
   present in the content, and pad with a single space on any side that
   touches a leading/trailing backtick — so net names never need backslash
   escaping at all; `_md_escape` now also covers underscore and angle
   brackets. Verified independently: `tests/test_renderers.py` adds
   standalone, non-circular reimplementations of CommonMark's reader-side
   rules (`_commonmark_unescape`, `_commonmark_code_spans`), deliberately not
   reusing `_md_escape`/`_md_code_span`, and uses them to round-trip the
   actual rendered Markdown rather than merely asserting the implementation's
   own escaped string is present.
2. **PDF font encoding mismatch.** `_pdf_textify` passed any character below
   U+0100 straight through on the assumption it would be read as Latin-1, but
   the Courier font object declared no `/Encoding`, so a conforming reader
   applies Courier's built-in StandardEncoding to high-bit bytes instead —
   which disagrees with Latin-1 across the whole 0x80–0xFF range, producing
   wrong glyphs for any accented character. Fixed: the font object now
   declares `/Encoding /WinAnsiEncoding` (PDF's predefined encoding equal to
   cp1252), and `_pdf_textify`'s safe pass-through range was narrowed from
   "anything below U+0100" to exactly the two sub-ranges WinAnsi and Latin-1
   agree on (`0x20-0x7E`, `0xA0-0xFF`); the already-accepted `"Ω" -> "Ohm"`
   transliteration (outside both ranges) is unaffected. Verified
   independently: tests decode the extracted `Tj` strings under the font's
   *actually-declared* encoding, not solely as raw Latin-1, so the test would
   fail if the declared encoding and the pass-through range ever disagreed
   again.
3. **PDF expand-before-wrap ordering bug.** `render_pdf` wrapped
   `render_text`'s original, un-expanded Unicode text, and only ran
   `_pdf_textify` per already-wrapped physical line inside
   `_pdf_page_stream`. A character that expands to several drawn characters
   (an NFKD decomposition, or a `\uXXXX` escape) was measured at its
   pre-expansion width when the wrap width was decided, so content that fit
   the 96-column wrap pre-expansion (e.g. 40× "電", or 50× "Ω") could balloon
   post-expansion and overflow or clip off the page. Fixed: `_pdf_textify` now
   runs exactly once per logical line inside `render_pdf`, before
   `_paginate`/wrapping ever runs, so the wrap-width measurement reflects the
   actual post-expansion glyph count. Verified: new tests assert every
   extracted PDF text-stream line stays within `_PDF_WRAP_COLUMNS`, and that
   the full expanded content (`"電" * 40`, `"Ohm" * 50`) survives intact
   across wrapped/paginated lines.

## Repair round 3 (coordinator review)

The coordinator's round-3 review confirmed round 1's four fixes and round
2's three fixes are all accepted and must be preserved, and found two
remaining defects, both in `pathminer/report/render.py`; both are fixed
here with failing-first regression tests (5 new, all in
`tests/test_renderers.py`).

1. **Code-span padding changed net names.** Round 2's `_md_code_span` padded
   only the side already touching a leading/trailing backtick (e.g. a name
   starting with `` ` `` got a leading space added). CommonMark's own
   code-span stripping rule removes a single space from each end only when
   the content *both* begins and ends with a space — a one-sided pad never
   satisfies that rule, so a name like `` `NET `` (leading backtick) parsed
   back with a visible extra leading space (`` " `NET" ``) instead of the
   original `` "`NET" ``. Fixed: pad both sides *together*, as a pair,
   whenever either side needs it — content adjacent to a backtick, or
   content that already begins and ends with its own genuine space. This
   always triggers the stripping rule symmetrically, removing exactly the
   pair just added and leaving the original content, including any of its
   own real surrounding spaces, intact; content made entirely of spaces (or
   empty) is left unpadded, since the rule never applies to it. Verified
   with the existing independent `_commonmark_code_spans` scanner (round 2)
   against leading-backtick, trailing-backtick, multiple-backtick-run, and
   genuinely-space-padded net names.
2. **Ordinary Markdown escaping missed entities and GFM strikethrough.**
   `_md_escape` did not escape `&` or `~`, so a literal warning like
   `"Literal &lt; and ~~unchanged~~"` was itself parsed by a conformant GFM
   reader as a named character reference (rendering `<`) and a struck-through
   span (removing the `~~` delimiters), rather than surviving as its
   original text. Fixed: `&` and `~` added to `_md_escape`'s
   escaped-character set. Verified with a second, independent, non-circular
   helper (`_gfm_resolve_entities_and_strikethrough`) written specifically
   because round 2's `_commonmark_unescape` only undoes backslash escapes
   and cannot detect either construct — it resolves CommonMark entity/
   numeric references and GFM double-tilde strikethrough, but only ever on
   *raw* (non-backslash-escaped) `&`/`~` characters, exactly mirroring how a
   real parser processes backslash escapes before considering any other
   inline construct.

## What this session builds

`pathminer/report/` was a docstring-only stub before this session (one line:
"Planned modules ... extracted in later sessions"). It now has:

- **`document.py`** — `result_to_document(result)`: the canonical JSON
  document for an `AnalysisResult` (ADR-007, AUTO-003). Built with one generic
  recursive serializer over the contract's own frozen-dataclass/`FrozenMap`/
  tuple/`Enum` shape (Session 09), not a hand-maintained field list, so it
  cannot drift out of sync with the contract as fields are added. Validated
  against `schema/result.schema.json` via the storage layer's own
  `validate_document` before being returned, so a schema/contract drift is
  caught here, not silently rendered.
- **`registry.py`** — `ReportRegistry` / `ReportType` (ARCH-008): register an
  ID, options schema, runner, and renderers; every type must register a
  `"json"` renderer. `ReportType.resolve_options` merges a report type's own
  schema defaults and validates with the storage layer's existing generic
  `validate()` function.
- **`render.py`** — the shared `render_json` / `render_text` /
  `render_markdown` / `render_pdf` (AUTO-003). `render_json` ignores
  *options* (a display preference never changes the canonical output);
  `render_markdown`/`render_text` are each built from the same small set of
  data-extraction helpers (`_facts`, `_summary_rows`, `_breakdown_table`,
  `_effective_inputs_table`, `_solver_line`, ...), so they cannot disagree on
  *content*, only decoration; `render_pdf` lays `render_text`'s own lines onto
  pages. `render_pdf` is a minimal, dependency-free, pure-Python PDF writer
  (no reportlab/fpdf installed, and the package declares no mandatory runtime
  dependencies — ADR-003): it lays the text lines onto Courier-font Letter
  pages with a hand-built, verified xref/trailer, transliterating any
  character outside Latin-1 to an explicit, documented spelling rather than
  dropping it.
- **`selection.py`** — `ImmutableRunStore` (AUTO-005): a run is selected once
  by `run_id` (`put`) and never replaced; `select` always returns the
  identical object.
- **`templates.py`** — `ReportTemplate` / `TemplateStore` (AUTO-005): named,
  pre-validated option sets, reusable across runs, independent of run
  selection. A saved template's `options` is deep-frozen, so it cannot be
  edited after the fact outside `TemplateStore.save`.
- **`resistance.py`** — registers `"resistance"` (ARCH-008 Done-when: "the
  first registered implementation"); its runner rejects any
  `AnalysisResult` whose `analysis_type` isn't
  `pathminer.analysis.resistance.RESISTANCE_ANALYSIS_TYPE`.
- **`schema/report_options.schema.json`** — the shared renderer-options
  shape (`sections` toggles mirroring `ReportSections`), validated with the
  storage layer's existing generic `validate()` function rather than
  registered as a new storage schema kind (that file is outside this
  session's write scope).

## Punch-list disposition

- **ARCH-008 — verified.** "Resistance reporting is the first registered
  implementation" is demonstrated now, independent of any later session:
  `tests/test_report_registry.py::test_resistance_is_registered_first_report_type`
  starts from an empty registry and registers only `"resistance"`; a second
  registered type leaves the first's `ReportType` object unchanged by
  identity.
- **AUTO-005 — verified.** "Changing a report never mutates the source
  analysis run" is demonstrated directly:
  `test_generating_a_report_does_not_change_the_stored_run` renders the same
  run twice (byte-identical output) and asserts `store.select(...)` still
  returns the original object by identity; `put` on an already-selected
  `run_id` raises. Report templates (the session's other named deliverable)
  are implemented and tested independently of run selection.
- **AUTO-003 — implemented, not closed.** The renderer layer's internal
  field-for-field agreement is fully verified
  (`test_all_formats_agree_on_run_id_and_verdict_and_metric`, now also
  checking the metric value *and* its PDF-transliterated unit;
  `test_rendering_twice_is_byte_identical_for_every_format`). Left open
  because the Done-when clause itself names **GUI and CLI** agreement, and
  neither exists yet (CLI is Session 15; GUI reporting is Session 16/20) —
  there is nothing to test that agreement against today. This session makes
  that future agreement structurally inevitable (every format renders from
  the one canonical document via shared data-extraction helpers; nothing
  re-derives a value), but per the session rules a punch item is not closed
  without evidence for its *exact* clause, and recommends leaving it for the
  coordinator to close once a CLI and a GUI report surface both consume
  `pathminer.report`.

## Tests

| Command | Exit | Result |
|---|---|---|
| `python3 -m pytest tests/test_report_registry.py tests/test_renderers.py` | 0 | 76 passed (43 + 33 — round 1's 45 plus 19 repair-round-1 plus 7 repair-round-2 plus 5 repair-round-3 regression tests) |
| `python3 -m pytest` | 0 | 1133 passed, 1 warning (baseline 1057 + 76, 0 regressions; the 1 warning is `tests/test_bundle.py`'s pre-existing, deliberate zipfile duplicate-name `UserWarning`, unrelated to this session) |
| `python3 tools/pcb_trace_resistance.py --selftest` | 0 | 118/118 (v0.13 numerical behavior preserved; this session never imports or edits `tools/pcb_trace_resistance.py`) |

## Key decisions

- One generic recursive serializer (`_jsonable`) walks `AnalysisResult`'s own
  dataclass/`FrozenMap`/tuple/`Enum` shape instead of a hand-listed field
  table, so the document cannot silently drift from the contract.
- A field is **omitted** only when that field's own declared default is
  `None` (every such contract module documents `None` as "not set at this
  level", and the nested `analysis_profile`/`net_selection` schemas mostly
  declare a `"default"` rather than a nullable type, so they reject an
  explicit `null` there). A *required* field with no declared default
  (`EffectiveValue.value`) is never omitted — a `None` there is written as
  JSON `null`, since it is a fact about the run, not an absence (repair
  round 1: the original blanket "omit every `None`" rule silently dropped
  the schema-required `"value"` key whenever the resolved value genuinely
  was `None`).
- Two narrow, contract-documented special cases: `OverrideLevel` (an
  `IntEnum`) serializes by `.name` (the schema wants the string token, not
  the integer rank); `PairRef` serializes to its `"SOURCE>SINK"` string form.
- `NetSelection.net_name` is dropped — it duplicates the enclosing `nets` map
  key, which `schema/pcb_net_selection.schema.json` already reflects by
  giving `nets.<net>` no `net_name` property.
- `render_json` is mandatory on every report type and ignores *options*; the
  canonical machine output must never change for a display preference
  (AUTO-003).
- `report_options.schema.json` is validated with the storage layer's
  existing generic `validate(doc, schema)`, not `validate_document(doc,
  kind)` — the latter needs a new entry in `pathminer/storage/schema.py`'s
  `SCHEMA_FILES` table, outside this session's write scope.
- `ImmutableRunStore` and `TemplateStore` are independent; they compose only
  at the `ReportRegistry.render(result=..., options=template.options)` call
  site.
- `ReportType.renderers`/`options_schema` and `ReportTemplate.options` are
  deep-frozen (`MappingProxyType`/`_FrozenList`), not merely deep-copied —
  `dataclass(frozen=True)` only blocks rebinding the attribute, not mutating
  the dict/list it still points at (repair round 1). `_FrozenList` subclasses
  `list` (not `tuple`) specifically so it still satisfies
  `pathminer.storage.schema.validate`'s `isinstance(x, list)` checks on a
  JSON-Schema array keyword.
- `ReportRegistry.render` gives every renderer its own fresh, plain-mutable
  copy of the document/options via a new `_thaw` helper, not
  `copy.deepcopy` (`MappingProxyType` cannot be deep-copied) — so one
  renderer's mutation can never leak into another's output or make the
  result depend on the requested format order (repair round 1).
- Net names in Markdown use a dedicated `_md_code_span` implementing
  CommonMark's own code-span delimiter algorithm, not `_md_escape` wrapped in
  a fixed backtick pair — CommonMark code spans are never subject to
  backslash-escape processing, so the latter was unsound by construction for
  any net name containing `|` or `` ` `` (repair round 2).
- `render_pdf`'s font declares `/Encoding /WinAnsiEncoding`, and
  `_pdf_textify`'s safe-pass-through range is exactly the WinAnsi/Latin-1
  overlap (`0x20-0x7E`, `0xA0-0xFF`) rather than "anything below U+0100" —
  Courier has no built-in Unicode mapping and, with no `/Encoding` declared,
  a reader falls back to StandardEncoding, which disagrees with Latin-1
  across `0x80-0xFF` (repair round 2).
- `_pdf_textify` runs once per logical line inside `render_pdf`, before
  wrapping/pagination, not per already-wrapped physical line inside
  `_pdf_page_stream` — a character that expands to several drawn characters
  must be measured at its expanded width when the wrap width is decided, or
  content that fits pre-expansion can overflow the page post-expansion
  (repair round 2).
- `_md_code_span` pads both sides of its content together, as a pair,
  whenever either side needs it, instead of round 2's one-sided pad —
  CommonMark's stripping rule only triggers when *both* ends have a space,
  so a one-sided pad never gets undone by a real parser and leaves a
  visible extra space (repair round 3).
- `_md_escape` also escapes `&` and `~` — an unescaped `&` lets a literal
  substring like `&lt;` be parsed as a named character reference, and an
  unescaped `~` lets a literal `~~...~~` run be parsed as GFM strikethrough
  (repair round 3).

## Known issues / deferred

- AUTO-003's full GUI/CLI agreement clause awaits Sessions 15/16/20 actually
  calling into `pathminer.report` (see above).
- `"stackup"` report-section toggle is accepted and validated but currently
  renders nothing — no corresponding field exists yet on the canonical
  `AnalysisResult`. Not a defect; a future board-aware report type can
  populate it via `breakdown`/`maps` without a renderer change. (`"notes"` is
  likewise unpopulated by design — no free-text notes field exists yet.)
- No `pathminer.storage` module writes a run's `AnalysisResult` to disk yet
  (`result.json` is documented in `bundle.py` but nothing integrated writes
  it); `ImmutableRunStore` is intentionally storage-agnostic (in-memory
  only) so a future writer/reader can feed it without any change here.
- **Repair round 1 resolved:** all four coordinator findings (required-field
  `null` preservation, literal-content/PDF-character fidelity, populated
  provenance rendering, registration/template/renderer mutation boundaries)
  — see "Repair round 1" above for detail and failing-first test names.
- **Repair round 2 resolved:** all three coordinator findings (Markdown
  code-span safety, PDF font-encoding mismatch, PDF expand-before-wrap
  ordering), all confined to `pathminer/report/render.py` — see "Repair
  round 2" above for detail and failing-first test names. Round 1's four
  fixes are confirmed preserved.
- **Repair round 3 resolved:** both coordinator findings (code-span paired
  padding, entity/GFM-strikethrough escaping), both confined to
  `pathminer/report/render.py` — see "Repair round 3" above for detail and
  failing-first test names. Round 1's four fixes and round 2's three fixes
  are confirmed preserved.

## Dependent-session impact

- **Session 15 (CLI):** `report`/`bundle` subcommands should call
  `ReportRegistry.render(...)` rather than reimplementing rendering; this is
  also where AUTO-003's "CLI" half becomes testable.
- **Session 16/20 (GUI shell / Reports & Diagnostics):** the Report tab
  should consume the same `ReportRegistry`/`ImmutableRunStore`/
  `TemplateStore`, closing AUTO-003's "GUI" half.
- **Future analysis sessions (thermal/power/signal):** register their own
  report type the way `pathminer/report/resistance.py` does; no change to
  `registry.py`/`render.py` required.
- **A future result-persistence session:** should feed
  `ImmutableRunStore.put` from a loaded `AnalysisResult`; the store needs no
  change.
- No breaking changes to any existing integrated API or schema.

## Recommended next action

Coordinator integration review (repair rounds 1, 2, and 3 all addressed).
ARCH-008 and AUTO-005 fully demonstrated; AUTO-003 implemented and
internally verified but recommended to stay open until a CLI and a GUI
report surface both consume `pathminer.report`. Only the coordinator marks
a session integrated or a punch item closed.
