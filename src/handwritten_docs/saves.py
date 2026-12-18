"""What people correct in the reader: saved, undone, carried to later runs and backed up (#69).

Each page has a history, `edits/<page>.jsonl`, that only ever grows: one entry per save, with the
line before and after, who and when. A save writes its entry first and the page file after, so a
save cut short is completed from the history the next time the page is read.

A saved text belongs to the source PDF and its place on the page, not to the run that read it
(ADR 0003). When the page moves to another run it is applied again where exactly one line stands at
its place; otherwise it is listed for a person, never dropped and never guessed.

This is about text only: a save never approves removing ink. Offline. The history holds document
text: keep it in ignored `local-data/`. Messages hold page numbers only.
"""

import hashlib
import logging
import os
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Literal

from pydantic import Field, model_validator

from .compare import overlap
from .config import SaveSettings, Settings
from .models import Analysis, Box, Decision, Record, Review
from .pages import (
    LINE_ID,
    REVIEWED,
    SHORT_ID,
    UNREVIEWED,
    Document,
    DocumentError,
    Line,
    PageText,
    line_before,
    load_document,
    page_file,
    read_page,
)
from .pipeline import create_review
from .storage import canonical, file_hash, read_json, write_json

LOGGER = logging.getLogger(__name__)

EDITS_FOLDER = "edits"
LOCK_FILE = ".lock"
MANIFEST_FILE = "manifest.json"
HASH = r"^[a-f0-9]{64}$"


class ChangeRefusedError(DocumentError):
    """The request itself can't be saved. Safe to show: fixed wording."""


class ConflictError(DocumentError):
    """The line changed since the person opened it. Nothing is written."""


# The history


class State(Record):
    """A line's text and review at one moment."""

    text: str = Field(max_length=4000)
    status: Literal["unreviewed", "reviewed"]
    reviewer: str = Field(default="", max_length=100)
    reviewed_at: str = ""


Action = Literal["save", "nothing", "add", "remove", "restore"]


class Edit(Record):
    """One entry of a page's history. Whole on its own, so a page can be rebuilt from them."""

    schema_version: Literal["1"] = "1"
    source_sha256: str = Field(pattern=HASH)
    page: int = Field(ge=1)
    # The page version this entry made.
    version: int = Field(ge=2)
    action: Action
    line: str = Field(pattern=LINE_ID)
    box: Box
    # A person drew this line; no run holds it.
    drawn: bool
    # None: the line was not there before, or is gone after.
    before: State | None
    after: State | None
    # A saved line without a place that this entry gives one.
    answers: str | None = Field(default=None, pattern=LINE_ID)
    by: str = Field(min_length=1, max_length=100)
    at: str = Field(min_length=1)

    @model_validator(mode="after")
    def some_state(self) -> "Edit":
        if self.before is None and self.after is None:
            raise ValueError("an entry changes something")
        return self


class Change(Record):
    """What the reader asks for."""

    action: Action
    line: str = Field(pattern=LINE_ID)
    # The line's version the person was looking at; None only for a new line.
    version: int | None = Field(default=None, ge=1)
    text: str = Field(default="", max_length=4000)
    box: Box | None = None
    answers: str | None = Field(default=None, pattern=LINE_ID)
    # For "restore": the history entry to bring back, 0 for the line before its first entry.
    entry: int | None = Field(default=None, ge=0)


def edits_file(folder: Path, page: int) -> Path:
    return folder / EDITS_FOLDER / f"{page:04d}.jsonl"


def _finished(content: bytes) -> bytes:
    """Without what a write cut short left after the last whole entry: it was never confirmed."""
    return content[: content.rfind(b"\n") + 1]


def _parse(content: bytes, source_sha256: str, page: int) -> list[Edit]:
    edits = [Edit.model_validate_json(entry) for entry in content.splitlines()]
    if any(edit.source_sha256 != source_sha256 or edit.page != page for edit in edits):
        raise DocumentError(f"the history of page {page} belongs to another page or PDF")
    versions = [edit.version for edit in edits]
    if versions != sorted(set(versions)):
        raise DocumentError(f"the history of page {page} is not in order")
    return edits


def read_edits(folder: Path, source_sha256: str, page: int, limit: int) -> list[Edit]:
    path = edits_file(folder, page)
    if not path.exists():
        return []
    if path.stat().st_size > limit:
        raise ValueError("a history exceeds the configured size limit")
    return _parse(_finished(path.read_bytes()), source_sha256, page)


def _append(folder: Path, edit: Edit) -> None:
    """Adds one entry and waits until it is on the disk; on failure the file is as before."""
    path = edits_file(folder, edit.page)
    path.parent.mkdir(exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        end = len(_finished(stream.read()))
        stream.truncate(end)
        try:
            stream.write(canonical(edit) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            stream.truncate(end)
            raise


# One writer at a time


def _try_lock(stream: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(stream: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_UN)


@contextmanager
def locked(folder: Path, options: SaveSettings) -> Iterator[None]:
    """Only one save, build, backup or restore changes a folder at a time, across programs. The
    system frees the lock when a program ends, however it ends."""
    with (folder / LOCK_FILE).open("a+b") as stream:
        deadline = time.monotonic() + options.lock_wait_seconds
        while True:
            try:
                _try_lock(stream)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise DocumentError(
                        "another command is changing this document; try again when it has finished"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            _unlock(stream)


# A page and its saves


def _state(line: Line) -> State:
    return State(
        text=line.text,
        status=line.status,
        reviewer=line.reviewer,
        reviewed_at=line.reviewed_at,
    )


def _saved_line(edit: Edit, state: State) -> Line:
    """A line known from the history alone: drawn by a person, or waiting for its place."""
    return Line(
        id=edit.line,
        annotation_id=None if edit.drawn else edit.line,
        box=edit.box,
        kind="text",
        di_text="",
        vision_text=None,
        alternatives=[],
        reasons=[],
        cells=[],
        word_indexes=[],
        version=edit.version,
        **state.model_dump(),
    )


def _waiting(line: Line) -> Line:
    """A saved line taken out of its run: its words and cells meant something there only."""
    return line.model_copy(update={"word_indexes": [], "cells": []})


def _insert(lines: list[Line], line: Line) -> None:
    """Puts a drawn line where a reader meets it, after the line just before it."""
    before = line_before(line.box, [((i,), other.box) for i, other in enumerate(lines)])
    lines.insert(0 if before is None else int(before[0]) + 1, line)


def apply_edits(page: PageText, edits: list[Edit]) -> PageText:
    """The page after these entries of its history."""
    last: dict[str, Edit | None] = {}
    for edit in edits:
        last[edit.line] = edit
        if edit.answers:
            last[edit.answers] = None
    if not last:
        return page
    lines, unplaced = list(page.lines), list(page.unplaced)
    for line_id, edit in last.items():
        state = edit.after if edit else None
        at = next((i for i, line in enumerate(lines) if line.id == line_id), None)
        if at is not None:
            if edit and state:
                update = state.model_dump() | {"version": edit.version}
                lines[at] = lines[at].model_copy(update=update)
            elif lines[at].drawn:
                del lines[at]
            continue
        unplaced = [line for line in unplaced if line.id != line_id]
        if edit and state and state.status == REVIEWED:
            saved = _saved_line(edit, state)
            if edit.drawn:
                _insert(lines, saved)
            else:
                unplaced.append(saved)
    return PageText.model_validate(
        page.model_dump()
        | {
            "version": max(page.version, edits[-1].version),
            "lines": [line.model_dump() for line in lines],
            "unplaced": [line.model_dump() for line in unplaced],
        }
    )


def load_page(folder: Path, document: Document, page: int, limit: int) -> PageText | None:
    """The text of a page, or None when no run has read it yet. A save cut short between the
    history and the page file is completed here."""
    if not 1 <= page <= len(document.pages):
        raise DocumentError(f"the document has no page {page}")
    if not document.pages[page - 1].read:
        return None
    return current_page(folder, document.source_sha256, page, limit)


def current_page(folder: Path, source_sha256: str, page: int, limit: int) -> PageText:
    text = read_page(folder, source_sha256, page, limit)
    edits = read_edits(folder, source_sha256, page, limit)
    return apply_edits(text, [edit for edit in edits if edit.version > text.version])


# One save


def _checked_text(text: str) -> str:
    text = text.strip()
    if not text:
        raise ChangeRefusedError("There is no text to save. If nothing is written there, say so.")
    if any(ord(character) < 32 for character in text):
        raise ChangeRefusedError("The text must be on one line.")
    return text


def _entry_state(edits: list[Edit], entry: int | None) -> State | None:
    if entry == 0:
        return edits[0].before if edits else None
    return next((edit.after for edit in edits if edit.version == entry), None)


def _edit(
    page: PageText,
    edits: list[Edit],
    change: Change,
    size: tuple[float, float],
    reviewer: str,
    options: SaveSettings,
) -> Edit:
    """The history entry a change makes, or the reason it is refused."""
    now = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    own = [edit for edit in edits if edit.line == change.line]
    on_page = next((line for line in page.lines if line.id == change.line), None)
    waiting = next((line for line in page.unplaced if line.id == change.line), None)
    line = on_page or waiting
    if change.action == "add":
        if line or own:
            raise ConflictError("This line is already saved.")
    else:
        version = line.version if line else own[-1].version if own else None
        if version is None:
            raise ConflictError("This line is no longer on the page.")
        if version != change.version:
            raise ConflictError("This line was changed meanwhile.")
        if not line and change.action != "restore":
            raise ConflictError("This line was removed meanwhile.")
    if change.answers:
        if change.action not in ("add", "save"):
            raise ChangeRefusedError("Only a saved or a new line can take the place of another.")
        if all(line.id != change.answers for line in page.unplaced):
            raise ConflictError("That saved line already has its place.")

    def reviewed(text: str) -> State:
        return State(text=text, status=REVIEWED, reviewer=reviewer, reviewed_at=now)

    box, drawn = (line.box, line.drawn) if line else (change.box, True)
    after: State | None
    if change.action == "add":
        if change.box is None:
            raise ChangeRefusedError("A new line needs its box.")
        b, least = change.box, options.smallest_box_points
        if b.x0 < 0 or b.y0 < 0 or b.x1 > size[0] or b.y1 > size[1]:
            raise ChangeRefusedError("The box is outside the page.")
        if b.x1 - b.x0 < least or b.y1 - b.y0 < least:
            raise ChangeRefusedError("The box is too small.")
        after = reviewed(_checked_text(change.text))
    elif change.action == "restore":
        if waiting:
            raise ChangeRefusedError("Give this line its place first.")
        if not line:
            box, drawn = own[-1].box, own[-1].drawn
        found = _entry_state(own, change.entry)
        if found is None or (not line and found.status != REVIEWED):
            raise ChangeRefusedError("There is no such earlier version.")
        # Bringing a reviewed text back is this person's approval, now.
        after = found if found.status == UNREVIEWED else reviewed(found.text)
        if on_page and on_page.drawn and after.status != REVIEWED:
            raise ChangeRefusedError("There is no such earlier version.")
    elif change.action == "remove":
        if on_page and not on_page.drawn:
            raise ChangeRefusedError("Only a line drawn by a person can be removed.")
        after = None
    elif waiting:
        raise ChangeRefusedError("Give this line its place first.")
    elif change.action == "nothing":
        if drawn:
            raise ChangeRefusedError("Remove this line instead: a person drew it.")
        after = reviewed("")
    else:
        after = reviewed(_checked_text(change.text))
    assert box is not None
    return Edit(
        source_sha256=page.source_sha256,
        page=page.page,
        version=max([page.version, *(edit.version for edit in edits)]) + 1,
        action=change.action,
        line=change.line,
        box=box,
        drawn=drawn,
        before=_state(line) if line else None,
        after=after,
        answers=change.answers,
        by=reviewer,
        at=now,
    )


def save_change(
    folder: Path,
    number: int,
    change: Change,
    reviewer: str,
    limit: int,
    options: SaveSettings,
) -> PageText:
    """Saves one line, under that person's name, and returns the page as it now is."""
    with locked(folder, options):
        document = load_document(folder, limit)
        page = load_page(folder, document, number, limit)
        if page is None:
            raise ChangeRefusedError("This page is not read yet.")
        entry = document.pages[number - 1]
        edits = read_edits(folder, document.source_sha256, number, limit)
        edit = _edit(page, edits, change, (entry.width, entry.height), reviewer, options)
        result = apply_edits(page, [edit])  # before writing: an entry that fails is never kept
        _append(folder, edit)
        try:
            write_json(page_file(folder, number), result)
        except OSError as error:
            # The save is in the history, and every reading of the page takes it from there.
            LOGGER.warning(
                "The file of page %d was not replaced (%s); the save is in its history",
                number,
                type(error).__name__,
            )
        return result


def removed_lines(page: PageText, edits: list[Edit]) -> list[Edit]:
    """The last entry of each line a person removed, so it can be brought back."""
    present = {line.id for line in (*page.lines, *page.unplaced)}
    placed = {edit.answers for edit in edits}
    last = {edit.line: edit for edit in edits}
    return [
        edit
        for line_id, edit in last.items()
        if edit.after is None and line_id not in present and line_id not in placed
    ]


def line_history(edits: list[Edit], line_id: str) -> list[dict[str, object]]:
    """Every version of a line, oldest first; `entry` names it in a "restore"."""
    own = [edit for edit in edits if edit.line == line_id]
    first = [{"entry": 0, "action": "", "by": "", "at": "", "state": own[0].before}] if own else []
    later = [
        {"entry": e.version, "action": e.action, "by": e.by, "at": e.at, "state": e.after}
        for e in own
    ]
    return [
        item | {"state": item["state"].model_dump() if item["state"] else None}
        for item in (*first, *later)
        if item["state"] or item["entry"]
    ]


# Another run


def same_places(old: list[Line], new: list[Line], least: float) -> dict[int, int]:
    """Which new line stands where an old one stood: the same ID, else one to one by overlap. An
    old line with two candidates, or sharing its only one, has none."""
    by_id = {line.id: index for index, line in enumerate(new)}
    found = {i: by_id[line.id] for i, line in enumerate(old) if line.id in by_id}
    taken = set(found.values())
    near = {
        i: [
            j
            for j, other in enumerate(new)
            if j not in taken and overlap(line.box, other.box) >= least
        ]
        for i, line in enumerate(old)
        if i not in found
    }
    wanted = Counter(j for candidates in near.values() for j in candidates)
    return found | {
        i: candidates[0]
        for i, candidates in near.items()
        if len(candidates) == 1 and wanted[candidates[0]] == 1
    }


def _with_save(line: Line, saved: Line) -> Line:
    """The run's line with the text a person saved at its place; what the new run proposes
    instead stays one click away."""
    other = [line.text] if line.text.strip() and line.text != saved.text else []
    return line.model_copy(
        update=_state(saved).model_dump()
        | {"id": saved.id, "alternatives": list(dict.fromkeys([*other, *line.alternatives]))}
    )


def _house(page: PageText, saved: list[Line], least: float) -> PageText:
    """Gives saved lines that are on no line of the page their place, or lists them."""
    lines, unplaced = list(page.lines), list(page.unplaced)
    places = same_places(saved, lines, least)
    homeless = []
    for i, line in enumerate(saved):
        j = places.get(i)
        if j is not None and lines[j].status != REVIEWED:
            lines[j] = _with_save(lines[j], line)
        else:
            homeless.append(line)
    for line in homeless:
        if line.drawn:
            _insert(lines, line)
        else:
            unplaced.append(_waiting(line))
    return page.model_copy(update={"lines": lines, "unplaced": unplaced})


def _numbered(page: PageText, version: int) -> PageText:
    """Every line takes the new page version: a save made from the earlier page is refused."""
    renew = {"version": version}
    return PageText.model_validate(
        page.model_copy(
            update=renew
            | {
                "lines": [line.model_copy(update=renew) for line in page.lines],
                "unplaced": [line.model_copy(update=renew) for line in page.unplaced],
            }
        ).model_dump()
    )


def carry(old: PageText, new: PageText, options: SaveSettings) -> PageText:
    """The page of another run, with the lines of the present one found again: their IDs, and the
    text people saved."""
    least = options.same_place
    places = same_places(old.lines, new.lines, least)
    lines = list(new.lines)
    left = []
    for i, line in enumerate(old.lines):
        if i not in places:
            left += [line] if line.status == REVIEWED else []
        elif line.status == REVIEWED:
            lines[places[i]] = _with_save(lines[places[i]], line)
        else:
            lines[places[i]] = lines[places[i]].model_copy(update={"id": line.id})
    # One that shares its place with another line of the old page is not matched on its own after.
    for line in left:
        if line.drawn:
            _insert(lines, line)
    page = new.model_copy(
        update={"lines": lines, "unplaced": [_waiting(line) for line in left if not line.drawn]}
    )
    return _numbered(_house(page, old.unplaced, least), old.version + 1)


def with_history(page: PageText, edits: list[Edit], options: SaveSettings) -> PageText:
    """A page with the saves of a history it does not have yet, each at its place or listed."""
    applied = apply_edits(page, edits)
    known = {line.id for line in (*page.lines, *page.unplaced)}
    loose = [
        line for line in (*applied.lines, *applied.unplaced) if line.id not in known
    ]  # drawn, or with an ID of another run
    ids = {line.id for line in loose}
    rest = applied.model_copy(
        update={
            "lines": [line for line in applied.lines if line.id not in ids],
            "unplaced": [line for line in applied.unplaced if line.id not in ids],
        }
    )
    return _numbered(_house(rest, loose, options.same_place), applied.version + 1)


# Backup


class BackupFile(Record):
    sha256: str = Field(pattern=HASH)
    saves: int = Field(ge=1)


class Manifest(Record):
    """`manifest.json` of a backup: what it must hold, by page."""

    schema_version: Literal["1"] = "1"
    source_sha256: str = Field(pattern=HASH)
    created_at: str
    pages: dict[int, BackupFile] = Field(min_length=1)


def _histories(folder: Path) -> dict[int, Path]:
    return {int(p.stem): p for p in sorted((folder / EDITS_FOLDER).glob("[0-9]*.jsonl"))}


def check_backup(backup: Path, limit: int) -> tuple[Manifest, dict[int, bytes]]:
    """Reads a backup back: every page it names, whole and unchanged, and nothing else."""
    if not (backup / MANIFEST_FILE).is_file():
        raise DocumentError("this is not a backup of saves: name its saves_Backup_... folder")
    manifest = Manifest.model_validate(read_json(backup / MANIFEST_FILE, limit))
    files = _histories(backup)
    if set(files) != set(manifest.pages):
        raise DocumentError("the backup does not hold the pages it names")
    contents = {}
    for page, expected in manifest.pages.items():
        content = files[page].read_bytes()
        if (
            hashlib.sha256(content).hexdigest() != expected.sha256
            or len(_parse(content, manifest.source_sha256, page)) != expected.saves
        ):
            raise DocumentError(f"the backup of page {page} is damaged")
        contents[page] = content
    return manifest, contents


def backup_saves(folder: Path, output: Path, limit: int, options: SaveSettings) -> Path:
    """Copies every history to a new folder under `output`, then reads the copy back."""
    if output.resolve().is_relative_to(folder.resolve()):
        raise DocumentError("keep the backup outside the document's own folder")
    with locked(folder, options):
        source = load_document(folder, limit).source_sha256
        contents = {page: _finished(p.read_bytes()) for page, p in _histories(folder).items()}
    contents = {page: content for page, content in contents.items() if content}
    if not contents:
        raise DocumentError("this document has no saves yet")
    now = datetime.now()
    target = output / f"saves_Backup_{now:%Y%m%d_%H%M%S}"
    (target / EDITS_FOLDER).mkdir(parents=True)
    pages = {
        page: BackupFile(
            sha256=hashlib.sha256(content).hexdigest(), saves=len(_parse(content, source, page))
        )
        for page, content in contents.items()
    }
    for page, content in contents.items():
        edits_file(target, page).write_bytes(content)
    write_json(
        target / MANIFEST_FILE,
        Manifest(
            source_sha256=source, created_at=now.isoformat(timespec="seconds"), pages=pages
        ).model_dump(mode="json"),
    )
    check_backup(target, limit)
    LOGGER.info(
        "Backup: %d saves on %d pages, copied to %s and read back",
        sum(file.saves for file in pages.values()),
        len(pages),
        target.name,
    )
    return target


def restore_saves(folder: Path, backup: Path, limit: int, options: SaveSettings) -> None:
    """Brings a backup's saves back into a document of the same PDF, whatever run it now shows.

    Everything is checked before anything is written. Saves made since the backup are kept; a page
    whose two histories went different ways stops the restore.
    """
    manifest, contents = check_backup(backup, limit)
    with locked(folder, options):
        document = load_document(folder, limit)
        source = document.source_sha256
        if manifest.source_sha256 != source:
            raise DocumentError("the backup belongs to another PDF")
        restored: dict[int, PageText] = {}
        for number, content in contents.items():
            path = edits_file(folder, number)
            present = _finished(path.read_bytes()) if path.exists() else b""
            if present.startswith(content):
                continue
            if not content.startswith(present):
                raise DocumentError(
                    f"page {number} has other saves than the backup; nothing was restored"
                )
            page = load_page(folder, document, number, limit)
            if page is None:
                raise DocumentError(
                    f"page {number} has saves but is not read in this document; add its run first"
                )
            missing = _parse(content, source, number)[len(_parse(present, source, number)) :]
            restored[number] = with_history(page, missing, options)
        for number, page in restored.items():
            path = edits_file(folder, number)
            path.parent.mkdir(exist_ok=True)
            temp = path.with_suffix(".jsonl.tmp")
            temp.write_bytes(contents[number])
            os.replace(temp, path)
            write_json(page_file(folder, number), page)
    LOGGER.info("Restore: %d pages brought back, %d had every save", len(restored), len(contents))
    report_unplaced(list(restored.values()))


def report_unplaced(pages: list[PageText]) -> None:
    listed = [f"{page.page} ({len(page.unplaced)})" for page in pages if page.unplaced]
    if listed:
        LOGGER.warning(
            "Saved lines for a person to place in the reader, by page: %s", ", ".join(listed)
        )


# review.json


def review_from_saves(
    source: Path,
    analysis: Analysis,
    folder: Path,
    output: Path,
    settings: Settings,
) -> Review:
    """`review.json` of one run, from the lines saved in the reader. Its bindings are worked out
    on this run, and `cleanup_reviewed` is always false: no ink is removed before a person has
    inspected that separately.
    """
    limit = settings.max_json_bytes
    document = load_document(folder, limit)
    if not file_hash(source) == analysis.source_sha256 == document.source_sha256:
        raise DocumentError("the PDF, the analysis and the document are not of the same source")
    lines: dict[str, Line] = {}
    drawn = waiting = 0
    for number in (page.geometry.page for page in analysis.pages):
        page = load_page(folder, document, number, limit)
        if page is None or page.run.run_id != analysis.run_id:
            raise DocumentError(
                f"page {number} of the document is not from run {analysis.run_id[:SHORT_ID]}; "
                "add that run to the document first"
            )
        lines |= {line.annotation_id: line for line in page.lines if line.annotation_id}
        drawn += sum(line.drawn for line in page.lines)
        waiting += len(page.unplaced)

    def decided(decision: Decision) -> Decision:
        line = lines[decision.annotation_id]
        if line.status != REVIEWED:
            return decision
        return Decision(
            **decision.model_dump(exclude={"state", "reviewer", "reviewed_at"}),
            # Nothing is written there: the ink stays, and is no text to index.
            state="approved" if line.text else "rejected",
            reviewer=line.reviewer,
            reviewed_at=line.reviewed_at,
        )

    existing = output / "review.json"
    if existing.exists():
        for old in Review.model_validate(read_json(existing, limit)).decisions:
            line = lines.get(old.annotation_id)
            if old.cleanup_reviewed or (
                old.state != "pending" and (line is None or line.status != REVIEWED)
            ):
                raise DocumentError(
                    "the output folder has a review.json with decisions made outside the reader; "
                    "choose another output folder"
                )
    texts = Review(
        analysis_sha256="",
        decisions=[
            Decision(annotation_id=key, binding="", text=line.text) for key, line in lines.items()
        ],
    )
    pending = create_review(source, analysis, output, settings, texts)
    review = pending.model_copy(update={"decisions": [decided(d) for d in pending.decisions]})
    write_json(existing, review)
    counts = Counter(decision.state for decision in review.decisions)
    LOGGER.info(
        "Review from the document: %d approved, %d with nothing written, %d pending. Not in it, "
        "because this run has no such line: %d drawn by a person, %d waiting for a place",
        counts["approved"],
        counts["rejected"],
        counts["pending"],
        drawn,
        waiting,
    )
    return review
