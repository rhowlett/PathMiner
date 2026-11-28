# v0.2
"""pathminer.storage.project — the `.pathminer/` project layout, discovery,
initialization, version-control policy, and stable-identifier resolution
against a live board (DATA-001, DATA-004, DATA-009; project specification
S9.1, S9.2, S9.4).

Three responsibilities:

1. **Layout, discovery, initialization (DATA-001).** `ProjectLayout`
   computes every path in the S9.1 `.pathminer/` tree from one root;
   `discover_project` finds an existing one beside the nearest
   `.kicad_pro`; `init_project` creates one (idempotently) without ever
   touching the `.kicad_pro` file or any `.pretty` library.
2. **Version-control policy (DATA-009).** `recommended_gitignore_fragment`
   is the one place S9.2's commit/ignore split is written down as code;
   `init_project` writes it into the new project as `.pathminer/.gitignore`
   so a project adopting Git immediately ignores cache/logs/generated
   results and reports.
3. **Stable-identifier resolution (DATA-004).** `resolve_captured_paths`
   bridges a persisted `captured_path`-schema document to a live
   `pathminer.models.board.BoardSource`, using only the stable `REF.PAD` /
   recorded-net identifiers that document carries — never a net number,
   route coordinate, layer assignment, or track/via UUID — and reports
   every broken or drifted reference (including an ambiguous terminal name)
   by name rather than failing on the first.

Repair round (coordinator review of commit d5433aa):

- `context_from_project` no longer assigns the project's own `.kicad_pro`
  reference to `ProjectContext.board_path`. `kicad_project` (S9.5) names
  the `.kicad_pro` file, not a board; the board PathMiner analyses is
  derived from it by the standard KiCad convention (same stem, same
  directory, `.kicad_pcb` suffix — see `_board_path_for_kicad_project`).
- `project_file.parent` (`.pathminer/`) is **not** the same directory as
  `layout.kicad_project_dir` — they differ by the `.pathminer` segment.
  The earlier claim that they "happen to be the same directory today" was
  wrong; every application path field is resolved against
  `kicad_project_dir` specifically because the two are different.
- `find_kicad_project` honors an explicit `.kicad_pro` file named directly
  (even when its directory holds more than one), and raises a named
  `AmbiguousKicadProjectError` — rather than silently picking the
  lexicographically first filename — when a directory search finds more
  than one and no file was named explicitly.
- `save_project_document`/`load_project_document`/`context_from_project`
  now enforce S9.3's "application path fields are relative to the KiCad
  project directory" rule (`ApplicationPathPolicyError`), independently of
  `$schema`'s own, unrelated URI-resolution rule.
- `load_project_document`/`save_project_document` no longer rely on an
  unenforced "already validated" assumption at the `context_from_project`
  boundary; it validates the document itself. `resolve_captured_paths`
  likewise validates its document (schema + the one currently-supported
  version) before any board access, instead of silently resolving an
  invalid or malformed document to an empty result.
- `_resolve_endpoint` now also catches `AmbiguousPadError`, so an
  ambiguous `REF.PAD` reference is collected into `PathDriftError.errors`
  alongside every other broken reference in the same path, rather than
  escaping uncaught and hiding the rest of that path's diagnostics.

Layer contract (ARCH-002): imports `pathminer.models` and sibling
`pathminer.storage` modules only. No Qt, wx, KiCad.
"""

from __future__ import annotations

import ntpath
import posixpath
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from pathminer.models.board import (
    AmbiguousPadError,
    BoardSource,
    NetDriftError,
    PadNotFoundError,
    Terminal,
)
from pathminer.models.project import ProjectContext
from pathminer.storage.json_store import (
    NO_GUARD,
    atomic_write_json,
    atomic_write_text,
    read_json,
)
from pathminer.storage.schema import CURRENT_SCHEMA_VERSIONS, validate_document

__all__ = [
    "PathLike",
    "PATHMINER_DIR_NAME",
    "PROJECT_FILE_NAME",
    "GITIGNORE_FILE_NAME",
    "SUBDIRECTORY_NAMES",
    "ProjectStorageError",
    "AmbiguousKicadProjectError",
    "ApplicationPathPolicyError",
    "ProjectLayout",
    "layout_for",
    "find_kicad_project",
    "discover_project",
    "init_project",
    "load_project_document",
    "save_project_document",
    "context_from_project",
    "recommended_gitignore_fragment",
    "PathDriftError",
    "PathResolution",
    "resolve_captured_paths",
]

PathLike = Union[str, Path]

PATHMINER_DIR_NAME = ".pathminer"
PROJECT_FILE_NAME = "project.json"
GITIGNORE_FILE_NAME = ".gitignore"

# Project specification S9.1's `.pathminer/` layout (schemas/ holds a
# project-local copy for portable analysis bundles; populating it is
# DATA-010/Session 12 scope, not this session's).
SUBDIRECTORY_NAMES: Tuple[str, ...] = (
    "profiles",
    "selections",
    "paths",
    "components",
    "signals",
    "schemas",
    "results",
    "reports",
    "cache",
    "logs",
)


class ProjectStorageError(Exception):
    """Base class for project-storage failures."""


class AmbiguousKicadProjectError(ProjectStorageError):
    """More than one `.kicad_pro` file sits in the same directory and none
    was named explicitly (DATA-001 repair).

    `find_kicad_project`/`discover_project` raise this rather than silently
    selecting the lexicographically first filename, which would guess
    wrong for a directory holding e.g. both `A.kicad_pro` and `B.kicad_pro`.
    Name the one to use explicitly (pass its path directly) to disambiguate.
    """

    def __init__(self, directory: Path, candidates: Sequence[Path]) -> None:
        self.directory = directory
        self.candidates = tuple(candidates)
        super().__init__(
            f"{directory}: multiple .kicad_pro files found "
            f"({', '.join(p.name for p in self.candidates)}); "
            "name the one to use explicitly instead of searching the directory"
        )


class ApplicationPathPolicyError(ProjectStorageError):
    """An "application path field" (project specification S9.3:
    "Application path fields are relative to the KiCad project directory,
    regardless of which JSON file contains them") was given as an absolute
    path.

    This is independent of `$schema`, which follows ordinary URI resolution
    relative to the containing file (S9.3) and is never checked here.
    """

    def __init__(self, field: str, value: Any) -> None:
        self.field = field
        self.value = value
        super().__init__(
            f"{field!r} must be a path relative to the KiCad project "
            f"directory (project specification S9.3), not an absolute "
            f"path: {value!r}"
        )


@dataclass(frozen=True)
class ProjectLayout:
    """Every path `.pathminer/` storage needs for one KiCad project,
    computed once (DATA-001).

    `kicad_project_dir` is the directory containing the `.kicad_pro` file.
    Every application path field project.json/profiles/etc. carry is
    resolved against *this* directory (project specification S9.3:
    "Application path fields are relative to the KiCad project directory,
    regardless of which JSON file contains them") — never against
    `project_file`'s own directory, which is a *different* directory:
    `project_file` (`.pathminer/project.json`) lives one level deeper, inside
    `root` (`.pathminer/`), itself a child of `kicad_project_dir`. Resolving
    against `kicad_project_dir` is what makes a path like the derived board
    path land beside the `.kicad_pro`/`.kicad_pcb` files, not inside
    `.pathminer/`.
    """

    kicad_project_dir: Path
    root: Path  # the .pathminer/ directory itself

    @property
    def project_file(self) -> Path:
        return self.root / PROJECT_FILE_NAME

    @property
    def gitignore_file(self) -> Path:
        return self.root / GITIGNORE_FILE_NAME

    def subdirectory(self, name: str) -> Path:
        if name not in SUBDIRECTORY_NAMES:
            raise ProjectStorageError(f"unknown .pathminer/ subdirectory {name!r}")
        return self.root / name

    @property
    def profiles_dir(self) -> Path:
        return self.subdirectory("profiles")

    @property
    def selections_dir(self) -> Path:
        return self.subdirectory("selections")

    @property
    def paths_dir(self) -> Path:
        return self.subdirectory("paths")

    @property
    def components_dir(self) -> Path:
        return self.subdirectory("components")

    @property
    def signals_dir(self) -> Path:
        return self.subdirectory("signals")

    @property
    def schemas_dir(self) -> Path:
        return self.subdirectory("schemas")

    @property
    def results_dir(self) -> Path:
        return self.subdirectory("results")

    @property
    def reports_dir(self) -> Path:
        return self.subdirectory("reports")

    @property
    def cache_dir(self) -> Path:
        return self.subdirectory("cache")

    @property
    def logs_dir(self) -> Path:
        return self.subdirectory("logs")


def layout_for(kicad_pro_path: PathLike) -> ProjectLayout:
    """The `ProjectLayout` for the `.kicad_pro` at *kicad_pro_path*. Pure
    path arithmetic; touches no filesystem."""
    kicad_pro_path = Path(kicad_pro_path)
    kicad_project_dir = kicad_pro_path.parent
    return ProjectLayout(
        kicad_project_dir=kicad_project_dir,
        root=kicad_project_dir / PATHMINER_DIR_NAME,
    )


def find_kicad_project(start: PathLike) -> Optional[Path]:
    """The `.kicad_pro` file at *start*, or the nearest one above it.

    When *start* itself names a `.kicad_pro` file (whether or not it
    exists on disk yet — see `init_project`'s "not yet saved" case), that
    *explicit* file is honored and no directory is searched at all. This is
    what lets a caller disambiguate a directory holding more than one
    `.kicad_pro`: ``find_kicad_project(path_to_B)`` returns ``B`` even when
    an unrelated `A.kicad_pro` sits beside it (DATA-001 repair — the
    previous directory-glob-only search silently preferred whichever name
    sorted first, ignoring which file the caller actually meant).

    Otherwise, walks up from *start* (or its directory) through ancestor
    directories looking for `*.kicad_pro`. Returns ``None`` when none is
    found anywhere up to the filesystem root. Raises
    `AmbiguousKicadProjectError` naming every candidate when a directory
    holds more than one and none was named explicitly — a malformed/
    ambiguous KiCad project directory is reported, not silently guessed at.
    """
    start = Path(start).resolve()
    if start.suffix == ".kicad_pro":
        return start
    current = start if start.is_dir() else start.parent
    while True:
        matches = sorted(current.glob("*.kicad_pro"))
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise AmbiguousKicadProjectError(current, matches)
        if current.parent == current:
            return None
        current = current.parent


def discover_project(start: PathLike) -> Optional[ProjectLayout]:
    """Find an already-initialized `.pathminer/` directory beside the
    nearest `.kicad_pro` at *start* or an ancestor (DATA-001 Done-when:
    "PathMiner discovers the folder beside the .kicad_pro file").

    Returns ``None`` when no `.kicad_pro` is found, or one is found but has
    no `.pathminer/` yet — a caller that wants to create one calls
    `init_project` instead, which only ever needs the `.kicad_pro` path,
    not a prior `discover_project` call. Propagates
    `AmbiguousKicadProjectError` from `find_kicad_project` unchanged when
    *start* is a directory holding more than one `.kicad_pro`; pass the
    specific `.kicad_pro` path directly to disambiguate.
    """
    kicad_pro = find_kicad_project(start)
    if kicad_pro is None:
        return None
    layout = layout_for(kicad_pro)
    if not layout.root.is_dir():
        return None
    return layout


def recommended_gitignore_fragment() -> str:
    """The recommended `.pathminer/.gitignore` fragment (DATA-009
    Done-when: "initialization can generate a recommended .gitignore
    fragment").

    Project specification S9.2: commit `project.json`, profiles,
    selections, captured paths, component-model snapshots/overrides,
    signal-channel definitions, and project-specific schema/migration
    metadata by default; ignore cache, logs, and generated results/reports
    by default. See `documents/version_control_policy.md` for the full
    rationale, including the "formal signoff" exception (committing
    selected immutable run records/reports)."""
    return (
        "# Generated by PathMiner init_project() (DATA-009).\n"
        "# Commit everything else under .pathminer/ by default: project.json,\n"
        "# profiles/, selections/, paths/, components/, signals/, schemas/.\n"
        "# See documents/version_control_policy.md.\n"
        "cache/\n"
        "logs/\n"
        "results/\n"
        "reports/\n"
    )


def init_project(
    kicad_pro_path: PathLike,
    *,
    project_id: Optional[str] = None,
    created_by: str = "PathMiner",
    notes: str = "",
) -> ProjectLayout:
    """Create (or complete) the `.pathminer/` layout beside *kicad_pro_path*
    (DATA-001 Done-when: "...can initialize it without modifying KiCad
    libraries"; DATA-009 Done-when: "initialization can generate a
    recommended .gitignore fragment").

    Idempotent: existing subdirectories are left alone, an existing
    `project.json` is never overwritten (call `save_project_document`
    directly to change one), and an existing `.gitignore` is left alone
    too. Never touches *kicad_pro_path* itself, any other file beside it,
    or any `.pretty` library (S9.1: "shall not write sidecars into
    official or shared .pretty libraries").
    """
    kicad_pro_path = Path(kicad_pro_path)
    if kicad_pro_path.suffix != ".kicad_pro":
        raise ProjectStorageError(f"{kicad_pro_path}: not a .kicad_pro file")

    layout = layout_for(kicad_pro_path)
    layout.root.mkdir(parents=True, exist_ok=True)
    for name in SUBDIRECTORY_NAMES:
        layout.subdirectory(name).mkdir(parents=True, exist_ok=True)

    if not layout.gitignore_file.exists():
        atomic_write_text(layout.gitignore_file, recommended_gitignore_fragment())

    if not layout.project_file.exists():
        document: Dict[str, Any] = {
            "schema_version": CURRENT_SCHEMA_VERSIONS["project"],
            "project_id": project_id or kicad_pro_path.stem,
            "kicad_project": kicad_pro_path.name,
            "model_sources": [],
            "created_by": created_by,
            "notes": notes,
        }
        atomic_write_json(layout.project_file, document, schema_kind="project")

    return layout


_APPLICATION_PATH_FIELDS: Tuple[str, ...] = ("kicad_project", "default_profile")
"""project.json fields S9.3 designates "application path fields," resolved
relative to the KiCad project directory. `$schema` is explicitly excluded —
it follows ordinary URI resolution instead (S9.3) — and is never checked by
`_check_application_path_fields`."""


def _is_absolute_path_string(value: str) -> bool:
    """True if *value* is absolute on POSIX or on Windows.

    A project directory is expected to move between machines/OSes (S9.3's
    whole reason for relative application paths), so both conventions are
    checked regardless of the platform actually running: a path such as
    `/other/machine/Private.kicad_pro` or `C:\\Users\\x\\Private.kicad_pro`
    is rejected either way.
    """
    return posixpath.isabs(value) or ntpath.isabs(value)


def _check_application_path_fields(document: Mapping[str, Any]) -> None:
    """Enforce S9.3's "application path fields are relative to the KiCad
    project directory" rule for every field project.json carries (group 1
    repair). Raises `ApplicationPathPolicyError` naming the first offending
    field."""
    for field in _APPLICATION_PATH_FIELDS:
        if field not in document:
            continue
        value = document[field]
        if not isinstance(value, str) or _is_absolute_path_string(value):
            raise ApplicationPathPolicyError(field, value)


def _board_path_for_kicad_project(kicad_project_dir: Path, kicad_project: str) -> Path:
    """The board (`.kicad_pcb`) file PathMiner analyses for one KiCad
    project, derived from its `.kicad_pro` reference (`project.json`'s
    `kicad_project` field) by the standard KiCad project convention: the
    board file shares the `.kicad_pro` file's stem and directory (project
    specification S9.1's own layout example: `MyProject.kicad_pro` beside
    `MyProject.kicad_pcb`).

    `project.json` carries no separate board-path field of its own (S9.5
    lists none) — `kicad_project` names the *project* file, and this is the
    one place that reference is turned into the board path `ProjectContext`
    needs (group 1 repair: `context_from_project` previously assigned
    `kicad_project` to `ProjectContext.board_path` directly, so a context
    built from ``"kicad_project": "B.kicad_pro"`` named `B.kicad_pro` — the
    project file itself — as the board, which `FileBoardSource` cannot
    parse as a board).
    """
    kicad_pro_path = kicad_project_dir / kicad_project
    return kicad_pro_path.with_suffix(".kicad_pcb")


def load_project_document(layout: ProjectLayout) -> Dict[str, Any]:
    """Read, schema-validate, and path-policy-validate
    `.pathminer/project.json` (DATA-002/DATA-008: "every persisted input
    ... validates before use"). Raises `ApplicationPathPolicyError` if the
    file on disk (e.g. hand-edited) now carries an absolute application
    path field."""
    document = read_json(layout.project_file, schema_kind="project")
    _check_application_path_fields(document)
    return document


def save_project_document(
    layout: ProjectLayout,
    document: Mapping[str, Any],
    *,
    expected_hash: Any = NO_GUARD,
) -> None:
    """Validate and atomically overwrite `.pathminer/project.json`
    (DATA-008). Pass *expected_hash* (from
    `pathminer.storage.json_store.file_hash` taken when *document* was
    last read) to detect an unsaved external change before overwriting
    (S9.12); pass `None` explicitly to assert "this file must not already
    exist."

    Raises `ApplicationPathPolicyError` — before any write is attempted —
    for an absolute `kicad_project`/`default_profile` (S9.3 repair).
    """
    _check_application_path_fields(document)
    atomic_write_json(
        layout.project_file,
        document,
        schema_kind="project",
        expected_hash=expected_hash,
    )


def context_from_project(
    layout: ProjectLayout,
    document: Mapping[str, Any],
    *,
    tool_version: Optional[str] = None,
) -> ProjectContext:
    """Build a `pathminer.models.project.ProjectContext` from a `project.json`
    document and the layout it came from.

    Validates *document* itself (schema + application-path policy) rather
    than assuming a caller already did (group 3 repair) — this is a public
    boundary a caller may reach with a hand-assembled document, not only one
    that passed through `load_project_document`.

    `ProjectContext.board_path` names the board file (`_board_path_for_kicad_
    project`), derived from `document["kicad_project"]` — never
    `kicad_project` itself, which names the `.kicad_pro` project file, not a
    board (group 1 repair). Both it and `default_profile` are resolved
    relative to `layout.kicad_project_dir` (S9.3's path-base rule), not
    relative to `project.json` itself: `project_file.parent` is
    `layout.root` (`.pathminer/`), a *different*, one-level-deeper directory
    from `kicad_project_dir` (see `ProjectLayout`'s docstring) — the two are
    never the same directory, let alone "happen to be" so.
    """
    validate_document(document, "project")
    _check_application_path_fields(document)
    board_path = _board_path_for_kicad_project(
        layout.kicad_project_dir, document["kicad_project"]
    )
    return ProjectContext(
        board_path=str(board_path),
        project_dir=str(layout.root),
        board_name=document.get("project_id", ""),
        tool_version=tool_version,
    )


# ---------------------------------------------------------------------------
# Stable-identifier resolution against a live board (DATA-004)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PathResolution:
    """One captured path's resolved terminals (DATA-004 Done-when: "a
    rerouted board resolves the same paths ...")."""

    path_id: str
    source: Terminal
    sink: Terminal
    hops: Tuple[Terminal, ...]


class PathDriftError(ProjectStorageError):
    """One or more `REF.PAD` references in a captured-path document failed
    to resolve, or drifted, against the current board (DATA-004 Done-when:
    "...or produces a named drift error").

    Every hop in the path is checked before this is raised, so `errors`
    names every broken/drifted reference in that one path at once — never
    only the first found.
    """

    def __init__(self, path_id: str, errors: Sequence[str]) -> None:
        self.path_id = path_id
        self.errors = tuple(errors)
        super().__init__(
            f"path {path_id!r}: {len(self.errors)} reference(s) failed to "
            "resolve against the current board:\n  " + "\n  ".join(self.errors)
        )


def _resolve_endpoint(
    board: BoardSource, label: str, ref_pad: str, recorded_net: Optional[str]
) -> Tuple[Optional[Terminal], Optional[str]]:
    """Resolve one `REF.PAD` reference, returning ``(terminal, None)`` on
    success or ``(None, message)`` naming the failure — never raising, so
    the caller can collect every failure in a path before deciding what to
    do.

    Catches exactly the three named `BoardSource` failure modes
    (`PadNotFoundError`, `AmbiguousPadError`, `NetDriftError`) and nothing
    broader — an unexpected programming error from *board* still propagates
    uncaught (group 5 repair note: "do not broadly swallow unexpected
    errors").

    `AmbiguousPadError` (group 5 repair) was previously uncaught here: a
    `FileBoardSource.resolve()` call on a `REF.PAD` name that collides
    across nets (two physical pads sharing one name on different nets —
    `pathminer.kicad.source`'s own ambiguous-identity guard) raised past
    `resolve_captured_paths` entirely, so the rest of that path's
    references — including a genuinely missing sink — were never resolved
    or reported at all. It is collected here exactly like the other two,
    keeping its own distinct wording so a caller can tell "ambiguous
    identity" apart from "missing" or "drifted."
    """
    try:
        return board.resolve(ref_pad, recorded_net), None
    except PadNotFoundError:
        return None, f"{label} {ref_pad!r}: no such terminal on the current board"
    except AmbiguousPadError as exc:
        return None, (
            f"{label} {ref_pad!r}: ambiguous terminal identity -- {exc}"
        )
    except NetDriftError as exc:
        drift = exc.drift
        return None, (
            f"{label} {ref_pad!r}: recorded net {drift.expected_net!r} does "
            f"not match current net {drift.current_net!r}"
        )


def resolve_captured_paths(
    document: Mapping[str, Any], board: BoardSource
) -> List[PathResolution]:
    """Resolve every path in a `captured_path`-schema document (project
    specification S9.7) against *board*, using only the stable identifiers
    the document carries: `REF.PAD` (``"at"``) and the recorded net name
    (``"recorded_net"``) — never a net number, route coordinate, layer
    assignment, or track/via UUID (S9.4).

    Raises `PathDriftError` per path naming every reference that failed to
    resolve or drifted; a path with none raised contributes one
    `PathResolution`. This is DATA-004's Done-when demonstrated at the
    storage layer: the resolution/drift mechanics themselves
    (`BoardSource.resolve`/`check_drift`, `NetDriftError`) are
    `pathminer.models.board`/`pathminer.kicad.source`'s (Session 06,
    ARCH-003); this function is the bridge from a *persisted* document to
    them.

    Validates *document* against the `captured_path` schema (shape and the
    one currently-supported `schema_version`) before touching *board* at
    all (group 3 repair: an empty or unsupported-version document
    previously resolved silently to an empty list instead of raising).
    """
    validate_document(document, "captured_path")
    resolutions: List[PathResolution] = []
    for path in document.get("paths", []):
        path_id = path["id"]
        errors: List[str] = []

        source_terminal, err = _resolve_endpoint(
            board, "source", path["source"]["at"], path["source"].get("recorded_net")
        )
        if err:
            errors.append(err)

        sink_terminal, err = _resolve_endpoint(
            board, "sink", path["sink"]["at"], path["sink"].get("recorded_net")
        )
        if err:
            errors.append(err)

        hop_terminals: List[Terminal] = []
        for hop in path.get("hops", []):
            terminal, err = _resolve_endpoint(board, "hop", hop["at"], None)
            if err:
                errors.append(err)
            else:
                hop_terminals.append(terminal)

        if errors:
            raise PathDriftError(path_id, errors)

        resolutions.append(
            PathResolution(
                path_id=path_id,
                source=source_terminal,
                sink=sink_terminal,
                hops=tuple(hop_terminals),
            )
        )
    return resolutions
