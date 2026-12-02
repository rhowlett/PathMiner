# v0.1
"""pathminer.report.render — canonical renderers (ARCH-008, AUTO-003).

Every renderer here takes the *same* canonical document
(:func:`pathminer.report.document.result_to_document`'s output) and *options*
(:class:`~pathminer.report.registry.ReportType.resolve_options`'s output); none
of them re-derives a metric, margin, or verdict, so JSON/text/Markdown/PDF
necessarily agree field-for-field (AUTO-003 Done-when).

``render_json`` is the canonical machine output (AUTO-003) and ignores
*options* (a display preference never changes the canonical document).
``render_text`` and ``render_pdf`` are both derived from ``render_markdown``'s
line list, so the three human-readable formats share one content generator
and cannot drift apart from each other. ``render_pdf`` is a minimal,
dependency-free PDF writer (the package declares no mandatory runtime
dependencies -- ADR-003): it lays the same lines ``render_text`` produces onto
Courier-font pages, with no Qt/wx and no third-party PDF library.

Layer contract (ARCH-002): standard library only. No Qt, no wx, no KiCad, no
file I/O (callers decide whether/where to write the returned bytes/str).
"""

from __future__ import annotations

import json
import re
import textwrap
from typing import Any, List, Mapping, Sequence

__all__ = [
    "render_json",
    "render_markdown",
    "render_text",
    "render_pdf",
    "DEFAULT_RENDERERS",
]

_SECTION_DEFAULTS = {
    "assumptions": True,
    "stackup": True,
    "selection": True,
    "summary": True,
    "detail": True,
    "notes": True,
}


def _sections(options: Mapping[str, Any]) -> Mapping[str, bool]:
    sections = dict(_SECTION_DEFAULTS)
    sections.update(options.get("sections") or {})
    return sections


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def render_json(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> str:
    """The canonical JSON rendering (AUTO-003): a deterministic, sorted
    serialization of *document* -- the single machine-readable source every
    other format renders from. *options* is accepted for a uniform renderer
    signature but never changes this output."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _markdown_lines(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> List[str]:
    options = options or {}
    sections = _sections(options)
    title = options.get("title") or (
        f"PathMiner {document.get('analysis_type', 'analysis')} report"
    )
    verdict = document.get("verdict") or {}
    reasons = verdict.get("reasons") or []

    lines: List[str] = []
    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"**Run** `{document.get('run_id', '')}`  ")
    lines.append(f"**Analysis type** `{document.get('analysis_type', '')}`  ")
    lines.append(f"**Verdict** {', '.join(reasons) or '(none)'}  ")
    lines.append(f"**Confidence** {document.get('confidence', '')}")
    lines.append("")

    if sections.get("assumptions", True):
        assumptions = document.get("assumptions") or []
        limitations = document.get("limitations") or []
        warnings = document.get("warnings") or []
        if assumptions or limitations or warnings:
            lines.append("## Assumptions")
            lines.append("")
            for item in assumptions:
                lines.append(f"- {item}")
            for item in limitations:
                lines.append(f"- _Limitation:_ {item}")
            for item in warnings:
                lines.append(f"- **Warning** {item}")
            lines.append("")

    if sections.get("selection", True):
        scenario = document.get("scenario") or {}
        selection = scenario.get("selection") or {}
        nets = selection.get("nets") or {}
        if nets:
            lines.append("## Net selection")
            lines.append("")
            lines.append(f"Reporting on {len(nets)} net(s): "
                         + ", ".join(f"`{name}`" for name in sorted(nets)))
            lines.append("")

    if sections.get("summary", True):
        metrics = document.get("metrics") or {}
        units = document.get("units") or {}
        margins = document.get("margins") or {}
        if metrics or margins:
            lines.append("## Summary")
            lines.append("")
            lines.append("| Metric | Value | Unit |")
            lines.append("|---|---|---|")
            for key in sorted(metrics):
                lines.append(f"| {key} | {_fmt(metrics[key])} | {units.get(key, '')} |")
            for key in sorted(margins):
                lines.append(f"| {key} | {_fmt(margins[key])} | {units.get(key, '')} |")
            lines.append("")
        rep_ohms = document.get("representative_ohms")
        net_ohms = document.get("network_equivalent_ohms")
        if rep_ohms is not None and net_ohms is not None:
            lines.append(f"Representative {_fmt(rep_ohms)} Ohm, "
                         f"network-equivalent {_fmt(net_ohms)} Ohm.")
            lines.append("")
        elif rep_ohms is not None:
            lines.append(f"Representative {_fmt(rep_ohms)} Ohm.")
            lines.append("")
        elif net_ohms is not None:
            lines.append(f"Network-equivalent {_fmt(net_ohms)} Ohm.")
            lines.append("")

    if sections.get("detail", True):
        breakdown = document.get("breakdown") or []
        if breakdown:
            lines.append("## Detail")
            lines.append("")
            columns = sorted({key for row in breakdown for key in row})
            lines.append("| " + " | ".join(columns) + " |")
            lines.append("|" + "|".join("---" for _ in columns) + "|")
            for row in breakdown:
                lines.append(
                    "| " + " | ".join(_fmt(row.get(col, "")) for col in columns) + " |"
                )
            lines.append("")

    solver = document.get("solver")
    if solver:
        lines.append(
            f"Solver: {solver.get('backend')}, {solver.get('node_count')} nodes, "
            f"{solver.get('edge_count')} edges, converged={solver.get('converged')}."
        )
        lines.append("")

    return lines


def render_markdown(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> str:
    """The Markdown rendering: every section ``options['sections']`` enables,
    built only from *document* fields (never a re-derivation)."""
    return "\n".join(_markdown_lines(document, options)) + "\n"


_HEADING_RE = re.compile(r"^#+\s*")


def render_text(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> str:
    """The plain-text rendering: `render_markdown`'s own lines with Markdown
    punctuation stripped, so text and Markdown can never disagree on content,
    only on decoration."""
    out: List[str] = []
    for line in _markdown_lines(document, options):
        stripped = line.strip()
        if stripped and set(stripped.replace(" ", "")) <= {"|", "-"}:
            continue
        line = line.replace("|", " ").replace("**", "").replace("`", "")
        line = _HEADING_RE.sub("", line)
        out.append(line.rstrip())
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# PDF (pure Python, no third-party dependency -- ADR-003)
# ---------------------------------------------------------------------------

_PDF_FONT_SIZE = 9
_PDF_LEADING = 11
_PDF_LEFT = 40
_PDF_TOP = 752
_PDF_BOTTOM = 40
_PDF_WRAP_COLUMNS = 96
_PDF_LINES_PER_PAGE = max(1, (_PDF_TOP - _PDF_BOTTOM) // _PDF_LEADING)


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def _paginate(lines: Sequence[str]) -> List[List[str]]:
    wrapped: List[str] = []
    for line in lines:
        if not line:
            wrapped.append("")
            continue
        wrapped.extend(textwrap.wrap(
            line, width=_PDF_WRAP_COLUMNS,
            break_long_words=True, break_on_hyphens=False,
        ) or [""])
    pages = [
        wrapped[i:i + _PDF_LINES_PER_PAGE]
        for i in range(0, len(wrapped), _PDF_LINES_PER_PAGE)
    ]
    return pages or [[]]


def _pdf_page_stream(lines: Sequence[str]) -> bytes:
    parts = [b"BT", f"/F1 {_PDF_FONT_SIZE} Tf".encode("latin-1"),
             f"{_PDF_LEADING} TL".encode("latin-1"),
             f"{_PDF_LEFT} {_PDF_TOP} Td".encode("latin-1")]
    for i, line in enumerate(lines):
        text = _escape_pdf_text(line).encode("latin-1", "replace")
        if i:
            parts.append(b"T*")
        parts.append(b"(" + text + b") Tj")
    parts.append(b"ET")
    return b"\n".join(parts)


def _pdf_bytes(pages_lines: Sequence[Sequence[str]]) -> bytes:
    """Assemble a minimal, valid single-font PDF from pre-paginated lines.

    No compression, no embedded fonts (Courier is a PDF base-14 font) -- just
    enough object/xref structure for a conforming PDF reader to show the text.
    """
    n = len(pages_lines)
    font_num = 3 + 2 * n
    objects: dict = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        2: (
            "<< /Type /Pages /Kids [" +
            " ".join(f"{3 + i} 0 R" for i in range(n)) +
            f"] /Count {n} >>"
        ).encode("latin-1"),
        font_num: b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
    }
    for i, lines in enumerate(pages_lines):
        page_num = 3 + i
        content_num = 3 + n + i
        objects[page_num] = (
            f"<< /Type /Page /Parent 2 0 R "
            f"/Resources << /Font << /F1 {font_num} 0 R >> >> "
            f"/MediaBox [0 0 612 792] /Contents {content_num} 0 R >>"
        ).encode("latin-1")
        stream_body = _pdf_page_stream(lines)
        objects[content_num] = (
            f"<< /Length {len(stream_body)} >>\nstream\n".encode("latin-1")
            + stream_body + b"\nendstream"
        )

    out = bytearray(b"%PDF-1.4\n")
    max_num = max(objects)
    offsets = {}
    for num in range(1, max_num + 1):
        offsets[num] = len(out)
        body = objects.get(num, b"<< >>")
        out += f"{num} 0 obj\n".encode("latin-1") + body + b"\nendobj\n"
    xref_offset = len(out)
    out += f"xref\n0 {max_num + 1}\n".encode("latin-1")
    out += b"0000000000 65535 f \n"
    for num in range(1, max_num + 1):
        out += f"{offsets[num]:010d} 00000 n \n".encode("latin-1")
    out += (
        f"trailer\n<< /Size {max_num + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF"
    ).encode("latin-1")
    return bytes(out)


def render_pdf(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> bytes:
    """The PDF rendering: `render_text`'s lines laid onto Courier-font pages.

    Pure Python, no third-party dependency and no Qt/wx -- the package
    declares no mandatory runtime dependencies (ADR-003) and the report layer
    must not import a GUI toolkit (ARCH-002).
    """
    text_lines = render_text(document, options).splitlines()
    return _pdf_bytes(_paginate(text_lines))


DEFAULT_RENDERERS = {
    "json": render_json,
    "text": render_text,
    "markdown": render_markdown,
    "pdf": render_pdf,
}
