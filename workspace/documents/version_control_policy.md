# PathMiner `.pathminer/` Version-Control Policy

**Session:** 11 — Project storage, identifiers, provenance and atomic writes
**Closes (slice):** DATA-009
**Source:** Project specification S9.2, implemented by
`pathminer.storage.project.recommended_gitignore_fragment` /
`init_project`.

## Commit by default

A project's `.pathminer/` directory is designed to be committed alongside
the `.kicad_pro`/`.kicad_sch`/`.kicad_pcb` files it sits beside. Commit:

- `project.json` — project metadata (schema version, project ID, the
  `.kicad_pro` reference, default profile reference, model sources).
- `profiles/` — analysis profiles (fabrication/environment/solver/threshold
  defaults).
- `selections/` — net/pair selection models.
- `paths/` — captured source-to-load path definitions.
- `components/` — component-model snapshots and project instance
  overrides.
- `signals/` — signal-channel definitions.
- `schemas/` — any project-specific schema/migration metadata (the schema
  files this build ships are not duplicated here by default; see "Open
  item" below).

These are small, human-reviewable JSON files. Keeping one logical
model/path/profile per file (project specification S9.12) keeps a Git diff
or merge conflict scoped to the one thing that actually changed.

## Ignore by default

Ignore, and never expect to be portable across machines or reproducible
from Git history alone:

- `cache/` — anything regenerable from committed JSON and KiCad inputs
  (project specification S9.12: "A cache database is permitted only when
  fully regenerable"). Never the sole source of truth for anything.
- `logs/` — tool/run logs, useful locally, meaningless to a reviewer.
- `results/` — generated run outputs (`manifest.json`, `result.json`, maps,
  diagnostics). Reproducible from the committed inputs plus the exact tool
  version named in the run manifest; committing every run would make the
  repository grow without bound and most runs are transient.
- `reports/` — generated human-readable reports rendered from `results/`.

`pathminer.storage.project.recommended_gitignore_fragment()` returns this
ignore list verbatim; `init_project()` writes it to
`.pathminer/.gitignore` the first time a project is initialized (DATA-009
Done-when: "initialization can generate a recommended .gitignore
fragment"), and never overwrites a `.gitignore` a user has since
customized.

## The formal-signoff exception

A project that requires a durable, auditable record of exactly which run
produced a signed-off result may explicitly commit selected immutable
`results/<run-id>/` directories and their rendered `reports/` (project
specification S9.2), or publish them through an external artifact/document
system instead of relying on Git. This is an explicit, selective override
of the default ignore rule for named runs the project chooses to keep —
not a reason to stop ignoring `results/`/`reports/` by default, since most
runs during day-to-day investigation are not signoff records.

## Rationale for the split

A `.pathminer/` project is meant to make a board's electrical analysis
**reproducible and reviewable in Git** the same way the board's schematic
and layout already are: the committed categories above are exactly the
reproducible *inputs* (what was assumed, what was selected, what
identifiers were captured) — never the board's own files, and never a
transient *output* of running PathMiner against them. A reviewer diffing a
pull request should see "the ambient temperature assumption changed from
25 C to 45 C," not a few hundred kilobytes of regenerated solver output
that changed only because the run's timestamp did.

## Open item for a later session

The project specification's S9.1 layout names a `schemas/` subdirectory
inside `.pathminer/`. This session creates it (empty) as part of
`init_project`'s subdirectory set but does not populate it with a
project-local copy of the schema files this build ships — that copy is
named by S9.13 as part of an *exported analysis bundle* ("Required
schemas"), which is DATA-010 / Session 12 scope (see ADR-005 §2).
