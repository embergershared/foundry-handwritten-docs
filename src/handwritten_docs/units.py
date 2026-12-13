"""Units for the vision pass: DI lines and ink DI did not read, bound to DI words by index.

Each unit is read on its own, so its answer is tied to the DI words it covers by ID and index,
never by box overlap: line boxes on a dense page overlap the words of neighbouring lines.
"""

from dataclasses import dataclass, field
from typing import Any

from PIL import Image, ImageDraw

from .config import Settings
from .ink import unrecognized_ink
from .models import Box, Geometry, Word


@dataclass(frozen=True)
class Unit:
    id: str
    box: Box
    word_indexes: list[int] = field(default_factory=list)


def union(boxes: list[Box]) -> Box:
    return Box(
        x0=min(b.x0 for b in boxes),
        y0=min(b.y0 for b in boxes),
        x1=max(b.x1 for b in boxes),
        y1=max(b.y1 for b in boxes),
    )


def line_units(raw: dict[str, Any], words: list[Word]) -> list[Unit]:
    """One unit per DI line, whatever DI's handwriting label; a word in no line gets its own.

    A word belongs to the first line whose spans contain it. Every line is read: on a page
    written by hand, DI labels short marks (single letters, two-digit numbers) as printed at
    higher resolutions, and a pass over handwritten lines only would never read them.
    `reconcile` keeps a reading that covers printed-labelled words review-only.
    """
    claimed: set[int] = set()
    groups: list[list[int]] = []
    for line in raw["pages"][0].get("lines", []):
        indexes = [
            i
            for i, word in enumerate(words)
            if i not in claimed
            and any(
                span["offset"] <= word.offset
                and word.offset + word.length <= span["offset"] + span["length"]
                for span in line.get("spans", [])
            )
        ]
        if indexes:
            claimed.update(indexes)
            groups.append(indexes)
    groups += [[i] for i in range(len(words)) if i not in claimed]
    boxes = [union([words[i].box for i in group]) for group in groups]
    ordered = sorted(zip(boxes, groups, strict=True), key=lambda pair: (pair[0].y0, pair[0].x0))
    return [
        Unit(id=f"L{n:03d}", box=box, word_indexes=group)
        for n, (box, group) in enumerate(ordered, start=1)
    ]


def spot_units(
    image: Image.Image, geom: Geometry, words: list[Word], settings: Settings
) -> list[Unit]:
    """Ink no DI word covers (phase 1 detector), as units with no word to bind."""
    return [
        Unit(id=f"S{n:03d}", box=box)
        for n, box in enumerate(unrecognized_ink(image, geom, words, [], settings), start=1)
    ]


def band_image(
    image: Image.Image,
    geom: Geometry,
    unit: Unit,
    margin_points: float,
    padding_points: float,
    line_points: float,
) -> Image.Image:
    """The page's full-width row band around a unit, the unit marked by a red rectangle.

    The rectangle sits `padding_points` outside the unit box so it does not touch its ink.
    """
    band = Box(
        x0=0,
        y0=max(0.0, unit.box.y0 - margin_points),
        x1=geom.width,
        y1=min(geom.height, unit.box.y1 + margin_points),
    )
    x0, y0, x1, y1 = geom.pixels(band, image.size)
    crop = image.crop((x0, y0, x1, y1)).convert("RGB")
    target = Box(
        x0=max(0.0, unit.box.x0 - padding_points),
        y0=max(band.y0, unit.box.y0 - padding_points),
        x1=min(geom.width, unit.box.x1 + padding_points),
        y1=min(band.y1, unit.box.y1 + padding_points),
    )
    tx0, ty0, tx1, ty1 = geom.pixels(target, image.size)
    width = max(1, round(line_points * image.size[0] / geom.width))
    ImageDraw.Draw(crop).rectangle(
        (tx0 - x0, ty0 - y0, tx1 - x0 - 1, ty1 - y0 - 1), outline=(255, 0, 0), width=width
    )
    return crop
