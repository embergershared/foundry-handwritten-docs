"""Missed-ink detection on synthetic images and the synthetic PDF; never reads a real sample."""

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from handwritten_docs.config import Settings
from handwritten_docs.demo import generate
from handwritten_docs.export import export_pdf
from handwritten_docs.ink import unrecognized_ink
from handwritten_docs.models import Box, Geometry, Word
from handwritten_docs.pipeline import INK_REASON, analyze, create_review
from handwritten_docs.storage import read_json, write_json

GEOM = Geometry(page=1, media=(0, 0, 300, 400), crop=(0, 0, 300, 400), rotation=0,
                width=300, height=400)  # fmt: skip


def page(scale: float) -> Image.Image:
    """A 300 x 400 point page drawn at `scale` pixels per point, with known marks."""
    image = Image.new("RGB", (round(300 * scale), round(400 * scale)), "white")
    draw = ImageDraw.Draw(image)

    def stroke(points: list[tuple[float, float]], width: float = 1.2) -> None:
        draw.line([(x * scale, y * scale) for x, y in points], fill="black",
                  width=max(1, round(width * scale)))  # fmt: skip

    stroke([(40, 50), (45, 40), (50, 50)])  # a "word" that DI recognized
    stroke([(200, 100), (205, 88), (210, 100)])  # a letter DI missed
    stroke([(206, 96), (204, 96)])
    stroke([(100, 200), (100.6, 200)])  # a speck, below the minimum size
    stroke([(10, 300), (290, 300)])  # a rule across the page, too wide
    stroke([(150, 350), (155, 338), (160, 350)])  # a mark inside an excluded region
    return image


def word(box: Box) -> Word:
    return Word(text="w", box=box, confidence=1, offset=0, length=1, handwritten=True,
                style_confidence=1)  # fmt: skip


@pytest.mark.parametrize("scale", [2, 200 / 72, 300 / 72])
def test_unrecognized_ink_finds_only_the_missed_letter_at_any_resolution(scale: float) -> None:
    spots = unrecognized_ink(
        page(scale),
        GEOM,
        [word(Box(x0=38, y0=38, x1=52, y1=52))],
        [Box(x0=140, y0=330, x1=170, y1=360)],
        Settings(),
    )
    assert len(spots) == 1
    spot = spots[0]
    assert Box(x0=196, y0=84, x1=214, y1=104).contains(spot)
    assert spot.x1 - spot.x0 >= 8 and spot.y1 - spot.y0 >= 10


def test_no_spots_when_every_mark_is_covered_or_excluded() -> None:
    covered = [word(Box(x0=38, y0=38, x1=52, y1=52)), word(Box(x0=198, y0=86, x1=212, y1=102))]
    spots = unrecognized_ink(
        page(2), GEOM, covered, [Box(x0=140, y0=330, x1=170, y1=360)], Settings()
    )
    assert spots == []


def test_missed_handwriting_becomes_a_pending_review_item_without_text(tmp_path: Path) -> None:
    source, evidence_path = generate(tmp_path / "input")
    evidence = read_json(evidence_path, 1_000_000)
    entry = evidence["pages"][0]
    # Document Intelligence and the vision model both "miss" the handwritten "42 mm".
    entry["di"]["pages"][0]["words"] = [
        w for w in entry["di"]["pages"][0]["words"] if w["content"] != "42 mm"
    ]
    entry["vision"]["proposals"] = [
        p for p in entry["vision"]["proposals"] if p["text"] != "42 mm"
    ]
    # Readings bind to DI words by index: the words after the removed one move up by one.
    entry["vision"]["proposals"][1]["word_indexes"] = [2]
    write_json(evidence_path, evidence)
    settings = Settings()
    output = tmp_path / "run"
    analysis = analyze(source, evidence_path, output, "1", settings)
    spots = [a for a in analysis.pages[0].annotations if INK_REASON in a.reasons]
    assert spots, "the missed handwriting must be flagged"
    for spot in spots:
        assert spot.text == "" and spot.ocr_text == "" and spot.word_indexes == []
        assert spot.grounded is False
        assert Box(x0=40, y0=120, x1=160, y1=160).contains(spot.box)
    review = create_review(source, analysis, output, settings)
    ids = {s.id for s in spots}
    assert all(d.state == "pending" for d in review.decisions if d.annotation_id in ids)
    manifest = export_pdf(source, analysis, review, output, settings)
    assert manifest["counts"]["replaced"] == 0
