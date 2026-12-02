# v0.2
"""pathminer.report.render — canonical renderers (ARCH-008, AUTO-003).

Every renderer here takes the *same* canonical document
(:func:`pathminer.report.document.result_to_document`'s output) and *options*
(:class:`~pathminer.report.registry.ReportType.resolve_options`'s output); none
of them re-derives a metric, margin, or verdict, so JSON/text/Markdown/PDF
necessarily agree field-for-field (AUTO-003 Done-when).

``render_json`` is the canonical machine output (AUTO-003) and ignores
*options* (a display preference never changes the canonical document).
``render_markdown`` and ``render_text`` are built from the same small set of
data-extraction helpers below (``_facts``, ``_assumptions_bullets``,
``_summary_rows``, ``_breakdown_table``, ``_effective_inputs_table``,
``_solver_line``, ...); each helper reads *document* fields only -- never a
re-derivation -- so the two formats cannot disagree on *what* is reported,
only on how it is decorated. Coordinator review round 1 found that an earlier
version of this module decorated first and stripped markup from the *same*
rendered text to get the plain-text form, which silently corrupted any data
value that happened to contain ``|``, `` ` ``, or ``**`` (a run ID, a warning
string, a table cell). Decoration is now applied only in ``render_markdown``,
only to *this module's own* literal syntax, via `_md_escape` (ordinary prose/
table text) or `_md_code_span` (a CommonMark code span, where backslash
escapes do not apply -- round 2 found `_md_escape` wrapped in a plain
single-backtick span still broke on a net name containing a backtick, and
still rendered an escaped pipe's backslash literally) -- so a data value is
never mistaken for the markup surrounding it, and `render_text` never touches
Markdown syntax at all. Round 3 found two further gaps, both confirmed by
independent GFM parsing rather than by re-checking this module's own escaped
output: `_md_code_span` padded only the side already touching a leading or
trailing backtick, which satisfies no CommonMark stripping rule (that rule
requires space on *both* ends) and so left a visible extra space in the
parsed content; and `_md_escape` did not escape ``&`` or ``~``, so a literal
substring like ``"&lt;"`` was itself parsed as a named character reference
(rendering as ``<``) and a literal ``"~~...~~"`` was parsed as GFM
strikethrough. Both are fixed below.

``render_pdf`` lays `render_text`'s own lines onto Courier-font pages (a
minimal, dependency-free PDF writer -- the package declares no mandatory
runtime dependencies, ADR-003). The font declares ``/Encoding
/WinAnsiEncoding`` (round 2: an undeclared encoding fell back to Courier's
built-in StandardEncoding, silently misrendering accented Latin-1 characters
as unrelated glyphs), and `_pdf_textify` gives known engineering symbols
outside the WinAnsi-safe range an explicit, documented spelling
(``"Ω"`` -> ``"Ohm"``) instead of silently collapsing them to ``"?"`` --
applied once, to the whole line, *before* wrapping/pagination (round 2: an
expanding substitution applied after wrapping could overrun the page width).

Layer contract (ARCH-002): standard library only. No Qt, no wx, no KiCad, no
file I/O (callers decide whether/where to write the returned bytes/str).
"""

from __future__ import annotations

import json
import textwrap
import unicodedata
from typing import Any, List, Mapping, Optional, Sequence, Tuple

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


def _title(document: Mapping[str, Any], options: Mapping[str, Any]) -> str:
    return options.get("title") or (
        f"PathMiner {document.get('analysis_type', 'analysis')} report"
    )


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _fmt_any(value: Any) -> str:
    """Render *value* preserving a meaningful ``None``/``False``/``0`` rather
    than treating any of them as "nothing to show" (coordinator review round
    1, finding 3)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return _fmt(value)
    return str(value)


# ---------------------------------------------------------------------------
# Data extraction -- shared by render_markdown and render_text. Neither format
# re-derives these from the document independently, so they cannot disagree
# on *content*, only on decoration.
# ---------------------------------------------------------------------------


def _facts(document: Mapping[str, Any]) -> List[Tuple[str, str]]:
    """Identity/provenance facts shown regardless of section options (this
    mirrors the pre-existing, always-shown Run/Analysis type/Verdict/
    Confidence block): the run's identity, verdict, and -- when the analysis
    layer recorded them -- its input/tool/schema hashes and versions
    (coordinator review round 1, finding 3: these were populated in the
    canonical document but silently absent from every human-readable
    format)."""
    verdict = document.get("verdict") or {}
    reasons = verdict.get("reasons") or []
    facts = [
        ("Run", str(document.get("run_id", ""))),
        ("Analysis type", str(document.get("analysis_type", ""))),
        ("Verdict", ", ".join(reasons) or "(none)"),
        ("Confidence", str(document.get("confidence", ""))),
    ]
    for label, key in (
        ("Input hash", "input_hash"),
        ("Tool version", "tool_version"),
        ("Tool hash", "tool_hash"),
        ("Schema version", "schema_version"),
        ("Schema hash", "schema_hash"),
    ):
        value = document.get(key)
        if value is not None:
            facts.append((label, str(value)))
    return facts


def _assumptions_bullets(document: Mapping[str, Any]) -> List[Tuple[str, str]]:
    bullets: List[Tuple[str, str]] = []
    for item in document.get("assumptions") or []:
        bullets.append(("", str(item)))
    for item in document.get("limitations") or []:
        bullets.append(("Limitation: ", str(item)))
    for item in document.get("warnings") or []:
        bullets.append(("Warning: ", str(item)))
    return bullets


def _net_names(document: Mapping[str, Any]) -> List[str]:
    scenario = document.get("scenario") or {}
    selection = scenario.get("selection") or {}
    nets = selection.get("nets") or {}
    return sorted(nets)


def _summary_rows(document: Mapping[str, Any]) -> List[Tuple[str, str, str]]:
    metrics = document.get("metrics") or {}
    units = document.get("units") or {}
    margins = document.get("margins") or {}
    rows: List[Tuple[str, str, str]] = []
    for key in sorted(metrics):
        rows.append((key, _fmt(metrics[key]), units.get(key, "")))
    for key in sorted(margins):
        rows.append((key, _fmt(margins[key]), units.get(key, "")))
    return rows


def _ohms_lines(document: Mapping[str, Any]) -> List[str]:
    rep_ohms = document.get("representative_ohms")
    net_ohms = document.get("network_equivalent_ohms")
    if rep_ohms is not None and net_ohms is not None:
        return [f"Representative {_fmt(rep_ohms)} Ohm, "
                f"network-equivalent {_fmt(net_ohms)} Ohm."]
    if rep_ohms is not None:
        return [f"Representative {_fmt(rep_ohms)} Ohm."]
    if net_ohms is not None:
        return [f"Network-equivalent {_fmt(net_ohms)} Ohm."]
    return []


def _summary_percentages(document: Mapping[str, Any]) -> List[str]:
    """Voltage margin / delivered percentage (coordinator review round 1,
    finding 3). ``is not None`` -- never truthiness -- so a meaningful ``0``
    is still reported."""
    lines = []
    voltage_margin_pct = document.get("voltage_margin_pct")
    if voltage_margin_pct is not None:
        lines.append(f"Voltage margin: {_fmt(voltage_margin_pct)}%")
    delivered_pct = document.get("delivered_pct")
    if delivered_pct is not None:
        lines.append(f"Delivered: {_fmt(delivered_pct)}%")
    return lines


def _breakdown_table(document: Mapping[str, Any]) -> Optional[Tuple[List[str], List[List[str]]]]:
    breakdown = document.get("breakdown") or []
    if not breakdown:
        return None
    columns = sorted({key for row in breakdown for key in row})
    rows = [
        [_fmt_any(row[col]) if col in row else "" for col in columns]
        for row in breakdown
    ]
    return columns, rows


def _effective_inputs_table(document: Mapping[str, Any]) -> Optional[Tuple[List[str], List[List[str]]]]:
    """Which override level supplied each effective input (coordinator review
    round 1, finding 3: populated in the canonical document, silently absent
    from every human-readable format)."""
    entries = document.get("effective_inputs") or []
    if not entries:
        return None
    columns = ["name", "net", "pair", "value", "source"]
    rows = []
    for entry in entries:
        effective = entry.get("effective") or {}
        pair = entry.get("pair")
        rows.append([
            str(entry.get("name", "")),
            str(entry.get("net", "")),
            "" if pair is None else str(pair),
            _fmt_any(effective.get("value")),
            str(effective.get("source", "")),
        ])
    return columns, rows


def _solver_line(document: Mapping[str, Any]) -> Optional[str]:
    """Solver backend/size/convergence/runtime/accuracy (coordinator review
    round 1, finding 3: ``runtime_s`` and ``estimate_accuracy`` were recorded
    but never rendered). Only fields the analysis layer actually set are
    shown -- an absent field is omitted, not printed as ``None``."""
    solver = document.get("solver")
    if not solver:
        return None
    parts = []
    for label, key in (
        ("backend", "backend"),
        ("nodes", "node_count"),
        ("edges", "edge_count"),
        ("converged", "converged"),
        ("runtime_s", "runtime_s"),
        ("estimate_accuracy", "estimate_accuracy"),
    ):
        value = solver.get(key)
        if value is not None:
            parts.append(f"{label}={_fmt_any(value)}")
    if not parts:
        return None
    return "Solver: " + ", ".join(parts) + "."


def render_json(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> str:
    """The canonical JSON rendering (AUTO-003): a deterministic, sorted
    serialization of *document* -- the single machine-readable source every
    other format renders from. *options* is accepted for a uniform renderer
    signature but never changes this output."""
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------------------
# Markdown -- the only format that adds decoration, and only to its own
# literal syntax (headings, labels, table/list punctuation). `_md_escape`
# protects that syntax from data that happens to contain it.
# ---------------------------------------------------------------------------


def _md_escape(value: Any) -> str:
    """Backslash-escape *value* for use as ordinary Markdown prose/table text
    (never inside a code span -- see `_md_code_span` for that), and flatten a
    literal newline (illegal inside a table cell) to a space.

    Escapes every CommonMark-escapable character this renderer's own syntax
    or a conformant GFM parser's *other* constructs could mistake data for:
    backslash, `` ` ``/``*`` (this renderer's own code-span/emphasis/bold
    delimiters), ``|`` (table-cell separator), ``_`` (emphasis), ``<``/``>``/
    ``[``/``]`` (raw HTML and link syntax), ``&`` (HTML/XML entity and
    numeric character references -- unescaped, a literal substring like
    ``"&lt;"`` is itself parsed as a named reference and rendered as ``<``),
    and ``~`` (GFM strikethrough: an unescaped ``"~~...~~"`` run is parsed as
    struck-through text). Coordinator review round 2, finding 1, widened this
    from round 1's `` ` ``/``*``/``|`` to also cover `_`/`<`/`>`/`[`/`]`;
    round 3, finding 2, widened it again to cover `&`/`~` after independent
    GFM parsing showed ``"Literal &lt; and ~~unchanged~~"`` still rendered as
    a literal ``<`` and struck-through text rather than its original
    characters. All ASCII punctuation this renderer's escaped-character set
    might ever need is escaped the same way: a backslash immediately before
    the literal character, which CommonMark recognises wherever ordinary
    text (not a code span) is being parsed."""
    text = str(value)
    text = text.replace("\\", "\\\\")
    for ch in ("`", "*", "_", "<", ">", "[", "]", "|", "&", "~"):
        text = text.replace(ch, "\\" + ch)
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def _md_code_span(value: Any) -> str:
    """Wrap *value* in a CommonMark code span that is safe for *any* content,
    including backticks, pipes, and leading/trailing spaces or backticks.

    Backslash escapes do not apply inside a code span (coordinator review
    round 2, finding 1): round 1's ``` `{_md_escape(name)}` ``` produced
    ``` `NET\\|A` ``` (a literal backslash shown to the reader, since the
    escape is never processed there) and, worse, ``` `NET\\` ``A` ``` for a
    name containing a backtick -- the inserted backslash does not stop the
    first backtick in the data from closing the span early. Per CommonMark's
    own code-span algorithm, this chooses a backtick delimiter run one longer
    than the longest run already inside *value* (so the content's backticks
    can never be confused with the delimiter).

    Padding (coordinator review round 3, finding 1): CommonMark strips a
    single leading and trailing space from a code span's content only when
    the content *both begins and ends* with a space and is not made entirely
    of spaces -- round 2's code padded only the side touching a leading or
    trailing backtick, so ``` `NET ``` (leading backtick only) became
    ``` ` `NET` ```, whose content " `NET" has a leading but no trailing
    space, so a conformant parser never strips it and shows the extra space.
    This pads *both* sides with one space together, as a pair, whenever
    either side needs it (content starts or ends with a backtick, or
    already starts and ends with a space of its own) -- so the stripping
    rule is always triggered symmetrically and removes exactly the pair just
    added, leaving the original content, including any of its own genuine
    surrounding spaces, intact. Content made entirely of spaces (or empty)
    is never padded, since the stripping rule explicitly never applies to
    it, so it is already safe to carry verbatim."""
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    longest_run = 0
    current_run = 0
    for ch in text:
        if ch == "`":
            current_run += 1
            longest_run = max(longest_run, current_run)
        else:
            current_run = 0
    delimiter = "`" * (longest_run + 1)
    all_spaces = text == "" or text.strip(" ") == ""
    needs_padding = not all_spaces and (
        text.startswith("`") or text.endswith("`")
        or (text.startswith(" ") and text.endswith(" "))
    )
    if needs_padding:
        text = " " + text + " "
    return f"{delimiter}{text}{delimiter}"


def _md_table(columns: Sequence[str], rows: Sequence[Sequence[str]]) -> List[str]:
    lines = ["| " + " | ".join(_md_escape(c) for c in columns) + " |",
             "|" + "|".join("---" for _ in columns) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_md_escape(v) for v in row) + " |")
    return lines


def render_markdown(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> str:
    """The Markdown rendering: every section ``options['sections']`` enables,
    built only from *document* fields (never a re-derivation)."""
    options = options or {}
    sections = _sections(options)
    lines: List[str] = [f"# {_md_escape(_title(document, options))}", ""]

    for label, value in _facts(document):
        lines.append(f"**{label}** {_md_escape(value)}  ")
    lines.append("")

    if sections.get("assumptions", True):
        bullets = _assumptions_bullets(document)
        if bullets:
            lines.append("## Assumptions")
            lines.append("")
            for prefix, text in bullets:
                md_prefix = f"_{prefix.strip()}_ " if prefix else ""
                lines.append(f"- {md_prefix}{_md_escape(text)}")
            lines.append("")

    if sections.get("selection", True):
        nets = _net_names(document)
        if nets:
            lines.append("## Net selection")
            lines.append("")
            lines.append(f"Reporting on {len(nets)} net(s): "
                         + ", ".join(_md_code_span(name) for name in nets))
            lines.append("")

    if sections.get("summary", True):
        rows = _summary_rows(document)
        if rows:
            lines.append("## Summary")
            lines.append("")
            lines.extend(_md_table(["Metric", "Value", "Unit"], rows))
            lines.append("")
        for line in _ohms_lines(document):
            lines.append(line)
            lines.append("")
        pct = _summary_percentages(document)
        if pct:
            lines.extend(_md_escape(line) for line in pct)
            lines.append("")

    if sections.get("detail", True):
        breakdown = _breakdown_table(document)
        if breakdown:
            lines.append("## Detail")
            lines.append("")
            lines.extend(_md_table(*breakdown))
            lines.append("")
        effective = _effective_inputs_table(document)
        if effective:
            lines.append("### Effective inputs")
            lines.append("")
            lines.extend(_md_table(*effective))
            lines.append("")
        solver_line = _solver_line(document)
        if solver_line:
            lines.append(_md_escape(solver_line))
            lines.append("")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Plain text -- no Markdown syntax is ever introduced, so no data value is
# ever at risk of being mistaken for it; nothing here is stripped or escaped.
# ---------------------------------------------------------------------------


def _text_table(columns: Sequence[str], rows: Sequence[Sequence[str]]) -> List[str]:
    lines = [" | ".join(columns)]
    for row in rows:
        lines.append(" | ".join(row))
    return lines


def render_text(document: Mapping[str, Any], options: Mapping[str, Any] = None) -> str:
    """The plain-text rendering. Built from the same data-extraction helpers
    as `render_markdown`, but never derived *from* `render_markdown`'s output
    -- no Markdown syntax is introduced here, so there is nothing to strip
    and no data value (a run ID, a warning, a table cell) can be corrupted by
    stripping it (coordinator review round 1, finding 2)."""
    options = options or {}
    sections = _sections(options)
    lines: List[str] = [_title(document, options), ""]

    for label, value in _facts(document):
        lines.append(f"{label}: {value}")
    lines.append("")

    if sections.get("assumptions", True):
        bullets = _assumptions_bullets(document)
        if bullets:
            lines.append("Assumptions")
            lines.append("")
            for prefix, text in bullets:
                lines.append(f"- {prefix}{text}")
            lines.append("")

    if sections.get("selection", True):
        nets = _net_names(document)
        if nets:
            lines.append("Net selection")
            lines.append("")
            lines.append(f"Reporting on {len(nets)} net(s): " + ", ".join(nets))
            lines.append("")

    if sections.get("summary", True):
        rows = _summary_rows(document)
        if rows:
            lines.append("Summary")
            lines.append("")
            lines.extend(_text_table(["Metric", "Value", "Unit"], rows))
            lines.append("")
        for line in _ohms_lines(document):
            lines.append(line)
            lines.append("")
        pct = _summary_percentages(document)
        if pct:
            lines.extend(pct)
            lines.append("")

    if sections.get("detail", True):
        breakdown = _breakdown_table(document)
        if breakdown:
            lines.append("Detail")
            lines.append("")
            lines.extend(_text_table(*breakdown))
            lines.append("")
        effective = _effective_inputs_table(document)
        if effective:
            lines.append("Effective inputs")
            lines.append("")
            lines.extend(_text_table(*effective))
            lines.append("")
        solver_line = _solver_line(document)
        if solver_line:
            lines.append(solver_line)
            lines.append("")

    return "\n".join(lines) + "\n"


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

# The Courier base-14 font has no embedded Unicode support (ADR-003: no
# third-party PDF/font library), so a character outside Latin-1 needs an
# explicit, faithful spelling rather than being silently dropped to "?"
# (coordinator review round 1, finding 2).
_PDF_CHAR_MAP = {
    "Ω": "Ohm",   # Ω GREEK CAPITAL LETTER OMEGA
    "ω": "ohm",   # ω GREEK SMALL LETTER OMEGA
    "µ": "u",     # µ MICRO SIGN
    "μ": "u",     # μ GREEK SMALL LETTER MU
    "°": "deg",   # ° DEGREE SIGN
    "±": "+/-",   # ± PLUS-MINUS SIGN
}

# The byte ranges `_pdf_textify` ever passes through unchanged: printable
# ASCII, plus the Latin-1-supplement range (0xA0-0xFF) where WinAnsiEncoding
# (the encoding `_pdf_bytes` now declares on the font, below) agrees exactly
# with Latin-1/ISO-8859-1. A character in neither range -- including 0x7F-0x9F,
# where WinAnsi and Latin-1 *disagree* -- is never passed through raw; it goes
# through the NFKD/\\uXXXX fallback below instead (coordinator review round 2,
# finding 2: the font object previously declared no ``/Encoding`` at all, so a
# conforming reader fell back to Courier's built-in StandardEncoding, which
# does not place Latin-1 glyphs at these byte values -- "café" misrendered as
# "cafØ" even though `_pdf_textify` itself passed the accented characters
# through unchanged).
_PDF_SAFE_RANGES = ((0x20, 0x7E), (0xA0, 0xFF))


def _pdf_textify(text: str) -> str:
    """A deterministic WinAnsiEncoding-safe representation of *text* for the
    Courier base-14 font. Known engineering symbols get their documented
    spelling (`_PDF_CHAR_MAP`); anything else outside `_PDF_SAFE_RANGES` is
    NFKD-decomposed to ASCII and, failing that, shown as an explicit
    ``\\uXXXX`` escape -- visible and greppable, never a silent ``'?'`` or a
    character the declared encoding would silently re-map to an unrelated
    glyph.

    Must run exactly once, on the *whole* line, before wrapping/pagination
    (coordinator review round 2, finding 3): a character this function
    expands (``"Ω"`` -> ``"Ohm"``, an unmappable character -> ``"\\u96fb"``)
    is 1 source character but up to 6 drawn glyphs, so wrapping the original,
    un-expanded text can let an expanded line overrun the page width."""
    out = []
    for ch in text:
        mapped = _PDF_CHAR_MAP.get(ch)
        if mapped is not None:
            out.append(mapped)
        elif any(lo <= ord(ch) <= hi for lo, hi in _PDF_SAFE_RANGES):
            out.append(ch)
        else:
            decomposed = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode("ascii")
            out.append(decomposed if decomposed else f"\\u{ord(ch):04x}")
    return "".join(out)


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
    """*lines* must already be `_pdf_textify`-ed (see `render_pdf`) -- this
    only applies the PDF string-literal syntax escape (backslash/parens) and
    encodes, so textify runs exactly once per line, before wrapping."""
    parts = [b"BT", f"/F1 {_PDF_FONT_SIZE} Tf".encode("latin-1"),
             f"{_PDF_LEADING} TL".encode("latin-1"),
             f"{_PDF_LEFT} {_PDF_TOP} Td".encode("latin-1")]
    for i, line in enumerate(lines):
        text = _escape_pdf_text(line).encode("latin-1")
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
        # /Encoding /WinAnsiEncoding (coordinator review round 2, finding 2):
        # without it, a conforming reader uses Courier's built-in
        # StandardEncoding for bytes >= 0x80, which does not place Latin-1
        # glyphs at the same code points _pdf_textify emits them at -- an
        # accented character would render as a wrong, unrelated glyph rather
        # than the one _PDF_SAFE_RANGES assumes. WinAnsiEncoding matches
        # Latin-1/ISO-8859-1 exactly over the 0xA0-0xFF range this module
        # ever emits raw.
        font_num: b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier "
                  b"/Encoding /WinAnsiEncoding >>",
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

    `_pdf_textify` runs here, once per line, *before* wrapping/pagination
    (coordinator review round 2, finding 3): wrapping the original Unicode
    text first and expanding characters afterward let an expanded line (one
    source character can become up to six drawn glyphs) silently overrun the
    page width. Wrapping the already-textified line instead measures exactly
    what will be drawn.
    """
    text_lines = render_text(document, options).splitlines()
    textified_lines = [_pdf_textify(line) for line in text_lines]
    return _pdf_bytes(_paginate(textified_lines))


DEFAULT_RENDERERS = {
    "json": render_json,
    "text": render_text,
    "markdown": render_markdown,
    "pdf": render_pdf,
}
