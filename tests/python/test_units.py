"""Handwriting units for the vision pass, and readings bound to DI words by index."""

import numpy as np
import pytest
from PIL import Image

from handwritten_docs.config import Settings
from handwritten_docs.extraction import reconcile
from handwritten_docs.models import UNREADABLE, Box, Geometry, Proposal, VisionResult, Word
from handwritten_docs.units import Unit, band_image, line_units

GEOM = Geometry(page=1, media=(0, 0, 200, 100), crop=(0, 0, 200, 100), rotation=0,
                width=200, height=100)  # fmt: skip


def word(text: str, offset: int, box: Box, handwritten: bool = True) -> Word:
    return Word(text=text, box=box, confidence=0.9, offset=offset, length=len(text),
                handwritten=handwritten, style_confidence=0.9)  # fmt: skip


# "Name: Ann Lee" on one line, the label printed; "42" on a second line; "x" in no line.
WORDS = [
    word("Name:", 0, Box(x0=10, y0=10, x1=40, y1=20), handwritten=False),
    word("Ann", 6, Box(x0=45, y0=9, x1=70, y1=21)),
    word("Lee", 10, Box(x0=75, y0=10, x1=95, y1=22)),
    word("42", 14, Box(x0=45, y0=40, x1=60, y1=52)),
    word("x", 17, Box(x0=150, y0=70, x1=156, y1=80)),
]
RAW = {
    "pages": [
        {
            "lines": [
                {"content": "Name: Ann Lee", "spans": [{"offset": 0, "length": 13}]},
                {"content": "42", "spans": [{"offset": 14, "length": 2}]},
            ]
        }
    ]
}


def test_line_units_bind_every_word_once_in_reading_order() -> None:
    units = line_units(RAW, WORDS)
    assert [(u.id, u.word_indexes) for u in units] == [
        ("L001", [0, 1, 2]),  # a word DI labels printed is read too
        ("L002", [3]),
        ("L003", [4]),  # a word in no DI line still gets read
    ]
    assert units[0].box == Box(x0=10, y0=9, x1=95, y1=22)


def test_band_is_full_width_with_the_unit_marked_outside_its_ink() -> None:
    image = Image.new("RGB", (400, 200), "white")  # 2 pixels per point
    unit = Unit(id="L001", box=Box(x0=45, y0=40, x1=60, y1=52), word_indexes=[3])
    band = band_image(image, GEOM, unit, margin_points=10, padding_points=2, line_points=1)
    assert band.size == (400, 2 * (62 - 30))
    pixels = np.asarray(band)
    red = (pixels[:, :, 0] == 255) & (pixels[:, :, 1] == 0)
    ys, xs = np.nonzero(red)
    # The rectangle starts 2 points (4 pixels) outside the unit box, never on it.
    assert (xs.min(), xs.max()) == (2 * 43, 2 * 62 - 1)
    assert (ys.min(), ys.max()) == (2 * (38 - 30), 2 * (54 - 30) - 1)
    inside = red[2 * (40 - 30) : 2 * (52 - 30), 2 * 45 : 2 * 60]
    assert not inside.any()


def proposal(pid: str, indexes: list[int], text: str = "Ann Lee") -> Proposal:
    return Proposal(id=pid, box=Box(x0=45, y0=9, x1=95, y1=22), text=text, kind="text",
                    uncertainty=[], word_indexes=indexes)  # fmt: skip


def result(*proposals: Proposal) -> VisionResult:
    return VisionResult(status="complete", proposals=list(proposals), protected=[],
                        model="synthetic", prompt_version=Settings().prompt_version)  # fmt: skip


def test_a_reading_is_bound_to_its_words_even_when_boxes_overlap_others() -> None:
    # The box also overlaps the printed label's neighbourhood; only the indexes count.
    annotations = reconcile(WORDS, result(proposal("L001", [1, 2])), GEOM, Settings())
    first = annotations[0]
    assert first.word_indexes == [1, 2] and first.ocr_text == "Ann Lee" and first.grounded
    assert "DI/vision transcription disagreement" not in first.reasons


@pytest.mark.parametrize(
    "proposals",
    [
        [proposal("L001", [1, 1])],  # repeated
        [proposal("L001", [9])],  # out of range
        [proposal("L001", [1, 2]), proposal("L002", [2], "Lee")],  # claimed twice
    ],
)
def test_invalid_or_shared_word_indexes_are_rejected(proposals: list[Proposal]) -> None:
    with pytest.raises(ValueError, match="word indexes"):
        reconcile(WORDS, result(*proposals), GEOM, Settings())


def test_a_reading_of_printed_labelled_words_stays_review_only() -> None:
    annotations = reconcile(WORDS, result(proposal("L001", [0, 1, 2], "Name: Ann Lee")),
                            GEOM, Settings())  # fmt: skip
    first = annotations[0]
    assert first.word_indexes == [0, 1, 2] and first.grounded is False
    assert "Document Intelligence labels this text printed" in first.reasons


def test_an_unreadable_reading_keeps_di_text_with_its_own_reason() -> None:
    unreadable = Proposal(id="L001", box=Box(x0=45, y0=9, x1=95, y1=22), text="", kind="unknown",
                          uncertainty=[UNREADABLE], word_indexes=[1, 2], empty=True)  # fmt: skip
    first = reconcile(WORDS, result(unreadable), GEOM, Settings())[0]
    assert first.text == "Ann Lee" and UNREADABLE in first.reasons
    assert "vision saw no handwriting where Document Intelligence read text" not in first.reasons


def test_an_empty_reading_has_no_text_and_text_is_never_empty() -> None:
    with pytest.raises(ValueError):
        Proposal(id="L001", box=Box(x0=0, y0=0, x1=1, y1=1), text="A", kind="text",
                 uncertainty=[], word_indexes=[1], empty=True)  # fmt: skip
    with pytest.raises(ValueError):
        Proposal(id="L001", box=Box(x0=0, y0=0, x1=1, y1=1), text=" ", kind="text",
                 uncertainty=[], word_indexes=[1])  # fmt: skip
