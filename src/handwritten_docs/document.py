"""One text version per page, across runs: the document the side-by-side reader shows.

Finished recognition runs of one PDF become a folder: `document.json` (title and page list), and
per page an image and one JSON file with every line, its place, both readings and its status.
Offline: no service is called and a run is never changed. The folder holds document text: keep it
in ignored `local-data/`.

A run is accepted on its source, its evidence and the page geometry, not on library versions: a
package upgrade must not stop a recorded run from being shown (ADR 0003). Export keeps its own,
stricter gate.
"""

import logging
import math
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from .compare import overlap, reported_model
from .config import DocumentSettings, Settings
from .extraction import NO_VISION_READING_REASONS, polygon_box
from .layout import cells_of
from .models import Analysis, Annotation, Box, Geometry, PageAnalysis, Record, VisionResult
from .pdf import geometry, open_pdf, render
from .pipeline import protect_output
from .repeats import flag_repeats
from .storage import digest, file_hash, read_json, select_pages, write_json

LOGGER = logging.getLogger(__name__)

DOCUMENT_FILE = "document.json"
REPEATS_FILE = "repeats.json"
RUNS_FOLDER = "runs"  # where the batch stage (batch.py) puts one finished run per page
SHORT_ID = 7  # characters of a run ID shown to a person and enough to name it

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

    `id` is given once and kept in the page file for as long as the page keeps its run.
    """

    id: str = Field(pattern=r"^[a-f0-9]{24}$")
    annotation_id: str = Field(pattern=r"^[a-f0-9]{24}$")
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

    @model_validator(mode="after")
    def signed(self) -> "Line":
        if (self.status == REVIEWED) != bool(self.reviewer.strip() and self.reviewed_at.strip()):
            raise ValueError("a reviewed line, and only that, names its reviewer and time")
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
    # Grows by one at each change, so a save made from an older version can be refused (#69).
    version: int = Field(default=1, ge=1)
    run: RunReference
    word_count: int = Field(ge=0)
    lines: list[Line]

    @model_validator(mode="after")
    def whole_page(self) -> "PageText":
        ids = [line.id for line in self.lines]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate line IDs")
        if sorted(i for line in self.lines for i in line.word_indexes) != list(
            range(self.word_count)
        ):
            raise ValueError("every word read on the page must be in exactly one line")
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


@dataclass(frozen=True)
class FinishedRun:
    analysis: Analysis
    reference: RunReference
    # Source page number to its evidence entry.
    evidence: dict[int, dict[str, Any]]


def page_file(folder: Path, page: int) -> Path:
    return folder / "pages" / f"{page:04d}.json"


def image_file(folder: Path, page: int) -> Path:
    return folder / "pages" / f"{page:04d}.png"


def load_document(folder: Path, limit: int) -> Document:
    return Document.model_validate(read_json(folder / DOCUMENT_FILE, limit))


def load_page(folder: Path, document: Document, page: int, limit: int) -> PageText | None:
    """The text of a page, or None when no run has read it yet."""
    if not 1 <= page <= len(document.pages):
        raise DocumentError(f"the document has no page {page}")
    if not document.pages[page - 1].read:
        return None
    return _read_page(folder, document.source_sha256, page, limit)


def load_repeats(folder: Path, document: Document, limit: int) -> dict[str, list[str]]:
    """The lines the repeated-word check flags across the document, with the spellings offered."""
    path = folder / REPEATS_FILE
    if not path.exists():
        return {}  # a document built before the check covered every page
    flags = RepeatFlags.model_validate(read_json(path, limit))
    if flags.source_sha256 != document.source_sha256:
        raise DocumentError("the repeated-word file belongs to another PDF")
    return flags.lines


def document_repeats(pages: list[PageText], settings: Settings) -> dict[str, list[str]]:
    """The repeated-word check (repeats.py) over every page; a reviewed line is never flagged."""
    lines = [(page.page, line) for page in pages for line in page.lines]
    items = [
        Annotation(
            id=line.id,
            page=number,
            box=line.box,
            polygon=[],
            word_indexes=[],
            ocr_text=line.di_text,
            text=line.text,
            kind="unknown",
            grounded=False,
            # An item without a vision reading confirms nothing.
            reasons=[reason for reason in line.reasons if reason in NO_VISION_READING_REASONS],
        )
        for number, line in lines
    ]
    flag_repeats(items, settings)
    return {
        item.id: item.alternatives
        for item, (_, line) in zip(items, lines, strict=True)
        if item.alternatives and line.status != REVIEWED
    }


def expand_runs(folders: list[Path]) -> list[Path]:
    """A folder of the batch stage stands for the finished runs in it, one per page."""
    expanded: list[Path] = []
    for folder in folders:
        if (folder / RUNS_FOLDER).is_dir():
            found = sorted(p.parent for p in (folder / RUNS_FOLDER).glob("*/analysis.json"))
            if not found:
                raise DocumentError("a folder of batch runs holds no finished page")
            expanded += found
        else:
            expanded.append(folder)
    return expanded


def _read_page(folder: Path, source_sha256: str, page: int, limit: int) -> PageText:
    text = PageText.model_validate(read_json(page_file(folder, page), limit))
    if text.page != page or text.source_sha256 != source_sha256:
        raise DocumentError(f"the file of page {page} belongs to another page or PDF")
    return text


def load_finished_run(folder: Path, source_sha256: str, limit: int) -> FinishedRun:
    """A run's `analysis.json` with the `evidence.json` it was made from, checked by digest."""
    analysis = Analysis.model_validate(read_json(folder / "analysis.json", limit))
    short = analysis.run_id[:SHORT_ID]
    if analysis.source_sha256 != source_sha256:
        raise DocumentError(f"run {short} was made from another PDF")
    evidence = read_json(folder / "evidence.json", limit)
    if digest(evidence) != analysis.evidence_sha256:
        raise DocumentError(f"run {short} was made from other evidence than its evidence.json")
    provenance = evidence["provenance"]
    vision = provenance.get("vision", {})
    return FinishedRun(
        analysis=analysis,
        reference=RunReference(
            run_id=analysis.run_id,
            evidence_sha256=analysis.evidence_sha256,
            vision_model=vision.get("model_profile") or reported_model(vision) or "not recorded",
            recognition_profile=provenance.get("recognition", {}).get("profile", "not recorded"),
        ),
        evidence={entry["source_page"]: entry for entry in evidence["pages"]},
    )


def vision_reading(
    annotation: Annotation, vision: VisionResult, spot_overlap: float
) -> str | None:
    """What the vision model itself answered for a line, never Document Intelligence's text.

    An analysis keeps DI's text where the model saw nothing, so the answer comes from the
    evidence. Words bind it exactly. Ink DI did not read is found again by the analysis, on a
    coarser image than the model was shown, so its box is close to the model's, not equal.
    """
    if annotation.word_indexes:
        answers = [p for p in vision.proposals if p.word_indexes == annotation.word_indexes]
    else:
        near = [
            (overlap(annotation.box, p.box), index, p)
            for index, p in enumerate(vision.proposals)
            if not p.word_indexes
        ]
        answers = [p for share, _, p in sorted(near, reverse=True)[:1] if share >= spot_overlap]
    if not answers:
        return None
    return "" if answers[0].empty else answers[0].text


def _center(box: Box) -> tuple[float, float]:
    return (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2


def _cell(table: int, raw: dict[str, Any]) -> Cell:
    return Cell(
        table=table,
        row=raw["rowIndex"],
        column=raw["columnIndex"],
        row_span=raw.get("rowSpan", 1),
        column_span=raw.get("columnSpan", 1),
    )


def line_cells(annotation: Annotation, page: PageAnalysis, raw: dict[str, Any]) -> list[Cell]:
    """The table cells of a line: by its words' spans; for ink DI did not read, by its centre."""
    tables = raw.get("tables", [])
    if annotation.word_indexes:
        found = {
            (table, cell["rowIndex"], cell["columnIndex"]): _cell(table, cell)
            for index in annotation.word_indexes
            for table, entry in enumerate(tables)
            for cell in cells_of(entry, page.words[index])
        }
        return [found[key] for key in sorted(found)]
    sx = page.geometry.width / raw["pages"][0]["width"]
    sy = page.geometry.height / raw["pages"][0]["height"]
    x, y = _center(annotation.box)
    for table, entry in enumerate(tables):
        for cell in entry.get("cells", []):
            for region in cell.get("boundingRegions", []):
                box = polygon_box(region["polygon"], sx, sy)
                if box.x0 <= x <= box.x1 and box.y0 <= y <= box.y1:
                    return [_cell(table, cell)]
    return []


OrderKey = tuple[float, ...]


def _line_before(spot: Box, others: list[tuple[OrderKey, Box]]) -> OrderKey | None:
    """The line a reader meets just before a spot: left of it on its row, else the closest
    above it."""
    _, y = _center(spot)
    beside = [(box.x0, key) for key, box in others if box.y0 <= y <= box.y1 and box.x0 < spot.x0]
    if beside:
        return max(beside)[1]
    above = [
        (
            math.hypot(max(0.0, box.x0 - spot.x1, spot.x0 - box.x1), max(0.0, spot.y0 - box.y1)),
            key,
        )
        for key, box in others
        if _center(box)[1] < y
    ]
    return min(above)[1] if above else None


def _rows(spots: list[Line]) -> dict[str, int]:
    """A row number per spot, so marks side by side are read left to right despite small
    differences in height."""
    rows: dict[str, int] = {}
    row, bottom = -1, -math.inf
    for spot in sorted(spots, key=lambda line: _center(line.box)[1]):
        if _center(spot.box)[1] > bottom:
            row, bottom = row + 1, spot.box.y1
        rows[spot.id] = row
    return rows


def reading_order(lines: list[Line], page: PageAnalysis, raw: dict[str, Any]) -> list[Line]:
    """Document Intelligence's reading order, each table as one block, its cells row by row.

    A line across several cells is read in the first one. Ink DI did not read has no place in
    its order: it comes after the line just before it on the page, inside its own cell if any.
    """
    starts = [
        min((span["offset"] for span in table.get("spans", [])), default=math.inf)
        for table in raw.get("tables", [])
    ]
    outside = (math.inf,)  # a row no table has: text after the table's own cells

    def block(line: Line) -> OrderKey | None:
        if not line.cells:
            return None
        cell = line.cells[0]
        return (starts[cell.table], cell.table, cell.row, cell.column)

    placed: list[tuple[OrderKey, Line]] = []
    for line in lines:
        if line.word_indexes:
            offset = min(page.words[i].offset for i in line.word_indexes)
            cell = block(line)
            placed.append((((*cell, offset) if cell else (offset, -1, -1, -1, offset)), line))
    worded = list(placed)
    spots = [line for line in lines if not line.word_indexes]
    rows = _rows(spots)
    for line in spots:
        cell = block(line)
        if cell:
            before = _line_before(line.box, [(k, o.box) for k, o in worded if k[:4] == cell])
            key = before or (*cell, -1)
        else:
            before = _line_before(line.box, [(k, o.box) for k, o in worded])
            if before is None:
                key = (-1, -1, -1, -1, -1)
            elif before[1] < 0:
                key = before
            else:  # after the whole table, never between two of its cells
                key = (*before[:2], *outside, *outside, *outside)
        placed.append(((*key, 1, rows[line.id], line.box.x0), line))
    return [line for _, line in sorted(placed, key=lambda pair: pair[0])]


def build_page(run: FinishedRun, page: PageAnalysis, options: DocumentSettings) -> PageText:
    """Every line of a page from one run; refuses a page whose words are not all in one line."""
    number = page.geometry.page
    short = run.reference.run_id[:SHORT_ID]
    claims = Counter(i for a in page.annotations for i in a.word_indexes)
    missing = len(page.words) - len(claims)
    repeated = sum(count > 1 for count in claims.values())
    if missing or repeated:
        raise DocumentError(
            f"page {number} of run {short}: {missing} words are in no line and {repeated} in "
            "more than one; read the page again with the current version"
        )
    entry = run.evidence[number]
    vision = VisionResult.model_validate(entry["vision"])
    lines = [
        Line(
            id=digest([run.reference.run_id, number, annotation.id])[:24],
            annotation_id=annotation.id,
            box=annotation.box,
            kind=annotation.kind,
            text=annotation.text,
            di_text=annotation.ocr_text,
            vision_text=vision_reading(annotation, vision, options.spot_overlap),
            alternatives=annotation.alternatives,
            reasons=annotation.reasons,
            cells=line_cells(annotation, page, entry["di"]),
            word_indexes=annotation.word_indexes,
        )
        for annotation in page.annotations
    ]
    return PageText(
        source_sha256=run.analysis.source_sha256,
        page=number,
        run=run.reference,
        word_count=len(page.words),
        lines=reading_order(lines, page, entry["di"]),
    )


def parse_choices(values: list[str], page_count: int) -> dict[int, str]:
    """`--use <pages>=<run>` options: the run ID (or its first characters) named per page."""
    chosen: dict[int, str] = {}
    for value in values:
        pages, separator, run = value.partition("=")
        if not separator or len(run) < SHORT_ID:
            raise DocumentError(
                f"name a run as <pages>=<run>, with at least {SHORT_ID} characters of its ID"
            )
        try:
            numbers = select_pages(pages, page_count, page_count)
        except ValueError:
            raise DocumentError("the pages of --use are not pages of the document") from None
        for page in numbers:
            if chosen.setdefault(page, run) != run:
                raise DocumentError(f"two runs are named for page {page}")
    return chosen


def choose_runs(
    runs: list[FinishedRun], stored: dict[int, str], chosen: dict[int, str]
) -> dict[int, str]:
    """The run ID each page is taken from. Never picks between two runs by itself.

    `stored` holds the run of every page already in the document; it counts like a given run.
    """
    held: dict[int, set[str]] = {page: {run_id} for page, run_id in stored.items()}
    for run in runs:
        for page in run.analysis.pages:
            held.setdefault(page.geometry.page, set()).add(run.reference.run_id)
    if absent := sorted(set(chosen) - set(held)):
        raise DocumentError(f"a run is named for page {absent[0]}, which no run holds")
    result = {}
    for page, run_ids in sorted(held.items()):
        names = ", ".join(sorted(run_id[:SHORT_ID] for run_id in run_ids))
        if page in chosen:
            matches = [run_id for run_id in run_ids if run_id.startswith(chosen[page])]
            if len(matches) != 1:
                raise DocumentError(f"the run named for page {page} is not one of: {names}")
            result[page] = matches[0]
        elif len(run_ids) > 1:
            raise DocumentError(
                f"page {page} is in several runs ({names}); name the one to use, "
                f"for example --use {page}={min(run_ids)[:SHORT_ID]}"
            )
        else:
            result[page] = next(iter(run_ids))
    return result


def _page_image(
    source: Path, folder: Path, geom: Geometry, settings: Settings, known: str | None
) -> str:
    """The page's image and its digest; a file that still has its `known` digest is kept."""
    path = image_file(folder, geom.page)
    if known and path.exists() and file_hash(path) == known:
        return known
    image = render(source, geom, settings)
    temp = path.with_suffix(".png.tmp")
    try:
        image.save(temp, format="PNG")
    finally:
        image.close()
    os.replace(temp, path)
    return file_hash(path)


def build_document(
    source: Path,
    run_folders: list[Path],
    output: Path,
    settings: Settings,
    options: DocumentSettings,
    title: str | None = None,
    use: list[str] | None = None,
) -> Document:
    """Create a document folder, or add finished runs to it.

    Everything is checked before anything is written. `document.json` is written last, so a
    build cut short leaves the earlier list and is completed by running it again.
    """
    protect_output(source, output)
    reader = open_pdf(source, settings)
    page_count = len(reader.pages)
    source_sha256 = file_hash(source)
    limit = settings.max_json_bytes

    existing = load_document(output, limit) if (output / DOCUMENT_FILE).exists() else None
    if existing and existing.source_sha256 != source_sha256:
        raise DocumentError("the folder holds the document of another PDF")
    title = title or (existing.title if existing else None)
    if not title:
        raise DocumentError("a new document needs a title")
    dpi = options.image_dpi or (existing.image_dpi if existing else options.default_image_dpi)

    # From the files, not the list: a build cut short may have written a page it does not name.
    stored = {
        number: _read_page(output, source_sha256, number, limit)
        for number in range(1, page_count + 1)
        if page_file(output, number).exists()
    }
    runs = [load_finished_run(folder, source_sha256, limit) for folder in expand_runs(run_folders)]
    by_id = {run.reference.run_id: run for run in runs}
    for position, run in enumerate(runs, start=1):
        # So a run named in a refusal can be matched to its --run option; never the folder name.
        LOGGER.info(
            "Run %d of %d is %s: %s, %s, pages %s",
            position,
            len(runs),
            run.reference.run_id[:SHORT_ID],
            run.reference.vision_model,
            run.reference.recognition_profile,
            ", ".join(str(p.geometry.page) for p in run.analysis.pages),
        )
    selected = choose_runs(
        runs,
        {number: text.run.run_id for number, text in stored.items()},
        parse_choices(use or [], page_count),
    )

    geometries = {number: geometry(reader, number) for number in range(1, page_count + 1)}
    changed: list[PageText] = []
    for number, run_id in selected.items():
        old = stored.get(number)
        if old and old.run.run_id == run_id:
            continue  # the stored page is kept as it is, with its line IDs
        if old and any(line.status == REVIEWED for line in old.lines):
            raise DocumentError(
                f"page {number} has reviewed lines; moving them to another run comes with #69"
            )
        run = by_id[run_id]
        page = next(p for p in run.analysis.pages if p.geometry.page == number)
        if page.geometry != geometries[number]:
            raise DocumentError(f"page {number} of run {run_id[:SHORT_ID]} has another geometry")
        text = build_page(run, page, options)
        changed.append(text.model_copy(update={"version": old.version + 1}) if old else text)

    (output / "pages").mkdir(parents=True, exist_ok=True)
    known = (
        {entry.page: entry.image_sha256 for entry in existing.pages}
        if existing and existing.image_dpi == dpi
        else {}
    )
    rendering = settings.model_copy(update={"dpi": dpi})
    entries = [
        PageEntry(
            page=number,
            width=geom.width,
            height=geom.height,
            image_sha256=_page_image(source, output, geom, rendering, known.get(number)),
            read=number in selected,
        )
        for number, geom in geometries.items()
    ]
    for text in changed:
        write_json(page_file(output, text.page), text)
    texts = stored | {text.page: text for text in changed}
    repeats = document_repeats([texts[number] for number in sorted(texts)], settings)
    write_json(output / REPEATS_FILE, RepeatFlags(source_sha256=source_sha256, lines=repeats))
    document = Document(source_sha256=source_sha256, title=title, image_dpi=dpi, pages=entries)
    write_json(output / DOCUMENT_FILE, document)
    LOGGER.info(
        "Document: %d pages, %d read, %d written now with %d lines; repeated-word check "
        "over all of them: %d flagged",
        page_count,
        len(selected),
        len(changed),
        sum(len(text.lines) for text in changed),
        len(repeats),
    )
    return document
