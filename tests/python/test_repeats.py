"""Repeated-word check: invented words only, never text from a real document."""

import json
from pathlib import Path

import pytest

from handwritten_docs import pipeline
from handwritten_docs.config import Settings
from handwritten_docs.demo import generate
from handwritten_docs.export import automatic
from handwritten_docs.extraction import VISION_EMPTY_REASON, VISION_MISSING_REASON
from handwritten_docs.models import Analysis, Annotation, Box
from handwritten_docs.repeats import REPEAT_REASON, flag_repeats
from handwritten_docs.report import write_report
from handwritten_docs.storage import read_json, write_json

SETTINGS = Settings()


def item(vision: str, di: str, reasons: list[str] | None = None, number: int = 0) -> Annotation:
    box = Box(x0=10, y0=10 + 20 * number, x1=200, y1=25 + 20 * number)
    return Annotation(
        id=f"{number:024x}",
        page=1,
        box=box,
        polygon=[box.x0, box.y0, box.x1, box.y0, box.x1, box.y1, box.x0, box.y1],
        word_indexes=[number],
        ocr_text=di,
        text=vision,
        kind="text",
        grounded=True,
        reasons=list(reasons or []),
    )


def run(*items: Annotation, settings: Settings = SETTINGS) -> list[Annotation]:
    flag_repeats(items, settings)
    return list(items)


def flagged(annotation: Annotation) -> bool:
    return REPEAT_REASON in annotation.reasons


def test_reading_near_a_spelling_both_readings_agree_on_elsewhere_is_flagged() -> None:
    agreed, misread = run(
        item("GLORP wendle", "GLORP wendle"), item("GLORP brask", "GLARP brask", number=1)
    )
    assert flagged(misread) and misread.alternatives == ["GLORP"]
    # The misspelling is from one reader only, so the agreed item is not flagged.
    assert not flagged(agreed) and agreed.alternatives == []


def test_both_readings_wrong_the_same_way_is_flagged_when_agreed_elsewhere() -> None:
    right, wrong = run(item("ZORBLE", "ZORBLE"), item("ZARBLE", "ZARBLE", number=1))
    # Both spellings are agreed on somewhere, so each item is offered the other one.
    assert flagged(wrong) and wrong.alternatives == ["ZORBLE"]
    assert flagged(right) and right.alternatives == ["ZARBLE"]


def test_agreement_in_the_same_item_only_does_not_count() -> None:
    (single,) = run(item("QUENTIX", "QUENTIX QUANTIX"))
    assert not flagged(single)


def test_an_item_without_its_own_vision_reading_confirms_nothing() -> None:
    items = run(
        item("BRAXEL", "BRAXEL", [VISION_EMPTY_REASON]),
        item("BRAXEL", "BRAXEL", [VISION_MISSING_REASON], number=1),
        item("BROXEL", "BROXEL", number=2),
    )
    assert not any(flagged(a) for a in items[2:])
    # The two unread items are still flagged against the agreed spelling.
    assert flagged(items[0]) and flagged(items[1])
    assert items[0].alternatives == items[1].alternatives == ["BROXEL"]


@pytest.mark.parametrize(
    ("agreed", "other"),
    [
        ("KX12", "KX13"),  # different digits are different values
        ("TROMB", "TROMBS"),  # singular and plural
        ("Flimp", "FLIMP"),  # case only: the DI/vision comparison checks case
        ("ZO", "ZA"),  # shorter than repeat_min_length
        ("PLONKA", "PLENKO"),  # two letters apart in a short word
    ],
)
def test_pairs_that_are_not_flagged(agreed: str, other: str) -> None:
    items = run(item(agreed, agreed), item(other, other, number=1))
    assert not any(flagged(a) for a in items)


def test_long_words_may_be_two_letters_apart() -> None:
    items = run(item("SNORKELDAB", "SNORKELDAB"), item("SNARKELDOB", "SNARKELDOB", number=1))
    assert all(flagged(a) for a in items)


def test_edge_punctuation_is_ignored() -> None:
    _, misread = run(item("GLORP,", "GLORP,"), item("(GLARP)", "(GLARP)", number=1))
    assert flagged(misread) and misread.alternatives == ["GLORP"]


def test_settings_change_the_rules() -> None:
    strict = Settings(repeat_min_length=6)
    items = run(item("GLORP", "GLORP"), item("GLARP", "GLARP", number=1), settings=strict)
    assert not any(flagged(a) for a in items)


def test_check_is_idempotent_and_never_edits_text() -> None:
    items = [item("GLORP", "GLORP"), item("GLORP x", "GLARP x", number=1)]
    flag_repeats(items, SETTINGS)
    flag_repeats(items, SETTINGS)
    assert items[1].reasons.count(REPEAT_REASON) == 1
    assert items[1].alternatives == ["GLORP"]
    assert (items[1].text, items[1].ocr_text) == ("GLORP x", "GLARP x")


def test_flagged_agreed_item_is_never_automatic() -> None:
    calibrated = Settings(calibration_id="synthetic-calibration")
    clean = item("plain glorp words", "plain glorp words", number=1)
    assert automatic(clean, calibrated)
    run(item("plain glarp words", "plain glarp words"), clean)
    assert flagged(clean) and not automatic(clean, calibrated)


def test_analyze_runs_the_check_once_over_every_selected_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    real = pipeline.flag_repeats

    def spy(annotations, settings):  # noqa: ANN001, ANN202
        listed = list(annotations)
        calls.append(len(listed))
        real(listed, settings)

    monkeypatch.setattr(pipeline, "flag_repeats", spy)
    source, evidence = generate(tmp_path / "input")
    first = pipeline.analyze(source, evidence, tmp_path / "run", "1", SETTINGS)
    assert calls == [len(first.pages[0].annotations)]
    # A cached analysis already holds the result; it is not checked again.
    pipeline.analyze(source, evidence, tmp_path / "run", "1", SETTINGS)
    assert len(calls) == 1


def two_page_case(tmp_path: Path) -> tuple[Path, Path]:
    """The demo evidence with a page 2 copy whose agreed reading is one letter off page 1's."""
    source, evidence = generate(tmp_path / "input")
    data = read_json(evidence, SETTINGS.max_json_bytes)
    second = json.loads(json.dumps(data["pages"][0]).replace("clearance", "clearanse"))
    second["source_page"] = 2
    data["pages"].append(second)
    write_json(evidence, data)
    return source, evidence


def repeat_items(analysis: Analysis) -> dict[int, list[Annotation]]:
    return {
        page.geometry.page: [a for a in page.annotations if flagged(a)] for page in analysis.pages
    }


def test_analyze_flags_a_near_spelling_on_another_page(tmp_path: Path) -> None:
    source, evidence = two_page_case(tmp_path)
    analysis = pipeline.analyze(source, evidence, tmp_path / "run", "1,2", SETTINGS)
    found = repeat_items(analysis)
    assert [a.alternatives for a in found[1]] == [["clearanse"]]
    assert [a.alternatives for a in found[2]] == [["clearance"]]


def test_resumed_analysis_from_page_checkpoints_flags_once(tmp_path: Path) -> None:
    source, evidence = two_page_case(tmp_path)
    output = tmp_path / "run"
    first = pipeline.analyze(source, evidence, output, "1,2", SETTINGS)
    (output / "cache" / f"{first.run_id}.json").unlink()
    resumed = pipeline.analyze(source, evidence, output, "1,2", SETTINGS)
    assert resumed == first
    assert all(a.reasons.count(REPEAT_REASON) == 1 for a in repeat_items(resumed)[2])


def test_report_shows_the_offered_spelling(tmp_path: Path) -> None:
    source, evidence = two_page_case(tmp_path)
    output = tmp_path / "run"
    analysis = pipeline.analyze(source, evidence, output, "1,2", SETTINGS)
    review = pipeline.create_review(source, analysis, output, SETTINGS)
    html = write_report(source, analysis, review, output, SETTINGS).read_text(encoding="utf-8")
    assert "Alternatives: clearanse" in html and "Alternatives: clearance" in html
