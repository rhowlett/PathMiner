# v0.2
"""pathminer.models.project — the shared project context (ARCH-005).

`ProjectContext` is the ambient handle every layer resolves work against: which
board is under analysis and where its ``.pathminer/`` project storage lives. It
is the object the application shell, CLI, and headless runner pass down instead
of each re-deriving paths from widget state (ARCH-005 objective; Refactor &
Development Plan step "Project destination using ``ProjectContext``").

This is a serialization-neutral value object. It records *locations* as plain
strings and opens nothing: it does not read the board, create the
``.pathminer/`` directory, or touch the filesystem. Discovery, initialization,
and atomic writes belong to the storage layer (Sessions 10–11); binding a live
`pathminer.models.board.BoardSource` to a context is the application shell's
job (Session 16). Keeping this layer inert is what lets `core`/`kicad`-free
consumers hold a context without dragging in I/O.

Stable identity is the board's design-level identity, not a transient path:
``board_path`` names where the ``.kicad_pcb`` was found for this run, while
``board_name`` is the human-facing label a report carries. Neither is a
persistent record identifier — that is minted by the storage layer.

Layer contract (ARCH-002): standard library only. No Qt, wx, KiCad, file I/O,
or upward pathminer imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

__all__ = [
    "ProjectContextError",
    "ProjectContext",
]


class ProjectContextError(ValueError):
    """A project-context invariant was violated."""


@dataclass(frozen=True)
class ProjectContext:
    """The board + project-storage context shared across a session.

    Fields
    ------
    board_path:
        Path to the ``.kicad_pcb`` (or other board source) under analysis, as a
        string. Required and non-empty: a context with no board to analyse is
        meaningless. Stored verbatim; not resolved, normalised, or opened here.
    project_dir:
        The ``.pathminer/`` project-storage root for this board, or ``None``
        when analysis is running board-only with no persisted project yet
        (standalone CLI on a bare board). The storage layer creates and
        discovers this directory; this contract only carries its location.
    board_name:
        Human-facing board label for reports/UI. Defaults to the empty string;
        a renderer may fall back to the ``board_path`` basename when it is
        blank (that basename derivation is a rendering concern, not stored
        here, to keep this object free of path manipulation).
    tool_version:
        The PathMiner version that established this context, for provenance on
        anything produced under it. Optional.
    """

    board_path: str
    project_dir: Optional[str] = None
    board_name: str = ""
    tool_version: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.board_path, str) or not self.board_path.strip():
            raise ProjectContextError("board_path must be a non-empty string")
        if self.project_dir is not None and (
            not isinstance(self.project_dir, str) or not self.project_dir.strip()
        ):
            raise ProjectContextError(
                "project_dir must be a non-empty string when provided, or None"
            )
        if not isinstance(self.board_name, str):
            raise ProjectContextError("board_name must be a string")
        if self.tool_version is not None and not isinstance(self.tool_version, str):
            raise ProjectContextError("tool_version must be a string or None")

    @property
    def has_project_storage(self) -> bool:
        """True when a ``.pathminer/`` project destination is bound.

        Callers that persist results branch on this rather than inspecting
        ``project_dir`` for ``None`` directly.
        """
        return self.project_dir is not None
