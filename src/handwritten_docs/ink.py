"""Ink that Document Intelligence did not turn into words: deterministic, local, review-only."""

import math
from collections import deque

import numpy as np
from PIL import Image

from .config import Settings
from .models import Box, Geometry, Word


def centred_in(box: Box, region: Box) -> bool:
    """The same spot found at another dpi differs by a pixel or two: compare by its centre."""
    x, y = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
    return region.x0 <= x <= region.x1 and region.y0 <= y <= region.y1


def unrecognized_ink(
    image: Image.Image,
    geom: Geometry,
    words: list[Word],
    exclude: list[Box],
    settings: Settings,
) -> list[Box]:
    """Connected ink outside every DI word box, as display-point boxes in reading order.

    A spot is only a pointer for the reviewer ("something is written here"); it never
    carries a value. Spots centred in `exclude` (vision readings, protected regions) are
    already review items and are skipped. Very wide or tall shapes (rules, borders,
    drawings) and specks below the minimum size are ignored.
    """
    width, height = image.size
    sx, sy = width / geom.width, height / geom.height
    ink = np.asarray(image.convert("L")) < settings.ink_threshold
    covered = np.zeros_like(ink)
    pad = settings.ink_spot_word_padding_points
    for word in words:
        b = word.box
        covered[
            max(0, math.floor((b.y0 - pad) * sy)) : math.ceil((b.y1 + pad) * sy),
            max(0, math.floor((b.x0 - pad) * sx)) : math.ceil((b.x1 + pad) * sx),
        ] = True
    # Link ink within about one point: a cell grid keeps strokes of one letter together.
    cell = max(1, round(settings.ink_spot_link_points * min(sx, sy)))
    rows, cols = height // cell, width // cell
    grid = (
        (ink & ~covered)[: rows * cell, : cols * cell]
        .reshape(rows, cell, cols, cell)
        .any(axis=(1, 3))
    )
    seen = np.zeros_like(grid)
    spots: list[Box] = []
    for start in zip(*np.nonzero(grid), strict=True):
        if seen[start]:
            continue
        seen[start] = True
        queue = deque([start])
        y0, x0 = y1, x1 = start
        while queue:
            y, x = queue.popleft()
            y0, y1, x0, x1 = min(y0, y), max(y1, y), min(x0, x), max(x1, x)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < rows and 0 <= nx < cols and grid[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        queue.append((ny, nx))
        box = Box(
            x0=x0 * cell / sx,
            y0=y0 * cell / sy,
            x1=min(geom.width, (x1 + 1) * cell / sx),
            y1=min(geom.height, (y1 + 1) * cell / sy),
        )
        w, h = box.x1 - box.x0, box.y1 - box.y0
        if (
            h < settings.ink_spot_min_height_points
            or w < settings.ink_spot_min_width_points
            or h > settings.ink_spot_max_height_points
            or w > geom.width * settings.ink_spot_max_width_fraction
            or any(centred_in(box, region) for region in exclude)
        ):
            continue
        spots.append(box)
    return sorted(spots, key=lambda b: (b.y0, b.x0))
