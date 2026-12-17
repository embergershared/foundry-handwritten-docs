"""Page-type profiles: a page's known layout guides the vision pass and checks its readings.

Phase 1 knows one page type, the table of contents: a title above a Document Intelligence table
whose header row names a PAGE column. Each reading in the table is placed in its row and column
from DI's own cells (by word span; ink DI did not read, by the cell around its centre).

The profile never changes a reading. In the recognize stage it adds a context line to a unit's
request; in the analyze stage it puts the readings back together as rows and adds a review
reason to a reading that breaks the column's rule. Pure and offline: both stages import it.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

from .config import Settings
from .extraction import polygon_box
from .models import Annotation, Box, Geometry, Word

# Part of the recognize page key and of every page layout, so a change re-reads and re-checks.
PROFILE_VERSION = "toc-v2"
TABLE_OF_CONTENTS = "table_of_contents"
Role = Literal["description", "revision", "page"]

TITLE = re.compile(r"\b(?:TABLE\s+OF\s+CONTENTS|CONTENTS)\b")
HEADER_PAGE = re.compile(r"^(?:PAGES?|PG|PP)$")
HEADER_REVISION = re.compile(r"^REV(?:ISION)?S?$")
# "Not applicable", allowed in any checked column.
NOT_APPLICABLE = r"N/?A|-+"
# One revision letter.
REVISION_VALUE = re.compile(rf"^(?:[A-Z]|{NOT_APPLICABLE})$")
# A page number, a page number with a letter (1A), roman numerals, or a list of those; the
# writer's trailing dot is kept and allowed.
_PAGE_ITEM = r"(?:\d+[A-Z]?|[ivxlcdm]+|[IVXLCDM]+)\.?"
PAGE_VALUE = re.compile(rf"^(?:{_PAGE_ITEM}(?:\s*,\s*{_PAGE_ITEM})*|{NOT_APPLICABLE})$")
ARABIC = re.compile(r"^(\d+)")

# What a unit's request is told about where it sits: a fixed vocabulary, never DI's text.
_HINT_END = (
    " This only says where the item sits: transcribe exactly what is inside the red rectangle, "
    "even when it does not look like that, and answer empty when there is no writing."
)
HINTS: dict[Role, str] = {
    "description": (
        "The item is in the DESCRIPTION column of a table of contents, where cells usually "
        "hold a section title." + _HINT_END
    ),
    "revision": (
        "The item is in the REVISION column of a table of contents, where cells usually hold "
        "one revision letter." + _HINT_END
    ),
    "page": (
        "The item is in the PAGE column of a table of contents, where cells usually hold a page "
        "number." + _HINT_END
    ),
}

REASON_REVISION = "table of contents: a REVISION cell usually holds one letter"
REASON_REVISION_SPLIT = "table of contents: more than one reading in one REVISION cell"
REASON_PAGE = "table of contents: a PAGE cell usually holds a page number"
REASON_PAGE_ORDER = "table of contents: page number lower than in a row above"


@dataclass(frozen=True)
class Placement:
    row: int
    role: Role


@dataclass(frozen=True)
class TableOfContents:
    """The DI table of a table-of-contents page, its column roles, and its cells' boxes."""

    table: dict[str, Any]
    roles: dict[int, Role]
    cells: list[tuple[dict[str, Any], Box]]


def _header(text: str) -> str:
    return re.sub(r"[^A-Z]", "", text.upper())


def find_table_of_contents(raw: dict[str, Any], geom: Geometry) -> TableOfContents | None:
    """The page's table of contents, or None for any other page.

    It needs a title line before the table in DI's reading order (a row of the table that
    mentions a table of contents does not count) and a header row naming a PAGE column.
    """
    page = raw["pages"][0]
    sx, sy = geom.width / page["width"], geom.height / page["height"]
    for table in raw.get("tables", []):
        spans = table.get("spans", [])
        if not spans:
            continue
        start = min(span["offset"] for span in spans)
        titled = any(
            TITLE.search(" ".join(line["content"].upper().split()))
            and all(span["offset"] < start for span in line.get("spans", []))
            for line in page.get("lines", [])
        )
        header = [
            cell
            for cell in table.get("cells", [])
            if cell.get("kind") == "columnHeader" or cell["rowIndex"] == 0
        ]
        roles: dict[int, Role] = {}
        for cell in header:
            name = _header(cell["content"])
            if HEADER_PAGE.match(name):
                roles[cell["columnIndex"]] = "page"
            elif HEADER_REVISION.match(name):
                roles[cell["columnIndex"]] = "revision"
            elif name:
                roles[cell["columnIndex"]] = "description"
        if not titled or "page" not in roles.values() or "description" not in roles.values():
            continue
        cells = [
            (cell, polygon_box(region["polygon"], sx, sy))
            for cell in table.get("cells", [])
            if cell not in header and cell["columnIndex"] in roles
            for region in cell.get("boundingRegions", [])
            if region["pageNumber"] == 1
        ]
        return TableOfContents(table=table, roles=roles, cells=cells)
    return None


def cells_of(table: dict[str, Any], word: Word) -> list[dict[str, Any]]:
    """The cells of a DI table whose spans hold a word."""
    return [
        cell
        for cell in table.get("cells", [])
        if any(
            span["offset"] <= word.offset
            and word.offset + word.length <= span["offset"] + span["length"]
            for span in cell.get("spans", [])
        )
    ]


def place(
    toc: TableOfContents, words: list[Word], word_indexes: list[int], box: Box
) -> Placement | None:
    """The row and column of a reading, or None outside the table's body.

    Words are placed by span; a reading whose words fall in different cells, or in the header,
    is not placed. Ink with no DI word is placed by the cell around its centre.
    """
    if word_indexes:
        found = set()
        for i in word_indexes:
            cells = cells_of(toc.table, words[i])
            if len(cells) != 1:
                return None
            found.add((cells[0]["rowIndex"], cells[0]["columnIndex"]))
        if len(found) != 1:
            return None
        row, column = found.pop()
        if not any(
            cell["rowIndex"] == row and cell["columnIndex"] == column for cell, _ in toc.cells
        ):
            return None
        return Placement(row=row, role=toc.roles[column])
    cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    for cell, cell_box in toc.cells:
        if cell_box.x0 <= cx <= cell_box.x1 and cell_box.y0 <= cy <= cell_box.y1:
            return Placement(row=cell["rowIndex"], role=toc.roles[cell["columnIndex"]])
    return None


def hint(placement: Placement | None) -> str | None:
    return HINTS[placement.role] if placement else None


def _levels(xs: list[float], indent_points: float) -> dict[float, int]:
    """Indent level of each left edge: a new level where the gap to the last exceeds the step."""
    levels: dict[float, int] = {}
    level, last = -1, None
    for x in sorted(set(xs)):
        if last is None or x - last > indent_points:
            level += 1
        levels[x] = level
        last = x
    return levels


def apply_profile(
    annotations: list[Annotation],
    words: list[Word],
    raw: dict[str, Any],
    geom: Geometry,
    settings: Settings,
) -> dict[str, Any]:
    """Rows of a table-of-contents page and its rule checks; {} for any other page.

    A reading that breaks its column's rule gets a review reason; its text is never changed.
    Rows hold annotation IDs, so a reviewer's correction is what the row shows.
    """
    toc = find_table_of_contents(raw, geom)
    if toc is None:
        return {}
    rows: dict[int, dict[Role, list[Annotation]]] = {}
    for annotation in annotations:
        placement = place(toc, words, annotation.word_indexes, annotation.box)
        if placement:
            rows.setdefault(placement.row, {}).setdefault(placement.role, []).append(annotation)
    edges = {
        row: min(a.box.x0 for a in cells["description"])
        for row, cells in rows.items()
        if cells.get("description")
    }
    levels = _levels(list(edges.values()), settings.toc_indent_points)
    highest: int | None = None
    result = []
    for row in sorted(rows):
        cells = {role: sorted(found, key=lambda a: a.box.x0) for role, found in rows[row].items()}
        revisions = cells.get("revision", [])
        for annotation in revisions:
            if len(revisions) > 1:
                annotation.reasons.append(REASON_REVISION_SPLIT)
            if not REVISION_VALUE.match(" ".join(annotation.text.split())):
                annotation.reasons.append(REASON_REVISION)
        for annotation in cells.get("page", []):
            text = " ".join(annotation.text.split())
            if not PAGE_VALUE.match(text):
                annotation.reasons.append(REASON_PAGE)
                continue
            number = ARABIC.match(text)
            if number:
                value = int(number.group(1))
                if highest is not None and value < highest:
                    annotation.reasons.append(REASON_PAGE_ORDER)
                highest = value if highest is None else max(highest, value)
        result.append(
            {
                "row": row,
                "level": levels.get(edges[row], 0) if row in edges else 0,
                **{role: [a.id for a in cells.get(role, [])] for role in HINTS},
            }
        )
    return {"page_type": TABLE_OF_CONTENTS, "profile_version": PROFILE_VERSION, "rows": result}
