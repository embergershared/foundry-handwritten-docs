"""What people save in the reader, on entirely synthetic pages (no real page text)."""

import json
import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from test_document import FIRST, LIMIT, OPTIONS, case, page_one, record_run
from test_reader import line_id, synthetic_document, synthetic_lines

from handwritten_docs import saves
from handwritten_docs.cli import main
from handwritten_docs.config import SaveSettings, Settings
from handwritten_docs.document import build_document
from handwritten_docs.export import export_pdf
from handwritten_docs.models import Analysis, Box, Review
from handwritten_docs.pages import DocumentError, Line, PageText, load_document, page_file
from handwritten_docs.saves import (
    Change,
    ChangeRefusedError,
    ConflictError,
    backup_saves,
    check_backup,
    edits_file,
    line_history,
    load_page,
    locked,
    read_edits,
    removed_lines,
    restore_saves,
    review_from_saves,
    same_places,
    save_change,
)
from handwritten_docs.storage import digest, file_hash, read_json, write_json

__all__ = ["case"]  # the fixture of two runs of one page

SETTINGS = Settings()
SAVES = SaveSettings(lock_wait_seconds=0.2)
ANN, BOB = "A. Reviewer", "B. Reviewer"
NEW = "f" * 24


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    synthetic_document(tmp_path / "document")
    return tmp_path / "document"


def page_of(folder: Path, number: int = 1) -> PageText:
    page = load_page(folder, load_document(folder, LIMIT), number, LIMIT)
    assert page is not None
    return page


def line_of(folder: Path, line: str) -> Line:
    page = page_of(folder)
    return next(entry for entry in (*page.lines, *page.unplaced) if entry.id == line)


def history(folder: Path, number: int = 1) -> list[saves.Edit]:
    return read_edits(folder, load_document(folder, LIMIT).source_sha256, number, LIMIT)


def change(
    folder: Path, line: str, action: str = "save", by: str = ANN, **values: Any
) -> PageText:
    if "version" not in values and action != "add":
        values["version"] = line_of(folder, line).version
    request = Change(action=action, line=line, **values)
    return save_change(folder, 1, request, by, LIMIT, SAVES)


PLAIN, OTHER, INK = line_id(1, 5), line_id(1, 6), line_id(1, 3)
BOX = Box(x0=420, y0=600, x1=560, y1=620)


# One save


def test_a_save_changes_that_line_only_and_signs_it(folder: Path) -> None:
    before = {line.id: line for line in page_of(folder).lines}
    change(folder, PLAIN, text="  Corrected ")
    page = page_of(folder)
    after = {line.id: line for line in page.lines}
    assert [key for key in before if before[key] != after[key]] == [PLAIN]
    line = after[PLAIN]
    assert (line.text, line.status, line.reviewer) == ("Corrected", "reviewed", ANN)
    assert line.reviewed_at.endswith("Z") and line.version == page.version == 2
    assert line.di_text == before[PLAIN].di_text  # the readings stay as they were


def test_confirming_and_saying_nothing_is_written(folder: Path) -> None:
    change(folder, PLAIN, text=line_of(folder, PLAIN).text)
    assert line_of(folder, PLAIN).status == "reviewed"
    change(folder, INK, "nothing")
    ink = line_of(folder, INK)
    assert (ink.text, ink.status) == ("", "reviewed")
    for text in ("", "   ", "two\nlines", "a\ttab"):
        with pytest.raises(ChangeRefusedError):
            change(folder, PLAIN, text=text)


def test_two_people_on_one_line_the_second_is_refused_and_nothing_is_lost(folder: Path) -> None:
    seen = line_of(folder, PLAIN).version
    change(folder, PLAIN, text="First", version=seen)
    with pytest.raises(ConflictError, match="changed meanwhile"):
        change(folder, PLAIN, text="Second", by=BOB, version=seen)
    assert line_of(folder, PLAIN).text == "First" and len(history(folder)) == 1
    # Another line of the same page, opened at the same moment, is not in the way.
    change(folder, OTHER, text="Elsewhere", by=BOB, version=seen)
    assert (line_of(folder, PLAIN).text, line_of(folder, OTHER).text) == ("First", "Elsewhere")


def test_saves_at_the_same_moment_are_all_kept(folder: Path) -> None:
    ids = [line.id for line in page_of(folder).lines][5:]
    options = SaveSettings(lock_wait_seconds=30)
    failed: list[BaseException] = []

    def save(line: str) -> None:
        try:
            request = Change(action="save", line=line, version=1, text=f"by {line}")
            save_change(folder, 1, request, ANN, LIMIT, options)
        except BaseException as error:  # reported below: a thread's failure is silent otherwise
            failed.append(error)

    threads = [threading.Thread(target=save, args=(line,)) for line in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failed
    page = page_of(folder)
    assert {line.text for line in page.lines if line.id in ids} == {f"by {i}" for i in ids}
    assert page.version == len(ids) + 1 == len(history(folder)) + 1


def test_every_version_can_be_brought_back_as_a_new_one(folder: Path) -> None:
    original = line_of(folder, PLAIN)
    change(folder, PLAIN, text="First")
    change(folder, PLAIN, text="Second", by=BOB)
    versions = line_history(history(folder), PLAIN)
    assert [v["state"]["text"] for v in versions] == [original.text, "First", "Second"]
    change(folder, PLAIN, "restore", by=BOB, entry=versions[1]["entry"])
    line = line_of(folder, PLAIN)
    assert (line.text, line.reviewer) == ("First", BOB)  # approved by the one who brought it back
    change(folder, PLAIN, "restore", entry=0)
    line = line_of(folder, PLAIN)
    assert (line.text, line.status, line.reviewer) == (original.text, "unreviewed", "")
    assert len(line_history(history(folder), PLAIN)) == 5
    assert history(folder)[-1].by == ANN  # who undid it is kept
    with pytest.raises(ChangeRefusedError, match="no such earlier version"):
        change(folder, PLAIN, "restore", entry=99)


def test_a_line_is_drawn_removed_and_brought_back(folder: Path) -> None:
    change(folder, NEW, "add", text="Missed by everyone", box=BOX)
    page = page_of(folder)
    at = [line.id for line in page.lines].index(NEW)
    assert page.lines[at].drawn and page.lines[at].status == "reviewed"
    assert at > 0 and page.lines[at - 1].box.y0 < BOX.y0
    with pytest.raises(ConflictError, match="already saved"):  # an answer lost on the way
        change(folder, NEW, "add", text="Missed by everyone", box=BOX)
    with pytest.raises(ChangeRefusedError, match="Remove this line instead"):
        change(folder, NEW, "nothing")
    with pytest.raises(ChangeRefusedError, match="drawn by a person"):
        change(folder, PLAIN, "remove")
    change(folder, NEW, text="Corrected since")
    change(folder, NEW, "remove")
    page = page_of(folder)
    assert NEW not in {line.id for line in page.lines}
    (gone,) = removed_lines(page, history(folder))
    with pytest.raises(ConflictError, match="removed meanwhile"):
        change(folder, NEW, text="Too late", version=gone.version)
    change(folder, NEW, "restore", version=gone.version, entry=2)
    assert line_of(folder, NEW).text == "Missed by everyone"
    assert not removed_lines(page_of(folder), history(folder))


@pytest.mark.parametrize(
    "box",
    [(590, 10, 610, 30), (-5, 10, 30, 30), (10, 770, 30, 790), (10, 10, 12, 30), None],
)
def test_a_drawn_box_must_be_on_the_page_and_large_enough(folder: Path, box: Any) -> None:
    named = Box(**dict(zip(("x0", "y0", "x1", "y1"), box, strict=True))) if box else None
    with pytest.raises(ChangeRefusedError):
        change(folder, NEW, "add", text="Text", box=named)
    assert not edits_file(folder, 1).exists()


def test_a_page_not_read_yet_takes_no_save(folder: Path) -> None:
    request = Change(action="add", line=NEW, text="Text", box=BOX)
    with pytest.raises(ChangeRefusedError, match="not read yet"):
        save_change(folder, 3, request, ANN, LIMIT, SAVES)


# The files


def test_a_page_file_written_before_saves_existed_still_loads(folder: Path) -> None:
    data = read_json(page_file(folder, 1), LIMIT)
    del data["unplaced"]
    for line in data["lines"]:
        del line["version"]
    write_json(page_file(folder, 1), data)
    change(folder, PLAIN, text="Corrected")
    assert line_of(folder, PLAIN).text == "Corrected"


def test_a_save_cut_short_is_completed_from_the_history(
    folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before = file_hash(page_file(folder, 1))

    def stop(path: Path, value: object) -> None:
        raise PermissionError("synthetic stop")

    monkeypatch.setattr(saves, "write_json", stop)
    change(folder, PLAIN, text="Kept all the same")
    monkeypatch.undo()
    assert file_hash(page_file(folder, 1)) == before  # only the history has it
    assert "is in its history" in caplog.text and "Kept" not in caplog.text
    assert line_of(folder, PLAIN).text == "Kept all the same"
    change(folder, OTHER, text="Next")  # and the next save writes both
    raw = PageText.model_validate(read_json(page_file(folder, 1), LIMIT))
    assert {"Kept all the same", "Next"} <= {line.text for line in raw.lines}


def test_half_an_entry_is_ignored_and_the_history_goes_on(folder: Path) -> None:
    change(folder, PLAIN, text="First")
    with edits_file(folder, 1).open("ab") as stream:
        stream.write(b'{"schema_version":"1","te')
    assert len(history(folder)) == 1
    change(folder, PLAIN, text="Second")
    assert [edit.after.text for edit in history(folder) if edit.after] == ["First", "Second"]


def test_an_entry_that_could_not_be_written_is_not_kept(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    change(folder, PLAIN, text="First")
    before = edits_file(folder, 1).read_bytes()

    def full(_: int) -> None:
        raise OSError("synthetic full disk")

    monkeypatch.setattr(saves.os, "fsync", full)
    with pytest.raises(OSError, match="full disk"):
        change(folder, PLAIN, text="Second")
    monkeypatch.undo()
    assert edits_file(folder, 1).read_bytes() == before
    assert line_of(folder, PLAIN).text == "First"


def test_a_history_of_another_page_or_out_of_order_is_refused(folder: Path) -> None:
    change(folder, PLAIN, text="First")
    content = edits_file(folder, 1).read_bytes()
    edits_file(folder, 2).write_bytes(content)
    with pytest.raises(DocumentError, match="another page"):
        history(folder, 2)
    edits_file(folder, 1).write_bytes(content * 2)
    with pytest.raises(DocumentError, match="not in order"):
        history(folder)


def test_another_program_holds_the_folder(folder: Path) -> None:
    code = (
        "import sys, pathlib; sys.path.insert(0, 'src');"
        "from handwritten_docs.saves import locked; from handwritten_docs.config import *;"
        f"lock = locked(pathlib.Path({str(folder)!r}), SaveSettings()); lock.__enter__();"
        "print('held', flush=True); sys.stdin.readline()"
    )
    root = Path(__file__).resolve().parents[2]
    with subprocess.Popen(
        [sys.executable, "-I", "-c", code],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as other:
        assert other.stdout and other.stdout.readline().strip() == "held"
        with pytest.raises(DocumentError, match="another command"):
            change(folder, PLAIN, text="Text")
        other.kill()  # it never frees the lock itself: the system does
    with locked(folder, SaveSettings(lock_wait_seconds=10)):
        pass
    change(folder, PLAIN, text="Text")


# Another run


def at(line: str, box: tuple[float, float, float, float]) -> Line:
    template = synthetic_lines(1)[5].model_dump()
    edges = dict(zip(("x0", "y0", "x1", "y1"), box, strict=True))
    return Line.model_validate(template | {"id": digest(line)[:24], "box": edges})


def test_a_line_is_found_again_only_where_one_stands() -> None:
    old = [at("a", (0, 0, 100, 10)), at("b", (0, 20, 100, 30)), at("c", (0, 40, 100, 50))]
    moved = [at("x", (2, 0, 100, 10)), at("y", (0, 26, 100, 36)), at("c", (300, 300, 310, 310))]
    # a: a little narrower. b: too far down. c: the same ID, wherever its box is.
    assert same_places(old, moved, 0.7) == {0: 0, 2: 2}
    twice = [at("x", (0, 0, 100, 10)), at("y", (0, 1, 100, 10))]
    assert same_places(old[:1], twice, 0.7) == {}
    assert same_places(twice, [at("z", (0, 0, 100, 10))], 0.7) == {}


def run_with(source: Path, evidence: dict[str, Any], folder: Path, **proposal: Any) -> Path:
    """Another run of the page, whose first vision reading differs."""
    data = json.loads(json.dumps(evidence))
    data["pages"][0]["vision"]["proposals"][0] |= proposal
    return record_run(source, data, folder)


def run_id(run: Path) -> str:
    return read_json(run / "analysis.json", LIMIT)["run_id"]


def save_on(folder: Path, line: Line, text: str) -> None:
    request = Change(action="save", line=line.id, version=line.version, text=text)
    save_change(folder, 1, request, ANN, LIMIT, SAVES)


def test_a_save_follows_its_place_into_another_run(case: tuple, tmp_path: Path) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    page = page_one(out)
    first = next(line for line in page.lines if line.text == FIRST)
    save_on(out, first, "Check clearance, twice")
    other = run_with(source, evidence, tmp_path / "other", text="Check clearances")
    build_document(source, [other], out, SETTINGS, OPTIONS, use=[f"1={run_id(other)}"])
    moved = page_one(out)
    line = next(line for line in moved.lines if line.id == first.id)
    assert moved.run.run_id == run_id(other)
    assert (line.text, line.status, line.reviewer) == ("Check clearance, twice", "reviewed", ANN)
    assert line.vision_text == "Check clearances" and "Check clearances" in line.alternatives
    # The other lines keep their IDs too, so links still work.
    assert {entry.id for entry in moved.lines} == {entry.id for entry in page.lines}
    assert not moved.unplaced
    with pytest.raises(ConflictError):  # opened before the page moved to the other run
        save_on(out, first, "Too late")


def test_a_save_without_one_place_is_listed_then_placed(
    case: tuple, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    first = next(line for line in page_one(out).lines if line.text == FIRST)
    ink = next(line for line in page_one(out).lines if not line.text)
    save_on(out, first, "Saved text")
    request = Change(action="add", line=NEW, text="Drawn", box=Box(x0=5, y0=5, x1=40, y1=15))
    save_change(out, 1, request, ANN, LIMIT, SAVES)
    # In the other run the same words stand elsewhere on the page.
    data = json.loads(json.dumps(evidence))
    word = data["pages"][0]["di"]["pages"][0]["words"][1]
    word["polygon"] = [v + 15 * (i % 2) for i, v in enumerate(word["polygon"])]
    proposal = data["pages"][0]["vision"]["proposals"][0]["box"]
    proposal["y0"] += 15
    proposal["y1"] += 15
    other = record_run(source, data, tmp_path / "other")
    with caplog.at_level(logging.WARNING):
        build_document(source, [other], out, SETTINGS, OPTIONS, use=[f"1={run_id(other)}"])
    assert "by page: 1 (1)" in caplog.text and "Saved text" not in caplog.text
    page = page_one(out)
    (waiting,) = page.unplaced
    assert (waiting.id, waiting.text, waiting.reviewer) == (first.id, "Saved text", ANN)
    assert next(line for line in page.lines if line.id == NEW).text == "Drawn"  # stays where drawn
    with pytest.raises(ChangeRefusedError, match="its place first"):
        save_on(out, waiting, "Anything")

    target = next(line for line in page.lines if line.id != ink.id and line.text == FIRST)
    request = Change(
        action="save",
        line=target.id,
        version=target.version,
        text="Saved text",
        answers=waiting.id,
    )
    save_change(out, 1, request, BOB, LIMIT, SAVES)
    page = page_one(out)
    assert not page.unplaced
    assert next(line for line in page.lines if line.id == target.id).text == "Saved text"
    with pytest.raises(ConflictError, match="already has its place"):
        again = request.model_copy(update={"version": page.version})
        save_change(out, 1, again, BOB, LIMIT, SAVES)
    # Back to the first run: its own line has the same place again.
    build_document(source, [run], out, SETTINGS, OPTIONS, use=[f"1={run_id(run)}"])
    assert "Saved text" in {line.text for line in (*page_one(out).lines, *page_one(out).unplaced)}


def test_a_waiting_line_can_be_discarded_and_brought_back(folder: Path) -> None:
    data = read_json(page_file(folder, 1), LIMIT)
    waiting = data["lines"].pop(0)  # the reviewed heading
    data["unplaced"] = [waiting]
    write_json(page_file(folder, 1), data)
    change(folder, waiting["id"], "remove")
    page = page_of(folder)
    (gone,) = removed_lines(page, history(folder))
    assert not page.unplaced and gone.line == waiting["id"]
    change(folder, waiting["id"], "restore", version=gone.version, entry=0)
    assert [line.text for line in page_of(folder).unplaced] == [waiting["text"]]


def test_building_again_from_the_same_run_keeps_the_saves(case: tuple, tmp_path: Path) -> None:
    source, _, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    save_on(out, page_one(out).lines[0], "Corrected")
    before = page_one(out)
    build_document(source, [run], out, SETTINGS, OPTIONS)
    assert page_one(out) == before


# Backup


def test_a_backup_is_checked_and_brings_every_save_back(case: tuple, tmp_path: Path) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    lines = page_one(out).lines
    save_on(out, lines[0], "Corrected")
    save_on(out, lines[1], "Undone later")
    undone = next(line for line in page_one(out).lines if line.id == lines[1].id)
    request = Change(action="restore", line=undone.id, version=undone.version, entry=0)
    save_change(out, 1, request, ANN, LIMIT, SAVES)
    request = Change(action="add", line=NEW, text="Drawn", box=Box(x0=5, y0=5, x1=40, y1=15))
    save_change(out, 1, request, ANN, LIMIT, SAVES)
    saved = page_one(out)
    backup = backup_saves(out, tmp_path / "backups", LIMIT, SAVES)
    assert check_backup(backup, LIMIT)[0].pages[1].saves == 4

    def texts(page: PageText) -> list[tuple]:
        return [(line.id, line.text, line.status, line.reviewer) for line in page.lines]

    # A folder built anew from the same run, then one from another run.
    other = run_with(source, evidence, tmp_path / "other", text="Check clearances")
    for number, used in enumerate((run, other)):
        fresh = tmp_path / f"fresh-{number}"
        build_document(source, [used], fresh, SETTINGS, OPTIONS, "Synthetic")
        restore_saves(fresh, backup, LIMIT, SAVES)
        page = page_one(fresh)
        assert len(page.lines) == len(saved.lines) and not page.unplaced
        assert {("Corrected", ANN), ("Drawn", ANN)} == {
            (line.text, line.reviewer) for line in page.lines if line.status == "reviewed"
        }
        if used is run:
            assert texts(page) == texts(saved)
        assert edits_file(fresh, 1).read_bytes() == edits_file(out, 1).read_bytes()
        save_on(fresh, page.lines[0], "And it goes on")


def test_a_restore_never_drops_a_newer_save(folder: Path, tmp_path: Path) -> None:
    change(folder, PLAIN, text="First")
    backup = backup_saves(folder, tmp_path / "backups", LIMIT, SAVES)
    change(folder, PLAIN, text="Newer")
    restore_saves(folder, backup, LIMIT, SAVES)
    assert line_of(folder, PLAIN).text == "Newer"
    # The same page went another way since: nothing is touched.
    synthetic_document(tmp_path / "copy")
    change(tmp_path / "copy", PLAIN, text="Another way")
    before = edits_file(tmp_path / "copy", 1).read_bytes()
    with pytest.raises(DocumentError, match="other saves than the backup"):
        restore_saves(tmp_path / "copy", backup, LIMIT, SAVES)
    assert edits_file(tmp_path / "copy", 1).read_bytes() == before


def test_a_damaged_or_foreign_backup_is_refused(folder: Path, tmp_path: Path) -> None:
    with pytest.raises(DocumentError, match="no saves yet"):
        backup_saves(folder, tmp_path / "backups", LIMIT, SAVES)
    change(folder, PLAIN, text="First")
    with pytest.raises(DocumentError, match="outside"):
        backup_saves(folder, folder / "backups", LIMIT, SAVES)
    backup = backup_saves(folder, tmp_path / "backups", LIMIT, SAVES)
    with pytest.raises(DocumentError, match="not a backup"):
        restore_saves(folder, backup.parent, LIMIT, SAVES)
    synthetic_document(tmp_path / "second", 3, "Second")
    with pytest.raises(DocumentError, match="another PDF"):
        restore_saves(tmp_path / "second", backup, LIMIT, SAVES)
    content = edits_file(backup, 1).read_bytes()
    edits_file(backup, 1).write_bytes(content.replace(b"First", b"Worst"))
    with pytest.raises(DocumentError, match="damaged"):
        restore_saves(folder, backup, LIMIT, SAVES)
    edits_file(backup, 1).unlink()
    with pytest.raises(DocumentError, match="does not hold"):
        check_backup(backup, LIMIT)


# review.json


def test_review_json_holds_the_saves_and_a_save_never_removes_ink(
    case: tuple, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source, _, run = case
    out, review_folder = tmp_path / "document", tmp_path / "review"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    lines = {line.text: line for line in page_one(out).lines}
    save_on(out, lines[FIRST], "Check clearance")
    request = Change(action="nothing", line=lines[""].id, version=lines[""].version)
    save_change(out, 1, request, ANN, LIMIT, SAVES)
    request = Change(action="add", line=NEW, text="Drawn", box=Box(x0=5, y0=5, x1=40, y1=15))
    save_change(out, 1, request, ANN, LIMIT, SAVES)
    command = ["review-report", str(source), "--analysis", str(run / "analysis.json")]
    with caplog.at_level(logging.INFO):
        code = main([*command, "--document", str(out), "--output", str(review_folder)])
    assert code == 0
    assert "1 approved, 1 with nothing written, 3 pending" in caplog.text
    assert "1 drawn by a person, 0 waiting" in caplog.text
    analysis = Analysis.model_validate(read_json(run / "analysis.json", LIMIT))
    review = Review.model_validate(read_json(review_folder / "review.json", LIMIT))
    decisions = {d.annotation_id: d for d in review.decisions}
    approved = decisions[lines[FIRST].annotation_id]
    assert (approved.state, approved.reviewer) == ("approved", ANN)
    assert decisions[lines[""].annotation_id].state == "rejected"
    assert not any(d.cleanup_reviewed for d in review.decisions)
    manifest = export_pdf(source, analysis, review, tmp_path / "export", SETTINGS)
    assert manifest["counts"]["replaced"] == 0 and manifest["changed_pages"] == []

    # Someone's own cleanup inspection in that file is never overwritten.
    data = review.model_dump()
    data["decisions"][1] |= {"cleanup_reviewed": True, "reviewer": BOB, "reviewed_at": "today"}
    write_json(review_folder / "review.json", data)
    with pytest.raises(DocumentError, match="another output folder"):
        review_from_saves(source, analysis, out, review_folder, SETTINGS)
    assert read_json(review_folder / "review.json", LIMIT) == json.loads(json.dumps(data))


def test_review_json_needs_the_run_the_document_shows(case: tuple, tmp_path: Path) -> None:
    source, evidence, run = case
    out = tmp_path / "document"
    build_document(source, [run], out, SETTINGS, OPTIONS, "Synthetic")
    other = run_with(source, evidence, tmp_path / "other", text="Check clearances")
    analysis = Analysis.model_validate(read_json(other / "analysis.json", LIMIT))
    with pytest.raises(DocumentError, match="add that run to the document first"):
        review_from_saves(source, analysis, out, tmp_path / "review", SETTINGS)


def test_the_commands_name_no_folder_and_no_text(
    folder: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    change(folder, PLAIN, text="Private words")
    with caplog.at_level(logging.INFO):
        assert main(["backup-saves", str(folder), "--output", str(tmp_path / "private")]) == 0
        (backup,) = (tmp_path / "private").iterdir()
        assert main(["restore-saves", str(folder), "--backup", str(backup)]) == 0
        assert main(["restore-saves", str(folder), "--backup", str(tmp_path / "absent")]) == 1
    assert "1 saves on 1 pages" in caplog.text
    for text in ("private", "Private", str(folder), ANN):
        assert text not in caplog.text
