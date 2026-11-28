# v0.1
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
   every broken or drifted reference by name rather than failing on the
   first.

Layer contract (ARCH-002): imports `pathminer.models` and sibling
`pathminer.storage` modules only. No Qt, wx, KiCad.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from pathminer.models.board import BoardSource, NetDriftError, PadNotFoundError, Terminal
from pathminer.models.project import ProjectContext
from pathminer.storage.json_store import atomic_write_json, atomic_write_text, read_json
from pathminer.storage.schema import CURRENT_SCHEMA_VERSIONS

__all__ = [
    "PathLike",
    "PATHMINER_DIR_NAME",
    "PROJECT_FILE_NAME",
    "GITIGNORE_FILE_NAME",
    "SUBDIRECTORY_NAMES",
    "ProjectStorageError",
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


@dataclass(frozen=True)
class ProjectLayout:
    """Every path `.pathminer/` storage needs for one KiCad project,
    computed once (DATA-001).

    `kicad_project_dir` is the directory containing the `.kicad_pro` file.
    Every application path field project.json/profiles/etc. carry is
    resolved against *this* directory (project specification S9.3:
    "Application path fields are relative to the KiCad project directory,
    regardless of which JSON file contains them"), never against
    `project_file`'s own directory, even though today they are the same
    directory's immediate child.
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
    """The nearest `.kicad_pro` file at *start* (if it is a directory) or
    one of its ancestors, or ``None`` if none exists.

    Exactly one `.kicad_pro` is expected per directory; if more than one is
    present the lexicographically first is returned (a malformed/ambiguous
    KiCad project directory is out of this session's scope to diagnose)."""
    start = Path(start).resolve()
    current = start if start.is_dir() else start.parent
    while True:
        matches = sorted(current.glob("*.kicad_pro"))
        if matches:
            return matches[0]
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
    not a prior `discover_project` call.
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


def load_project_document(layout: ProjectLayout) -> Dict[str, Any]:
    """Read and schema-validate `.pathminer/project.json` (DATA-002/DATA-008:
    "every persisted input ... validates before use")."""
    return read_json(layout.project_file, schema_kind="project")


def save_project_document(
    layout: ProjectLayout,
    document: Mapping[str, Any],
    *,
    expected_hash: Optional[str] = None,
) -> None:
    """Validate and atomically overwrite `.pathminer/project.json`
    (DATA-008). Pass *expected_hash* (from
    `pathminer.storage.json_store.file_hash` taken when *document* was
    last read) to detect an unsaved external change before overwriting
    (S9.12)."""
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
    """Build a `pathminer.models.project.ProjectContext` from a validated
    `project.json` document and the layout it came from.

    `document["kicad_project"]` is resolved relative to
    `layout.kicad_project_dir` (S9.3's path-base rule), not relative to
    `project.json` itself — the two happen to be the same directory today,
    but the rule, not the coincidence, is what this function encodes.
    """
    board_path = layout.kicad_project_dir / document["kicad_project"]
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
    do."""
    try:
        return board.resolve(ref_pad, recorded_net), None
    except PadNotFoundError:
        return None, f"{label} {ref_pad!r}: no such terminal on the current board"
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
    """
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
