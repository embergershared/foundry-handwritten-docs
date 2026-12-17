"""The reader's document folder, from entirely synthetic runs (no real page text)."""

import logging
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from handwritten_docs import document as module
from handwritten_docs.cli import main
from handwritten_docs.config import DocumentSettings, Settings
from handwritten_docs.demo import generate
from handwritten_docs.document import (
    Cell,
    DocumentError,
    Line,
    PageText,
    build_document,
    image_file,
    load_document,
    load_page,
    page_file,
    parse_choices,
    reading_order,
    vision_reading,
)
from handwritten_docs.models import Annotation, Box, Geometry, PageAnalysis, VisionResult, Word
from handwritten_docs.pdf import geometry, open_pdf
from handwritten_docs.pipeline import analyze
from handwritten_docs.storage import file_hash, read_json, write_json

SETTINGS = Settings()
OPTIONS = DocumentSettings(default_image_dpi=72)
LIMIT = SETTINGS.max_json_bytes
HEADING, FIRST, SECOND, CROSSING = "Printed heading", "Check clearance", "42 mm", "Crossing text"


def full_evidence(source: Path, evidence_path: Path) -> dict[str, Any]:
    """The demo's evidence as a current run leaves it: every word read, its drawing not marked
    protected (so it is missed ink), and a two-cell table around the two middle lines."""
    evidence = read_json(evidence_path, LIMIT)
    entry = evidence["pages"][0]
    words = entry["di"]["pages"][0]["words"]

    def box(i: int) -> dict[str, float]:
        xs, ys = words[i]["polygon"][::2], words[i]["polygon"][1::2]
        return {"x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys)}

    entry["vision"]["proposals"].append(
        {
            "id": "synthetic-heading",
            "box": box(0),
            "text": HEADING,
            "kind": "text",
            "uncertainty": [],
            "alternatives": ["Printed reading"],
            "word_indexes": [0],
            "empty": False,
        }
    )
    entry["local_review"]["protected"].pop()
    entry["di"]["tables"] = [
        {
            "rowCount": 2,
            "columnCount": 1,
            "spans": [
                {
                    "offset": words[1]["span"]["offset"],
                    "length": words[2]["span"]["offset"]
                    + words[2]["span"]["length"]
                    - words[1]["span"]["offset"],
                }
            ],
            "cells": [
                {
                    "rowIndex": row,
                    "columnIndex": 0,
                    "content": words[i]["content"],
                    "spans": [words[i]["span"]],
                    "boundingRegions": [{"pageNumber": 1, "polygon": words[i]["polygon"]}],
                }
                for row, i in enumerate((1, 2))
            ],
        }
    ]
    return evidence


def record_run(
    source: Path, evidence: dict[str, Any], folder: Path, settings: Settings = SETTINGS
) -> Path:
    write_json(folder / "evidence.json", evidence)
    analyze(source, folder / "evidence.json", folder, "1", settings)
    return folder


@pytest.fixture
def case(tmp_path: Path) -> tuple[Path, dict[str, Any], Path]:
    source, evidence_path = generate(tmp_path / "input")
    evidence = full_evidence(source, evidence_path)
    return source, evidence, record_run(source, evidence, tmp_path / "run")


def other_run(source: Path, evidence: dict[str, Any], folder: Path) -> Path:
    evidence["pages"][0]["vision"]["proposals"][0]["text"] = "Check clearances"
    return record_run(source, evidence, folder)


def page_one(folder: Path) -> PageText:
    page = load_page(folder, load_document(folder, LIMIT), 1, LIMIT)
    assert page is not None
    return page


def snapshot(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): file_hash(p) for p in folder.rglob("*") if p.is_file()}


# The whole stage


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_a_page_holds_every_word_once_with_its_cell_and_missed_ink(
    tmp_path: Path, rotation: int
) -> None:
    source, evidence_path = generate(tmp_path / "input", rotation)
    # The drawing stands 80 points tall on a sideways page, over the detector's default limit.
    tall = Settings(ink_spot_max_height_points=100)
    run = record_run(source, full_evidence(source, evidence_path), tmp_path / "run", tall)
    out = tmp_path / "document"
    document = build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    page = page_one(out)
    read = {line.text: line for line in page.lines if line.text}
    assert set(read) == {HEADING, FIRST, SECOND, CROSSING}
    assert sorted(i for line in page.lines for i in line.word_indexes) == [0, 1, 2, 3]
    assert read[FIRST].cells == [Cell(table=0, row=0, column=0)]
    assert read[SECOND].cells == [Cell(table=0, row=1, column=0)]
    assert read[HEADING].cells == read[CROSSING].cells == []
    assert read[HEADING].alternatives == ["Printed reading"]
    # Ink nobody could read is an empty line at its place.
    spots = [line for line in page.lines if not line.word_indexes]
    drawing = geometry(open_pdf(source, SETTINGS), 1).pdf_to_display(90, 120)
    assert any(
        s.box.x0 <= drawing[0] <= s.box.x1 and s.box.y0 <= drawing[1] <= s.box.y1 for s in spots
    )
    assert all(line.text == line.di_text == "" and line.vision_text is None for line in spots)
    assert all(line.status == "unreviewed" and not line.reviewer for line in page.lines)
    # Worded lines keep the reading order whatever the page's rotation.
    assert [line.text for line in page.lines if line.text] == [HEADING, FIRST, SECOND, CROSSING]
    geom = geometry(open_pdf(source, SETTINGS), 1)
    assert (document.pages[0].width, document.pages[0].height) == (geom.width, geom.height)


def test_a_page_not_read_yet_is_listed_with_its_image(case: tuple, tmp_path: Path) -> None:
    source, _, run = case
    out = tmp_path / "document"
    document = build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    assert [entry.read for entry in document.pages] == [True, False]
    assert load_page(out, document, 2, LIMIT) is None
    for entry in document.pages:
        assert file_hash(image_file(out, entry.page)) == entry.image_sha256
    with pytest.raises(DocumentError, match="no page 3"):
        load_page(out, document, 3, LIMIT)


def test_building_again_from_the_same_run_changes_nothing(case: tuple, tmp_path: Path) -> None:
    source, _, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    before = snapshot(out)
    build_document(source, [run], out, SETTINGS, OPTIONS)
    assert snapshot(out) == before


def test_another_library_version_does_not_stop_a_recorded_run(
    case: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, run = case
    monkeypatch.setattr("handwritten_docs.pipeline.version", lambda name: "999.0")
    build_document(source, [run], tmp_path / "document", SETTINGS, OPTIONS, "Synthetic")
    assert page_one(tmp_path / "document").lines


def test_two_runs_of_a_page_are_never_mixed_silently(case: tuple, tmp_path: Path) -> None:
    source, evidence, run = case
    other = other_run(source, evidence, tmp_path / "other")
    out = tmp_path / "document"
    with pytest.raises(DocumentError, match="page 1 is in several runs"):
        build_document(source, [run, other], out, SETTINGS, OPTIONS, "Synthetic")
    assert not out.exists()
    wanted = read_json(other / "analysis.json", LIMIT)["run_id"]
    build_document(source, [run, other], out, SETTINGS, OPTIONS, "Synthetic", [f"1={wanted[:7]}"])
    page = page_one(out)
    assert page.run.run_id == wanted
    assert "Check clearances" in {line.text for line in page.lines}


def test_a_stored_page_changes_run_only_when_named(case: tuple, tmp_path: Path) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    other = other_run(source, evidence, tmp_path / "other")
    before = snapshot(out)
    with pytest.raises(DocumentError, match="several runs"):
        build_document(source, [other], out, SETTINGS, OPTIONS)
    assert snapshot(out) == before
    wanted = read_json(other / "analysis.json", LIMIT)["run_id"]
    build_document(source, [other], out, SETTINGS, OPTIONS, use=[f"1={wanted}"])
    assert (page_one(out).run.run_id, page_one(out).version) == (wanted, 2)


def test_a_page_with_reviewed_lines_keeps_its_run(case: tuple, tmp_path: Path) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    page = page_one(out).model_dump()
    page["lines"][0] |= {
        "status": "reviewed",
        "reviewer": "Synthetic reviewer",
        "reviewed_at": "2026-12-16T00:00:00Z",
    }
    write_json(page_file(out, 1), PageText.model_validate(page))
    before = snapshot(out)
    other = other_run(source, evidence, tmp_path / "other")
    wanted = read_json(other / "analysis.json", LIMIT)["run_id"]
    with pytest.raises(DocumentError, match="reviewed lines"):
        build_document(source, [other], out, SETTINGS, OPTIONS, use=[f"1={wanted}"])
    build_document(source, [run], out, SETTINGS, OPTIONS)
    assert snapshot(out) == before


def test_a_build_cut_short_is_completed_by_running_it_again(
    case: tuple, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _, run = case
    out = tmp_path / "document"
    written = module.write_json

    def stop_at_the_list(path: Path, value: object) -> None:
        if path.name == module.DOCUMENT_FILE:
            raise OSError("synthetic stop")
        written(path, value)

    monkeypatch.setattr(module, "write_json", stop_at_the_list)
    with pytest.raises(OSError, match="synthetic stop"):
        build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    monkeypatch.undo()
    ids = [line["id"] for line in read_json(page_file(out, 1), LIMIT)["lines"]]
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    assert [line.id for line in page_one(out).lines] == ids


def test_words_in_no_line_or_in_two_stop_the_build(tmp_path: Path) -> None:
    source, evidence_path = generate(tmp_path / "input")  # the demo leaves its heading unread
    run = record_run(source, read_json(evidence_path, LIMIT), tmp_path / "run")
    out = tmp_path / "document"
    with pytest.raises(DocumentError, match="1 words are in no line and 0 in more than one"):
        build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    assert not out.exists()


def test_a_page_file_with_a_word_twice_is_refused(case: tuple, tmp_path: Path) -> None:
    source, _, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    page = read_json(page_file(out, 1), LIMIT)
    worded = [line for line in page["lines"] if line["word_indexes"]]
    worded[0]["word_indexes"] = worded[1]["word_indexes"]
    with pytest.raises(ValidationError, match="exactly one line"):
        PageText.model_validate(page)


def test_changed_evidence_another_pdf_and_a_missing_title_are_refused(
    case: tuple, tmp_path: Path
) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    with pytest.raises(DocumentError, match="title"):
        build_document(source, [run], out, SETTINGS, OPTIONS)
    evidence["provenance"]["mode"] = "changed"
    write_json(run / "evidence.json", evidence)
    with pytest.raises(DocumentError, match="other evidence"):
        build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    second, _ = generate(tmp_path / "second", rotation=90)
    with pytest.raises(DocumentError, match="another PDF"):
        build_document(second, [run], out, SETTINGS, OPTIONS, "Synthetic")


def test_the_command_reports_a_refusal_without_names_or_text(
    case: tuple, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source, evidence, run = case
    other = other_run(source, evidence, tmp_path / "other")
    out = tmp_path / "document"
    command = ["document", str(source), "--title", "Secret title", "--output", str(out)]
    command += ["--image-dpi", "72", "--run", str(run)]
    with caplog.at_level(logging.INFO):
        assert main([*command, "--run", str(other)]) == 1
        assert main(command) == 0
    assert "page 1 is in several runs" in caplog.text
    short = read_json(other / "analysis.json", LIMIT)["run_id"][:7]
    assert f"Run 2 of 2 is {short}" in caplog.text
    for private in ("Secret title", FIRST, HEADING, source.name, str(tmp_path)):
        assert private not in caplog.text
    assert load_document(out, LIMIT).image_dpi == 72


# Choices, the model's own answer, and reading order


def test_choices_name_pages_and_runs() -> None:
    assert parse_choices(["1-2=abcdef0", "4=1234567"], 5) == {
        1: "abcdef0",
        2: "abcdef0",
        4: "1234567",
    }
    for bad in (["1"], ["1=abc"], ["9=abcdef0"], ["x=abcdef0"], ["1=abcdef0", "1=1234567"]):
        with pytest.raises(DocumentError):
            parse_choices(bad, 5)


def vision(*proposals: dict[str, Any]) -> VisionResult:
    common = {"kind": "text", "uncertainty": [], "alternatives": []}
    return VisionResult(
        status="complete",
        proposals=[common | {"id": f"U{i}"} | p for i, p in enumerate(proposals)],
        protected=[],
        model="synthetic",
        prompt_version=SETTINGS.prompt_version,
    )


def annotation(box: Box, word_indexes: list[int], text: str = "") -> Annotation:
    return Annotation(
        id="0" * 24,
        page=1,
        box=box,
        polygon=[],
        word_indexes=word_indexes,
        ocr_text=text,
        text=text,
        kind="text",
        grounded=False,
        reasons=[],
    )


def test_the_vision_reading_is_never_document_intelligence_text() -> None:
    box = Box(x0=10, y0=10, x1=50, y1=20)
    empty = {"box": box, "text": "", "empty": True}
    item = annotation(box, [0], "DI text")
    assert vision_reading(item, vision(empty | {"word_indexes": [0]}), 0.5) == ""
    assert vision_reading(item, vision(), 0.5) is None
    read = {"box": box, "text": "model text", "word_indexes": [0], "empty": False}
    assert vision_reading(item, vision(read), 0.5) == "model text"


def test_missed_ink_takes_the_answer_of_the_closest_spot() -> None:
    # The analysis finds the spot again on a coarser image: close to the model's box, not equal.
    spot = annotation(Box(x0=10, y0=10, x1=20, y1=20), [])
    near = {"box": Box(x0=10.5, y0=10, x1=20, y1=20.5), "word_indexes": []}
    far = {"box": Box(x0=17, y0=10, x1=27, y1=20), "word_indexes": []}
    empty, other = {"text": "", "empty": True}, {"text": "x", "empty": False}
    assert vision_reading(spot, vision(far | other, near | empty), 0.5) == ""
    assert vision_reading(spot, vision(far | other), 0.5) is None


def layout(
    items: list[tuple[str, tuple[float, float, float, float], int | None, list[Cell]]],
    table_start: int,
) -> tuple[list[Line], PageAnalysis, dict[str, Any]]:
    """Lines named by text; a given offset makes a one-word line, None makes missed ink."""
    geom = Geometry(
        page=1, media=(0, 0, 600, 800), crop=(0, 0, 600, 800), rotation=0, width=600, height=800
    )
    words: list[Word] = []
    lines = []
    for n, (name, corners, offset, cells) in enumerate(items):
        box = Box(**dict(zip(("x0", "y0", "x1", "y1"), corners, strict=True)))
        if offset is not None:
            words.append(
                Word(
                    text=name,
                    box=box,
                    confidence=1,
                    offset=offset,
                    length=1,
                    handwritten=True,
                    style_confidence=1,
                )
            )
        lines.append(
            Line(
                id=f"{n:024x}",
                annotation_id=f"{n:024x}",
                box=box,
                kind="text",
                text=name,
                di_text=name,
                vision_text=None,
                alternatives=[],
                reasons=[],
                cells=cells,
                word_indexes=[len(words) - 1] if offset is not None else [],
            )
        )
    page = PageAnalysis(geometry=geom, raster_sha256="", words=words, annotations=[])
    return lines, page, {"tables": [{"spans": [{"offset": table_start, "length": 40}]}]}


def cell(row: int, column: int) -> Cell:
    return Cell(table=0, row=row, column=column)


def test_tables_are_read_row_by_row_as_one_block() -> None:
    # DI's offsets run down the columns here, and a note beside the table sits between them.
    lines, page, raw = layout(
        [
            ("after", (40, 300, 100, 310), 90, []),
            ("r1c1", (200, 130, 260, 140), 23, [cell(1, 1)]),
            ("r0c1", (200, 110, 260, 120), 22, [cell(0, 1)]),
            ("note", (500, 110, 560, 120), 21, []),
            ("r1c0", (40, 130, 100, 140), 20, [cell(1, 0)]),
            ("r0c0-1", (40, 110, 260, 120), 10, [cell(0, 0), cell(0, 1)]),
            ("before", (40, 50, 100, 60), 0, []),
        ],
        table_start=10,
    )
    order = [line.text for line in reading_order(lines, page, raw)]
    assert order == ["before", "r0c0-1", "r0c1", "r1c0", "r1c1", "note", "after"]


def test_missed_ink_comes_after_the_line_just_before_it() -> None:
    lines, page, raw = layout(
        [
            ("in-empty-cell", (200, 112, 206, 120), None, [cell(0, 1)]),
            ("below-table", (40, 145, 46, 153), None, []),
            ("right-mark", (130, 52, 136, 60), None, []),
            ("left-mark", (110, 53, 116, 61), None, []),
            ("top-corner", (300, 5, 306, 12), None, []),
            ("title", (40, 50, 100, 60), 0, []),
            ("r0c0", (40, 110, 100, 120), 10, [cell(0, 0)]),
            ("r1c0", (40, 130, 100, 140), 20, [cell(1, 0)]),
            ("footer", (40, 700, 100, 710), 90, []),
        ],
        table_start=10,
    )
    assert [line.text for line in reading_order(lines, page, raw)] == [
        "top-corner",
        "title",
        "left-mark",
        "right-mark",
        "r0c0",
        "in-empty-cell",
        "r1c0",
        "below-table",
        "footer",
    ]


def test_a_reviewed_line_names_its_reviewer() -> None:
    lines, _, _ = layout([("a", (1, 1, 2, 2), 0, [])], table_start=10)
    data = lines[0].model_dump()
    with pytest.raises(ValidationError):
        Line.model_validate(data | {"status": "reviewed"})
    with pytest.raises(ValidationError):
        Line.model_validate(data | {"reviewer": "A", "reviewed_at": "2026-12-16T00:00:00Z"})
