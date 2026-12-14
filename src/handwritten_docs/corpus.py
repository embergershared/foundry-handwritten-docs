"""Offline knowledge records: the approved readings of one analysed PDF, and its printed text.

The live index stage (index.py) embeds and uploads these records; this module makes no
network call. Only a decision a person approved, whose binding still matches its reading,
becomes a handwriting record, so the index never holds a reading nobody checked. Printed
text from Document Intelligence goes in too, tagged as not reviewed.
"""

import io
from pathlib import Path
from typing import Literal

from PIL import Image
from pydantic import Field

from .config import CorpusSettings, Settings
from .models import Analysis, Box, PageAnalysis, Record, Review, Word
from .pdf import render
from .pipeline import bound_annotations, checked_decisions
from .storage import digest

APPROVED = "handwriting-approved"
PRINTED = "printed-unreviewed"
Origin = Literal["handwriting-approved", "printed-unreviewed"]


class CorpusRecord(Record):
    """One searchable record. `content_sha256` changes whenever anything uploaded would."""

    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    page: int = Field(ge=1)
    origin: Origin
    annotation_id: str | None
    kind: str
    text: str = Field(min_length=1)
    box: Box
    reviewed_at: str
    crop_sha256: str | None
    content_sha256: str


def record_key(source_sha256: str, *parts: object) -> str:
    """Deterministic: a rerun overwrites the same documents instead of adding copies."""
    return digest([source_sha256, *parts])


def _record(crop: bytes | None, **fields: object) -> CorpusRecord:
    crop_sha256 = digest(crop.hex()) if crop is not None else None
    content = digest({k: v for k, v in fields.items() if k != "key"} | {"crop": crop_sha256})
    return CorpusRecord(**fields, crop_sha256=crop_sha256, content_sha256=content)


def _utf8(text: str) -> int:
    return len(text.encode("utf-8"))


def crop_png(image: Image.Image, page: PageAnalysis, box: Box, padding: float) -> bytes:
    """The reading's box plus a margin, from a page render; PNG, so nothing is recompressed."""
    geom = page.geometry
    padded = Box(
        x0=max(0, box.x0 - padding),
        y0=max(0, box.y0 - padding),
        x1=min(geom.width, box.x1 + padding),
        y1=min(geom.height, box.y1 + padding),
    )
    crop = image.crop(geom.pixels(padded, image.size))
    buffer = io.BytesIO()
    crop.save(buffer, format="PNG")
    crop.close()
    return buffer.getvalue()


def printed_words(page: PageAnalysis) -> list[Word]:
    """Words DI read as print and no annotation covers: never a handwritten reading.

    A handwritten word, or one inside any annotation (pending and rejected ones included),
    stays out, so unreviewed handwriting never reaches the index as printed text.
    """
    covered = {i for a in page.annotations for i in a.word_indexes}
    return [
        word
        for index, word in enumerate(page.words)
        if not word.handwritten and index not in covered and word.text.strip()
    ]


def printed_chunks(words: list[Word], max_bytes: int) -> list[list[Word]]:
    """Words in reading order, cut so each chunk's text stays under `max_bytes`."""
    chunks: list[list[Word]] = []
    current: list[Word] = []
    for word in words:
        if _utf8(word.text) > max_bytes:
            raise ValueError("a printed word is longer than the embedding input limit")
        if current and _utf8(" ".join(w.text for w in [*current, word])) > max_bytes:
            chunks.append(current)
            current = []
        current.append(word)
    if current:
        chunks.append(current)
    return chunks


def build_corpus(
    source: Path,
    analysis: Analysis,
    review: Review,
    settings: Settings,
    corpus: CorpusSettings,
) -> list[tuple[CorpusRecord, bytes | None]]:
    """Every record of the document with its crop (PNG bytes, or None for printed text).

    Fails like export on a changed source, configuration, analysis or stale approval.
    """
    decisions = checked_decisions(source, analysis, review, settings)
    entries: list[tuple[CorpusRecord, bytes | None]] = []
    for page in analysis.pages:
        image = render(source, page.geometry, settings)
        try:
            bound = bound_annotations(analysis, page, image, decisions, settings)
        finally:
            image.close()
        approved = [
            (annotation, decision)
            for annotation, decision, _ in bound
            if decision.state == "approved" and decision.text.strip()
        ]
        if approved:
            fine = render(
                source, page.geometry, settings.model_copy(update={"dpi": corpus.crop_dpi})
            )
            try:
                for annotation, decision in approved:
                    if _utf8(decision.text) > corpus.max_text_bytes:
                        raise ValueError(
                            "an approved reading is longer than the embedding input limit"
                        )
                    crop = crop_png(fine, page, annotation.box, corpus.crop_padding_points)
                    entries.append(
                        (
                            _record(
                                crop,
                                key=record_key(
                                    analysis.source_sha256, "annotation", annotation.id
                                ),
                                source_sha256=analysis.source_sha256,
                                page=page.geometry.page,
                                origin=APPROVED,
                                annotation_id=annotation.id,
                                kind=annotation.kind,
                                text=decision.text,
                                box=annotation.box,
                                reviewed_at=decision.reviewed_at,
                            ),
                            crop,
                        )
                    )
            finally:
                fine.close()
        for index, chunk in enumerate(printed_chunks(printed_words(page), corpus.max_text_bytes)):
            box = Box(
                x0=min(w.box.x0 for w in chunk),
                y0=min(w.box.y0 for w in chunk),
                x1=max(w.box.x1 for w in chunk),
                y1=max(w.box.y1 for w in chunk),
            )
            entries.append(
                (
                    _record(
                        None,
                        key=record_key(
                            analysis.source_sha256, "printed", page.geometry.page, index
                        ),
                        source_sha256=analysis.source_sha256,
                        page=page.geometry.page,
                        origin=PRINTED,
                        annotation_id=None,
                        kind="text",
                        text=" ".join(w.text for w in chunk),
                        box=box,
                        reviewed_at="",
                    ),
                    None,
                )
            )
    return entries
