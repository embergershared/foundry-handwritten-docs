"""Repeated-word check across the selected pages, in code only.

A word one or two letters away from a spelling that both readings (Document Intelligence and
the vision model) agree on in another review item is flagged for review, with that spelling
offered as an alternative. It catches a misread that a confidence threshold cannot: on the
first measured page the wrong reading of a repeated acronym was the more confident one.

No model request ever receives another reading or this check's result, so the two readings
stay independent, and nothing is corrected: the reviewer decides.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable

from .config import Settings
from .extraction import NO_VISION_READING_REASONS
from .models import Annotation

REPEAT_REASON = "spelled differently where both readings agree elsewhere in the selected pages"


def tokens(text: str, settings: Settings) -> list[str]:
    """Words of a reading with edge punctuation stripped; too short or letterless ones dropped."""
    found = []
    for raw in text.split():
        word = raw.strip(settings.repeat_strip_characters)
        if settings.repeat_min_length <= len(word) <= settings.repeat_max_length and any(
            c.isalpha() for c in word
        ):
            found.append(word)
    return found


def allowed_distance(first: str, second: str, settings: Settings) -> int:
    return 2 if max(len(first), len(second)) >= settings.repeat_long_length else 1


def distance(first: str, second: str, cap: int) -> int:
    """Levenshtein distance, stopping early once it exceeds `cap`."""
    if abs(len(first) - len(second)) > cap:
        return cap + 1
    previous = list(range(len(second) + 1))
    for i, a in enumerate(first, 1):
        current = [i]
        for j, b in enumerate(second, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a != b)))
        if min(current) > cap:
            return cap + 1
        previous = current
    return previous[-1]


def deletions(word: str, depth: int) -> set[str]:
    """The word with up to `depth` characters removed (symmetric-delete candidate index)."""
    found = {word}
    frontier = {word}
    for _ in range(depth):
        frontier = {w[:i] + w[i + 1 :] for w in frontier for i in range(len(w))}
        found |= frontier
    return found


def near(first: str, second: str, settings: Settings) -> bool:
    if first == second or re.sub(r"\D", "", first) != re.sub(r"\D", "", second):
        # Different digits are different values (a row number, a date), not a misread.
        return False
    if settings.repeat_skip_plural and (first + "s" == second or second + "s" == first):
        return False
    cap = allowed_distance(first, second, settings)
    return distance(first, second, cap) <= cap


def flag_repeats(annotations: Iterable[Annotation], settings: Settings) -> None:
    """Add the repeat reason and alternatives to near-miss items; idempotent, never edits text.

    Spellings are compared ignoring letter case (case is checked by the DI/vision comparison).
    A spelling counts as confirmed only where both readings of one item contain it; a vision
    reading that saw nothing, or a word the vision pass did not read, confirms nothing.
    """
    items = list(annotations)
    occurrences: dict[str, set[int]] = defaultdict(set)
    confirmed: dict[str, set[int]] = defaultdict(set)
    forms: dict[str, Counter] = defaultdict(Counter)
    for index, item in enumerate(items):
        read = not any(reason in item.reasons for reason in NO_VISION_READING_REASONS)
        vision = tokens(item.text, settings) if read else []
        di = tokens(item.ocr_text, settings)
        for word in vision + di:
            occurrences[word.lower()].add(index)
        agreed = {w.lower() for w in vision} & {w.lower() for w in di}
        for word in vision + di:
            if word.lower() in agreed:
                confirmed[word.lower()].add(index)
                # Both readings' written forms count, so the form offered keeps the case
                # most often read (the vision model sometimes writes capitals in mixed case).
                forms[word.lower()][word] += 1
    depth = 2
    index_of: dict[str, set[str]] = defaultdict(set)
    for spelling in confirmed:
        for variant in deletions(spelling, depth):
            index_of[variant].add(spelling)
    offered: dict[int, set[str]] = defaultdict(set)
    for spelling, where in occurrences.items():
        candidates = {c for v in deletions(spelling, depth) for c in index_of.get(v, ())}
        for other in candidates:
            if not near(spelling, other, settings):
                continue
            # The most frequent written form; ties go to the first in sort order.
            form = min(forms[other].items(), key=lambda kv: (-kv[1], kv[0]))[0]
            for index in where:
                if confirmed[other] - {index}:
                    offered[index].add(form)
    for index, alternatives in offered.items():
        item = items[index]
        if REPEAT_REASON not in item.reasons:
            item.reasons.append(REPEAT_REASON)
        for alternative in sorted(alternatives):
            if alternative not in item.alternatives:
                item.alternatives.append(alternative)
