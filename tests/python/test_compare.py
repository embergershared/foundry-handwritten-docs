"""Comparison page: synthetic runs only, no service call."""

import copy
import re
from pathlib import Path

import pytest

from handwritten_docs.cli import main
from handwritten_docs.compare import (
    DI_COLUMN,
    Reading,
    Row,
    marked,
    page_rows,
    parse_labels,
    reported_model,
    score,
    write_comparison,
)
from handwritten_docs.config import Settings
from handwritten_docs.demo import generate
from handwritten_docs.storage import file_hash, read_json, write_json


@pytest.fixture
def runs(tmp_path: Path) -> tuple[Path, list[Path]]:
    """The demo evidence as two runs: the second reads the first unit differently."""
    source, evidence = generate(tmp_path / "input")
    base = read_json(evidence, Settings().max_json_bytes)
    paths = []
    for model in ("model-a", "model-b"):
        run = copy.deepcopy(base)
        run["provenance"]["vision"] = {"model_profile": model}
        if model == "model-b":
            run["pages"][0]["vision"]["proposals"][0]["text"] = "Check <b>clear</b>"
        path = tmp_path / model / "evidence.json"
        write_json(path, run)
        paths.append(path)
    return source, paths


def label_file(source: Path, paths: list[Path], folder: Path, text: str) -> Path:
    unit = read_json(paths[0], Settings().max_json_bytes)["pages"][0]["vision"]["proposals"][0]
    box = ",".join(str(unit["box"][k]) for k in ("x0", "y0", "x1", "y1"))
    path = folder / "labels.txt"
    path.write_text(
        f"# comment\n@page 1\n@source {file_hash(source)}\nR01 | box={box} pt | {text}\n",
        encoding="utf-8",
    )
    return path


def results(html: str) -> dict[str, str]:
    return dict(re.findall(r'data-id="([^"]+)" data-page="1" data-result="([^"]+)"', html))


def test_unlabelled_page_shows_disagreement_and_escapes_text(
    runs: tuple[Path, list[Path]], tmp_path: Path
) -> None:
    source, paths = runs
    html = write_comparison(source, paths, tmp_path / "out", "1", Settings()).read_text("utf-8")
    found = results(html)
    assert list(found.values()).count("differ") == 1
    assert set(found.values()) == {"same", "differ"}
    assert "<b>" not in html
    assert "not which one is right" in html
    assert "Rows exact" not in html
    assert html.count("data:image/png;base64,") == len(found)
    assert not re.search(r'(?:src|href)="(?!data:)', html)


def test_labels_score_the_runs(runs: tuple[Path, list[Path]], tmp_path: Path) -> None:
    source, paths = runs
    labels = label_file(source, paths, tmp_path, "Check clearance")
    html = write_comparison(source, paths, tmp_path / "out", "1", Settings(), [labels]).read_text(
        "utf-8"
    )
    found = results(html)
    assert found.pop("R01") == "some-wrong"
    assert set(found.values()) == {"unlabelled"}
    assert "<td>1/1</td>" in html and "<td>0/1</td>" in html


def test_cli_writes_the_page_and_refuses_one_run(
    runs: tuple[Path, list[Path]], tmp_path: Path
) -> None:
    source, paths = runs
    command = ["compare", str(source), "--pages", "1", "--output", str(tmp_path / "out")]
    assert main([*command, "--evidence", str(paths[0])]) == 1
    assert not (tmp_path / "out").exists()
    assert main([*command, "--evidence", str(paths[0]), "--evidence", str(paths[1])]) == 0
    assert (tmp_path / "out" / "compare.html").exists()


def test_runs_and_labels_of_another_source_are_refused(
    runs: tuple[Path, list[Path]], tmp_path: Path
) -> None:
    source, paths = runs
    labels = label_file(source, paths, tmp_path, "Check clearance")
    labels.write_text(labels.read_text("utf-8").replace(file_hash(source), "0" * 64), "utf-8")
    with pytest.raises(ValueError, match="another source"):
        write_comparison(source, paths, tmp_path / "out", "1", Settings(), [labels])
    other = read_json(paths[1], Settings().max_json_bytes) | {"source_sha256": "0" * 64}
    write_json(paths[1], other)
    with pytest.raises(ValueError, match="another source"):
        write_comparison(source, paths, tmp_path / "out", "1", Settings())


@pytest.mark.parametrize("text", ["<fill>", ""])
def test_unfinished_label_file_is_refused(
    runs: tuple[Path, list[Path]], tmp_path: Path, text: str
) -> None:
    source, paths = runs
    with pytest.raises(ValueError, match="still has rows"):
        parse_labels(label_file(source, paths, tmp_path, text))


def test_same_model_twice_is_told_apart(runs: tuple[Path, list[Path]], tmp_path: Path) -> None:
    source, paths = runs
    second = read_json(paths[1], Settings().max_json_bytes)
    second["provenance"]["vision"]["model_profile"] = "model-a"
    write_json(paths[1], second)
    html = write_comparison(source, paths, tmp_path / "out", "1", Settings()).read_text("utf-8")
    assert "model-a [model-a]" in html and "model-a [model-b]" in html


def test_result_and_score_count_blank_rows_and_case() -> None:
    def row(expected: str | None, *texts: str) -> Row:
        return Row(
            "R", None, expected, {n: Reading(t, True) for n, t in zip("ab", texts, strict=True)}
        )

    rows = [row("42 mm", "42 mm", "42 MM"), row("", "", "x"), row("Z", "2", "7")]
    assert [r.result("ab") for r in rows] == ["some-wrong", "blank-text", "all-wrong"]
    assert row("", "", "").result("ab") == "blank-clean"
    assert score(rows, "b") == {
        "written": 2,
        "exact": 0,
        "exact_ignoring_case": 1,
        "characters": 6,
        "errors": 3,
        "blank": 1,
        "text_on_blank": 1,
    }


def test_marks_show_extra_and_missing_text_escaped() -> None:
    assert marked("a<c", "abc") == "a<del>b</del><mark>&lt;</mark>c"
    assert marked("same", "same") == "same"


def test_every_row_has_every_column(runs: tuple[Path, list[Path]]) -> None:
    from handwritten_docs.compare import load_run
    from handwritten_docs.pdf import geometry, open_pdf

    source, paths = runs
    settings = Settings()
    pages = {1: geometry(open_pdf(source, settings), 1)}
    missing = read_json(paths[1], settings.max_json_bytes)
    missing["pages"][0]["vision"]["proposals"].pop()
    write_json(paths[1], missing)
    loaded = {
        p.parent.name: load_run(p, file_hash(source), pages, settings.max_json_bytes)
        for p in paths
    }
    rows = page_rows(1, loaded, None)
    assert all(set(r.readings) == {"model-a", "model-b", DI_COLUMN} for r in rows)
    assert [r.result(loaded) for r in rows if not r.readings["model-b"].found] == ["split"]


def test_reported_model_drops_empty_names() -> None:
    assert reported_model({"models": [",model-a", "model-a"]}) == "model-a"
    assert reported_model({}) == ""
