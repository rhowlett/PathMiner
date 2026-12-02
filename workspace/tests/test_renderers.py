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
    _md_escape,
    render_json,
    render_markdown,
    render_pdf,
    render_text,
)
from pathminer.report.resistance import register as register_resistance_report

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
    adversarial/populated (coordinator review round 1, findings 2 and 3): a
    run ID containing Markdown-special characters, a warning containing
    literal ``|``/`` ` ``/``**``, and every S7.5 provenance/solver field set."""
    base = _result(run_id="run-base")
    return dataclasses.replace(
        base,
        run_id=run_id,
        warnings=("Keep A|B and `literal` **literal** unchanged",),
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


def _extract_pdf_strings(pdf_bytes: bytes):
    """Every literal ``(...)`` string drawn by a Tj operator, unescaped."""
    out = []
    for match in re.finditer(rb"\((?:\\.|[^()\\])*\)", pdf_bytes):
        raw = match.group(0)[1:-1]
        raw = raw.replace(rb"\)", b")").replace(rb"\(", b"(").replace(rb"\\", b"\\")
        out.append(raw.decode("latin-1"))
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
    same syntax is escaped (recoverable), never deleted."""
    result = _populated_result()
    doc = result_to_document(result)
    md = render_markdown(doc)
    assert _md_escape(result.run_id) in md
    for warning in result.warnings:
        assert _md_escape(warning) in md
    # the un-escaped literal must not appear broken into pieces by a
    # destructive strip of '|'/'`'/'**':
    assert "Keep A B and literal literal unchanged" not in md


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


# ---------------------------------------------------------------------------
# Populated provenance/result metadata rendered in every human-readable
# format (coordinator review round 1, finding 3): these were already present
# in the canonical document but silently absent from text/Markdown/PDF.
# ---------------------------------------------------------------------------


def test_render_text_and_markdown_show_populated_provenance_and_solver_metadata():
    result = _populated_result()
    doc = result_to_document(result)
    for content in (render_text(doc), render_markdown(doc)):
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
