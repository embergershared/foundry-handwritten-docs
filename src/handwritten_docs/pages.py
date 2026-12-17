"""The reader's document folder: what its files hold, and how they are read.

`document.json` (title and page list), and per page an image and one JSON file with every line.
`document.py` builds it, `saves.py` keeps what people correct, `reader.py` shows it. Offline.
"""

import math
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .models import Box, Record
from .storage import read_json

DOCUMENT_FILE = "document.json"
REPEATS_FILE = "repeats.json"
SHORT_ID = 7  # characters of a run ID shown to a person and enough to name it
LINE_ID = r"^[a-f0-9]{24}$"

UNREVIEWED = "unreviewed"
REVIEWED = "reviewed"


class DocumentError(ValueError):
    """Safe to show and log: page numbers and short run IDs only, never text or file names."""


class Cell(Record):
    """A cell of a Document Intelligence table; `table` counts the page's tables from 0."""

    table: int = Field(ge=0)
    row: int = Field(ge=0)
    column: int = Field(ge=0)
    row_span: int = Field(default=1, ge=1)
    column_span: int = Field(default=1, ge=1)


class Line(Record):
    """One place on the page and its text.

    `id` is given once. It stays with the line when the page moves to another run and the line is
    found again there (saves.py), so links and the history follow it.
    """

    id: str = Field(pattern=LINE_ID)
    # The run's own ID of this line. None: a person drew the line, no run holds it.
    annotation_id: str | None = Field(pattern=LINE_ID)
    box: Box
    kind: str
    # Empty where there is ink nobody could read.
    text: str = Field(max_length=4000)
    # Empty where Document Intelligence read nothing.
    di_text: str
    # None: the vision model gave no reading here. Empty: it looked and saw no handwriting.
    vision_text: str | None
    alternatives: list[str]
    reasons: list[str]
    # Every cell its words fall in, in table order; usually none or one.
    cells: list[Cell]
    word_indexes: list[int]
    status: Literal["unreviewed", "reviewed"] = UNREVIEWED
    reviewer: str = Field(default="", max_length=100)
    reviewed_at: str = ""
    # The page version that last changed this line: a save made from an older one is refused.
    version: int = Field(default=1, ge=1)

    @property
    def drawn(self) -> bool:
        return self.annotation_id is None

    @model_validator(mode="after")
    def signed(self) -> "Line":
        if (self.status == REVIEWED) != bool(self.reviewer.strip() and self.reviewed_at.strip()):
            raise ValueError("a reviewed line, and only that, names its reviewer and time")
        if self.drawn and (self.status != REVIEWED or self.word_indexes):
            raise ValueError("a drawn line is reviewed and covers no word of a run")
        return self


class RunReference(Record):
    """The run a page's text comes from."""

    run_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    vision_model: str
    recognition_profile: str


class PageText(Record):
    """`pages/<page>.json`: the lines of one page, in reading order."""

    schema_version: Literal["1"] = "1"
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    page: int = Field(ge=1)
    # Grows by one at each change. An entry of the history with a higher one is not in this file
    # yet (saves.py).
    version: int = Field(default=1, ge=1)
    run: RunReference
    word_count: int = Field(ge=0)
    lines: list[Line]
    # Saved lines with no single place in this run, for a person to place (saves.py).
    unplaced: list[Line] = Field(default_factory=list)

    @model_validator(mode="after")
    def whole_page(self) -> "PageText":
        ids = [line.id for line in (*self.lines, *self.unplaced)]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate line IDs")
        if sorted(i for line in self.lines for i in line.word_indexes) != list(
            range(self.word_count)
        ):
            raise ValueError("every word read on the page must be in exactly one line")
        if any(line.status != REVIEWED for line in self.unplaced):
            raise ValueError("only a saved line waits for a place")
        return self


class PageEntry(Record):
    """A page of the list. `read` is False until a run holds it: it has an image, no text."""

    page: int = Field(ge=1)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    image_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    read: bool


class Document(Record):
    """`document.json`: the title and every page of the PDF, read or not."""

    schema_version: Literal["1"] = "1"
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    title: str = Field(min_length=1, max_length=300)
    image_dpi: int = Field(ge=72, le=300)
    pages: list[PageEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def every_page(self) -> "Document":
        if [entry.page for entry in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("the page list must hold every page once, in order")
        return self


class RepeatFlags(Record):
    """`repeats.json`: the repeated-word check across every page read so far.

    Worked out again at each build and kept apart from the page files, so a page added later never
    changes a page a person works on. It flags and offers spellings; it changes no text.
    """

    schema_version: Literal["1"] = "1"
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    # Line ID to the spellings offered.
    lines: dict[str, list[str]]


def page_file(folder: Path, page: int) -> Path:
    return folder / "pages" / f"{page:04d}.json"


def image_file(folder: Path, page: int) -> Path:
    return folder / "pages" / f"{page:04d}.png"


def load_document(folder: Path, limit: int) -> Document:
    return Document.model_validate(read_json(folder / DOCUMENT_FILE, limit))


def load_repeats(folder: Path, document: Document, limit: int) -> dict[str, list[str]]:
    """The lines the repeated-word check flags across the document, with the spellings offered."""
    path = folder / REPEATS_FILE
    if not path.exists():
        return {}  # a document built before the check covered every page
    flags = RepeatFlags.model_validate(read_json(path, limit))
    if flags.source_sha256 != document.source_sha256:
        raise DocumentError("the repeated-word file belongs to another PDF")
    return flags.lines


def read_page(folder: Path, source_sha256: str, page: int, limit: int) -> PageText:
    text = PageText.model_validate(read_json(page_file(folder, page), limit))
    if text.page != page or text.source_sha256 != source_sha256:
        raise DocumentError(f"the file of page {page} belongs to another page or PDF")
    return text


# Where a box stands on the page


def center(box: Box) -> tuple[float, float]:
    return (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2


OrderKey = tuple[float, ...]


def line_before(spot: Box, others: list[tuple[OrderKey, Box]]) -> OrderKey | None:
    """The line a reader meets just before a spot: left of it on its row, else the closest
    above it."""
    _, y = center(spot)
    beside = [(box.x0, key) for key, box in others if box.y0 <= y <= box.y1 and box.x0 < spot.x0]
    if beside:
        return max(beside)[1]
    above = [
        (
            math.hypot(max(0.0, box.x0 - spot.x1, spot.x0 - box.x1), max(0.0, spot.y0 - box.y1)),
            key,
        )
        for key, box in others
        if center(box)[1] < y
    ]
    return min(above)[1] if above else None
