"""Page-type profiles on synthetic Document Intelligence layouts (no real page text)."""

from typing import Any

import pytest

from handwritten_docs.config import Settings
from handwritten_docs.layout import (
    HINTS,
    REASON_PAGE,
    REASON_PAGE_ORDER,
    REASON_REVISION,
    REASON_REVISION_SPLIT,
    TABLE_OF_CONTENTS,
    Placement,
    apply_profile,
    find_table_of_contents,
    hint,
    place,
)
from handwritten_docs.models import Annotation, Box, Geometry, Word

GEOM = Geometry(
    page=1, media=(0, 0, 612, 792), crop=(0, 0, 612, 792), rotation=0, width=612, height=792
)
# Columns of the synthetic table: description, revision, page.
COLUMNS = {0: (40.0, 400.0), 1: (400.0, 480.0), 2: (480.0, 570.0)}
HEADERS = ("DESCRIPTION", "REV.", "PAGE")


def quad(x0: float, y0: float, x1: float, y1: float) -> list[float]:
    return [x0, y0, x1, y0, x1, y1, x0, y1]


class Page:
    """A synthetic DI page: a title line, then a table whose body rows are given as text."""

    def __init__(
        self,
        rows: list[tuple[str, str, str]],
        title: str = "Table of Contents",
        headers: tuple[str, ...] = HEADERS,
        title_inside: bool = False,
    ) -> None:
        self.content = ""
        self.words: list[Word] = []
        self.lines: list[dict[str, Any]] = []
        self.cells: list[dict[str, Any]] = []
        self.word_cell: list[tuple[int, int]] = []
        if not title_inside:
            self._line(title, 40, 30, 300)
        table_start = len(self.content)
        for column, name in enumerate(headers):
            x0, x1 = COLUMNS[column]
            self.cells.append(
                self._cell(0, column, name, quad(x0, 60, x1, 80), [], "columnHeader")
            )
        for r, values in enumerate(rows, start=1):
            y = 60 + 25 * r
            for column, text in enumerate(values):
                x0, x1 = COLUMNS[column]
                spans = []
                if text:
                    offset = len(self.content)
                    self._line(text, x0 + 2, y + 3, x1 - 2)
                    spans = [{"offset": offset, "length": len(text)}]
                self.cells.append(self._cell(r, column, text, quad(x0, y, x1, y + 25), spans))
        if title_inside:
            self._line(title, 40, 700, 300)
        self.table = {
            "rowCount": len(rows) + 1,
            "columnCount": len(headers),
            "cells": self.cells,
            "spans": [{"offset": table_start, "length": len(self.content) - table_start}],
        }

    def _line(self, text: str, x0: float, y0: float, x1: float) -> None:
        offset = len(self.content)
        self.content += text + "\n"
        width = (x1 - x0) / max(1, len(text))
        position = 0
        for part in text.split(" "):
            start = offset + text.index(part, position)
            px0 = x0 + (start - offset) * width
            self.words.append(
                Word(
                    text=part,
                    box=Box(x0=px0, y0=y0, x1=px0 + max(1.0, len(part) * width), y1=y0 + 15),
                    confidence=0.99,
                    offset=start,
                    length=len(part),
                    handwritten=True,
                    style_confidence=0.99,
                )
            )
            position = start - offset + len(part)
        self.lines.append(
            {
                "content": text,
                "polygon": quad(x0, y0, x1, y0 + 15),
                "spans": [{"offset": offset, "length": len(text)}],
            }
        )

    @staticmethod
    def _cell(
        row: int, column: int, text: str, polygon: list[float], spans: list, kind: str = "content"
    ) -> dict[str, Any]:
        return {
            "rowIndex": row,
            "columnIndex": column,
            "content": text,
            "kind": kind,
            "spans": spans,
            "boundingRegions": [{"pageNumber": 1, "polygon": polygon}],
        }

    def raw(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "pages": [{"width": 612, "height": 792, "unit": "pixel", "lines": self.lines}],
            "tables": [self.table],
        }

    def indexes(self, text: str, row: int) -> list[int]:
        """Indexes of the words of the cell holding `text` in body row `row`."""
        cell = next(c for c in self.cells if c["rowIndex"] == row and c["content"] == text)
        span = cell["spans"][0]
        return [
            i
            for i, w in enumerate(self.words)
            if span["offset"] <= w.offset < span["offset"] + span["length"]
        ]

    def annotations(self) -> list[Annotation]:
        """One annotation per body cell with text, reading exactly what DI read."""
        result = []
        for cell in self.cells:
            if cell["rowIndex"] == 0 or not cell["content"]:
                continue
            indexes = self.indexes(cell["content"], cell["rowIndex"])
            words = [self.words[i] for i in indexes]
            box = Box(
                x0=min(w.box.x0 for w in words),
                y0=min(w.box.y0 for w in words),
                x1=max(w.box.x1 for w in words),
                y1=max(w.box.y1 for w in words),
            )
            result.append(
                Annotation(
                    id=f"{cell['rowIndex']:02d}{cell['columnIndex']:02d}".ljust(24, "0"),
                    page=1,
                    box=box,
                    polygon=quad(box.x0, box.y0, box.x1, box.y1),
                    word_indexes=indexes,
                    ocr_text=cell["content"],
                    text=cell["content"],
                    kind="text",
                    grounded=True,
                    reasons=[],
                )
            )
        return result


ROWS = [
    ("Cover sheet", "B", "i, ii"),
    ("Part one", "A", "1A"),
    ("First item", "A", "3"),
    ("Second item", "N/A", "29."),
]


def reasons(annotations: list[Annotation], text: str) -> list[str]:
    return next(a.reasons for a in annotations if a.text == text)


def test_a_titled_table_with_a_page_column_is_a_table_of_contents() -> None:
    toc = find_table_of_contents(Page(ROWS).raw(), GEOM)
    assert toc is not None
    assert toc.roles == {0: "description", 1: "revision", 2: "page"}


@pytest.mark.parametrize(
    "page",
    [
        Page(ROWS, title="Calculation sheet"),
        Page(ROWS, title_inside=True),  # a body row naming a table of contents does not count
        Page(ROWS, headers=("DESCRIPTION", "REV.", "SHEET")),
    ],
    ids=["no title", "title after the table", "no page column"],
)
def test_other_pages_get_no_profile(page: Page) -> None:
    assert find_table_of_contents(page.raw(), GEOM) is None
    annotations = page.annotations()
    assert apply_profile(annotations, page.words, page.raw(), GEOM, Settings()) == {}
    assert all(not a.reasons for a in annotations)


def test_readings_are_placed_by_word_span_and_ink_by_the_cell_around_it() -> None:
    page = Page(ROWS)
    toc = find_table_of_contents(page.raw(), GEOM)
    assert toc is not None
    far = Box(x0=0, y0=0, x1=1, y1=1)  # word placement ignores the box
    assert place(toc, page.words, page.indexes("Part one", 2), far) == Placement(2, "description")
    assert place(toc, page.words, page.indexes("1A", 2), far) == Placement(2, "page")
    # Words of two cells: not placed.
    mixed = page.indexes("Part one", 2) + page.indexes("A", 2)
    assert place(toc, page.words, mixed, far) is None
    # Ink with no DI word: the cell around its centre.
    assert place(toc, page.words, [], Box(x0=430, y0=137, x1=440, y1=147)) == Placement(
        3, "revision"
    )
    # Outside the table body (the title, the header row): not placed.
    assert place(toc, page.words, [], Box(x0=430, y0=62, x1=440, y1=72)) is None
    assert place(toc, page.words, [0], far) is None  # the title's first word


def test_hints_are_a_fixed_vocabulary_that_never_asks_to_fit_the_pattern() -> None:
    assert hint(None) is None
    for role, text in HINTS.items():
        assert hint(Placement(1, role)) == text
        assert "transcribe exactly what is inside the red rectangle" in text
        assert "answer empty when there is no writing" in text


def test_rows_hold_annotation_ids_with_indent_levels() -> None:
    page = Page(ROWS)
    annotations = page.annotations()
    layout = apply_profile(annotations, page.words, page.raw(), GEOM, Settings())
    assert layout["page_type"] == TABLE_OF_CONTENTS
    by_id = {a.id: a.text for a in annotations}
    rows = [
        (r["row"], [by_id[i] for i in r["description"]], [by_id[i] for i in r["page"]])
        for r in layout["rows"]
    ]
    assert rows == [
        (1, ["Cover sheet"], ["i, ii"]),
        (2, ["Part one"], ["1A"]),
        (3, ["First item"], ["3"]),
        (4, ["Second item"], ["29."]),
    ]
    # Every description starts at the same left edge here: one level.
    assert {r["level"] for r in layout["rows"]} == {0}


def test_valid_cells_raise_no_flag() -> None:
    page = Page(ROWS)
    annotations = page.annotations()
    apply_profile(annotations, page.words, page.raw(), GEOM, Settings())
    assert all(not a.reasons for a in annotations)


def test_rule_breaks_are_flagged_and_the_text_is_kept() -> None:
    page = Page(
        [
            ("Cover sheet", "AB", "1"),
            ("Part one", "A", "IA"),
            ("First item", "A", "12"),
            ("Second item", "A", "7"),
        ]
    )
    annotations = page.annotations()
    apply_profile(annotations, page.words, page.raw(), GEOM, Settings())
    assert reasons(annotations, "AB") == [REASON_REVISION]
    assert reasons(annotations, "IA") == [REASON_PAGE]
    assert reasons(annotations, "7") == [REASON_PAGE_ORDER]
    assert reasons(annotations, "12") == []
    assert {a.text for a in annotations} >= {"AB", "IA", "7"}


def test_two_readings_in_one_revision_cell_are_both_flagged() -> None:
    page = Page(ROWS)
    annotations = page.annotations()
    first = next(a for a in annotations if a.text == "B")
    second = first.model_copy(
        update={"id": "f" * 24, "box": Box(x0=460, y0=88, x1=470, y1=103), "word_indexes": []}
    )
    # The ink spot is inside the same cell as the first reading.
    second.reasons = []
    annotations.append(second)
    apply_profile(annotations, page.words, page.raw(), GEOM, Settings())
    assert first.reasons == second.reasons == [REASON_REVISION_SPLIT]


def test_indent_levels_follow_the_left_edges() -> None:
    page = Page(ROWS)
    annotations = page.annotations()
    for a in annotations:
        if a.text in ("First item", "Second item"):
            a.box = Box(x0=a.box.x0 + 20, y0=a.box.y0, x1=a.box.x1 + 20, y1=a.box.y1)
    layout = apply_profile(annotations, page.words, page.raw(), GEOM, Settings())
    assert [r["level"] for r in layout["rows"]] == [0, 0, 1, 1]
