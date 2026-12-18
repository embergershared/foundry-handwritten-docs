"""The side-by-side reader, on an entirely synthetic document folder (no real page text)."""

import logging
import random
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw
from starlette.testclient import TestClient

from handwritten_docs import reader
from handwritten_docs.config import ReaderSettings, Settings
from handwritten_docs.models import Box
from handwritten_docs.pages import (
    Document,
    DocumentError,
    Line,
    PageEntry,
    PageText,
    RepeatFlags,
    RunReference,
    image_file,
    page_file,
)
from handwritten_docs.reader import Library, create_app, places
from handwritten_docs.storage import digest, file_hash, write_json

SETTINGS = Settings()
OPTIONS = ReaderSettings()
BASE = "http://127.0.0.1:8765"
MARKUP = "<img src=x onerror=alert(1)> & <b>bold</b>"
LONG = "A long remark written in a very small place, which cannot fit even in the smallest letters"
TITLE = "Synthetic <notes> & drawings"
PORTRAIT, LANDSCAPE = (600, 780), (780, 600)
UNREAD_PAGE = 3


def line_id(page: int, index: int) -> str:
    return digest(["synthetic", page, index])[:24]


def synthetic_lines(page: int) -> list[Line]:
    """Every kind of line the reader shows, then plain ones down the page."""
    special: list[dict[str, Any]] = [
        {"box": (40, 40, 260, 60), "text": "Reviewed heading", "status": "reviewed"},
        {"box": (300, 40, 560, 58), "text": MARKUP},
        {"box": (40, 80, 110, 92), "text": LONG},
        {"box": (40, 110, 200, 170), "text": "", "kind": "unknown", "vision_text": ""},
        {"box": (300, 110, 480, 170), "text": "A. Person", "kind": "signature"},
        # Two pairs of overlapping boxes: side by side, and one inside the other.
        {"box": (40, 200, 260, 220), "text": "Left of a pair"},
        {"box": (240, 202, 460, 222), "text": "Right of a pair"},
        {"box": (40, 240, 400, 290), "text": "Around another"},
        {"box": (60, 262, 160, 280), "text": "Inside"},
        {"box": (500, 100, 520, 380), "text": "Written down the side of the page"},
    ]
    plain = [
        {"box": (40, y, 60 + 9 * (12 + y % 30), y + 16), "text": f"Page {page} note at {y}"}
        for y in range(310, 580, 24)
    ]
    lines = []
    for index, entry in enumerate([*special, *plain]):
        text = entry["text"]
        signed = entry.get("status") == "reviewed"
        lines.append(
            Line(
                id=line_id(page, index),
                annotation_id=line_id(page, index),
                box=Box(**dict(zip(("x0", "y0", "x1", "y1"), entry["box"], strict=True))),
                kind=entry.get("kind", "text"),
                text=text,
                di_text=text and f"{text}?",
                vision_text=entry.get("vision_text", text),
                alternatives=["Reviewed heeding"] if signed else [],
                reasons=["readings differ"],
                cells=[],
                word_indexes=[],
                status=entry.get("status", "unreviewed"),
                reviewer="A. Reviewer" if signed else "",
                reviewed_at="2026-12-17T10:00:00Z" if signed else "",
            )
        )
    return lines


def synthetic_document(folder: Path, pages: int = 4, title: str = TITLE) -> Document:
    """A document folder as `document.py` leaves it, with scans drawn from the lines."""
    source = digest(["synthetic document", title])
    entries = []
    (folder / "pages").mkdir(parents=True)
    for number in range(1, pages + 1):
        width, height = LANDSCAPE if number == 2 else PORTRAIT
        lines = synthetic_lines(number)
        image = Image.new("RGB", (width, height), "white")
        draw = ImageDraw.Draw(image)
        for line in lines:
            box = (line.box.x0, line.box.y0, line.box.x1, line.box.y1)
            if line.text and line.kind == "text":
                draw.text(box[:2], line.text[: int((box[2] - box[0]) / 6)], fill="#223")
            else:
                draw.line((*box[:2], box[2], box[3] - 20, box[0], box[3]), fill="#223", width=2)
        image.save(image_file(folder, number))
        entries.append(
            PageEntry(
                page=number,
                width=width,
                height=height,
                image_sha256=file_hash(image_file(folder, number)),
                read=number != UNREAD_PAGE,
            )
        )
        if number != UNREAD_PAGE:
            text = PageText(
                source_sha256=source,
                page=number,
                run=RunReference(
                    run_id=digest("run"),
                    evidence_sha256=digest("evidence"),
                    vision_model="synthetic",
                    recognition_profile="synthetic",
                ),
                word_count=0,
                lines=lines,
            )
            write_json(page_file(folder, number), text)
    flags = RepeatFlags(source_sha256=source, lines={line_id(1, 5): ["Left of a pear"]})
    write_json(folder / "repeats.json", flags)
    document = Document(source_sha256=source, title=title, image_dpi=72, pages=entries)
    write_json(folder / "document.json", document)
    return document


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    synthetic_document(tmp_path / "private-folder-name")
    return tmp_path / "private-folder-name"


@pytest.fixture
def client(folder: Path) -> TestClient:
    return TestClient(create_app([folder], SETTINGS, OPTIONS), base_url=BASE)


def key_of(title: str = TITLE) -> str:
    return digest(["synthetic document", title])[: reader.DOCUMENT_ID]


API = f"/api/documents/{key_of()}"


# What it serves


def test_the_page_list_opens_no_page_and_the_counts_come_apart(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    counts = client.get(f"{API}/counts").json()
    total = len(synthetic_lines(1))
    assert counts[0] == {"unreviewed": total - 2, "reviewed": 1, "unread": 1, "unplaced": 0}
    assert len(counts) == 4 and set(counts[UNREAD_PAGE - 1].values()) == {0}
    monkeypatch.setattr(Library, "page", lambda *args: pytest.fail("a page file was opened"))
    listing = client.get(API).json()
    assert listing["title"] == TITLE
    assert [(p["width"], p["height"]) for p in listing["pages"]][:2] == [PORTRAIT, LANDSCAPE]
    assert [p["read"] for p in listing["pages"]] == [True, True, False, True]
    assert listing["display"]["smallest_text_px"] == OPTIONS.smallest_text_px


def test_the_lines_of_a_page_keep_their_order_text_and_readings(client: TestClient) -> None:
    lines = client.get(f"{API}/pages/1").json()["lines"]
    assert [line["id"] for line in lines] == [line.id for line in synthetic_lines(1)]
    heading, markup, _, ink, signature, left = lines[:6]
    assert (heading["state"], heading["reviewer"]) == ("reviewed", "A. Reviewer")
    assert (markup["text"], markup["di"]) == (MARKUP, f"{MARKUP}?")
    assert (ink["state"], ink["picture"], ink["vision"]) == ("unread", True, "")
    assert (signature["state"], signature["picture"]) == ("unreviewed", True)
    assert not heading["picture"]
    # The spelling offered by the check over the whole document.
    assert left["spellings"] == ["Left of a pear"]


def test_a_page_not_read_yet_has_its_scan_and_no_lines(client: TestClient) -> None:
    assert client.get(f"{API}/pages/{UNREAD_PAGE}").json()["lines"] == []
    answer = client.get(f"{API}/pages/{UNREAD_PAGE}/image")
    assert answer.headers["content-type"] == "image/png"
    assert answer.content.startswith(b"\x89PNG")


def test_a_saved_page_shows_without_a_restart(client: TestClient, folder: Path) -> None:
    client.get(f"{API}/counts")
    page = PageText.model_validate_json(page_file(folder, 1).read_bytes())
    page.lines[1].text = "Corrected since"
    write_json(page_file(folder, 1), page.model_copy(update={"version": 2}))
    answer = client.get(f"{API}/pages/1").json()
    assert (answer["version"], answer["lines"][1]["text"]) == (2, "Corrected since")


def test_several_documents_are_listed_and_one_opens_directly(
    client: TestClient, folder: Path, tmp_path: Path
) -> None:
    assert client.get("/", follow_redirects=False).headers["location"] == f"/documents/{key_of()}"
    synthetic_document(tmp_path / "second", 3, "Second")
    both = TestClient(create_app([folder, tmp_path / "second"], SETTINGS, OPTIONS), base_url=BASE)
    html = both.get("/").text
    assert f"/documents/{key_of('Second')}" in html and "Synthetic &lt;notes&gt;" in html
    assert "3 of 4 pages read" in html
    with pytest.raises(DocumentError, match="same PDF"):
        Library([folder, folder], SETTINGS.max_json_bytes)


# What it refuses


@pytest.mark.parametrize("host", ["example.invalid", "example.invalid:8765", "127.0.0.1.evil", ""])
def test_another_host_name_is_refused(client: TestClient, host: str) -> None:
    answer = client.get(API, headers={"host": host})
    assert answer.status_code == 400
    assert TITLE not in answer.text
    assert answer.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.1:8765", "localhost:9000"])
def test_this_computer_is_accepted(client: TestClient, host: str) -> None:
    assert client.get(API, headers={"host": host}).status_code == 200


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_nothing_can_be_changed(client: TestClient, method: str) -> None:
    for path in (API, f"{API}/pages/1", f"/documents/{key_of()}"):
        assert getattr(client, method)(path).status_code == 405


@pytest.mark.parametrize(
    "path",
    [
        "/api/documents/unknown",
        "/documents/private-folder-name",
        f"{API}/pages/0",
        f"{API}/pages/5",
        f"{API}/pages/5/image",
        f"{API}/pages/-1",
        f"{API}/pages/../document.json",
        f"{API}/pages/%2e%2e%2fdocument.json",
        f"{API}/document.json",
        "/static/..%2fconfig.py",
        "/static/reader.py",
        "/pages/0001.png",
    ],
)
def test_only_the_pages_of_the_document_are_served(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_the_page_runs_no_inline_or_outside_code(client: TestClient) -> None:
    answer = client.get(f"/documents/{key_of()}")
    policy = answer.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy and "http" not in policy
    assert answer.headers["cache-control"] == "no-store"
    html = answer.text
    assert "Synthetic &lt;notes&gt; &amp; drawings" in html and "<notes>" not in html
    assert "http:" not in html and "https:" not in html and " style=" not in html
    assert "<script>" not in html and "<style>" not in html
    for name in ("theme.js", "controls.js", "reader.js", "base.css", "controls.css", "reader.css"):
        assert f"/static/{name}" in html
        assert client.get(f"/static/{name}").status_code == 200


def test_the_script_never_puts_text_in_as_markup() -> None:
    script = reader.static_files()["reader.js"][1]
    for name in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert name not in script
    assert "http://" not in script and "https://" not in script


def test_a_damaged_file_is_reported_without_its_text(
    client: TestClient, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "private handwriting"
    write_json(page_file(folder, 1), {"lines": secret})
    image_file(folder, 2).write_bytes(b"another picture")
    with caplog.at_level(logging.DEBUG):
        answers = [client.get(f"{API}/pages/1"), client.get(f"{API}/pages/2/image")]
    assert [answer.status_code for answer in answers] == [500, 409]
    for text in (secret, "another picture", "private-folder-name", TITLE):
        assert text not in caplog.text
        assert all(text not in answer.text for answer in answers)


# Saving

NAME = "A. Reviewer"
EDITS = f"{API}/pages/1/edits"
OWN = {"origin": BASE}


@pytest.fixture
def editor(folder: Path) -> TestClient:
    return TestClient(create_app([folder], SETTINGS, OPTIONS, NAME), base_url=BASE)


def saved(text: str = "Corrected", **values: Any) -> dict[str, Any]:
    return {"action": "save", "line": line_id(1, 5), "version": 1, "text": text} | values


def test_a_save_answers_with_the_page_and_shows_everywhere(editor: TestClient) -> None:
    assert editor.get(API).json()["reviewer"] == NAME
    answer = editor.post(EDITS, json=saved(), headers=OWN)
    assert answer.status_code == 200
    line = next(line for line in answer.json()["lines"] if line["id"] == line_id(1, 5))
    assert (line["text"], line["state"], line["reviewer"]) == ("Corrected", "reviewed", NAME)
    assert editor.get(f"{API}/pages/1").json() == answer.json()
    assert editor.get(f"{API}/counts").json()[0]["reviewed"] == 2
    versions = editor.get(f"{API}/pages/1/lines/{line_id(1, 5)}/history").json()
    assert [v["state"]["text"] for v in versions] == ["Left of a pair", "Corrected"]


def test_a_line_where_nothing_is_written_shows_no_ink(editor: TestClient) -> None:
    request = {"action": "nothing", "line": line_id(1, 5), "version": 1}
    page = editor.post(EDITS, json=request, headers=OWN).json()
    line = next(line for line in page["lines"] if line["id"] == line_id(1, 5))
    assert (line["text"], line["state"], line["picture"]) == ("", "reviewed", False)


def test_the_second_save_of_a_line_is_refused_with_the_newer_text(editor: TestClient) -> None:
    editor.post(EDITS, json=saved("First"), headers=OWN)
    answer = editor.post(EDITS, json=saved("Second"), headers=OWN)
    assert answer.status_code == 409
    line = next(x for x in answer.json()["page"]["lines"] if x["id"] == line_id(1, 5))
    assert (line["text"], line["version"]) == ("First", 2)


def test_a_removed_line_is_listed_with_the_entry_that_brings_it_back(editor: TestClient) -> None:
    line = "f" * 24
    box = {"x0": 420, "y0": 600, "x1": 560, "y1": 620}
    request = {"action": "add", "line": line, "text": "Drawn", "box": box}
    assert editor.post(EDITS, json=request, headers=OWN).status_code == 200
    request = {"action": "remove", "line": line, "version": 2}
    (gone,) = editor.post(EDITS, json=request, headers=OWN).json()["removed"]
    assert (gone["text"], gone["entry"], gone["version"]) == ("Drawn", 2, 3)
    request = {"action": "restore", "line": line, "version": 3, "entry": gone["entry"]}
    page = editor.post(EDITS, json=request, headers=OWN).json()
    assert page["removed"] == [] and line in {entry["id"] for entry in page["lines"]}


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"origin": "null"},
        {"origin": "http://127.0.0.1:9999"},
        {"origin": "http://localhost:8765"},
        {"origin": "https://127.0.0.1:8765"},
        {"origin": "http://127.0.0.1:8765.example.invalid"},
        {"origin": "http://example.invalid"},
    ],
)
def test_only_the_readers_own_page_can_save(
    editor: TestClient, folder: Path, headers: dict[str, str]
) -> None:
    assert editor.post(EDITS, json=saved(), headers=headers).status_code == 403
    assert not (folder / "edits").exists()


def test_a_save_is_json_of_a_limited_size(editor: TestClient, folder: Path) -> None:
    plain = OWN | {"content-type": "text/plain"}
    assert editor.post(EDITS, content="{}", headers=plain).status_code == 415
    typed = OWN | {"content-type": "application/json"}
    size = OPTIONS.max_save_bytes + 1
    assert editor.post(EDITS, content=b" " * size, headers=typed).status_code == 413
    # Without an announced length, in small parts.
    parts = (b" " * 1000 for _ in range(size // 1000 + 1))
    assert editor.post(EDITS, content=parts, headers=typed).status_code == 413
    assert editor.post(EDITS, json=saved("x" * 4000), headers=OWN).status_code == 200


@pytest.mark.parametrize(
    "request_body",
    [
        {"action": "approve-all"},
        saved(line="../../etc"),
        saved("x" * 4001),
        saved() | {"reviewer": "Someone else"},
        saved(""),
        {"action": "nothing", "line": "0" * 24},
        {"action": "add", "line": "f" * 24, "text": "x", "box": {"x0": 5, "y0": 5}},
    ],
)
def test_a_wrong_change_is_refused_and_writes_nothing(
    editor: TestClient, folder: Path, request_body: dict, caplog: pytest.LogCaptureFixture
) -> None:
    answer = editor.post(EDITS, json=request_body, headers=OWN)
    assert answer.status_code in (400, 409)
    assert "Someone else" not in answer.text + caplog.text
    assert not (folder / "edits").exists()


def test_without_a_name_the_reader_is_read_only(client: TestClient, folder: Path) -> None:
    assert client.get(API).json()["reviewer"] == ""
    assert client.post(EDITS, json=saved(), headers=OWN).status_code == 403
    assert not (folder / "edits").exists()


def test_the_name_comes_from_the_setting_then_the_sign_in(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    asked = []
    monkeypatch.setattr(reader.shutil, "which", lambda name: name)

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess:
        asked.append(command)
        return subprocess.CompletedProcess(command, 0, "someone@example.invalid\n", "")

    monkeypatch.setattr(reader.subprocess, "run", run)
    monkeypatch.setenv(reader.REVIEWER_ENVIRONMENT, f" {NAME} ")
    assert reader.reviewer_name(1) == NAME and not asked
    monkeypatch.delenv(reader.REVIEWER_ENVIRONMENT)
    assert reader.reviewer_name(1) == "someone@example.invalid" and len(asked) == 1
    monkeypatch.setattr(reader.shutil, "which", lambda name: None)
    assert reader.reviewer_name(1) == ""
    assert "Saving is off" in caplog.text
    assert NAME not in caplog.text and "someone" not in caplog.text
    monkeypatch.setenv(reader.REVIEWER_ENVIRONMENT, "x" * 101)
    with pytest.raises(DocumentError, match="at most 100"):
        reader.reviewer_name(1)


# Typed lines never hide each other


def apart(a: tuple, b: tuple) -> bool:
    return a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]


def test_places_are_the_boxes_when_nothing_overlaps() -> None:
    boxes = [Box(x0=0, y0=0, x1=10, y1=10), Box(x0=10, y0=0, x1=20, y1=10)]
    assert places(boxes) == [(0, 0, 10, 10), (10, 0, 20, 10)]


def test_overlapping_boxes_are_cut_apart_where_least_is_lost() -> None:
    side_by_side = places([Box(x0=0, y0=0, x1=100, y1=20), Box(x0=90, y0=2, x1=200, y1=22)])
    assert side_by_side[0][2] == side_by_side[1][0] == 95  # split across, not in height
    around, inside = places([Box(x0=0, y0=0, x1=100, y1=50), Box(x0=10, y0=30, x1=60, y1=45)])
    assert inside == (10, 30, 60, 45) and around == (0, 0, 100, 30)
    same = Box(x0=0, y0=0, x1=40, y1=20)
    first, second = places([same, same])
    assert apart(first, second)


def test_crowded_places_never_overlap_and_never_vanish() -> None:
    rng = random.Random(68)
    for _ in range(50):
        boxes = []
        for _ in range(40):
            x, y = rng.uniform(0, 500), rng.uniform(0, 700)
            boxes.append(Box(x0=x, y0=y, x1=x + rng.uniform(5, 200), y1=y + rng.uniform(5, 40)))
        result = places(boxes)
        assert all(apart(a, b) for i, a in enumerate(result) for b in result[i + 1 :])
        for box, (x0, y0, x1, y1) in zip(boxes, result, strict=True):
            assert box.x0 <= x0 < x1 <= box.x1 and box.y0 <= y0 < y1 <= box.y1


# The command


@pytest.fixture(autouse=True)
def named(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test asks the Azure CLI who is signed in on this computer."""
    monkeypatch.setenv(reader.REVIEWER_ENVIRONMENT, "Synthetic reviewer")


def test_it_listens_on_this_computer_only(
    folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen = {}

    def run(self: Any, sockets: list[socket.socket]) -> None:
        seen["address"] = sockets[0].getsockname()
        seen["access_log"] = self.config.access_log
        raise KeyboardInterrupt  # as uvicorn does after Ctrl+C

    monkeypatch.setattr(reader.uvicorn.Server, "run", run)
    with caplog.at_level(logging.INFO):
        assert reader.main([str(folder), "--port", "0"]) == 0
    assert seen["address"][0] == "127.0.0.1" and seen["access_log"] is False
    assert "http://127.0.0.1:" in caplog.text
    assert "private-folder-name" not in caplog.text and TITLE not in caplog.text
    with pytest.raises(SystemExit):
        reader.main([str(folder), "--host", "0.0.0.0"])


def test_a_port_in_use_or_a_folder_without_document_is_said(
    folder: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        assert reader.main([str(folder), "--port", str(port)]) == 1
    assert f"Port {port} is not free" in caplog.text
    assert reader.main([str(tmp_path / "private-nothing")]) == 1
    assert "could not be opened" in caplog.text and "private-nothing" not in caplog.text


def test_the_reader_loads_no_service_client() -> None:
    code = (
        "import sys; sys.path.insert(0, 'src'); import handwritten_docs.reader;"
        "bad = [m for m in sys.modules if m.startswith(('azure', 'openai', 'httpx',"
        " 'handwritten_docs.services', 'handwritten_docs.recognize', 'handwritten_docs.batch',"
        " 'handwritten_docs.index'))];"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
