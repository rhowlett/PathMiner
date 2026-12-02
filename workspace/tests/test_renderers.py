# v0.1
"""Tests for pathminer.report.render (Session 14, ARCH-008 / AUTO-003).

AUTO-003 Done-when: "GUI, CLI, and reports agree field-for-field." Every
renderer here is built from the same canonical document, so these tests
assert the json/text/markdown/pdf outputs of one `ReportRegistry.render` call
agree on the facts that matter (run_id, verdict, metrics) rather than testing
each renderer in isolation against a hand-written expectation that could
silently drift from the others.
"""

from __future__ import annotations

import dataclasses
import json
import re

import pytest

from pathminer.analysis.model_selection import select_model
from pathminer.analysis.resistance import RESISTANCE_ANALYSIS_TYPE, resistance_result
from pathminer.core.network import ResistorNetwork
from pathminer.models.result import EffectiveInput, SolverReport
from pathminer.models.scenario import (
    AnalysisProfile,
    AnalysisScenario,
    EffectiveValue,
    OverrideLevel,
)
from pathminer.models.selection import NetSelection, PairRef, SelectionModel
from pathminer.report.document import result_to_document
from pathminer.report.registry import ReportRegistry
from pathminer.report.render import (
    DEFAULT_RENDERERS,
    _PDF_WRAP_COLUMNS,
    _md_escape,
    render_json,
    render_markdown,
    render_pdf,
    render_text,
)
from pathminer.report.resistance import register as register_resistance_report

# ---------------------------------------------------------------------------
# Independent CommonMark helpers (coordinator review round 2, finding 1):
# re-implementations of the *reader* side of CommonMark's backslash-escape
# and code-span rules, written independently of pathminer.report.render's
# writer-side _md_escape/_md_code_span, so a test built on these is a real
# check against Markdown semantics and not a restatement of the
# implementation (`assert _md_escape(x) in md` alone would be circular).
# ---------------------------------------------------------------------------

_COMMONMARK_ESCAPABLE = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


def _commonmark_unescape(text: str) -> str:
    """CommonMark section 2.4: a backslash before an ASCII punctuation
    character is that literal character (the backslash is not shown)."""
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] in _COMMONMARK_ESCAPABLE:
            out.append(text[i + 1])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _commonmark_code_spans(text: str):
    """CommonMark section 6.1's backtick-matching algorithm: a run of N
    backticks opens a code span, closed only by another run of exactly N
    backticks; the content between is literal (line endings become spaces,
    and one leading/trailing space is stripped unless the content is all
    spaces). Returns the literal content of every code span found, in order.
    """
    spans = []
    i, n = 0, len(text)
    while i < n:
        if text[i] != "`":
            i += 1
            continue
        j = i
        while j < n and text[j] == "`":
            j += 1
        opener_len = j - i
        k = j
        closed = False
        while k < n:
            if text[k] != "`":
                k += 1
                continue
            m = k
            while m < n and text[m] == "`":
                m += 1
            if m - k == opener_len:
                content = text[j:k].replace("\n", " ")
                if (content.startswith(" ") and content.endswith(" ")
                        and content.strip() != ""):
                    content = content[1:-1]
                spans.append(content)
                i = m
                closed = True
                break
            k = m
        if not closed:
            i = j
    return spans


# ---------------------------------------------------------------------------
# Independent GFM entity/strikethrough resolver (coordinator review round 3,
# finding 2): `_commonmark_unescape` alone only undoes backslash escapes, so
# it cannot detect a named/numeric character reference (CommonMark 6.2) or a
# GFM `~~struck~~` span being interpreted -- neither touches a backslash at
# all. This is a second, independent reader-side approximation, written
# without reusing pathminer.report.render's `_md_escape`, that resolves both
# constructs the way a real GFM reader would, but only ever on RAW
# (non-backslash-escaped) '&'/'~' characters -- exactly mirroring how a real
# parser processes backslash escapes before considering any other inline
# construct, so an escaped ``\&``/``\~`` can never be reinterpreted.
# ---------------------------------------------------------------------------

_NAMED_ENTITIES = {"lt": "<", "gt": ">", "amp": "&", "quot": '"', "apos": "'"}


def _gfm_resolve_entities_and_strikethrough(text: str) -> str:
    """Resolve CommonMark entity/numeric character references and GFM
    double-tilde strikethrough, considering only RAW characters (those not
    already consumed by a backslash escape) as syntax. Returns the plain
    text a reader would actually see."""
    tokens = []  # [char, is_raw]
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] in _COMMONMARK_ESCAPABLE:
            tokens.append([text[i + 1], False])
            i += 2
        else:
            tokens.append([ch, True])
            i += 1

    # Entity / numeric character references: only a RAW '&' can start one.
    i = 0
    while i < len(tokens):
        ch, raw = tokens[i]
        if raw and ch == "&":
            j = i + 1
            if j < len(tokens) and tokens[j][1] and tokens[j][0] == "#":
                k = j + 1
                hexmode = k < len(tokens) and tokens[k][1] and tokens[k][0] in "xX"
                if hexmode:
                    k += 1
                start = k
                valid = (lambda c: c in "0123456789abcdefABCDEF") if hexmode else str.isdigit
                while k < len(tokens) and tokens[k][1] and valid(tokens[k][0]):
                    k += 1
                if (k > start and k < len(tokens) and tokens[k][1]
                        and tokens[k][0] == ";"):
                    digits = "".join(t[0] for t in tokens[start:k])
                    code = int(digits, 16 if hexmode else 10)
                    tokens[i:k + 1] = [[chr(code), False]]
                    i += 1
                    continue
            else:
                k = j
                while k < len(tokens) and tokens[k][1] and tokens[k][0].isalnum():
                    k += 1
                name = "".join(t[0] for t in tokens[j:k]).lower()
                if (name in _NAMED_ENTITIES and k < len(tokens)
                        and tokens[k][1] and tokens[k][0] == ";"):
                    tokens[i:k + 1] = [[_NAMED_ENTITIES[name], False]]
                    i += 1
                    continue
        i += 1

    # GFM strikethrough: a RAW run of exactly two '~' opens/closes a struck
    # span; the first matching raw "~~...~~" pair has its delimiters
    # dropped (content kept) -- the common, real-world GFM case.
    def _find_raw_double_tilde(start):
        k = start
        while k < len(tokens):
            if tokens[k][1] and tokens[k][0] == "~":
                run_start = k
                while k < len(tokens) and tokens[k][1] and tokens[k][0] == "~":
                    k += 1
                if k - run_start == 2:
                    return run_start
            else:
                k += 1
        return -1

    open_at = _find_raw_double_tilde(0)
    if open_at != -1:
        close_at = _find_raw_double_tilde(open_at + 2)
        if close_at != -1:
            del tokens[close_at:close_at + 2]
            del tokens[open_at:open_at + 2]

    return "".join(t[0] for t in tokens)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _result(run_id="run-1", n_pairs=1):
    net = ResistorNetwork(name="NET1")
    net.add_edge(0, 1, 1.0, "trace")
    net.add_edge(1, 2, 2.0, "trace")
    net.add_edge(2, 3, 4.0, "trace")
    net.terminals["A"] = 0
    net.terminals["B"] = 2
    net.terminals["C"] = 3

    choice = select_model(has_pour=True, aspect=5.0)
    pairs = [(PairRef("A", "B"), net.two_terminal(0, 2))]
    if n_pairs > 1:
        pairs.append((PairRef("A", "C"), net.two_terminal(0, 3)))

    sel = SelectionModel(nets={"NET1": NetSelection("NET1")})
    scenario = AnalysisScenario(
        analysis_type=RESISTANCE_ANALYSIS_TYPE,
        selection=sel,
        profile=AnalysisProfile(),
    )
    return resistance_result(scenario, run_id, choice, pairs)


def _registry():
    reg = ReportRegistry()
    register_resistance_report(reg)
    return reg


def _populated_result(run_id="run|alpha`beta"):
    """A result whose literal-content and provenance fields are deliberately
    adversarial/populated (coordinator review rounds 1-3): a run ID
    containing Markdown-special characters, warnings containing literal
    ``|``/`` ` ``/``**``/``_``/``<``/``>``/``&``/``~``, and every S7.5
    provenance/solver field set."""
    base = _result(run_id="run-base")
    return dataclasses.replace(
        base,
        run_id=run_id,
        warnings=(
            "Keep A|B and `literal` **literal** unchanged",
            "_literal_ and <tag>signal</tag>",
            "Literal &lt; and ~~unchanged~~",
        ),
        effective_inputs=(
            EffectiveInput(
                name="current_a",
                effective=EffectiveValue(5, OverrideLevel.RUN_OVERRIDE),
            ),
        ),
        input_hash="board-hash-123",
        tool_version="1.2.3",
        voltage_margin_pct=12,
        delivered_pct=99,
        solver=SolverReport(
            backend="dense", node_count=4, edge_count=3, converged=True,
            runtime_s=1.23, estimate_accuracy=0.001,
        ),
    )


def _extract_pdf_strings(pdf_bytes: bytes, encoding: str = "latin-1"):
    """Every literal ``(...)`` string drawn by a Tj operator, unescaped and
    decoded under *encoding*. Defaults to ``"latin-1"`` for the ASCII-range
    content most tests check; a test of the font's *declared* ``/Encoding``
    (coordinator review round 2, finding 2) passes ``encoding="cp1252"`` --
    the real-world codec for PDF's ``/WinAnsiEncoding`` -- as an independent
    cross-check, not an assumption."""
    out = []
    for match in re.finditer(rb"\((?:\\.|[^()\\])*\)", pdf_bytes):
        raw = match.group(0)[1:-1]
        raw = raw.replace(rb"\)", b")").replace(rb"\(", b"(").replace(rb"\\", b"\\")
        out.append(raw.decode(encoding))
    return out


# ---------------------------------------------------------------------------
# render_json
# ---------------------------------------------------------------------------


def test_render_json_round_trips_through_json_loads():
    doc = result_to_document(_result())
    text = render_json(doc)
    assert json.loads(text) == doc


def test_render_json_is_deterministic():
    doc = result_to_document(_result())
    assert render_json(doc) == render_json(doc)


def test_render_json_ignores_options():
    doc = result_to_document(_result())
    assert render_json(doc, {"sections": {"detail": False}}) == render_json(doc, {})


# ---------------------------------------------------------------------------
# render_markdown / render_text
# ---------------------------------------------------------------------------


def test_render_text_is_markdown_with_decoration_stripped():
    doc = result_to_document(_result())
    md = render_markdown(doc)
    text = render_text(doc)
    assert "**" not in text
    assert "`" not in text
    assert "#" not in text.split("\n", 1)[0]
    # The same facts appear in both, just undecorated.
    assert "run-1" in md and "run-1" in text


def test_render_text_hides_detail_section_when_disabled():
    doc = result_to_document(_result())
    full = render_text(doc, {"sections": {"detail": True}})
    hidden = render_text(doc, {"sections": {"detail": False}})
    assert "Detail" in full
    assert "Detail" not in hidden
    # Everything else is unaffected by hiding one section.
    assert "Summary" in full and "Summary" in hidden


def test_render_markdown_default_sections_all_present():
    doc = result_to_document(_result())
    md = render_markdown(doc)
    assert "## Assumptions" in md
    assert "## Net selection" in md
    assert "## Summary" in md
    assert "## Detail" in md


# ---------------------------------------------------------------------------
# Literal-content preservation (coordinator review round 1, finding 2): a
# data value (run ID, warning) must survive rendering exactly, never be
# corrupted by whatever syntax the format itself relies on.
# ---------------------------------------------------------------------------


def test_render_text_preserves_literal_run_id_and_warning_verbatim():
    """Plain text introduces no Markdown syntax, so nothing is ever stripped
    from a data value -- a run ID or warning containing '|', '`', or '**'
    must appear completely unchanged."""
    result = _populated_result()
    doc = result_to_document(result)
    text = render_text(doc)
    assert result.run_id in text
    assert "Keep A|B and `literal` **literal** unchanged" in text


def test_render_markdown_escapes_but_never_corrupts_literal_content():
    """Markdown decorates its own syntax, so a data value containing that
    same syntax is escaped (recoverable), never deleted. Verified against an
    independent CommonMark unescape, not merely that the output contains
    `_md_escape(input)` -- which would only restate the implementation and
    miss a parser actually misinterpreting the escaped form (coordinator
    review round 2)."""
    result = _populated_result()
    doc = result_to_document(result)
    md = render_markdown(doc)
    unescaped = _commonmark_unescape(md)
    assert result.run_id in unescaped
    for warning in result.warnings:
        assert warning in unescaped
    # the un-escaped literal must not appear broken into pieces by a
    # destructive strip of '|'/'`'/'**':
    assert "Keep A B and literal literal unchanged" not in md
    # a conformant parser must not see these as emphasis/raw HTML -- the
    # un-escaped forms must not appear contiguously in the raw Markdown:
    assert "_literal_" not in md
    assert "<tag>signal</tag>" not in md


def test_render_markdown_protects_ampersand_and_tilde_from_entity_and_strikethrough():
    """Coordinator review round 3, finding 2: a literal warning containing
    ``"&lt;"`` or ``"~~unchanged~~"`` is not itself a backslash-escape
    problem -- `_commonmark_unescape` alone reconstructs it perfectly even
    when a real GFM reader would show a visible ``<`` (entity reference) and
    strike through ``"unchanged"`` (GFM strikethrough), since neither
    construct touches a backslash. Verified with the independent
    `_gfm_resolve_entities_and_strikethrough`, which resolves exactly those
    two constructs on RAW (non-escaped) characters only."""
    result = _populated_result()
    doc = result_to_document(result)
    md = render_markdown(doc)
    line = next(line for line in md.splitlines() if "unchanged" in line and "Literal" in line)
    resolved = _gfm_resolve_entities_and_strikethrough(line)
    assert "Literal &lt; and ~~unchanged~~" in resolved
    # a raw (unescaped) double-tilde run must not survive in the Markdown
    # source at all -- every '~' is individually escaped, so no two could
    # ever be adjacent without a backslash between them:
    assert "~~" not in md


def test_render_markdown_table_cell_escapes_pipe_and_newline_without_losing_data():
    result = dataclasses.replace(
        _result(),
        effective_inputs=(
            EffectiveInput(
                name="note",
                effective=EffectiveValue("a|b\nc", OverrideLevel.RUN_OVERRIDE),
            ),
        ),
    )
    doc = result_to_document(result)
    md = render_markdown(doc)
    row = next(line for line in md.splitlines() if line.startswith("| note"))
    # 5 columns -> 6 *structural* separators; the embedded '|' is escaped
    # ('\|'), not a 7th, so it is not corrupted by the escaping scheme either.
    assert len(re.findall(r"(?<!\\)\|", row)) == 6
    assert "a\\|b" in row
    assert "\n" not in row
    text = render_text(doc)
    assert "a|b\nc" in text  # plain text keeps the embedded newline and pipe


def _result_with_net_name(net_name: str):
    base = _result()
    selection = SelectionModel(nets={net_name: NetSelection(net_name)})
    scenario = dataclasses.replace(base.scenario, selection=selection)
    return dataclasses.replace(base, scenario=scenario)


def test_render_markdown_net_name_with_pipe_is_a_well_formed_code_span():
    """Coordinator review round 2, finding 1: wrapping `_md_escape(name)` in
    plain single backticks produced `` `NET\\|A` `` -- backslash escapes do
    not apply inside a code span, so a conformant parser shows the backslash
    literally rather than suppressing it. Verified with an independent
    CommonMark code-span scanner, not by checking for the escaped string."""
    doc = result_to_document(_result_with_net_name("NET|A"))
    md = render_markdown(doc)
    spans = _commonmark_code_spans(md)
    assert "NET|A" in spans
    assert "NET\\|A" not in spans


def test_render_markdown_net_name_with_backtick_is_a_well_formed_code_span():
    """A net name containing a backtick must not break the span open early
    (round 1's single-backtick wrapper did exactly that)."""
    doc = result_to_document(_result_with_net_name("NET`A"))
    md = render_markdown(doc)
    spans = _commonmark_code_spans(md)
    assert "NET`A" in spans


def test_render_markdown_net_name_with_leading_backtick_is_a_well_formed_code_span():
    """Coordinator review round 3, finding 1: padding only the side already
    touching a backtick satisfies no CommonMark stripping rule (which
    requires a space on *both* ends), so a leading-backtick name ended up
    with a visible extra leading space in the parsed code-span content."""
    doc = result_to_document(_result_with_net_name("`NET"))
    md = render_markdown(doc)
    spans = _commonmark_code_spans(md)
    assert "`NET" in spans
    assert " `NET" not in spans


def test_render_markdown_net_name_with_trailing_backtick_is_a_well_formed_code_span():
    doc = result_to_document(_result_with_net_name("NET`"))
    md = render_markdown(doc)
    spans = _commonmark_code_spans(md)
    assert "NET`" in spans
    assert "NET` " not in spans


def test_render_markdown_net_name_with_multiple_backtick_runs_is_a_well_formed_code_span():
    """A name with more than one internal backtick run, including runs at
    both ends, must still round-trip exactly -- the delimiter must exceed
    every run inside, and both ends must be padded together or not at all."""
    doc = result_to_document(_result_with_net_name("`A``B`"))
    md = render_markdown(doc)
    spans = _commonmark_code_spans(md)
    assert "`A``B`" in spans


def test_render_markdown_net_name_with_surrounding_spaces_is_a_well_formed_code_span():
    """Coordinator review round 3, finding 1: a name that is not adjacent to
    a backtick but already begins and ends with a genuine space of its own
    must keep exactly those spaces -- CommonMark's stripping rule would
    otherwise eat one from each end of an unpadded span, or an asymmetric
    pad would leave an extra one."""
    doc = result_to_document(_result_with_net_name(" NET "))
    md = render_markdown(doc)
    spans = _commonmark_code_spans(md)
    assert " NET " in spans


# ---------------------------------------------------------------------------
# Populated provenance/result metadata rendered in every human-readable
# format (coordinator review round 1, finding 3): these were already present
# in the canonical document but silently absent from text/Markdown/PDF.
# ---------------------------------------------------------------------------


def test_render_text_and_markdown_show_populated_provenance_and_solver_metadata():
    result = _populated_result()
    doc = result_to_document(result)
    text = render_text(doc)
    # Markdown escapes '_' (coordinator review round 2, finding 1), so a
    # field name containing it ('runtime_s', 'current_a', 'RUN_OVERRIDE')
    # must be recovered through an independent CommonMark unescape, not
    # matched as a literal substring -- it is still present, just escaped.
    md = _commonmark_unescape(render_markdown(doc))
    for content in (text, md):
        assert "board-hash-123" in content
        assert "1.2.3" in content
        assert "Voltage margin: 12%" in content
        assert "Delivered: 99%" in content
        assert "runtime_s=1.23" in content
        assert "estimate_accuracy=0.001" in content
        assert "current_a" in content
        assert "RUN_OVERRIDE" in content


def test_render_respects_section_options_for_effective_inputs_and_solver():
    """These additions live under 'detail' like the breakdown they sit beside
    -- hiding 'detail' hides them too, consistently."""
    result = _populated_result()
    doc = result_to_document(result)
    hidden = render_text(doc, {"sections": {"detail": False}})
    assert "RUN_OVERRIDE" not in hidden
    assert "runtime_s=1.23" not in hidden
    # identity/provenance facts are not a togglable section (pre-existing
    # behaviour for Run/Analysis type/Verdict/Confidence):
    assert "board-hash-123" in hidden


# ---------------------------------------------------------------------------
# render_pdf
# ---------------------------------------------------------------------------


def test_render_pdf_is_well_formed():
    doc = result_to_document(_result())
    pdf_bytes = render_pdf(doc)
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert pdf_bytes.rstrip().endswith(b"%%EOF")
    assert b"/Type /Catalog" in pdf_bytes
    assert b"/Type /Pages" in pdf_bytes
    assert b"xref" in pdf_bytes


def test_render_pdf_xref_offsets_are_correct():
    """Every object's byte offset recorded in the xref table must point at
    that object's own 'N 0 obj' marker."""
    doc = result_to_document(_result())
    pdf_bytes = render_pdf(doc)
    startxref = int(pdf_bytes.rsplit(b"startxref\n", 1)[1].split(b"\n", 1)[0])
    xref_section = pdf_bytes[startxref:]
    lines = xref_section.split(b"\n")
    assert lines[0] == b"xref"
    _start, count = lines[1].split()
    count = int(count)
    for i in range(1, count):  # entry 0 is the free-list head, no object
        offset_line = lines[2 + i]
        offset = int(offset_line.split()[0])
        assert pdf_bytes[offset:offset + len(f"{i} 0 obj".encode())] == f"{i} 0 obj".encode()


def test_render_pdf_contains_the_run_id_and_verdict():
    doc = result_to_document(_result())
    pdf_bytes = render_pdf(doc)
    strings = " ".join(_extract_pdf_strings(pdf_bytes))
    assert "run-1" in strings
    assert "PASS" in strings


def test_render_pdf_represents_ohm_unit_faithfully_not_as_question_mark():
    """Coordinator review round 1, finding 2: the Courier base-14 font cannot
    draw 'Ω' (it isn't in Latin-1), so the old code silently replaced it with
    '?'. It must now get its documented spelling, 'Ohm'."""
    result = _result()
    assert result.units["R[A>B]"] == "Ω"
    doc = result_to_document(result)
    pdf_bytes = render_pdf(doc)
    strings = " ".join(_extract_pdf_strings(pdf_bytes))
    assert "Ohm" in strings
    assert "?" not in strings


def test_render_pdf_declares_winansi_encoding_on_the_font():
    """Coordinator review round 2, finding 2: without a declared /Encoding, a
    conforming reader falls back to Courier's built-in StandardEncoding for
    bytes >= 0x80, which does not place Latin-1 glyphs at the same code
    points _pdf_textify emits them at."""
    doc = result_to_document(_result())
    pdf_bytes = render_pdf(doc)
    assert b"/Encoding /WinAnsiEncoding" in pdf_bytes


def test_render_pdf_represents_accented_characters_under_its_declared_encoding():
    """Independent reproduction: decode the drawn bytes with ``cp1252`` --
    the real-world codec for PDF's ``/WinAnsiEncoding``, matching Latin-1
    exactly over the 0xA0-0xFF range this module emits raw -- rather than
    assuming Latin-1, so this verifies against the font's *declared*
    encoding and not an assumption (coordinator review round 2, finding 2:
    "café × ÷ é ñ ü" previously decoded, under the font's actual built-in
    encoding, as "cafØ × ÷ Ø æ ü")."""
    text = "café × ÷ é ñ ü"
    result = dataclasses.replace(_result(), warnings=(text,))
    doc = result_to_document(result)
    pdf_bytes = render_pdf(doc)
    assert b"/Encoding /WinAnsiEncoding" in pdf_bytes
    decoded = " ".join(_extract_pdf_strings(pdf_bytes, encoding="cp1252"))
    assert text in decoded


def test_render_pdf_preserves_accepted_ohm_transliteration_alongside_accents():
    """The previously-accepted Ω -> "Ohm" behaviour must still hold now that
    the font declares an explicit encoding."""
    doc = result_to_document(_result())
    assert _result().units["R[A>B]"] == "Ω"
    pdf_bytes = render_pdf(doc)
    strings = " ".join(_extract_pdf_strings(pdf_bytes, encoding="cp1252"))
    assert "Ohm" in strings


def test_render_pdf_contains_populated_provenance_and_metric_value():
    result = _populated_result()
    doc = result_to_document(result)
    pdf_bytes = render_pdf(doc)
    strings = " ".join(_extract_pdf_strings(pdf_bytes))
    assert "board-hash-123" in strings
    assert "RUN_OVERRIDE" in strings
    metric_key = next(iter(result.metrics))
    assert f"{result.metrics[metric_key]:.6g}" in strings


def test_render_pdf_paginates_long_reports():
    """A result with many breakdown rows must span more than one PDF page."""
    doc = result_to_document(_result(n_pairs=2))
    # Pad the breakdown so the rendered text overflows one page.
    doc = dict(doc)
    doc["breakdown"] = list(doc["breakdown"]) * 40
    pdf_bytes = render_pdf(doc)
    # Count /Page objects distinctly from the single, plural /Pages object.
    page_objects = re.findall(rb"/Type /Page[^s]", pdf_bytes)
    assert len(page_objects) >= 2


def test_render_pdf_wraps_after_expanding_characters_not_before():
    """Coordinator review round 2, finding 3: a character that expands to
    several drawn glyphs (an unmappable character -> a 6-character '\\uXXXX'
    escape) must be expanded *before* the line is wrapped, or the expanded
    line silently overruns the page width. 40 copies of '電' is 40 source
    characters (comfortably inside the original 96-column wrap width) but
    240 drawn characters once expanded."""
    result = dataclasses.replace(_result(), warnings=("電" * 40,))
    doc = result_to_document(result)
    pdf_bytes = render_pdf(doc)
    lines = _extract_pdf_strings(pdf_bytes)
    assert lines
    for line in lines:
        assert len(line) <= _PDF_WRAP_COLUMNS
    assert "\\u96fb" * 40 in "".join(lines)


def test_render_pdf_wraps_after_expanding_ohm_not_before():
    """Same defect, via the already-accepted Ω -> 'Ohm' expansion: 50 copies
    of 'Ω' is 50 source characters but 150 drawn characters."""
    result = dataclasses.replace(_result(), warnings=("Ω" * 50,))
    doc = result_to_document(result)
    pdf_bytes = render_pdf(doc)
    lines = _extract_pdf_strings(pdf_bytes)
    assert lines
    for line in lines:
        assert len(line) <= _PDF_WRAP_COLUMNS
    assert "Ohm" * 50 in "".join(lines)


# ---------------------------------------------------------------------------
# Cross-renderer equality (AUTO-003 Done-when)
# ---------------------------------------------------------------------------


def test_default_renderers_cover_json_text_markdown_pdf():
    assert set(DEFAULT_RENDERERS) == {"json", "text", "markdown", "pdf"}


def test_all_formats_agree_on_run_id_and_verdict_and_metric():
    reg = _registry()
    result = _result()
    rendered = reg.render(RESISTANCE_ANALYSIS_TYPE, result,
                          formats=("json", "text", "markdown", "pdf"))

    doc = json.loads(rendered["json"])
    assert doc["run_id"] == result.run_id
    assert doc["verdict"]["reasons"] == ["PASS"]

    metric_key = next(iter(result.metrics))
    expected_value = f"{result.metrics[metric_key]:.6g}"

    for fmt in ("text", "markdown"):
        content = rendered[fmt]
        assert result.run_id in content
        assert "PASS" in content
        assert expected_value in content

    pdf_strings = " ".join(_extract_pdf_strings(rendered["pdf"]))
    assert result.run_id in pdf_strings
    assert "PASS" in pdf_strings
    assert expected_value in pdf_strings
    # the metric's unit ('Ω') is not representable in the PDF's Courier
    # base-14 font; it must appear with its documented spelling, not be
    # silently dropped (coordinator review round 1, finding 2).
    assert result.units[metric_key] == "Ω"
    assert "Ohm" in pdf_strings


def test_rendering_twice_is_byte_identical_for_every_format():
    reg = _registry()
    result = _result()
    first = reg.render(RESISTANCE_ANALYSIS_TYPE, result,
                       formats=("json", "text", "markdown", "pdf"))
    second = reg.render(RESISTANCE_ANALYSIS_TYPE, result,
                        formats=("json", "text", "markdown", "pdf"))
    assert first == second


def test_two_runs_render_independently():
    reg = _registry()
    out_1 = reg.render(RESISTANCE_ANALYSIS_TYPE, _result("run-1"), formats=("json",))
    out_2 = reg.render(RESISTANCE_ANALYSIS_TYPE, _result("run-2"), formats=("json",))
    assert out_1 != out_2
    assert "run-1" in out_1["json"]
    assert "run-2" in out_2["json"]
    assert "run-1" not in out_2["json"]
